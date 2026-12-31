"""A vigia diz o que entregar e onde pesquisar, e cada coletor pode ter um teto por dia (D-347,
D-348).

Só acrescenta: duas colunas vazias nas vigias e uma tabela vazia. As vigias que existem continuam
trazendo só o número, em todo coletor que sabe fazer a busca.
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vigias", sa.Column("entrega", sa.String(12)))
    op.add_column("vigias", sa.Column("fontes", sa.JSON))
    op.create_table(
        "cotas",
        sa.Column("coletor", sa.String(80), primary_key=True),
        sa.Column("por_minuto", sa.Integer),
        sa.Column("por_dia", sa.Integer),
        sa.Column("dia", sa.String(10)),
        sa.Column("consultas", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("cotas")
    op.drop_column("vigias", "fontes")
    op.drop_column("vigias", "entrega")
