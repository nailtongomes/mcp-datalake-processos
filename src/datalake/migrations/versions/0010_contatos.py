"""contatos de pessoas: telefone, e-mail e endereço com a origem (D-58)

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contatos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chave", sa.String(length=140), nullable=False),
        sa.Column("tipo", sa.String(length=12), nullable=False),
        sa.Column("valor", sa.String(length=500), nullable=False),
        sa.Column("valor_norm", sa.String(length=500), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=True),
        sa.Column("evidencia", sa.Text(), nullable=True),
        sa.Column("confianca", sa.String(length=20), nullable=True),
        sa.Column("coletado_em", sa.String(length=25), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("atualizado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chave", "tipo", "valor_norm", "fonte", name="uq_contatos"),
    )


def downgrade() -> None:
    op.drop_table("contatos")
