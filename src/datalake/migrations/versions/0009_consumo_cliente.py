"""Nome da credencial, peça da solicitação e formato de saída do cliente (D-104, D-105).

Só acrescenta: colunas anuláveis e uma tabela nova. Nada é reescrito nas tabelas em uso."""

from alembic import op
from sqlalchemy import JSON, Column, Float, String

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("compartilhamentos", Column("nome", String(80)))
    op.add_column("solicitacoes", Column("peca", String(40)))
    op.create_table(
        "modelos",
        Column("cliente", String(80), primary_key=True),
        Column("esquema", JSON, nullable=False),
        Column("autor", String(40), nullable=False),
        Column("atualizado_em", Float, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("modelos")
    op.drop_column("solicitacoes", "peca")
    op.drop_column("compartilhamentos", "nome")
