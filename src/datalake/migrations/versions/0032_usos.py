"""Uso por dia de cada rota e ferramenta (D-241). Sai ``relatorios``, sem uso (D-238)."""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None
apaga = ("relatorios",)  # sem uso desde a D-238


def upgrade() -> None:
    op.create_table(
        "usos",
        sa.Column("dia", sa.String(10), primary_key=True),
        sa.Column("token", sa.String(20), primary_key=True),
        sa.Column("canal", sa.String(4), primary_key=True),
        sa.Column("nome", sa.String(200), primary_key=True),
        sa.Column("quem", sa.String(100), nullable=False),
        sa.Column("n", sa.Integer, nullable=False),
        sa.Column("erros", sa.Integer, nullable=False),
    )
    op.drop_table("relatorios")


def downgrade() -> None:
    op.create_table(
        "relatorios",
        sa.Column("destino", sa.String(80), primary_key=True),
        sa.Column("fim", sa.BigInteger, primary_key=True),
        sa.Column("dados", sa.JSON, nullable=False),
    )
    op.drop_table("usos")
