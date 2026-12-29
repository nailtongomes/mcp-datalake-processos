"""As colunas curtas vêm antes da ficha inteira (D-189).

O SQLite guarda as colunas na ordem da tabela, e o que passa de uma página vai para uma corrente
de páginas. Com o consolidado no começo, contar conflitos lia a ficha inteira de cada processo.
Os dados são os mesmos; só muda a ordem. Cada tabela é copiada e trocada na mesma transação.
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None
apaga = ()  # cada tabela é copiada antes de sair


def _entidades() -> tuple[sa.schema.SchemaItem, ...]:
    return (
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("registros", sa.Integer, nullable=False),
        sa.Column("conflitos", sa.Integer, nullable=False),
        sa.Column("regras_sha", sa.String(16), nullable=False),
        sa.Column("consolidado_sha", sa.String(16), nullable=True),
        sa.Column("atualizado_em", sa.Float, nullable=False),
        sa.Column("mudou_em", sa.Float, nullable=True),
        sa.Column("ultimo_evento", sa.String(19), nullable=True),
        sa.Column("minima_desde", sa.Float, nullable=True),
        sa.Column("enriquecida_em", sa.Float, nullable=True),
        sa.Column("fontes", sa.JSON, nullable=False),
        sa.Column("tipos", sa.JSON, nullable=False),
        sa.Column("resumo", sa.JSON, nullable=True),
        sa.Column("busca", sa.Text, nullable=False),
        sa.Column("consolidado", sa.JSON, nullable=False),
    )


def _limpos() -> tuple[sa.schema.SchemaItem, ...]:
    return (
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("chave", sa.String(300), nullable=False),
        sa.Column("fonte", sa.String(80), nullable=False),
        sa.Column("entidade", sa.String(200), nullable=False),
        sa.Column("tipo", sa.String(80), nullable=False),
        sa.Column("versao", sa.Integer, nullable=False),
        sa.Column("schema_versao", sa.Integer, nullable=False),
        sa.Column("hash_limpo", sa.String(64), nullable=False),
        sa.Column("script", sa.String(120), nullable=False),
        sa.Column("script_versao", sa.Integer, nullable=False),
        sa.Column("script_sha", sa.String(64), nullable=True),
        sa.Column("bruto_id", sa.Integer, sa.ForeignKey("brutos.id"), nullable=False),
        sa.Column("referencia_em", sa.Float),
        sa.Column("publicado_em", sa.Float, nullable=False),
        sa.Column("dados", sa.JSON, nullable=False),
        sa.UniqueConstraint("chave", "versao", name="uq_limpos_chave_versao"),
    )


def _refazer(tabela: str, colunas: tuple[sa.schema.SchemaItem, ...]) -> None:
    conn = op.get_bind()
    # Índices e gatilhos somem com a tabela antiga: voltam como estavam.
    junto = conn.execute(
        sa.text(
            "SELECT sql FROM sqlite_master WHERE tbl_name = :t AND sql IS NOT NULL "
            "AND type IN ('index', 'trigger') ORDER BY type, name"
        ),
        {"t": tabela},
    ).scalars()
    refazer = list(junto)
    nova = f"{tabela}_nova"
    op.execute(f"DROP TABLE IF EXISTS {nova}")  # sobra de uma troca interrompida
    nomes = ", ".join(c.name for c in colunas if isinstance(c, sa.Column))
    op.create_table(nova, *colunas)
    # O índice de busca aponta para o rowid: ele não pode mudar.
    op.execute(f"INSERT INTO {nova} (rowid, {nomes}) SELECT rowid, {nomes} FROM {tabela}")  # noqa: S608
    op.execute(f"DROP TABLE {tabela}")
    op.execute(f"ALTER TABLE {nova} RENAME TO {tabela}")
    for sql in refazer:
        conn.exec_driver_sql(sql)


PARCIAIS = {
    "ix_entidades_parciais": "json_extract(resumo, '$.campos.aviso_captura') IS NOT NULL",
    "ix_entidades_sugestoes": "json_array_length(resumo, '$.sugestoes') > 0",
}


def upgrade() -> None:
    op.drop_index("ix_limpos_publicado", "limpos")
    op.drop_index("ix_brutos_processado", "brutos")
    if op.get_bind().dialect.name == "sqlite":  # o PostgreSQL já guarda o grande fora da linha
        _refazer("entidades", _entidades())
        _refazer("limpos", _limpos())
    # Índices que respondem à contagem sem abrir a linha.
    op.create_index("ix_limpos_publicado", "limpos", ["publicado_em", "tipo"])
    op.create_index("ix_limpos_script", "limpos", ["script", "script_versao"])
    op.create_index("ix_brutos_processado", "brutos", ["processado_em", "estado"])
    op.create_index("ix_auditoria_acao", "auditoria", ["acao", "id"])
    op.create_index("ix_entidades_descoberta", "entidades", ["enriquecida_em", "minima_desde"])
    for nome, condicao in PARCIAIS.items():
        op.create_index(nome, "entidades", ["entidade"], sqlite_where=sa.text(condicao))


def downgrade() -> None:
    """Só os índices voltam: a ordem das colunas não muda nada para o código antigo."""
    for nome in (*PARCIAIS, "ix_entidades_descoberta"):
        op.drop_index(nome, "entidades")
    op.drop_index("ix_auditoria_acao", "auditoria")
    op.drop_index("ix_limpos_script", "limpos")
    op.drop_index("ix_limpos_publicado", "limpos")
    op.create_index("ix_limpos_publicado", "limpos", ["publicado_em"])
    op.drop_index("ix_brutos_processado", "brutos")
    op.create_index("ix_brutos_processado", "brutos", ["processado_em"])
