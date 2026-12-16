"""SA-62 : outils catalogue en lecture seule (formations, détails, matières, frais).

Fines enveloppes autour de `services.catalogue` : la règle « seule une offre publiée et valide
est visible du public » reste portée par le service, jamais dupliquée ici.

SA-65 : les outils tolèrent les formulations du candidat (« maths », « Licence », accents oubliés)
et signalent explicitement ce qui n'est pas publié, pour que l'agent n'ait rien à inventer.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.agents.tools.base import ToolContext, ToolResult, ToolSpec
from app.models import Program, ProgramYear, Subject
from app.models.enums import ProgramLevel
from app.schemas.catalogue import CatalogueProgramOut, OfferOut, SubjectOut
from app.services import catalogue

LIST_NAME = "rechercher_formations"
DETAILS_NAME = "details_formation"
SUBJECTS_NAME = "matieres_formation"
FEES_NAME = "frais_formation"


#: Devise des montants du catalogue (voir `ProgramYear.tuition_amount`).
DEVISE = "TND"
SANS_OFFRE = (
    "Aucun tarif ni condition d'admission officiellement publiés pour cette formation : "
    "à confirmer auprès du service des admissions."
)


def _offer_payload(year: ProgramYear) -> dict[str, Any]:
    return {**OfferOut.model_validate(year).model_dump(mode="json"), "devise": DEVISE}


def _program_payload(program: Program, year: ProgramYear | None) -> dict[str, Any]:
    payload = CatalogueProgramOut.model_validate(program).model_dump(mode="json")
    payload["offer"] = _offer_payload(year) if year else None
    if year is None:
        payload["avertissement"] = SANS_OFFRE
    return payload


def _resume_payload(program: Program, year: ProgramYear | None) -> dict[str, Any]:
    """Version courte pour les listes : dix fiches complètes dépassent le contexte du LLM."""
    complet = _program_payload(program, year)
    resume = {cle: complet[cle] for cle in ("id", "name", "level", "duration_years")}
    resume["institution"] = program.institution.code
    resume["offer"] = complet["offer"] and {
        cle: complet["offer"][cle]
        for cle in (
            "academic_year",
            "tuition_amount",
            "registration_fee",
            "devise",
            "min_average",
            "bac_sections",
        )
    }
    if year is None:
        resume["avertissement"] = SANS_OFFRE
    return resume


class _Arguments(BaseModel):
    """Arguments du LLM : une valeur vide (« » ou null) équivaut à un argument absent."""

    @model_validator(mode="before")
    @classmethod
    def _ignorer_les_vides(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {cle: valeur for cle, valeur in data.items() if valeur not in (None, "")}
        return data


# --------------------------------------------------------------- rechercher_formations
#: Autres façons de nommer un niveau (clés normalisées par `_mots`).
_NIVEAUX = {
    "licences": ProgramLevel.licence,
    "preparatoire": ProgramLevel.prepa,
    "cycle preparatoire": ProgramLevel.prepa,
    "ingenieur": ProgramLevel.ingenierie,
    "cycle ingenieur": ProgramLevel.ingenierie,
    "master": ProgramLevel.autre,
    "mastere": ProgramLevel.autre,
    "mba": ProgramLevel.autre,
}


class _ListIn(_Arguments):
    q: str | None = Field(default=None, max_length=200)
    niveau: ProgramLevel | None = None
    institution: str | None = Field(default=None, max_length=20)
    competence: str | None = Field(default=None, max_length=100)
    bac_section: str | None = Field(default=None, max_length=60)
    frais_max: float | None = Field(default=None, ge=0)
    limit: int = Field(default=10, ge=1, le=50)

    @field_validator("niveau", mode="before")
    @classmethod
    def _normaliser_niveau(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        cle = " ".join(_mots(value))
        return _NIVEAUX.get(cle, cle)


#: Nombre de formations relues par le repli « par mots » (SA-62).
_MAX_RELECTURE = 200


def _mots(texte: str) -> list[str]:
    """Mots comparables : minuscules, sans accents, sans ponctuation."""
    decompose = unicodedata.normalize("NFD", texte.lower())
    sans_accents = "".join(char for char in decompose if not unicodedata.combining(char))
    return [mot for mot in re.split(r"[^a-z0-9]+", sans_accents) if len(mot) > 1]


#: Abréviations qui ne sont pas le début du nom officiel, et mots sans information.
_ALIAS_SECTION = {"maths": "mathematiques", "informatiques": "informatique"}
_MOTS_VIDES_SECTION = {"bac", "baccalaureat", "section", "de", "des", "en", "et", "la", "le"}


def _resoudre_section(saisie: str, sections: list[str]) -> list[str]:
    """Sections officielles correspondant à la saisie (« bac maths » -> « Mathématiques »)."""
    mots = [_ALIAS_SECTION.get(m, m) for m in _mots(saisie) if m not in _MOTS_VIDES_SECTION]
    if not mots:
        return []
    officielles = {s: [m for m in _mots(s) if m not in _MOTS_VIDES_SECTION] for s in sections}
    exactes = [s for s, noms in officielles.items() if sorted(noms) == sorted(mots)]
    # Chaque mot saisi commence un mot du nom officiel : « math », « sciences ex », « éco »
    debuts = [
        s
        for s, noms in officielles.items()
        if all(any(nom.startswith(mot) for nom in noms) for mot in mots)
    ]
    # Nom officiel inclus dans la saisie : « sciences de l'informatique »
    inclus = [s for s, noms in officielles.items() if set(noms) <= set(mots)]
    return exactes or debuts or inclus


def _repli_par_mots(
    context: ToolContext, params: _ListIn
) -> list[tuple[Program, ProgramYear | None]]:
    """Repli côté outil quand `q` ou `competence` ne correspond à rien tel quel.

    Le catalogue filtre `q` en sous-chaîne, donc « licence informatique » ne trouve pas
    « Licence en Informatique » ; de même « securite » n'est pas le tag « sécurité ». On relit sans
    ces deux critères (les autres filtres restent appliqués par le service) puis on exige que
    **chaque** mot apparaisse dans le nom, la description ou les compétences.
    """
    rows, _ = catalogue.list_catalogue(
        context.db,
        today=context.today,
        q=None,
        level=params.niveau,
        institution=params.institution,
        skill=None,
        bac_section=params.bac_section,
        max_tuition=params.frais_max,
        offset=0,
        size=_MAX_RELECTURE,
    )
    mots = _mots(f"{params.q or ''} {params.competence or ''}")
    if not mots:
        return []
    return [
        (program, year)
        for program, year in rows
        if set(mots)
        <= set(
            _mots(
                f"{program.name} {program.description or ''} {' '.join(program.skills_tags or [])}"
            )
        )
    ]


def rechercher_formations(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _ListIn.model_validate(arguments)
    avertissements: list[str] = []
    if params.bac_section:
        sections = catalogue.list_bac_sections(context.db, context.today)
        trouvees = _resoudre_section(params.bac_section, sections)
        if len(trouvees) == 1:
            params.bac_section = trouvees[0]
        else:
            avertissements.append(
                f"Section de bac « {params.bac_section} » non reconnue ou ambiguë : seules les "
                "formations sans restriction de section sont listées. Demande au candidat de "
                f"préciser parmi : {', '.join(trouvees or sections)}."
            )
    rows, total = catalogue.list_catalogue(
        context.db,
        today=context.today,
        q=params.q,
        level=params.niveau,
        institution=params.institution,
        skill=params.competence,
        bac_section=params.bac_section,
        max_tuition=params.frais_max,
        offset=0,
        size=params.limit,
    )
    if (params.q or params.competence) and not rows:
        rows = _repli_par_mots(context, params)
        total = len(rows)
    results = [_resume_payload(program, year) for program, year in rows[: params.limit]]
    if total > len(results):
        avertissements.append(
            f"Liste partielle : {len(results)} formations affichées sur {total}. "
            "Précise le niveau ou l'institution pour voir les autres."
        )
    data: dict[str, Any] = {"total": total, "results": results}
    if avertissements:
        data["avertissements"] = avertissements
    return ToolResult(tool=LIST_NAME, ok=True, data=data)


LIST_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "q": {
            "type": "string",
            "description": (
                "Mots-clés COURTS sur le nom ou la description (ex. « génie », « informatique »). "
                "Ne jamais recopier la question entière. Laisser vide pour lister toutes les "
                "formations."
            ),
        },
        "niveau": {
            "type": "string",
            "enum": [level.value for level in ProgramLevel],
            "description": "Niveau de la formation (« autre » : mastères et MBA).",
        },
        "institution": {"type": "string", "description": "Code institution, ex. « IIT », « ISB »."},
        "competence": {"type": "string", "description": "Compétence recherchée (tag)."},
        "bac_section": {"type": "string", "description": "Section du bac acceptée."},
        "frais_max": {"type": "number", "minimum": 0, "description": "Frais de scolarité maximum."},
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "Nombre de formations à retourner (défaut 10).",
        },
    },
}


# ----------------------------------------------------------------- details_formation
class _ProgramIn(_Arguments):
    program_id: uuid.UUID


def details_formation(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _ProgramIn.model_validate(arguments)
    program, year = catalogue.get_catalogue_program(context.db, params.program_id, context.today)
    return ToolResult(tool=DETAILS_NAME, ok=True, data=_program_payload(program, year))


PROGRAM_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_id": {
            "type": "string",
            "description": (
                "Identifiant UUID de la formation, récupéré via « rechercher_formations ». "
                "Ne jamais le deviner."
            ),
        },
    },
    "required": ["program_id"],
}


# --------------------------------------------------------------- matieres_formation
#: Au-delà, la liste est condensée : un programme complet dépasserait le contexte du LLM.
_MATIERES_DETAILLEES = 25


class _SubjectsIn(_Arguments):
    program_id: uuid.UUID
    semestre: int | None = Field(default=None, ge=1, le=12)
    specialite: str | None = Field(default=None, max_length=40)
    q: str | None = Field(default=None, max_length=200)


def _subject_payload(subject: Subject) -> dict[str, Any]:
    # Sans identifiants techniques ni champs vides : inutiles au LLM
    return SubjectOut.model_validate(subject).model_dump(
        mode="json", exclude={"id", "program_id"}, exclude_none=True
    )


def _programme_condense(subjects: list[Subject]) -> dict[str, Any]:
    """Programme long : « matière (crédits) » regroupées par semestre, spécialité et option."""
    groupes: dict[str, list[str]] = {}
    for subject in subjects:
        titre = " - ".join(
            str(partie)
            for partie in (f"Semestre {subject.semester}", subject.track, subject.option_name)
            if partie
        )
        credits = f" ({subject.credits} cr.)" if subject.credits is not None else ""
        groupes.setdefault(titre, []).append(f"{subject.name}{credits}")
    specialites = sorted({subject.track for subject in subjects if subject.track})
    data: dict[str, Any] = {"count": len(subjects), "programme": groupes}
    if len(specialites) > 1:
        data["avertissements"] = [
            f"Spécialités au choix : {', '.join(specialites)}. Les semestres sans spécialité sont "
            "communs."
        ]
    return data


def matieres_formation(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _SubjectsIn.model_validate(arguments)
    subjects = catalogue.list_public_subjects(
        context.db, params.program_id, params.semestre, params.q, params.specialite
    )
    if len(subjects) > _MATIERES_DETAILLEES:
        return ToolResult(tool=SUBJECTS_NAME, ok=True, data=_programme_condense(subjects))
    data = [_subject_payload(subject) for subject in subjects]
    return ToolResult(tool=SUBJECTS_NAME, ok=True, data={"count": len(data), "results": data})


SUBJECTS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_id": {
            "type": "string",
            "description": (
                "Identifiant UUID de la formation, récupéré via « rechercher_formations ». "
                "Ne jamais le deviner."
            ),
        },
        "semestre": {"type": "integer", "minimum": 1, "maximum": 12, "description": "Semestre."},
        "specialite": {"type": "string", "description": "Spécialité, ex. « GLID » ou « ARSI »."},
        "q": {"type": "string", "description": "Filtrer les matières par nom."},
    },
    "required": ["program_id"],
}


# ------------------------------------------------------------------ frais_formation
class _FeesIn(_Arguments):
    program_id: uuid.UUID
    annee: str | None = Field(default=None, max_length=9)


def frais_formation(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _FeesIn.model_validate(arguments)
    offer = catalogue.get_valid_offer(context.db, params.program_id, context.today, params.annee)
    return ToolResult(tool=FEES_NAME, ok=True, data=_offer_payload(offer))


FEES_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "program_id": {
            "type": "string",
            "description": (
                "Identifiant UUID de la formation, récupéré via « rechercher_formations ». "
                "Ne jamais le deviner."
            ),
        },
        "annee": {
            "type": "string",
            "description": "Année universitaire, ex. « 2026-2027 » (la plus récente par défaut).",
        },
    },
    "required": ["program_id"],
}


SPECS = [
    ToolSpec(
        name=LIST_NAME,
        label="Recherche de formations",
        description=(
            "Recherche des formations de l'IIT et de l'ISB (nom, niveau, institution, "
            "compétence, section de bac, frais maximum). Renvoie un résumé de chaque formation "
            "avec ses frais et conditions officiels du jour (bac_sections null : toutes les "
            "sections du bac sont acceptées)."
        ),
        parameters=LIST_PARAMETERS,
        handler=rechercher_formations,
        kind="read",
    ),
    ToolSpec(
        name=DETAILS_NAME,
        label="Détail d'une formation",
        description="Détail d'une formation (description, durée, débouchés, offre valide).",
        parameters=PROGRAM_PARAMETERS,
        handler=details_formation,
        kind="read",
    ),
    ToolSpec(
        name=SUBJECTS_NAME,
        label="Matières d'une formation",
        description="Matières (programme pédagogique) d'une formation, filtrables par semestre.",
        parameters=SUBJECTS_PARAMETERS,
        handler=matieres_formation,
        kind="read",
    ),
    ToolSpec(
        name=FEES_NAME,
        label="Frais et conditions d'admission",
        description="Frais et conditions d'admission (offre officielle valide) d'une formation.",
        parameters=FEES_PARAMETERS,
        handler=frais_formation,
        kind="read",
    ),
]
