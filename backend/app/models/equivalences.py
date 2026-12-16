"""SA-70 : dossier de demande d'équivalence d'un candidat vers un cycle ingénieur."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.catalogue import Program
from app.models.enums import EquivalenceFileKind, EquivalenceStatus, pg_enum

_UUID_PK = {"primary_key": True, "server_default": text("gen_random_uuid()")}
_NOW = text("now()")


class EquivalenceRequest(Base):
    __tablename__ = "equivalence_requests"
    __table_args__ = (
        CheckConstraint("option_name IS NULL OR track IS NOT NULL", name="option_has_track"),
        # Un seul dossier en cours par candidat et par formation ; un refus permet d'en recréer un
        Index(
            "uq_equivalence_requests_open",
            "candidate_id",
            "program_id",
            unique=True,
            postgresql_where=text("status IN ('draft', 'to_review')"),
        ),
        Index("ix_equivalence_requests_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **_UUID_PK)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), index=True
    )
    program_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("programs.id", ondelete="RESTRICT"), index=True
    )
    track: Mapped[str | None] = mapped_column(String(40))  # spécialité visée
    option_name: Mapped[str | None] = mapped_column(String(60))
    source_diploma: Mapped[str | None] = mapped_column(String(200))  # ex. mastère suivi
    source_institution: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[EquivalenceStatus] = mapped_column(
        pg_enum(EquivalenceStatus, "equivalence_status"),
        server_default=EquivalenceStatus.draft.value,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    program: Mapped[Program] = relationship()
    files: Mapped[list["EquivalenceFile"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="EquivalenceFile.created_at"
    )
    subjects: Mapped[list["EquivalenceSubject"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="EquivalenceSubject.position"
    )


class EquivalenceFile(Base):
    """Relevé ou descriptif déposé par le candidat : privé, jamais indexé pour le chat."""

    __tablename__ = "equivalence_files"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **_UUID_PK)
    request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("equivalence_requests.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[EquivalenceFileKind] = mapped_column(
        pg_enum(EquivalenceFileKind, "equivalence_file_kind")
    )
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    checksum: Mapped[str] = mapped_column(String(64))
    extraction_status: Mapped[str] = mapped_column(String(20))  # ok, partial ou unreadable
    warnings: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )


class EquivalenceSubject(Base):
    """Matière étudiée : lue dans un fichier ou saisie par le candidat, toujours corrigeable."""

    __tablename__ = "equivalence_subjects"
    __table_args__ = (
        CheckConstraint("grade BETWEEN 0 AND 20", name="grade_range"),
        CheckConstraint("credits >= 0", name="credits_non_negative"),
        CheckConstraint("hours > 0", name="hours_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **_UUID_PK)
    request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("equivalence_requests.id", ondelete="CASCADE"), index=True
    )
    # Fichier d'origine ; NULL : matière saisie à la main
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("equivalence_files.id", ondelete="SET NULL"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    credits: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    hours: Mapped[int | None] = mapped_column(Integer)
    grade: Mapped[Decimal | None] = mapped_column(Numeric(4, 2))  # sur 20
    content: Mapped[str | None] = mapped_column(Text)
    # Vrai si le candidat a corrigé ou saisi la ligne : elle n'est plus modifiée automatiquement
    edited: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Vrai si la ligne vient d'un scan (OCR) et que le candidat ne l'a pas encore confirmée
    to_verify: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
