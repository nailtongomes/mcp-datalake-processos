"""O que falta em cada ficha, guardado pronto (D-201).

Uma linha por dado que falta. Aqui a tabela é enchida a partir do resumo das fichas; depois, cada
consolidação refaz as linhas do processo.
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None
apaga = ()  # só a tabela provisória

CAMPOS = ("classe", "orgao_julgador", "data_distribuicao", "valor_causa")
TIPOS = {"capa": "capa", "movimentos": "movimentacao", "peticao_inicial": "peticao-inicial"}


def _peca(*pecas: str) -> str:
    """A primeira que ainda não veio inteira. Captura incompleta: a primeira, sempre."""
    quando = "".join(
        f" WHEN instr(tipos, '\"{TIPOS[p]}\"') = 0 OR instr(parciais, '\"{TIPOS[p]}\"') > 0 "
        f"THEN '{p}'"
        for p in pecas
    )
    return f"CASE WHEN aviso THEN '{pecas[0]}'{quando} END"


def upgrade() -> None:
    op.create_table(
        "lacunas",
        sa.Column("codigo", sa.String(40), primary_key=True),
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("peca", sa.String(40), nullable=True),
        sqlite_with_rowid=False,
    )
    conn = op.get_bind()
    if conn.dialect.name == "sqlite":
        campos = [
            (c, f"coalesce({c}, '') = ''", _peca("capa", "peticao_inicial"))
            if c == "valor_causa"
            else (c, f"coalesce({c}, '') = ''", _peca("capa"))
            for c in CAMPOS
        ]
        regras = [
            *campos,
            ("partes", "n_partes = 0", _peca("capa")),
            ("documento_partes", "sem_documento", _peca("capa")),
            ("movimentos", "n_movimentos = 0", _peca("movimentos")),
            ("minima", "so_descoberta", "NULL"),
        ]
        colunas = ", ".join(f"json_extract(resumo, '$.campos.{c}') AS {c}" for c in CAMPOS)
        # Uma passada só pelas fichas: cada uma tem o resumo aberto uma vez, não oito.
        conn.exec_driver_sql(
            "CREATE TEMP TABLE _resumos AS SELECT entidade, json(tipos) AS tipos, "  # noqa: S608
            f"{colunas}, "
            "json(fontes) = '[\"descoberta\"]' AS so_descoberta, "
            "coalesce(json_extract(resumo, '$.parciais'), '') AS parciais, "
            "json_type(resumo, '$.campos.aviso_captura') IS NOT NULL AS aviso, "
            "coalesce(json_array_length(resumo, '$.partes'), 0) AS n_partes, "
            "coalesce(json_extract(resumo, '$.contagens.movimentos'), 0) AS n_movimentos, "
            "EXISTS (SELECT 1 FROM json_each(entidades.resumo, '$.partes') AS p WHERE "
            "json_extract(p.value, '$.polo') IN ('ativo', 'passivo') AND "
            "coalesce(json_extract(p.value, '$.documento'), '') = '') AS sem_documento, "
            "entidade LIKE '_______-__.____._.__.____' "
            "AND coalesce(json_extract(resumo, '$.campos.segredo_justica'), 0) != 1 AS vale "
            "FROM entidades WHERE resumo IS NOT NULL"
        )
        for codigo, falta, peca in regras:
            vale = "" if codigo == "minima" else " AND vale"
            conn.exec_driver_sql(
                "INSERT INTO lacunas (codigo, entidade, peca) "  # noqa: S608
                f"SELECT '{codigo}', entidade, {peca} "
                f"FROM _resumos WHERE {falta}{vale} ORDER BY entidade"
            )
        conn.exec_driver_sql("DROP TABLE _resumos")
    op.create_index("ix_lacunas_entidade", "lacunas", ["entidade"])


def downgrade() -> None:
    op.drop_table("lacunas")
