"""Busca dentro dos textos (D-158) e processos ligados (D-159). Enchem quando a ficha é refeita."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

# Sem conteúdo: o índice guarda as palavras, e o texto fica só onde já está.
FTS = """CREATE VIRTUAL TABLE textos_fts USING fts5(
    publicacoes, andamentos, arquivos, content='', contentless_delete=1,
    tokenize='unicode61 remove_diacritics 2')"""


def upgrade() -> None:
    op.create_table(
        "ligacoes",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("ligado", sa.String(200), primary_key=True),
        sa.Column("relacao", sa.String(20), nullable=False),
        sa.Column("tipo", sa.String(120), nullable=True),
        sa.Column("certeza", sa.String(8), nullable=False),
        sa.Column("fonte", sa.String(80), nullable=True),
        sa.Column("trecho", sa.Text, nullable=True),
    )
    op.create_index("ix_ligacoes_ligado", "ligacoes", ["ligado"])
    op.create_table(
        "textos",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("entidade", sa.String(200), nullable=False, unique=True),
        sa.Column("sha", sa.String(16), nullable=False),
    )
    if op.get_bind().dialect.name == "sqlite":
        op.execute(FTS)


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        op.execute("DROP TABLE IF EXISTS textos_fts")
    op.drop_table("textos")
    op.drop_index("ix_ligacoes_ligado", "ligacoes")
    op.drop_table("ligacoes")
