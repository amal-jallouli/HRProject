"""Historique des changements de documents (SA-48) : table + déclencheur PostgreSQL.

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Colonnes dont la modification demande un nouveau traitement. `status` (état d'indexation) et
# `updated_at` en sont exclues : le traitement les modifie lui-même, ce qui créerait une boucle.
WATCHED = (
    "title",
    "doc_type",
    "program_id",
    "institution_id",
    "storage_key",
    "checksum",
    "content_type",
    "publication_status",
)

TRIGGER_FUNCTION = (
    """
CREATE OR REPLACE FUNCTION log_document_change() RETURNS trigger AS $$
DECLARE
    changed text[] := ARRAY[]::text[];
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO document_changes (document_id, family_id, version, title, change_type)
        VALUES (NEW.id, NEW.family_id, NEW.version, NEW.title, 'created');
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO document_changes (document_id, family_id, version, title, change_type)
        VALUES (OLD.id, OLD.family_id, OLD.version, OLD.title, 'deleted');
        RETURN OLD;
    END IF;
"""
    + "".join(
        f"    IF NEW.{column} IS DISTINCT FROM OLD.{column} THEN "
        f"changed := array_append(changed, '{column}'); END IF;\n"
        for column in WATCHED
    )
    + """
    IF cardinality(changed) > 0 THEN
        INSERT INTO document_changes
            (document_id, family_id, version, title, change_type, changed_fields)
        VALUES (NEW.id, NEW.family_id, NEW.version, NEW.title, 'updated', changed);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""
)


def upgrade() -> None:
    change_type = postgresql.ENUM(
        "created", "updated", "deleted", name="document_change_type", create_type=False
    )
    change_type.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "document_changes",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("family_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(255), nullable=True),
        sa.Column("change_type", change_type, nullable=False),
        sa.Column("changed_fields", postgresql.ARRAY(sa.String()), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(name="job_status", create_type=False),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_changes")),
        sa.UniqueConstraint("seq", name=op.f("uq_document_changes_seq")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_document_changes_attempts_non_negative")),
    )
    op.create_index(op.f("ix_document_changes_document_id"), "document_changes", ["document_id"])
    op.create_index(
        "ix_document_changes_queue",
        "document_changes",
        ["status", "next_attempt_at", "seq"],
    )
    op.execute(TRIGGER_FUNCTION)
    op.execute(
        "CREATE TRIGGER trg_documents_log_change "
        "AFTER INSERT OR UPDATE OR DELETE ON documents "
        "FOR EACH ROW EXECUTE FUNCTION log_document_change()"
    )
    # Les documents déjà présents sont enregistrés comme « created » : ils seront traités.
    op.execute(
        "INSERT INTO document_changes (document_id, family_id, version, title, change_type) "
        "SELECT id, family_id, version, title, 'created' FROM documents "
        "WHERE storage_key IS NOT NULL ORDER BY created_at"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_documents_log_change ON documents")
    op.execute("DROP FUNCTION IF EXISTS log_document_change()")
    op.drop_table("document_changes")
    # `job_status` est partagé avec sync_jobs : on ne le supprime jamais ici.
    postgresql.ENUM(name="document_change_type").drop(op.get_bind(), checkfirst=True)
