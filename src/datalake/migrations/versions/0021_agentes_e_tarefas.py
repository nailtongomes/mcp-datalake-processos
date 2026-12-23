"""Acesso próprio de cada agente, fontes pausadas e tarefas em andamento (D-176 a D-179)."""

from alembic import op
from sqlalchemy import JSON, Column, Float, Integer, String, Text

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("compartilhamentos", Column("agente", JSON))
    op.create_table(
        "agentes_dia",
        Column("agente_id", Integer, primary_key=True),
        Column("dia", String(10), primary_key=True),
        Column("tipo", String(16), primary_key=True),
        Column("total", Integer, nullable=False),
    )
    op.create_table(
        "pausas",
        Column("sistema", String(60), primary_key=True),
        Column("motivo", String(20), nullable=False),
        Column("detalhe", Text),
        Column("falhas", Integer, nullable=False),
        Column("desde", Float, nullable=False),
        Column("ate", Float),
        Column("quem", String(80), nullable=False),
    )
    op.create_table(
        "tarefas",
        Column("chave", String(160), primary_key=True),
        Column("quem", String(80), nullable=False),
        Column("ate", Float, nullable=False),
        Column("devolvida", Integer, nullable=False),
        Column("motivo", Text),
        Column("criada_em", Float, nullable=False),
    )
    op.create_index("ix_pedidos_quem", "pedidos", ["reservado_por", "estado"])


def downgrade() -> None:
    op.drop_index("ix_pedidos_quem", "pedidos")
    op.drop_table("tarefas")
    op.drop_table("pausas")
    op.drop_table("agentes_dia")
    op.drop_column("compartilhamentos", "agente")
