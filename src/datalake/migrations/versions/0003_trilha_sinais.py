"""Acompanhamento de sinais sem modificar o contrato anterior."""

from alembic import op
from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trilha_sinais",
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("sinal_id", Integer, ForeignKey("sinais.id"), nullable=False),
        Column("quando", Float, nullable=False),
        Column("autor", String(40), nullable=False),
        Column("fase", String(30), nullable=False),
        Column("nota", Text),
        Column("resposta", Text),
        Column("grupo_id", Integer, ForeignKey("grupos.id")),
        Column("proposta_id", Integer, ForeignKey("propostas.id")),
        Column("responsavel", String(80)),
        Column("dono", String(64)),
    )
    op.create_index("ix_trilha_sinal", "trilha_sinais", ["sinal_id", "id"])


def downgrade() -> None:
    op.drop_table("trilha_sinais")
