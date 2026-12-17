"""pedidos: fila de pedidos aos robos, roteada por sistema (D-35)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pedidos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("peca", sa.String(length=40), nullable=False),
        sa.Column("alvo", sa.String(length=160), server_default="", nullable=False),
        sa.Column("tribunal", sa.String(length=8), server_default="", nullable=False),
        sa.Column("sistema", sa.String(length=60), nullable=True),
        sa.Column("candidatos", sa.JSON(), nullable=False),
        sa.Column("descartados", sa.JSON(), nullable=False),
        sa.Column("rota", sa.String(length=16), nullable=False),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("prioridade", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lote", sa.String(length=80), nullable=True),
        sa.Column("solicitante", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("validade_ate", sa.Float(), nullable=True),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
        sa.Column("reservado_por", sa.String(length=80), nullable=True),
        sa.Column("reservado_sistema", sa.String(length=60), nullable=True),
        sa.Column("reservado_ate", sa.Float(), nullable=True),
        sa.Column("resposta", sa.String(length=20), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("atendido_em", sa.Float(), nullable=True),
        sa.Column("atendido_por", sa.String(length=300), nullable=True),
        sa.Column("atualizado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("pedidos", schema=None) as batch_op:
        batch_op.create_index("ix_pedidos_entidade", ["entidade", "peca", "estado"], unique=False)
        batch_op.create_index("ix_pedidos_fila", ["estado", "sistema", "prioridade"], unique=False)
        batch_op.create_index("ix_pedidos_lote", ["lote"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("pedidos", schema=None) as batch_op:
        batch_op.drop_index("ix_pedidos_lote")
        batch_op.drop_index("ix_pedidos_fila")
        batch_op.drop_index("ix_pedidos_entidade")
    op.drop_table("pedidos")
