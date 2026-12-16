"""SA-48 : historique des changements de documents, file de travail de la synchronisation."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import JobStatus, pg_enum


class DocumentChangeType(enum.StrEnum):
    created = "created"
    updated = "updated"
    deleted = "deleted"


class DocumentChange(Base):
    """Un changement de document (ajout, modification, suppression), à synchroniser.

    Les lignes sont créées UNIQUEMENT par un déclencheur PostgreSQL sur `documents` : tout
    changement est donc enregistré, quel que soit le code qui l'a provoqué. Il n'y a volontairement
    pas de clé étrangère vers `documents` : l'historique survit à la suppression du document.
    """

    __tablename__ = "document_changes"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        Index("ix_document_changes_queue", "status", "next_attempt_at", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    # Ordre strict d'arrivée (l'horodatage seul peut être identique dans une transaction).
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(255))
    change_type: Mapped[DocumentChangeType] = mapped_column(
        pg_enum(DocumentChangeType, "document_change_type")
    )
    # Colonnes modifiées (pour `updated`) : title, checksum, publication_status...
    changed_fields: Mapped[list[str] | None] = mapped_column(ARRAY(String))
    status: Mapped[JobStatus] = mapped_column(
        pg_enum(
            JobStatus,
            "job_status",
        ),
        server_default=JobStatus.pending.value,
    )
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
