"""SA-62 : outils catalogue en lecture seule (formations, détails, matières, frais).

Fines enveloppes autour de `services.catalogue` : la règle « seule une offre publiée et valide
est visible du public » reste portée par le service, jamais dupliquée ici.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from typing import Any

from pydantic import BaseModel, Field

from app.agents.tools.base import ToolContext, ToolResult, ToolSpec
from app.models import Program, ProgramYear, Subject
from app.models.enums import ProgramLevel
from app.schemas.catalogue import CatalogueProgramOut, OfferOut, SubjectOut
from app.services import catalogue

LIST_NAME = "rechercher_formations"
DETAILS_NAME = "details_formation"
SUBJECTS_NAME = "matieres_formation"
FEES_NAME = "frais_formation"


def _program_payload(program: Program, year: ProgramYear | None) -> dict[str, Any]:
    payload = CatalogueProgramOut.model_validate(program).model_dump(mode="json")
    payload["offer"] = OfferOut.model_validate(year).model_dump(mode="json") if year else None
    return payload


# --------------------------------------------------------------- rechercher_formations
class _ListIn(BaseModel):
    q: str | None = Field(default=None, max_length=200)
    niveau: ProgramLevel | None = None
    institution: str | None = Field(default=None, max_length=20)
    competence: str | None = Field(default=None, max_length=100)
    bac_section: str | None = Field(default=None, max_length=60)
    frais_max: float | None = Field(default=None, ge=0)
    limit: int = Field(default=10, ge=1, le=50)


#: Nombre de formations relues par le repli « par mots » (SA-62).
_MAX_RELECTURE = 200


def _mots(texte: str) -> list[str]:
    """Mots comparables : minuscules, sans accents, sans ponctuation."""
    decompose = unicodedata.normalize("NFD", texte.lower())
    sans_accents = "".join(char for char in decompose if not unicodedata.combining(char))
    return [mot for mot in re.split(r"[^a-z0-9]+", sans_accents) if len(mot) > 1]


def _repli_par_mots(
    context: ToolContext, params: _ListIn
) -> list[tuple[Program, ProgramYear | None]]:
    """Repli côté outil quand `q` ne correspond à rien en sous-chaîne.

    Le catalogue filtre `q` en sous-chaîne, donc « licence informatique » ne trouve pas
    « Licence en Informatique ». On relit sans `q` (les autres filtres restent appliqués par le
    service) puis on exige que **chaque** mot apparaisse dans le nom ou la description. Le service
    public `catalogue` n'est pas modifié.
    """
    rows, _ = catalogue.list_catalogue(
        context.db,
        today=context.today,
        q=None,
        level=params.niveau,
        institution=params.institution,
        skill=params.competence,
        bac_section=params.bac_section,
        max_tuition=params.frais_max,
        offset=0,
        size=_MAX_RELECTURE,
    )
    mots = _mots(params.q or "")
    return [
        (program, year)
        for program, year in rows
        if all(mot in _mots(f"{program.name} {program.description or ''}") for mot in mots)
    ]


def rechercher_formations(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _ListIn.model_validate(arguments)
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
    if params.q and not rows:
        rows = _repli_par_mots(context, params)
        total = len(rows)
    data = [_program_payload(program, year) for program, year in rows[: params.limit]]
    return ToolResult(tool=LIST_NAME, ok=True, data={"total": total, "results": data})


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
            "description": "Niveau de la formation.",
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
class _ProgramIn(BaseModel):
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
class _SubjectsIn(BaseModel):
    program_id: uuid.UUID
    semestre: int | None = Field(default=None, ge=1, le=12)
    q: str | None = Field(default=None, max_length=200)


def _subject_payload(subject: Subject) -> dict[str, Any]:
    return SubjectOut.model_validate(subject).model_dump(mode="json")


def matieres_formation(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _SubjectsIn.model_validate(arguments)
    subjects = catalogue.list_public_subjects(
        context.db, params.program_id, params.semestre, params.q
    )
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
        "q": {"type": "string", "description": "Filtrer les matières par nom."},
    },
    "required": ["program_id"],
}


# ------------------------------------------------------------------ frais_formation
class _FeesIn(BaseModel):
    program_id: uuid.UUID
    annee: str | None = Field(default=None, max_length=9)


def frais_formation(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    params = _FeesIn.model_validate(arguments)
    offer = catalogue.get_valid_offer(context.db, params.program_id, context.today, params.annee)
    return ToolResult(
        tool=FEES_NAME, ok=True, data=OfferOut.model_validate(offer).model_dump(mode="json")
    )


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
        description=(
            "Recherche des formations de l'IIT et de l'ISB (nom, niveau, institution, "
            "compétence, section de bac, frais maximum). Renvoie chaque formation avec son "
            "offre valide du jour."
        ),
        parameters=LIST_PARAMETERS,
        handler=rechercher_formations,
        kind="read",
    ),
    ToolSpec(
        name=DETAILS_NAME,
        description="Détail d'une formation (description, durée, débouchés, offre valide).",
        parameters=PROGRAM_PARAMETERS,
        handler=details_formation,
        kind="read",
    ),
    ToolSpec(
        name=SUBJECTS_NAME,
        description="Matières (programme pédagogique) d'une formation, filtrables par semestre.",
        parameters=SUBJECTS_PARAMETERS,
        handler=matieres_formation,
        kind="read",
    ),
    ToolSpec(
        name=FEES_NAME,
        description="Frais et conditions d'admission (offre officielle valide) d'une formation.",
        parameters=FEES_PARAMETERS,
        handler=frais_formation,
        kind="read",
    ),
]
