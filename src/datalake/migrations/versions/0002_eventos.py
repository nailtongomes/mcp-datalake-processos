"""Trilha de eventos de negócio (D-66).

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eventos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("quando", sa.Float(), nullable=False),
        sa.Column("tipo", sa.String(length=30), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=True),
        sa.Column("pessoa", sa.String(length=140), nullable=True),
        sa.Column("detalhes", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_eventos_entidade", "eventos", ["entidade", "id"])
    op.create_index("ix_eventos_pessoa", "eventos", ["pessoa", "id"])
    op.create_index("ix_eventos_tipo", "eventos", ["tipo", "id"])
    op.create_index("ix_eventos_quando", "eventos", ["quando"])


def downgrade() -> None:
    op.drop_index("ix_eventos_quando", table_name="eventos")
    op.drop_index("ix_eventos_tipo", table_name="eventos")
    op.drop_index("ix_eventos_pessoa", table_name="eventos")
    op.drop_index("ix_eventos_entidade", table_name="eventos")
    op.drop_table("eventos")
