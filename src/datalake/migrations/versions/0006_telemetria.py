"""telemetria: sinais de melhoria e índices de janela de tempo (D-41, D-42)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sinais",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("categoria", sa.String(length=20), nullable=False),
        sa.Column("texto", sa.Text(), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=True),
        sa.Column("chave", sa.String(length=300), nullable=True),
        sa.Column("contexto", sa.JSON(), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("papel", sa.String(length=16), nullable=False),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("resolvido_em", sa.Float(), nullable=True),
        sa.Column("resolucao", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("sinais", schema=None) as batch_op:
        batch_op.create_index("ix_sinais_estado", ["estado", "id"], unique=False)
    with op.batch_alter_table("brutos", schema=None) as batch_op:
        batch_op.create_index("ix_brutos_recebido", ["recebido_em"], unique=False)
        batch_op.create_index("ix_brutos_processado", ["processado_em"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("brutos", schema=None) as batch_op:
        batch_op.drop_index("ix_brutos_processado")
        batch_op.drop_index("ix_brutos_recebido")
    with op.batch_alter_table("sinais", schema=None) as batch_op:
        batch_op.drop_index("ix_sinais_estado")
    op.drop_table("sinais")
