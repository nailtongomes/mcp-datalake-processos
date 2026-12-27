"""O que uma ação tirou de etiqueta, guardado por 30 dias para desfazer (D-253)."""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "etiquetas_retiradas",
        sa.Column("acao", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("etiqueta", sa.String(80), primary_key=True),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("etiquetas_retiradas")
