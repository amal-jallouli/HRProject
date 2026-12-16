"""Schémas de suivi de la synchronisation documents → base vectorielle (SA-47)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.document_changes import DocumentChangeType
from app.models.enums import JobStatus


class ChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    seq: int
    document_id: uuid.UUID
    family_id: uuid.UUID
    version: int
    title: str
    change_type: DocumentChangeType
    changed_fields: list[str] | None
    status: JobStatus
    attempts: int
    next_attempt_at: datetime
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_message: str | None


class ChangePage(BaseModel):
    items: list[ChangeOut]
    total: int
    page: int
    size: int


class SyncSummary(BaseModel):
    pending: int
    running: int
    success: int
    failed: int


class RetryAllOut(BaseModel):
    relaunched: int


class RunOut(BaseModel):
    processed: int
    indexed: int
    removed: int
    failed: int
    retry: int
