"""Consulta de tela não lê a base inteira (D-222).

Com poucos processos toda consulta é rápida, e a lenta só aparece na produção. Aqui cada leitura
roda de verdade, e o SQLite conta por onde passou: varrer ``entidades`` ou ``eventos`` reprova, com
e sem as estatísticas que o serviço mantém.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event

from datalake import conhecimento, consultas, curadoria, eventos, ligacoes, telemetria, textos
from datalake.analises import Filtro

from .carteira_sintetica import numero
from .conftest import Cliente

PROCESSOS, EVENTOS = 1_500, 4_500
HOJE = date.today()
SO_O_NUMERO = numero(1, "20")
# Só guardam os que têm conflito e os que só têm o número: ler inteiro é o certo.
SO_ELES = "ix_entidades_(com_conflito|so_numero)"
VARREDURA = re.compile(
    rf"SCAN (entidades|eventos|ligacoes)\b(?! USING (COVERING )?INDEX {SO_ELES})"
)


def _ficha(i: int) -> dict[str, Any]:
    conflito = {
        "campo": "classe",
        "criterio": "prioridade",
        "escolhido": "A",
        "valores": [{"valor": "A", "fontes": ["pje"]}, {"valor": "B", "fontes": ["djen"]}],
    }
    dia = (HOJE + timedelta(days=i % 60 - 30)).isoformat()
    audiencia = {"data": dia, "hora": "09:00", "situacao": "marcada", "tipo": "una"}
    nome = numero(i)
    return {
        "entidade": nome,
        "conflitos": int(i % 5 == 0),
        "ultimo_evento": f"{dia}T00:00:00",
        "resumo": json.dumps(
            {
                "campos": {"classe": "A", "tribunal": "TJXX" if i == 7 else "TJRJ"},
                "partes": [],
                **({"audiencias": [audiencia]} if i % 10 == 0 else {}),
                **({"intimacoes": [{"data": dia, "advogados": []}]} if i % 6 == 0 else {}),
            }
        ),
        "consolidado": json.dumps(
            {
                "conflitos": [conflito] if i % 5 == 0 else [],
                "listas": {"publicacoes": [{"texto": "expedido o alvará", "data": dia}]},
            }
        ),
    }


@pytest.fixture(params=["sem estatísticas", "com estatísticas"])
def grande(cliente: Cliente, request: pytest.FixtureRequest) -> Cliente:
    agora = time.time()

    async def encher() -> None:
        async with cliente.servicos.db.escrita() as conn:
            fichas = [_ficha(i) for i in range(1, PROCESSOS + 1)]
            await conn.exec_driver_sql(
                "INSERT INTO entidades (entidade, registros, conflitos, regras_sha, atualizado_em,"
                " mudou_em, ultimo_evento, fontes, tipos, resumo, busca, consolidado) VALUES"
                " (:entidade, 1, :conflitos, 'r', 1, 1, :ultimo_evento, '[]', '[]', :resumo, '',"
                " :consolidado)",
                fichas,
            )
            await conn.exec_driver_sql(
                "INSERT INTO entidades (entidade, registros, conflitos, regras_sha, atualizado_em,"
                " mudou_em, fontes, tipos, resumo, busca, consolidado) VALUES (?, 1, 0, 'r', 1, 1,"
                " '[]', '[]', '{\"campos\": {}, \"partes\": []}', '', '{}')",
                [(SO_O_NUMERO,)],
            )
            await conn.exec_driver_sql(
                "INSERT INTO textos (id, entidade, sha) VALUES (?, ?, 's')",
                [(i, f["entidade"]) for i, f in enumerate(fichas, 1)],
            )
            await conn.exec_driver_sql(
                "INSERT INTO textos_fts (rowid, publicacoes, andamentos, arquivos)"
                " VALUES (?, 'expedido o alvará', '', '')",
                [(i,) for i in range(1, PROCESSOS + 1)],
            )
            # Um a cada dez minutos, até agora.
            await conn.exec_driver_sql(
                "INSERT INTO eventos (quando, tipo, entidade, detalhes) VALUES (?, ?, ?, '{}')",
                [
                    (
                        agora - (EVENTOS - i) * 600,
                        ("campo_mudou", "pessoa_entrou", "processo_novo")[i % 3],
                        fichas[i % PROCESSOS]["entidade"],
                    )
                    for i in range(EVENTOS)
                ],
            )
            # O 1 tem uma corrente de recursos e é citado por muitos.
            pares = [(i, i + 1) for i in range(1, 5)] + [(i, 1) for i in range(100, 900)]
            await conn.exec_driver_sql(
                "INSERT INTO ligacoes (entidade, ligado, relacao, certeza)"
                " VALUES (?, ?, 'recurso', 'fonte')",
                [(numero(a), numero(b)) for a, b in pares],
            )
            if request.param == "com estatísticas":
                await conn.exec_driver_sql("ANALYZE")

    cliente.http.portal.call(encher)  # type: ignore[union-attr]
    return cliente


@contextmanager
def _anotando(cliente: Cliente) -> Iterator[list[tuple[str, Any]]]:
    vistas: list[tuple[str, Any]] = []
    motor = cliente.servicos.db.engine.sync_engine

    def anotar(_c: Any, _cur: Any, sql: str, params: Any, *_: Any) -> None:
        vistas.append((sql, params))

    event.listen(motor, "before_cursor_execute", anotar)
    try:
        yield vistas
    finally:
        event.remove(motor, "before_cursor_execute", anotar)


def _ler(cliente: Cliente, ler: Callable[[Any], Any]) -> tuple[Any, list[str]]:
    """O resultado e, de cada consulta que ele fez, o caminho no banco."""

    async def rodar() -> tuple[Any, list[str]]:
        async with cliente.servicos.db.leitura() as conn:
            with _anotando(cliente) as vistas:
                saida = await ler(conn)
            planos = [
                str(x[3])
                for sql, params in vistas
                for x in (await conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", params)).all()
            ]
        return saida, planos

    return cliente.http.portal.call(rodar)  # type: ignore[union-attr,no-any-return]


def _dia(n: int) -> str:
    return (HOJE + timedelta(days=n)).isoformat()


TELAS: dict[str, tuple[Callable[[Any], Any], Callable[[Any], bool]]] = {
    "audiencias": (
        lambda c: consultas.agenda_de_audiencias(c, cliente=None, de=_dia(0), ate=_dia(30)),
        lambda r: r["total"] > 0,
    ),
    "intimacoes": (
        lambda c: consultas.intimacoes_com_prazo(c, cliente=None, desde=_dia(-10)),
        lambda r: r["processos"] > 0,
    ),
    "tribunal": (
        lambda c: consultas.listar_entidades(
            c, cliente=None, filtro=Filtro(tribunal="tjxx"), depois_de=None, limite=50
        ),
        lambda r: [i["entidade"] for i in r["itens"]] == [numero(7)],
    ),
    "tribunal que só o número diz": (
        lambda c: consultas.listar_entidades(
            c, cliente=None, filtro=Filtro(tribunal="TJRN"), depois_de=None, limite=50
        ),
        lambda r: [i["entidade"] for i in r["itens"]] == [SO_O_NUMERO],
    ),
    "uf": (
        lambda c: consultas.listar_entidades(
            c, cliente=None, filtro=Filtro(uf="RN"), depois_de=None, limite=50
        ),
        lambda r: [i["entidade"] for i in r["itens"]] == [SO_O_NUMERO],
    ),
    "só o número": (
        lambda c: consultas.listar_entidades(
            c, cliente=None, filtro=Filtro(so_numero=True), depois_de=None, limite=50
        ),
        lambda r: [i["entidade"] for i in r["itens"]] == [SO_O_NUMERO],
    ),
    "conflitos": (
        lambda c: curadoria.listar_conflitos(c, limite=50),
        lambda r: len(r["itens"]) == 50 and r["processos_com_conflito"] == PROCESSOS // 5,
    ),
    "padroes de conflito": (
        lambda c: curadoria.padroes_de_conflito(c),
        lambda r: (
            r["padroes"] == [{"campo": "classe", "fontes": ["djen", "pje"], "processos": 300}]
        ),
    ),
    "lista com conflitos": (
        lambda c: consultas.listar_entidades(
            c, cliente=None, filtro=Filtro(conflitos=True), depois_de=None, limite=50
        ),
        lambda r: len(r["itens"]) == 50,
    ),
    "eventos de um tipo, por data": (
        lambda c: eventos.listar(c, cliente=None, desde_data=_dia(-2), tipos=["campo_mudou"]),
        lambda r: len(r["itens"]) > 90,
    ),
    "fichas que mudaram": (  # o software do escritório, a cada volta (D-336)
        lambda c: conhecimento.mudadas(c, None, (0.0, ""), 101),
        lambda r: len(r) == 101 and r == sorted(r, key=lambda x: (x[1], x[0])),
    ),
    "resumo de 24 horas": (
        lambda c: eventos.resumir(c, cliente=None, horas=24),
        lambda r: r["total"] > 40 and not r["cortado"],
    ),
    "eventos mais antigos": (
        lambda c: eventos.listar(c, cliente=None, depois_de=2_000, limite=50, recentes=True),
        lambda r: r["itens"][0]["id"] == 1_999 and r["proximo"] == 1_950,
    ),
    "caso inteiro": (
        lambda c: ligacoes.caso(c, numero(1), None),
        lambda r: r["cortado"] and r["itens"][1]["numero"] == numero(2),
    ),
    "busca nos textos": (
        lambda c: textos.buscar(c, "alvará", cliente=None, limite=5),
        lambda r: len(r["itens"]) == 5 and r["candidatos"] == PROCESSOS,
    ),
    "busca nos textos, depois": (
        lambda c: textos.buscar(c, "alvará", cliente=None, limite=5, inicio=5),
        lambda r: len(r["itens"]) == 5 and r["candidatos"] is None and r["proximo"] == 10,
    ),
}


@pytest.mark.parametrize("tela", TELAS)
def test_a_tela_usa_indice(grande: Cliente, tela: str) -> None:
    ler, certo = TELAS[tela]
    saida, planos = _ler(grande, ler)
    assert certo(saida), saida
    assert planos and not [p for p in planos if VARREDURA.search(p)], planos


def test_a_conferencia_pega_uma_varredura(grande: Cliente) -> None:
    """O próprio teste: uma consulta que lê tudo tem de reprovar."""
    _, planos = _ler(
        grande,
        lambda c: consultas.listar_entidades(
            c, cliente=None, filtro=Filtro(classe="z"), depois_de=None, limite=50
        ),
    )
    assert [p for p in planos if VARREDURA.search(p)]


def test_evento_gravado_fora_de_ordem_nao_some(cliente: Cliente) -> None:
    """Quem esperou a vez de gravar tem data um pouco anterior à do evento de número menor."""
    agora = time.time()
    corte = datetime.fromtimestamp(agora - 1_000, UTC).strftime("%Y-%m-%dT%H:%M:%S")

    async def rodar() -> list[int]:
        async with cliente.servicos.db.escrita() as conn:
            await conn.exec_driver_sql(
                "INSERT INTO eventos (id, quando, tipo, detalhes) VALUES (?, ?, 'varredura', '{}')",
                [(1, agora - 9_000), (2, agora - 900), (3, agora - 990), (4, agora - 1_500)],
            )
            r = await eventos.listar(conn, cliente=None, desde_data=corte)
            return [i["id"] for i in r["itens"]]

    assert cliente.http.portal.call(rodar) == [2, 3]  # type: ignore[union-attr]


def test_a_telemetria_conta_os_conflitos(grande: Cliente) -> None:
    r = grande.get("/v1/telemetria", "curador").json()
    assert r["fichas"]["com_conflito"] == PROCESSOS // 5
    assert telemetria.estado_geral([]) == "ok"
