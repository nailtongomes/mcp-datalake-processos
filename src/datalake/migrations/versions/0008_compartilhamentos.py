"""Credenciais de leitura e solicitações de captura de clientes."""

from alembic import op
from sqlalchemy import JSON, Column, Float, Integer, String

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "compartilhamentos",
        Column("id", Integer, primary_key=True),
        Column("digest", String(64), nullable=False, unique=True),
        Column("cliente", String(80), nullable=False),
        Column("solicitar", Integer, nullable=False),
        Column("expira", Integer, nullable=False),
        Column("revogado", Integer, nullable=False),
    )
    op.create_table(
        "solicitacoes",
        Column("id", Integer, primary_key=True),
        Column("cliente", String(80), nullable=False),
        Column("numero", String(25), nullable=False),
        Column("publicacao", JSON),
        Column("estado", String(20), nullable=False),
        Column("criado_em", Float, nullable=False),
        Column("pedido_id", Integer),
        Column("aberta", String(120), unique=True),
    )


def downgrade() -> None:
    op.drop_table("solicitacoes")
    op.drop_table("compartilhamentos")
