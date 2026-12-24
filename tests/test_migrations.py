from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import func, select, text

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
            assert agora == limpo and nomes <= set(conn.execute(objetos).scalars())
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
