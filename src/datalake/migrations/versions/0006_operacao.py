"""Carga histórica e referências de regressão."""

from alembic import op
from sqlalchemy import JSON, Column, Float, Integer, String

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brutos", Column("historico", Integer, nullable=False, server_default="0"))
    op.add_column("limpos", Column("referencia_em", Float))
    op.create_table(
        "referencias",
        Column("id", Integer, primary_key=True),
        Column("bruto_id", Integer, nullable=False),
        Column("fonte", String(80), nullable=False),
        Column("tipo", String(80), nullable=False),
        Column("formato", String(8), nullable=False),
        Column("script", String(120), nullable=False),
        Column("versao", Integer, nullable=False),
        Column("criado_em", Float, nullable=False),
        Column("amostra", JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("referencias")
    op.drop_column("limpos", "referencia_em")
    op.drop_column("brutos", "historico")
