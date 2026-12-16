"""SA-67 : quels outils et quelles sources l'agent a le droit d'utiliser.

- Outil : défini dans le code (`READ_TOOLS`). On ne peut ni en créer ni en renommer un par l'API,
  seulement l'autoriser ou le désactiver. Le réglage vaut pour les deux institutions.
- Source : un type de document officiel d'une institution (ex. la FAQ de l'IIT). Un responsable
  académique ne gère que les sources de son institution ; l'admin gère tout.

La configuration est relue à chaque question : un changement s'applique immédiatement.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.agents.tools import READ_TOOLS, ToolRegistry
from app.models import AgentSourceSetting, AgentToolSetting, Document, Institution, User
from app.models.enums import DocumentType, PublicationStatus, UserRole
from app.schemas.agent_config import AgentConfigOut, SourceSettingOut, ToolSettingOut


# ------------------------------------------------------------------ utilisée par l'agent
def registre_autorise(db: Session) -> ToolRegistry:
    """Registre limité aux outils autorisés : les autres sont invisibles et inexécutables."""
    desactives = set(
        db.scalars(select(AgentToolSetting.tool_name).where(AgentToolSetting.enabled.is_(False)))
    )
    registry = ToolRegistry()
    registry.register_all(spec for spec in READ_TOOLS if spec.name not in desactives)
    return registry


def sources_exclues(db: Session) -> frozenset[tuple[str, DocumentType]]:
    """Couples (code institution, type de document) que la recherche doit ignorer."""
    rows = db.execute(
        select(Institution.code, AgentSourceSetting.doc_type)
        .join(Institution, Institution.id == AgentSourceSetting.institution_id)
        .where(AgentSourceSetting.enabled.is_(False))
    )
    return frozenset((code, doc_type) for code, doc_type in rows)


# ------------------------------------------------------------------ lecture (responsable)
def _auteur(nom: str | None, email: str | None) -> str | None:
    return nom or email


def _outils(db: Session) -> list[ToolSettingOut]:
    rows = db.execute(
        select(
            AgentToolSetting.tool_name,
            AgentToolSetting.enabled,
            AgentToolSetting.updated_at,
            User.full_name,
            User.email,
        ).outerjoin(User, User.id == AgentToolSetting.updated_by)
    )
    reglages = {nom: (actif, date, _auteur(*auteur)) for nom, actif, date, *auteur in rows}
    outils = []
    for spec in READ_TOOLS:
        actif, date, auteur = reglages.get(spec.name, (True, None, None))
        outils.append(
            ToolSettingOut(
                name=spec.name,
                label=spec.label or spec.name,
                description=spec.description,
                kind=spec.kind,
                enabled=actif,
                updated_at=date,
                updated_by=auteur,
            )
        )
    return outils


def _sources(db: Session, user: User) -> list[SourceSettingOut]:
    institutions = select(Institution.id, Institution.code).order_by(Institution.code)
    if user.role == UserRole.academic:
        institutions = institutions.where(Institution.id == user.institution_id)
    rows = db.execute(
        select(
            AgentSourceSetting.institution_id,
            AgentSourceSetting.doc_type,
            AgentSourceSetting.enabled,
            AgentSourceSetting.updated_at,
            User.full_name,
            User.email,
        ).outerjoin(User, User.id == AgentSourceSetting.updated_by)
    )
    reglages = {
        (institution, type_): (actif, date, _auteur(*auteur))
        for institution, type_, actif, date, *auteur in rows
    }
    publies = {
        (institution, type_): nombre
        for institution, type_, nombre in db.execute(
            select(Document.institution_id, Document.doc_type, func.count())
            .where(Document.publication_status == PublicationStatus.published)
            .group_by(Document.institution_id, Document.doc_type)
        )
    }
    sources = []
    for institution_id, code in db.execute(institutions).all():
        for type_ in DocumentType:
            actif, date, auteur = reglages.get((institution_id, type_), (True, None, None))
            sources.append(
                SourceSettingOut(
                    institution_code=code,
                    doc_type=type_,
                    published_documents=publies.get((institution_id, type_), 0),
                    enabled=actif,
                    updated_at=date,
                    updated_by=auteur,
                )
            )
    return sources


def lire(db: Session, user: User) -> AgentConfigOut:
    return AgentConfigOut(tools=_outils(db), sources=_sources(db, user))


# -------------------------------------------------------------- modification (responsable)
def _enregistrer(
    db: Session,
    modele: type[AgentToolSetting] | type[AgentSourceSetting],
    cle: dict[str, Any],
    user: User,
    enabled: bool,
) -> None:
    """Crée ou remplace le réglage en une seule requête (deux clics simultanés : sans erreur)."""
    valeurs = {"enabled": enabled, "updated_by": user.id, "updated_at": func.now()}
    db.execute(
        insert(modele)
        .values(**cle, **valeurs)
        .on_conflict_do_update(index_elements=list(cle), set_=valeurs)
    )
    db.commit()


def modifier_outil(db: Session, user: User, name: str, enabled: bool) -> ToolSettingOut:
    if all(spec.name != name for spec in READ_TOOLS):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Outil inconnu")
    _enregistrer(db, AgentToolSetting, {"tool_name": name}, user, enabled)
    return next(outil for outil in _outils(db) if outil.name == name)


def modifier_source(
    db: Session, user: User, institution_code: str, doc_type: DocumentType, enabled: bool
) -> SourceSettingOut:
    code = institution_code.upper()
    institution_id = db.scalar(select(Institution.id).where(Institution.code == code))
    if institution_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Institution introuvable")
    if user.role == UserRole.academic and user.institution_id != institution_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Vous ne gérez pas cette institution")
    cle = {"institution_id": institution_id, "doc_type": doc_type}
    _enregistrer(db, AgentSourceSetting, cle, user, enabled)
    return next(
        source
        for source in _sources(db, user)
        if source.institution_code == code and source.doc_type == doc_type
    )
