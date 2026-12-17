"""navegacao e anotacoes: enderecos por sistema (D-31) e anotacoes externas (D-32)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "anotacoes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("campo", sa.String(length=80), nullable=False),
        sa.Column("valor", sa.JSON(), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("documento", sa.String(length=100), server_default="", nullable=False),
        sa.Column("categoria", sa.String(length=40), nullable=True),
        sa.Column("evidencia", sa.Text(), nullable=True),
        sa.Column("confianca", sa.String(length=20), nullable=True),
        sa.Column("gerado_em", sa.String(length=25), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("substituida_em", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("anotacoes", schema=None) as batch_op:
        batch_op.create_index(
            "ix_anotacoes_atual",
            ["entidade", "campo", "fonte", "documento", "substituida_em"],
            unique=False,
        )
        batch_op.create_index("ix_anotacoes_entidade", ["entidade", "substituida_em"], unique=False)

    op.create_table(
        "enderecos",
        sa.Column("sistema", sa.String(length=60), nullable=False),
        sa.Column("id_interno", sa.String(length=200), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("sistema", "id_interno"),
    )
    with op.batch_alter_table("enderecos", schema=None) as batch_op:
        batch_op.create_index("ix_enderecos_entidade", ["entidade"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("enderecos", schema=None) as batch_op:
        batch_op.drop_index("ix_enderecos_entidade")
    op.drop_table("enderecos")
    with op.batch_alter_table("anotacoes", schema=None) as batch_op:
        batch_op.drop_index("ix_anotacoes_entidade")
        batch_op.drop_index("ix_anotacoes_atual")
    op.drop_table("anotacoes")
