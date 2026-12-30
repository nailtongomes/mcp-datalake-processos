from __future__ import annotations

import inspect
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, event, func, select, text

from datalake import schema
from datalake.config import Settings
from datalake.db import (
    alembic_config,
    current_revision,
    head_revision,
    make_sync_engine,
    migrate,
)
from datalake.schema import (
    CAPTURA_PARCIAL,
    COM_SUGESTAO,
    FONTE_INCOMPLETA,
    entidades,
    metadata,
    so_os,
)


def test_schema_matches_migrations(settings: Settings) -> None:
    migrate(settings)
    assert current_revision(settings) == head_revision(settings)
    engine = make_sync_engine(settings)
    try:
        with engine.connect() as conn:
            # O índice de texto (FTS5, D-47) vive fora do metadata: tabela virtual e sombras.
            contexto = MigrationContext.configure(
                conn,
                opts={
                    "include_name": lambda nome, tipo, _: (
                        not (
                            tipo == "table"
                            and str(nome).startswith(("entidades_fts", "textos_fts"))
                        )
                    )
                },
            )
            diff = compare_metadata(contexto, metadata)
    finally:
        engine.dispose()
    assert diff == []


def test_expressao_do_indice_e_a_da_consulta(settings: Settings) -> None:
    """O comparador do Alembic não olha a expressão. Se ela mudar só no código, o SQLite deixa de
    usar o índice, ou pior: lê o valor antigo (D-319)."""
    migrate(settings)
    engine = make_sync_engine(settings)
    try:
        with engine.connect() as conn:
            no_banco = dict(
                conn.exec_driver_sql(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'index'"
                ).all()
            )
    finally:
        engine.dispose()
    esperadas = {
        "ix_entidades_tribunal": schema.TRIBUNAL,
        "ix_entidades_uf": schema.UF,
        "ix_entidades_so_numero": schema.SO_NUMERO,
        "ix_entidades_audiencia": schema.AUDIENCIA,
        "ix_entidades_sugestoes": schema.COM_SUGESTAO,
    }
    for nome, expressao in esperadas.items():
        assert expressao in no_banco[nome], nome


def test_migrate_idempotente(settings: Settings) -> None:
    migrate(settings)
    migrate(settings)
    assert current_revision(settings) == head_revision(settings)


def test_0016_guarda_as_vigias_e_volta(settings: Settings) -> None:
    """A tabela das vigias é refeita: nenhuma pode sumir, nem na ida nem na volta."""
    migrate(settings)
    cfg = alembic_config(settings)
    command.downgrade(cfg, "0015")
    engine = make_sync_engine(settings)
    colunas = "id, alvo, por, valor, etiqueta, dias, desde, buscas, autor, criado_em"
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO vigias ({colunas}) VALUES (7, 'oab:rn1234', 'oab', 'RN1234', "
                    "'carteira_x', 2, '2026-01-01', '{\"djen\": {\"em\": 5}}', 'token:x', 10.0)"
                )
            )
            antes = conn.execute(text(f"SELECT {colunas} FROM vigias")).all()
        migrate(settings)
        with engine.begin() as conn:
            assert conn.execute(text(f"SELECT {colunas} FROM vigias")).all() == antes
            novas = conn.execute(text("SELECT cliente, estado, teto, trazidos FROM vigias")).one()
            assert tuple(novas) == ("", "ativa", None, 0)
            dela = f"INSERT INTO vigias ({colunas}, cliente, estado, trazidos, mudou_em) "
            dela += f"SELECT 8, {colunas[4:]}, 'a', 'ativa', 0, 1.0 FROM vigias"
            conn.execute(text(dela))  # a mesma OAB, agora também de um cliente
        command.downgrade(cfg, "0015")
        with engine.begin() as conn:
            assert conn.execute(text(f"SELECT {colunas} FROM vigias")).all() == antes
    finally:
        engine.dispose()


