"""analises: resumo materializado das entidades (D-28)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Colunas vazias: a reconsolidação ao subir a biblioteca preenche (resumo nulo é refeito).
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.add_column(sa.Column("resumo", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("ultimo_evento", sa.String(length=19), nullable=True))
        batch_op.add_column(sa.Column("consolidado_sha", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("mudou_em", sa.Float(), nullable=True))
        batch_op.create_index("ix_entidades_ultimo_evento", ["ultimo_evento"], unique=False)
        batch_op.create_index("ix_entidades_mudou_em", ["mudou_em"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.drop_index("ix_entidades_mudou_em")
        batch_op.drop_index("ix_entidades_ultimo_evento")
        batch_op.drop_column("mudou_em")
        batch_op.drop_column("consolidado_sha")
        batch_op.drop_column("ultimo_evento")
        batch_op.drop_column("resumo")
