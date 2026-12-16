"""Schémas de recherche RAG réservée au personnel."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.enums import DocumentType


class SearchIn(BaseModel):
    query: str = Field(min_length=1)
    k: int = Field(default=5, ge=1, le=20)
    institution_code: str | None = None
    program_id: uuid.UUID | None = None
    doc_types: list[DocumentType] | None = None
    include_unpublished: bool = False
    min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    include_general: bool = True


class SearchChunkOut(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    family_id: uuid.UUID
    version: int
    document_title: str
    doc_type: DocumentType
    institution_code: str
    program_id: uuid.UUID | None
    section_title: str | None
    page_start: int | None
    page_end: int | None
    content: str
    score: float


class IndexOut(BaseModel):
    status: str
    chunks: int
    warnings: list[str]
    job_id: uuid.UUID | None


class IndexStatusOut(BaseModel):
    document_status: str
    chunk_count: int
    embedding_models: list[str]
    last_job_status: str | None
    last_job_started_at: datetime | None
    last_job_finished_at: datetime | None
    last_job_message: str | None
