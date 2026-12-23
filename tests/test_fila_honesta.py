"""O que se diz ao cliente enquanto ele espera (D-181) e quem grava primeiro (D-180)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from sqlalchemy import select, update

from datalake import atendimento
from datalake.db import FilaDeEscrita
from datalake.schema import atendimentos
from datalake.schema import pedidos as fila

from .conftest import Cliente
from .test_agentes_ia import agente, chamada, proxima
from .test_agentes_ia import pedir as pedir_equipe
from .test_compartilhamentos import FILA, headers
from .test_consumo_cliente import emitir
from .test_entrega import FORA, capturar_capa, executar, um
from .test_mcp import _base

HORA = 3600
PJE = "tjrn-1g-pje"  # o destino que o catálogo dá ao pedido


def esperando(c: Cliente, h: dict[str, str]) -> dict[str, Any]:
    r = um(c, h, FORA, pecas=["capa"])
    return dict(r["pedidos"][0])


def tudo_no_passado(c: Cliente, horas: float) -> None:
    quando = time.time() - horas * HORA
    executar(c, update(atendimentos).values(visto_em=quando))


def robo(c: Cliente, sistema: str = PJE, **corpo: Any) -> list[dict[str, Any]]:
    r = c.post("/v1/pedidos:reservar", "robo", json={"sistema": sistema, "n": 1, **corpo})
    assert r.status_code == 200, r.text
    itens: list[dict[str, Any]] = r.json()["pedidos"]
    return itens


def test_cliente_sabe_que_ninguem_atende(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    executar(cliente, atendimentos.delete())
    p = esperando(cliente, h)
    assert p["situacao"] == "capturando" and p["parada"] is True and p["previsao"] is None
    assert p["motivo"] == "na fila, mas nenhum robô está atendendo este tribunal agora"
    # O nome do sistema é assunto da equipe.
    assert PJE not in str(p)
    # A mesma resposta pelo protocolo.
    (item, *_) = cliente.http.get(FILA + "?recentes=true", headers=h).json()["itens"]
    assert item["parada"] is True and "sistema" not in item and "tribunal" not in item


def test_robo_que_passa_com_a_fila_vazia_conta(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    assert robo(cliente) == []
    p = esperando(cliente, h)
    assert p["motivo"] == "na fila dos robôs" and "parada" not in p
    tudo_no_passado(cliente, 3)
    p = esperando(cliente, h)
    assert p["parada"] and "o último passou" in p["motivo"]


def test_robo_de_outro_tribunal_nao_conta(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    executar(cliente, atendimentos.delete())
    robo(cliente, "tjsp-esaj-1g")
    assert esperando(cliente, h)["parada"]


@pytest.mark.parametrize(("fontes", "anda"), [([], True), (["tjrn-*"], True), (["tjsp-*"], False)])
def test_agente_conta_nas_fontes_dele(cliente: Cliente, fontes: list[str], anda: bool) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    executar(cliente, atendimentos.delete())
    a = agente(cliente, "um", "capturar", fontes=fontes)
    assert proxima(cliente, a)["tarefa"] is None
    assert ("parada" not in esperando(cliente, h)) is anda


def test_agente_que_so_conserta_parser_nao_conta(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    executar(cliente, atendimentos.delete())
    proxima(cliente, agente(cliente, "p", "propor"))
    proxima(cliente, agente(cliente, "c", "capturar", "propor"), tipo="parser")
    # O curador olhando a fila também não é um robô.
    cliente.post("/v1/tarefas:proxima", "curador", json={})
    assert esperando(cliente, h)["parada"]


def test_entregar_tambem_conta(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    esperando(cliente, h)
    executar(cliente, atendimentos.delete())
    capturar_capa(cliente, FORA)
    assert um(cliente, h, FORA, pecas=["capa"])["situacao"] == "pronto"

    async def presente() -> bool:
        async with cliente.servicos.db.leitura() as conn:
            return (await atendimento.ler(conn)).atende(PJE)

    assert cliente.http.portal.call(presente)  # type: ignore[union-attr]


def test_fonte_pausada_diz_o_motivo_da_pausa(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    esperando(cliente, h)
    a = agente(cliente)
    t = proxima(cliente, a)["tarefa"]
    ids = [p["id"] for p in t["pedidos"]]
    chamada(cliente, a, "/v1/tarefas:devolver", ids=ids, resultado="fora_do_ar", motivo="503")
    p = esperando(cliente, h)
    assert p["parada"] and "fora do ar" in p["motivo"] and "nenhum robô" not in p["motivo"]


def test_pedido_sem_sistema_vale_por_tribunal() -> None:
    p = atendimento.Presenca([("pje", 100.0, frozenset({"8.20"}))], 100.0)
    assert p.atende(None, "8.20") and not p.atende(None, "8.26")
    todas = atendimento.Presenca([("*", 100.0, frozenset())], 100.0)
    assert todas.atende(None, "8.26") and todas.atende("qualquer")
    assert not atendimento.Presenca().atende("pje")


def test_rastro_grava_no_maximo_uma_vez_por_minuto(cliente: Cliente) -> None:
    async def visto() -> tuple[float, list[str]]:
        async with cliente.servicos.db.escrita() as conn:
            await atendimento.marcar(conn, ["x"], "a", ["8.20"], agora=1000)
            await atendimento.marcar(conn, ["x"], "b", ["8.20"], agora=1030)
            q = select(atendimentos).where(atendimentos.c.fonte == "x")
            r = (await conn.execute(q)).one()
            assert (r.visto_em, r.quem) == (1000, "a")
            # Entrega não sabe dos tribunais: não os apaga.
            await atendimento.marcar(conn, ["x"], "entrega", agora=1100)
            r = (await conn.execute(q)).one()
            return r.visto_em, r.tribunais

    assert cliente.http.portal.call(visto) == (1100, ["8.20"])  # type: ignore[union-attr]


def test_hoje_avisa_da_fila_sem_robo(cliente: Cliente) -> None:
    def parados() -> dict[str, Any] | None:
        itens = cliente.get("/v1/curadoria/hoje").json()["itens"]
        return next((i for i in itens if i["tipo"] == "pedidos_parados"), None)

    pedir_equipe(cliente, FORA, sistema=PJE)
    assert parados() is None  # acabou de entrar
    executar(cliente, update(fila).values(criado_em=time.time() - 3 * HORA))
    item = parados()
    assert item and PJE in item["titulo"] and item["exemplos"][0]["sem_robo"] is True
    # Com robô passando, três horas são só fila.
    robo(cliente, pecas=["copia_integral"])
    assert parados() is None
    executar(cliente, update(fila).values(criado_em=time.time() - 30 * HORA))
    item = parados()
    assert item and "mais de um dia" in item["titulo"] and item["total"] == 1


# --- Fila de escrita --------------------------------------------------------------------------


async def _ordem(pedidos: list[tuple[str, bool]]) -> list[str]:
    f, saida, solta = FilaDeEscrita(), [], asyncio.Event()

    async def segurar() -> None:
        async with f.vez(False):
            await solta.wait()

    async def um_(nome: str, fundo: bool) -> None:
        async with f.vez(fundo):
            saida.append(nome)
            await asyncio.sleep(0)

    primeira = asyncio.create_task(segurar())
    await asyncio.sleep(0)
    outras = []
    for nome, fundo in pedidos:
        outras.append(asyncio.create_task(um_(nome, fundo)))
        await asyncio.sleep(0)
    solta.set()
    await asyncio.gather(primeira, *outras)
    return saida


def test_quem_espera_resposta_passa_na_frente() -> None:
    lote = [(f"fundo{i}", True) for i in range(3)]
    assert (asyncio.run(_ordem([*lote, ("robo", False)])))[0] == "robo"


def test_o_fundo_nunca_para() -> None:
    frente = [(f"f{i}", False) for i in range(20)]
    ordem = asyncio.run(_ordem([("x", True), ("y", True), *frente]))
    assert ordem.index("x") == FilaDeEscrita.VEZES
    assert ordem.index("y") == 2 * FilaDeEscrita.VEZES + 1
    assert len(ordem) == 22


def test_desistir_ou_falhar_nao_trava_a_fila() -> None:
    async def rodar() -> int:
        f, dentro, maximo = FilaDeEscrita(), 0, 0

        async def um_(i: int) -> None:
            nonlocal dentro, maximo
            async with f.vez(i % 2 == 0):
                dentro += 1
                maximo = max(maximo, dentro)
                try:
                    await asyncio.sleep(0.001)
                    if i % 5 == 0:
                        raise RuntimeError
                finally:
                    dentro -= 1

        tarefas = [asyncio.create_task(um_(i)) for i in range(60)]
        for i in range(0, 60, 7):
            await asyncio.sleep(0.002)
            tarefas[i].cancel()
        async with asyncio.timeout(10):
            await asyncio.gather(*tarefas, return_exceptions=True)
            async with f.vez(True):
                pass
        assert not f._ocupada
        return maximo

    assert asyncio.run(rodar()) == 1


def test_cancelado_na_hora_em_que_a_vez_chega() -> None:
    async def rodar() -> None:
        f = FilaDeEscrita()
        async with f.vez(False):
            t = asyncio.create_task(f.vez(False).__aenter__())
            await asyncio.sleep(0)
        # A vez já foi dada a ``t``, que ainda não acordou.
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        async with asyncio.timeout(1), f.vez(True):
            pass

    asyncio.run(rodar())
