"""Relatórios e versões dos adaptadores."""

from alembic import op
from sqlalchemy import JSON, BigInteger, Column, Integer, String, Text, UniqueConstraint

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_limpos_publicado", "limpos", ["publicado_em"])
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
    op.create_table(
        "relatorios",
        Column("destino", String(80), primary_key=True),
        Column("fim", BigInteger, primary_key=True),
        Column("dados", JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_index("ix_limpos_publicado", table_name="limpos")
    op.drop_table("relatorios")
    op.drop_table("adaptadores")
