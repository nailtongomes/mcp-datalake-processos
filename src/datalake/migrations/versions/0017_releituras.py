"""Fichas que a releitura não atualizou sozinha: perderiam dado, ou falta a captura (D-149)."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "releituras",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("leitura", sa.String(64), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("perdas", sa.JSON, nullable=False),
        sa.Column("total", sa.Integer, nullable=False),
        sa.Column("pecas", sa.JSON, nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("releituras")
