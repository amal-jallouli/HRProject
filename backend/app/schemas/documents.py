"""Schémas des documents institutionnels et de leurs versions."""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.enums import DocumentStatus, DocumentType, PublicationStatus
from app.schemas.catalogue import InstitutionOut

DocumentTitle = Annotated[str, Field(min_length=2, max_length=255)]


class DocumentUpdate(BaseModel):
    title: DocumentTitle | None = None
    doc_type: DocumentType | None = None
    program_id: uuid.UUID | None = None
    change_note: str | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> Self:
        for field in ("title", "doc_type"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} ne peut pas être null")
        return self


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    family_id: uuid.UUID
    version: int
    institution: InstitutionOut
    program_id: uuid.UUID | None
    title: str
    doc_type: DocumentType
    publication_status: PublicationStatus
    status: DocumentStatus
    original_filename: str | None
    content_type: str | None
    size_bytes: int | None
    checksum: str | None
    change_note: str | None
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None