def test_0024_refaz_as_tabelas_sem_perder_nada(settings: Settings) -> None:
    """As duas maiores tabelas são copiadas com outra ordem de colunas (D-189): as linhas, a
    numeração que a busca usa, os índices e os gatilhos precisam continuar iguais."""
    migrate(settings, "0023")
    engine = make_sync_engine(settings)
    ficha = (
        "INSERT INTO entidades (entidade, consolidado, fontes, tipos, registros, conflitos, busca, "
        "regras_sha, atualizado_em, resumo) VALUES (:e, '{\"a\": 1.0}', '[\"x\"]', '[]', 1, 2, "
        ":b, 'r', 3.0, :r)"
    )
    campos = "rowid, entidade, consolidado, fontes, tipos, registros, conflitos, busca, resumo"
    achar = text("SELECT rowid FROM entidades_fts WHERE entidades_fts MATCH 'souza'")
    objetos = text(
        "SELECT name FROM sqlite_master WHERE tbl_name IN ('entidades', 'limpos') "
        "AND type IN ('index', 'trigger')"
    )
    try:
        with engine.begin() as conn:
            for i, nome in enumerate(("ana lima", "bia souza", "caio reis")):
                conn.execute(text(ficha), {"e": f"p{i}", "b": nome, "r": '{"campos": {}}'})
            conn.execute(text("DELETE FROM entidades WHERE entidade = 'p0'"))  # rowid com buraco
            conn.execute(
                text(
                    "INSERT INTO brutos (id, chave, fonte, entidade, tipo, estado, hash_bruto, "
                    "assinatura, trecho, formato, tamanho, recebido_em, ultimo_recebimento, "
                    "historico) VALUES "
                    "(9, 'k', 'f', 'p1', 't', 'limpo', 'h', 'a', '', 'json', 1, 1.0, 1.0, 0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO limpos (id, chave, fonte, entidade, tipo, versao, schema_versao, "
                    "dados, hash_limpo, script, script_versao, bruto_id, publicado_em) VALUES "
                    "(5, 'k', 'f', 'p1', 't', 1, 1, '{\"n\": 2}', 'h', 's', 1, 9, 4.0)"
                )
            )
            antes = conn.execute(text(f"SELECT {campos} FROM entidades")).all()
            limpo = conn.execute(text("SELECT id, dados, script, bruto_id FROM limpos")).all()
            nomes = set(conn.execute(objetos).scalars())
        migrate(settings)
        with engine.begin() as conn:
            assert conn.execute(text(f"SELECT {campos} FROM entidades")).all() == antes
            agora = conn.execute(text("SELECT id, dados, script, bruto_id FROM limpos")).all()
            # A 0028 trocou este índice por um menor; os outros têm de estar todos lá.
            restam = nomes - {"ix_entidades_conflitos"}
            assert agora == limpo and restam <= set(conn.execute(objetos).scalars())
            colunas = [c[1] for c in conn.execute(text("PRAGMA table_info(entidades)"))]
            assert colunas[-1] == "consolidado"
            assert conn.execute(achar).scalars().all() == [2]
            conn.execute(text("UPDATE entidades SET busca = 'dora souza' WHERE entidade = 'p2'"))
            assert conn.execute(achar).scalars().all() == [2, 3]  # os gatilhos seguem valendo
            assert not conn.execute(text("PRAGMA foreign_key_check")).all()
        command.downgrade(alembic_config(settings), "0023")
        with engine.begin() as conn:
            assert set(conn.execute(objetos).scalars()) == nomes
        migrate(settings)
    finally:
        engine.dispose()


def test_contagens_do_dia_usam_o_indice(settings: Settings) -> None:
    """O SQLite só usa um índice parcial quando a condição da consulta é o mesmo texto: se um dos
    lados mudar, a conta continua certa e volta a ler todas as fichas."""
    migrate(settings)
    engine = make_sync_engine(settings)
    indices = {
        "ix_entidades_incompletas": FONTE_INCOMPLETA,
        "ix_entidades_parciais": CAPTURA_PARCIAL,
        "ix_entidades_sugestoes": COM_SUGESTAO,
    }
    try:
        with engine.connect() as conn:
            for indice, condicao in indices.items():
                q = select(func.count()).select_from(entidades).where(so_os(condicao))
                plano = conn.execute(text(f"EXPLAIN QUERY PLAN {q}")).all()
                assert indice in str(plano), (indice, plano)
    finally:
        engine.dispose()


ESCRITAS = {"CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE"}


