"""A vigia de acervo e a que roda uma vez só (D-362 a D-364).

Só acrescenta: uma coluna vazia nas vigias e uma tabela vazia. As vigias que existem não mudam.
"""

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vigias", sa.Column("unica_em", sa.Float))
    op.create_table(
        "acervo",
        sa.Column("vigia", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("onde", sa.String(80), primary_key=True),
        sa.Column("numero", sa.String(200), primary_key=True),
        sa.Column("situacao", sa.String(10)),
        sa.Column("base", sa.String(160)),
        sa.Column("ultimo_movimento", sa.String(10)),
        sa.Column("entrou_em", sa.Float),
        sa.Column("mudou_em", sa.Float),
        sa.Column("saiu_em", sa.Float),
    )


def downgrade() -> None:
    op.drop_table("acervo")
    op.drop_column("vigias", "unica_em")
