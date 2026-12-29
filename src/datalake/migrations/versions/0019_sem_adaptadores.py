"""Sai a tabela dos adaptadores em Python: o formato do cliente é o de para (D-165)."""

from alembic import op
from sqlalchemy import JSON, Column, Integer, String, Text, UniqueConstraint

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None
apaga = ("adaptadores",)  # sem uso desde a D-165


def upgrade() -> None:
    op.drop_table("adaptadores")


def downgrade() -> None:
    op.create_table(
        "adaptadores",
        Column("id", Integer, primary_key=True),
        Column("cliente", String(80), nullable=False),
        Column("nome", String(80), nullable=False),
        Column("versao", Integer, nullable=False),
        Column("codigo", Text, nullable=False),
        Column("casos", JSON, nullable=False),
        Column("estado", String(20), nullable=False),
        Column("autor", String(40), nullable=False),
        Column("anterior", Integer),
        UniqueConstraint("cliente", "nome", "versao", name="uq_adaptador_versao"),
    )