@pytest.mark.parametrize("de", ["0023", "0027"])
def test_cair_no_meio_da_migracao_nao_deixa_metade(settings: Settings, de: str) -> None:
    """Uma queda em qualquer comando volta tudo, e a subida seguinte termina o serviço (D-225)."""

    class Queda(BaseException):
        pass

    def retrato() -> list[Any]:
        with sqlite3.connect(str(settings.arquivo_banco)) as conn:
            versao = conn.execute("SELECT version_num FROM alembic_version").fetchall()
            return (
                versao
                + conn.execute("SELECT name, sql FROM sqlite_master ORDER BY type, name").fetchall()
            )

    restam = 0

    def cair(_c: Any, _cur: Any, sql: str, *_: Any) -> None:
        nonlocal restam
        if (
            sql.strip()
            .upper()
            .startswith(("CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE"))
        ):
            restam -= 1
            if restam < 0:
                raise Queda

    migrate(settings, de)
    antes = retrato()
    event.listen(Engine, "before_cursor_execute", cair)
    try:
        for comando in range(1, 500):
            restam = comando
            try:
                migrate(settings)
            except Queda:
                assert retrato() == antes, f"sobrou metade no comando {comando}"
            else:
                break
    finally:
        event.remove(Engine, "before_cursor_execute", cair)
    assert comando > 5 and current_revision(settings) == head_revision(settings)


# --- Migração que apaga dados tem de dizer (D-296) ----------------------------------------------

APAGA = re.compile(
    r"drop_table|drop_column|DROP (TABLE|COLUMN)|DELETE FROM|REPLACE INTO|SET \w+ = (NULL|'')", re.I
)
VERSOES = Path(__file__).parents[1] / "docs" / "versoes.md"


def _migracoes() -> list[Any]:
    """Da primeira para a última."""
    pasta = ScriptDirectory.from_config(alembic_config(Settings(tokens=[])))
    return list(reversed(list(pasta.walk_revisions())))


def _sobe(modulo: Any) -> str:
    """O código da ida: o ``downgrade`` apaga por natureza."""
    inteiro = inspect.getsource(modulo)
    return inteiro.replace(inspect.getsource(modulo.downgrade), "")


def test_migracao_que_apaga_diz_o_que_apaga() -> None:
    """``apaga`` lista ``tabela`` ou ``tabela.coluna``; vazia, diz que alguém olhou e nada se perde.
    Sem ela a subida recusaria a própria versão, na base de quem atualiza."""
    calados = [
        m.revision
        for m in _migracoes()
        if APAGA.search(_sobe(m.module)) and not hasattr(m.module, "apaga")
    ]
    assert calados == [], "declare ``apaga`` ao lado de ``depends_on`` (docs/desenvolver.md)"
    declaradas = {m.revision for m in _migracoes() if hasattr(m.module, "apaga")}
    assert {"0016", "0019", "0024", "0025", "0026", "0032"} <= declaradas


@pytest.mark.parametrize(
    "linha",
    [
        'op.drop_table("brutos")',
        'op.drop_column("brutos", "motor")',
        'op.execute("DELETE FROM brutos WHERE id = 1")',
        'op.execute("UPDATE brutos SET capturado_em = NULL")',
        'op.execute("DROP TABLE brutos")',
        "op.execute(\"UPDATE entidades SET regras_sha = ''\")",
    ],
)
def test_a_busca_por_quem_apaga_acha(linha: str) -> None:
    assert APAGA.search(linha)
    assert not APAGA.search('op.add_column("brutos", sa.Column("visto_em", sa.Float))')


def test_as_notas_dizem_se_a_versao_mexe_no_banco() -> None:
    """Quem atualiza lê ali se o serviço vai parar para mudar o banco, e por quanto tempo."""
    secoes = re.split(r"^## (?=\d)", VERSOES.read_text(encoding="utf-8"), flags=re.M)[1:]
    ditas = [m[1] for s in secoes if (m := re.search(r"^\*\*Banco:\*\* (.+)$", s, re.M))]
    assert re.search(r"^\*\*Banco:\*\* ", secoes[0], re.M), (
        "falta a linha **Banco:** na versão nova"
    )
    mudancas = [(m[1], d) for d in ditas if (m := re.match(r"muda, até a (\d{4})\b", d))]
    migracoes = _migracoes()
    ate, texto = mudancas[0]
    assert ate == migracoes[-1].revision, "há migração que as notas não contam"
    ja_ditas = mudancas[1][0] if len(mudancas) > 1 else "0036"
    apagam = [m for m in migracoes if m.revision > ja_ditas and getattr(m.module, "apaga", ())]
    assert not apagam or "apaga" in texto, "a migração apaga dados, e as notas não dizem quais"
