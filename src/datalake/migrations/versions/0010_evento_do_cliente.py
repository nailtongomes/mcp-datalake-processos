"""Evento com dono: "seu pedido ficou pronto" é só de quem pediu (D-108).

Coluna anulável, sem valor padrão: no SQLite não reescreve a tabela de eventos."""

from alembic import op
from sqlalchemy import Column, String

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("eventos", Column("cliente", String(80)))


def downgrade() -> None:
    op.drop_column("eventos", "cliente")
