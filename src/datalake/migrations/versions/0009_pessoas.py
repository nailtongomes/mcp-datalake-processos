"""pessoas: vínculos de partes, advogados e buscas; ficha mínima (D-56, D-57)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vinculos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("papel", sa.String(length=12), nullable=False),
        sa.Column("chave", sa.String(length=140), nullable=True),
        sa.Column("nome", sa.String(length=300), nullable=True),
        sa.Column("nome_norm", sa.String(length=300), nullable=True),
        sa.Column("polo", sa.String(length=10), nullable=True),
        sa.Column("documento", sa.String(length=20), nullable=True),
        sa.Column("representa", sa.String(length=300), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("vinculos", schema=None) as batch_op:
        batch_op.create_index("ix_vinculos_chave", ["chave", "entidade"], unique=False)
        batch_op.create_index("ix_vinculos_nome", ["nome_norm"], unique=False)
        batch_op.create_index("ix_vinculos_entidade", ["entidade"], unique=False)
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.add_column(sa.Column("minima_desde", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("enriquecida_em", sa.Float(), nullable=True))
    # Os vínculos das entidades que já existem nascem na reconsolidação: as regras mudaram
    # (fontes provisórias), então a subida recalcula tudo em lotes.


def downgrade() -> None:
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.drop_column("enriquecida_em")
        batch_op.drop_column("minima_desde")
    with op.batch_alter_table("vinculos", schema=None) as batch_op:
        batch_op.drop_index("ix_vinculos_entidade")
        batch_op.drop_index("ix_vinculos_nome")
        batch_op.drop_index("ix_vinculos_chave")
    op.drop_table("vinculos")
