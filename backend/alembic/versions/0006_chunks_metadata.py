"""Métadonnées des chunks pour l'indexation RAG.

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document_chunks", sa.Column("chunk_index", sa.Integer(), nullable=True))
    op.execute("UPDATE document_chunks SET chunk_index = 0")
    op.alter_column("document_chunks", "chunk_index", nullable=False)
    op.add_column("document_chunks", sa.Column("section_title", sa.String(255), nullable=True))
    op.add_column("document_chunks", sa.Column("page_start", sa.SmallInteger(), nullable=True))
    op.add_column("document_chunks", sa.Column("page_end", sa.SmallInteger(), nullable=True))
    op.add_column("document_chunks", sa.Column("embedding_model", sa.String(100), nullable=True))
    op.execute("UPDATE document_chunks SET embedding_model = ''")
    op.alter_column("document_chunks", "embedding_model", nullable=False)
    op.add_column("document_chunks", sa.Column("char_count", sa.Integer(), nullable=True))
    op.execute("UPDATE document_chunks SET char_count = length(content)")
    op.alter_column("document_chunks", "char_count", nullable=False)
    op.add_column(
        "document_chunks",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_unique_constraint(
        op.f("uq_document_chunks_document_id_chunk_index"),
        "document_chunks",
        ["document_id", "chunk_index"],
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("uq_document_chunks_document_id_chunk_index"), "document_chunks", type_="unique"
    )
    for column in (
        "created_at",
        "char_count",
        "embedding_model",
        "page_end",
        "page_start",
        "section_title",
        "chunk_index",
    ):
        op.drop_column("document_chunks", column)
