"""Programme officiel par spécialité et dossiers de demande d'équivalence (SA-70).

- `subjects` : volume horaire, module, spécialité et option (colonnes facultatives) ;
- `equivalence_requests`, `equivalence_files`, `equivalence_subjects` : dossier du candidat.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_UNIQUE = "uq_subjects_program_semester_track_option_name"
equivalence_status = postgresql.ENUM(
    "draft", "to_review", "approved", "rejected", name="equivalence_status", create_type=False
)
equivalence_file_kind = postgresql.ENUM(
    "transcript", "syllabus", name="equivalence_file_kind", create_type=False
)


def _id() -> sa.Column:
    return sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def upgrade() -> None:
    op.add_column("subjects", sa.Column("hours", sa.SmallInteger(), nullable=True))
    op.add_column("subjects", sa.Column("module", sa.String(length=120), nullable=True))
    op.add_column("subjects", sa.Column("track", sa.String(length=40), nullable=True))
    op.add_column("subjects", sa.Column("option_name", sa.String(length=60), nullable=True))
    op.create_check_constraint(
        op.f("ck_subjects_hours_positive"), "subjects", "hours IS NULL OR hours > 0"
    )
    op.create_check_constraint(
        op.f("ck_subjects_option_has_track"), "subjects", "option_name IS NULL OR track IS NOT NULL"
    )
    op.drop_constraint("uq_subjects_program_id_semester_name", "subjects", type_="unique")
    op.create_unique_constraint(
        _NEW_UNIQUE,
        "subjects",
        ["program_id", "semester", "track", "option_name", "name"],
        postgresql_nulls_not_distinct=True,
    )

    equivalence_status.create(op.get_bind())
    equivalence_file_kind.create(op.get_bind())
    op.create_table(
        "equivalence_requests",
        _id(),
        sa.Column("candidate_id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("track", sa.String(length=40), nullable=True),
        sa.Column("option_name", sa.String(length=60), nullable=True),
        sa.Column("source_diploma", sa.String(length=200), nullable=True),
        sa.Column("source_institution", sa.String(length=200), nullable=True),
        sa.Column("status", equivalence_status, server_default="draft", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "option_name IS NULL OR track IS NOT NULL",
            name=op.f("ck_equivalence_requests_option_has_track"),
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id"],
            ["candidates.id"],
            name=op.f("fk_equivalence_requests_candidate_id_candidates"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_equivalence_requests_program_id_programs"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equivalence_requests")),
    )
    op.create_index(
        op.f("ix_equivalence_requests_candidate_id"), "equivalence_requests", ["candidate_id"]
    )
    op.create_index(
        op.f("ix_equivalence_requests_program_id"), "equivalence_requests", ["program_id"]
    )
    op.create_index("ix_equivalence_requests_status", "equivalence_requests", ["status"])
    op.create_index(
        "uq_equivalence_requests_open",
        "equivalence_requests",
        ["candidate_id", "program_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('draft', 'to_review')"),
    )

    op.create_table(
        "equivalence_files",
        _id(),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("kind", equivalence_file_kind, nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("extraction_status", sa.String(length=20), nullable=False),
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["equivalence_requests.id"],
            name=op.f("fk_equivalence_files_request_id_equivalence_requests"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equivalence_files")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_equivalence_files_storage_key")),
    )
    op.create_index(op.f("ix_equivalence_files_request_id"), "equivalence_files", ["request_id"])

    op.create_table(
        "equivalence_subjects",
        _id(),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("file_id", sa.UUID(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("credits", sa.Numeric(precision=4, scale=1), nullable=True),
        sa.Column("hours", sa.Integer(), nullable=True),
        sa.Column("grade", sa.Numeric(precision=4, scale=2), nullable=True),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("edited", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("to_verify", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint(
            "grade BETWEEN 0 AND 20", name=op.f("ck_equivalence_subjects_grade_range")
        ),
        sa.CheckConstraint(
            "credits >= 0", name=op.f("ck_equivalence_subjects_credits_non_negative")
        ),
        sa.CheckConstraint("hours > 0", name=op.f("ck_equivalence_subjects_hours_positive")),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["equivalence_requests.id"],
            name=op.f("fk_equivalence_subjects_request_id_equivalence_requests"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["equivalence_files.id"],
            name=op.f("fk_equivalence_subjects_file_id_equivalence_files"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equivalence_subjects")),
    )
    op.create_index(
        op.f("ix_equivalence_subjects_request_id"), "equivalence_subjects", ["request_id"]
    )
    op.create_index(op.f("ix_equivalence_subjects_file_id"), "equivalence_subjects", ["file_id"])


def downgrade() -> None:
    op.drop_table("equivalence_subjects")
    op.drop_table("equivalence_files")
    op.drop_table("equivalence_requests")
    equivalence_file_kind.drop(op.get_bind())
    equivalence_status.drop(op.get_bind())

    op.drop_constraint(_NEW_UNIQUE, "subjects", type_="unique")
    # L'ancien schéma ignore les spécialités : leurs matières n'y ont pas de place
    op.execute("DELETE FROM subjects WHERE track IS NOT NULL")
    op.create_unique_constraint(
        "uq_subjects_program_id_semester_name", "subjects", ["program_id", "semester", "name"]
    )
    op.drop_constraint(op.f("ck_subjects_option_has_track"), "subjects", type_="check")
    op.drop_constraint(op.f("ck_subjects_hours_positive"), "subjects", type_="check")
    for column in ("option_name", "track", "module", "hours"):
        op.drop_column("subjects", column)
