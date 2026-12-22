"""Manter atualizado: recaptura periódica por processo ou etiqueta (D-117). Cria a tabela e o
índice das últimas entregas."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "acompanhamentos",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("alvo", sa.String(220), nullable=False, unique=True),
        sa.Column("etiqueta", sa.String(80)),
        sa.Column("entidade", sa.String(200)),
        sa.Column("dias", sa.Integer, nullable=False),
        sa.Column("pecas", sa.JSON, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("ultima_em", sa.Float),
        sa.Column("ultimos_pedidos", sa.Integer),
    )
    op.create_index("ix_pedidos_atendido", "pedidos", ["atendido_em"])


def downgrade() -> None:
    op.drop_index("ix_pedidos_atendido", "pedidos")
    op.drop_table("acompanhamentos")
