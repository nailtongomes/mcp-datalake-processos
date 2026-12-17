"""propostas: scripts propostos por quem processou pendências por fora (D-48)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "propostas",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("nome", sa.String(length=120), nullable=False),
        sa.Column("tipo", sa.String(length=80), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("sha", sa.String(length=64), nullable=False),
        sa.Column("codigo", sa.Text(), nullable=False),
        sa.Column("grupo_id", sa.Integer(), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("avaliacao", sa.JSON(), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("decidido_em", sa.Float(), nullable=True),
        sa.Column("decidido_por", sa.String(length=40), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("propostas", schema=None) as batch_op:
        batch_op.create_index("ix_propostas_estado", ["estado", "id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("propostas", schema=None) as batch_op:
        batch_op.drop_index("ix_propostas_estado")
    op.drop_table("propostas")
