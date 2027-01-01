"""O curador aceita conviver com um aviso de Hoje (D-356).

Só acrescenta uma tabela vazia: sem nada nela, a fila do dia mostra o mesmo de antes.
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "aceitos",
        sa.Column("tipo", sa.String(100), primary_key=True),
        sa.Column("total", sa.Integer, nullable=False),
        sa.Column("desde", sa.Float, nullable=False),
        sa.Column("por", sa.String(100), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("aceitos")
