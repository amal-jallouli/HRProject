"""Schémas des dossiers de demande d'équivalence (SA-70)."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.enums import EquivalenceFileKind, EquivalenceStatus

Nom = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]
Texte = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Credits = Annotated[Decimal, Field(ge=0, le=60, max_digits=4, decimal_places=1)]
Heures = Annotated[int, Field(ge=1, le=1000)]
Note = Annotated[Decimal, Field(ge=0, le=20, max_digits=4, decimal_places=2)]
Contenu = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]


# ------------------------------------------------------------------ programmes proposés
class TrackOut(BaseModel):
    name: str
    options: list[str]


class TargetProgramOut(BaseModel):
    id: uuid.UUID
    name: str
    tracks: list[TrackOut] = Field(description="Spécialités à choisir ; vide si aucune")


# --------------------------------------------------------------------------- dossier
class RequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    program_id: uuid.UUID
    track: Texte | None = None
    option_name: Texte | None = None
    source_diploma: Texte | None = Field(default=None, examples=["Mastère en informatique"])
    source_institution: Texte | None = None


class RequestUpdate(BaseModel):
    """PATCH : seuls les champs envoyés sont modifiés."""

    model_config = ConfigDict(extra="forbid")

    track: Texte | None = None
    option_name: Texte | None = None
    source_diploma: Texte | None = None
    source_institution: Texte | None = None


class SubjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Nom
    credits: Credits | None = None
    hours: Heures | None = None
    grade: Note | None = Field(default=None, description="Note sur 20")
    content: Contenu | None = None


class SubjectPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Nom | None = None
    credits: Credits | None = None
    hours: Heures | None = None
    grade: Note | None = None
    content: Contenu | None = None

    @model_validator(mode="after")
    def _name_not_null(self) -> Self:
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name ne peut pas être null")
        return self


class SubjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    file_id: uuid.UUID | None = Field(description="null : matière saisie par le candidat")
    name: str
    credits: Decimal | None
    hours: int | None
    grade: Decimal | None
    content: str | None
    edited: bool
    to_verify: bool = Field(description="Lue dans un scan : à confirmer avant l'envoi")


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: EquivalenceFileKind
    original_filename: str
    size_bytes: int
    extraction_status: str
    warnings: list[str]
    created_at: datetime


class RequestSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    program_id: uuid.UUID
    program_name: str
    track: str | None
    option_name: str | None
    source_diploma: str | None
    source_institution: str | None
    status: EquivalenceStatus
    created_at: datetime
    submitted_at: datetime | None


class RequestOut(RequestSummaryOut):
    files: list[FileOut]
    subjects: list[SubjectOut]
