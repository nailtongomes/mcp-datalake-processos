"""conhecimento

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16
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
        "entidades",
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("consolidado", sa.JSON(), nullable=False),
        sa.Column("fontes", sa.JSON(), nullable=False),
        sa.Column("tipos", sa.JSON(), nullable=False),
        sa.Column("registros", sa.Integer(), nullable=False),
        sa.Column("conflitos", sa.Integer(), nullable=False),
        sa.Column("busca", sa.Text(), nullable=False),
        sa.Column("regras_sha", sa.String(length=16), nullable=False),
        sa.Column("atualizado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("entidade"),
    )
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.create_index("ix_entidades_atualizado", ["atualizado_em"], unique=False)
        batch_op.create_index("ix_entidades_conflitos", ["conflitos"], unique=False)

    op.create_table(
        "etiquetas",
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("etiqueta", sa.String(length=80), nullable=False),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("entidade", "etiqueta"),
    )
    with op.batch_alter_table("etiquetas", schema=None) as batch_op:
        batch_op.create_index("ix_etiquetas_etiqueta", ["etiqueta", "entidade"], unique=False)

    op.create_table(
        "resolucoes",
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("campo", sa.String(length=80), nullable=False),
        sa.Column("valor", sa.JSON(), nullable=False),
        sa.Column("valores_vistos", sa.JSON(), nullable=False),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("entidade", "campo"),
    )
    op.create_table(
        "visoes",
        sa.Column("cliente", sa.String(length=80), nullable=False),
        sa.Column("etiqueta", sa.String(length=80), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("cliente", "etiqueta"),
    )
    with op.batch_alter_table("visoes", schema=None) as batch_op:
        batch_op.create_index("ix_visoes_etiqueta", ["etiqueta"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("visoes", schema=None) as batch_op:
        batch_op.drop_index("ix_visoes_etiqueta")

    op.drop_table("visoes")
    op.drop_table("resolucoes")
    with op.batch_alter_table("etiquetas", schema=None) as batch_op:
        batch_op.drop_index("ix_etiquetas_etiqueta")

    op.drop_table("etiquetas")
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.drop_index("ix_entidades_conflitos")
        batch_op.drop_index("ix_entidades_atualizado")

    op.drop_table("entidades")
