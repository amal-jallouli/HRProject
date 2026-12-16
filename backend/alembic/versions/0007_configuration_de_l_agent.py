"""Configuration de l'agent : outils et sources autorisés (SA-67).

Une ligne n'existe que si un responsable a modifié le réglage : sans ligne, l'outil ou la source
est autorisé (comportement inchangé après la migration).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _suivi(table: str) -> list:
    """Colonnes communes : état, date et auteur de la dernière modification."""
    return [
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f(f"fk_{table}_updated_by_users"),
            ondelete="SET NULL",
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "agent_tool_settings",
        sa.Column("tool_name", sa.String(length=60), nullable=False),
        *_suivi("agent_tool_settings"),
        sa.PrimaryKeyConstraint("tool_name", name=op.f("pk_agent_tool_settings")),
    )
    op.create_table(
        "agent_source_settings",
        sa.Column("institution_id", sa.UUID(), nullable=False),
        sa.Column(
            "doc_type",
            postgresql.ENUM(name="document_type", create_type=False),  # type créé par 0001
            nullable=False,
        ),
        *_suivi("agent_source_settings"),
        sa.ForeignKeyConstraint(
            ["institution_id"],
            ["institutions.id"],
            name=op.f("fk_agent_source_settings_institution_id_institutions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "institution_id", "doc_type", name=op.f("pk_agent_source_settings")
        ),
    )


def downgrade() -> None:
    op.drop_table("agent_source_settings")
    op.drop_table("agent_tool_settings")
