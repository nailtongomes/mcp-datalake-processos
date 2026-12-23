"""Quem atende cada fonte e a aprovação automática por parser (D-181 e D-182)."""

from alembic import op
from sqlalchemy import JSON, Column, Float, String, Text

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "atendimentos",
        Column("fonte", String(60), primary_key=True),
        Column("visto_em", Float, nullable=False),
        Column("quem", String(80), nullable=False),
        Column("tribunais", JSON, nullable=False),
    )
    op.create_table(
        "aprovacoes_automaticas",
        Column("script", String(120), primary_key=True),
        Column("quem", String(40), nullable=False),
        Column("desde", Float, nullable=False),
        Column("parada_em", Float),
        Column("parada_por", Text),
    )


def downgrade() -> None:
    op.drop_table("aprovacoes_automaticas")
    op.drop_table("atendimentos")
