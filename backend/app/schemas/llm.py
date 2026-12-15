"""Schémas de l'API de dialogue avec le LLM (SA-36)."""

import uuid
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.models.enums import DocumentType


class QuestionIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000, description="Question du candidat")


class QuestionRAGIn(QuestionIn):
    k: int = Field(default=5, ge=1, le=20)
    institution_code: str | None = Field(default=None, min_length=1, max_length=20)
    program_id: uuid.UUID | None = None
    doc_types: list[DocumentType] | None = None
    min_score: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("message")
    @classmethod
    def message_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Le message ne peut pas être vide.")
        return value


class ReponseOut(BaseModel):
    reponse: str = Field(description="Réponse générée pour le candidat")
    intention: str | None = Field(description="Intention détectée (None si non comprise)")
    langue: str | None = Field(description="fr, tn_ar, arabizi ou mixte")
    profil: dict[str, Any] = Field(description="Informations du candidat extraites du message")
    repli: bool = Field(description="True si la demande n'a pas été comprise (reformulation)")
    modele: str
    latence_s: float


class SourceOut(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    institution_code: str
    section_title: str | None
    page_start: int | None
    page_end: int | None
    score: float


class ReponseRAGOut(ReponseOut):
    found: bool
    sources: list[SourceOut]


class StatutLLMOut(BaseModel):
    serveur: str = Field(description="up ou down")
    modele: str
    modele_installe: bool
