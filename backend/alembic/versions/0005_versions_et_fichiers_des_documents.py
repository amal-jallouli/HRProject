"""Versions, publication et métadonnées des fichiers des documents.

Chaque ligne de ``documents`` représente désormais une version d'un document logique.
Les versions existantes deviennent la première version de leur propre famille.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Le type existe depuis 0002 : il ne doit ni être recréé ni être supprimé ici.
publication_status = postgresql.ENUM(
    "draft", "published", "archived", name="publication_status", create_type=False
)


def upgrade() -> None:
    op.add_column("documents", sa.Column("family_id", sa.UUID(), nullable=True))
    op.execute("UPDATE documents SET family_id = id")
    op.alter_column("documents", "family_id", nullable=False)

    op.add_column(
        "documents", sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False)
    )
    op.add_column(
        "documents",
        sa.Column("publication_status", publication_status, server_default="draft", nullable=False),
    )
    op.add_column("documents", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents", sa.Column("storage_key", sa.String(length=500), nullable=True))
    op.add_column("documents", sa.Column("original_filename", sa.String(length=255), nullable=True))
    op.add_column("documents", sa.Column("content_type", sa.String(length=100), nullable=True))
    op.add_column("documents", sa.Column("size_bytes", sa.BigInteger(), nullable=True))
    op.add_column("documents", sa.Column("change_note", sa.Text(), nullable=True))
    op.add_column("documents", sa.Column("created_by", sa.UUID(), nullable=True))
    op.add_column(
        "documents",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )

    op.create_foreign_key(
        op.f("fk_documents_created_by_users"),
        "documents",
        "users",
        ["created_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(op.f("ck_documents_version_minimum"), "documents", "version >= 1")
    op.create_check_constraint(
        op.f("ck_documents_size_bytes_non_negative"),
        "documents",
        "size_bytes IS NULL OR size_bytes >= 0",
    )
    op.create_unique_constraint(
        op.f("uq_documents_family_id_version"), "documents", ["family_id", "version"]
    )
    op.create_unique_constraint(op.f("uq_documents_storage_key"), "documents", ["storage_key"])
    op.create_index(op.f("ix_documents_family_id"), "documents", ["family_id"])
    op.create_index(op.f("ix_documents_publication_status"), "documents", ["publication_status"])
    op.create_index(
        "uq_documents_one_published_per_family",
        "documents",
        ["family_id"],
        unique=True,
        postgresql_where=sa.text("publication_status = 'published'"),
    )


def downgrade() -> None:
    op.drop_index("uq_documents_one_published_per_family", table_name="documents")
    op.drop_index(op.f("ix_documents_publication_status"), table_name="documents")
    op.drop_index(op.f("ix_documents_family_id"), table_name="documents")
    op.drop_constraint(op.f("uq_documents_storage_key"), "documents", type_="unique")
    op.drop_constraint(op.f("uq_documents_family_id_version"), "documents", type_="unique")
    op.drop_constraint(op.f("ck_documents_size_bytes_non_negative"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_version_minimum"), "documents", type_="check")
    op.drop_constraint(op.f("fk_documents_created_by_users"), "documents", type_="foreignkey")

    op.drop_column("documents", "created_at")
    op.drop_column("documents", "created_by")
    op.drop_column("documents", "change_note")
    op.drop_column("documents", "size_bytes")
    op.drop_column("documents", "content_type")
    op.drop_column("documents", "original_filename")
    op.drop_column("documents", "storage_key")
    op.drop_column("documents", "published_at")
    op.drop_column("documents", "publication_status")
    op.drop_column("documents", "version")
    op.drop_column("documents", "family_id")
