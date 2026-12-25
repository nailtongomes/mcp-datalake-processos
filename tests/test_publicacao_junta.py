"""Publicar juntando as capturas do mesmo processo (D-200): a ficha sai igual à de uma por uma, uma
captura ruim não leva as outras, e a gravação num passo só é tudo ou nada."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select

from datalake import pipeline
from datalake.api.app import create_app
from datalake.config import Settings
from datalake.db import Database
from datalake.schema import auditoria, brutos, eventos
from datalake.servicos import Servicos

from .conftest import Cliente
from .test_descoberta import _capa
from .test_esteira import CNJ, HTML, _cnj

A, B = _cnj("0800002", "2024.8.20.0001"), CNJ


def _movimentos(*dias: int) -> dict[str, Any]:
    itens = [
        {"dataHora": f"2024-03-{d:02}T10:00:00", "descricao": f"Conclusos para despacho {d}"}
        for d in dias
    ]
    return {**_capa(A), "movimentos": itens}


ENVIOS: list[tuple[str, Any, dict[str, Any]]] = [
    (f"jusbr:{A}:captura", _movimentos(1, 2), {"capturado_em": "2024-03-03T00:00:00Z"}),
    (f"tjrn-pje-1g:{A}:capa", HTML.replace(CNJ, A), {"capturado_em": "2024-03-04T00:00:00Z"}),
    (
        f"tjrn-pje-2g:{A}:capa",
        HTML.replace(CNJ, A).replace("Vara", "Câmara"),
        {"historico": True, "capturado_em": "2020-01-02T00:00:00Z"},
    ),
    (f"jusbr:{A}:captura", _movimentos(1, 2, 5), {"capturado_em": "2024-03-06T00:00:00Z"}),
    (f"tjrn-pje-1g:{A}:capa", "<p>layout desconhecido</p>", {}),
    (f"jusbr:{A}:captura", _movimentos(1, 2, 5), {"capturado_em": "2024-03-07T00:00:00Z"}),
]


def _em(pasta: Path, settings: Settings, usar: Callable[[Cliente], Any]) -> Any:
    pasta.mkdir()
    banco = f"sqlite+aiosqlite:///{pasta / 'datalake.db'}"
    s = settings.model_copy(update={"database_url": banco, "data_dir": pasta})
    servicos = Servicos(s)
    with TestClient(create_app(s, servicos, tarefas=False)) as http:
        return usar(Cliente(http, servicos))


def _sem_relogio(x: Any) -> Any:
    fora = {"atualizado_em", "mudou_em", "publicado_em", "gerado_em", "recebido_em"}
    if isinstance(x, dict):
        return {k: _sem_relogio(v) for k, v in x.items() if k not in fora}
    return [_sem_relogio(v) for v in x] if isinstance(x, list) else x


def _ler(c: Cliente, q: Any) -> list[Any]:
    async def rodar() -> list[Any]:
        async with c.servicos.db.leitura() as conn:
            return list((await conn.execute(q)).all())

    portal = c.http.portal
    assert portal
    return portal.call(rodar)


def test_juntas_ou_uma_por_uma_a_ficha_e_a_mesma(settings: Settings, tmp_path: Path) -> None:
    def rodar(juntas: bool) -> Callable[[Cliente], Any]:
        def usar(c: Cliente) -> Any:
            for chave, conteudo, extra in ENVIOS:
                c.enviar(chave, conteudo, **extra)
                if not juntas:
                    c.processar()
            c.processar()
            ficha = c.get(f"/v1/entidades/{A}").json()
            q = select(brutos.c.chave, brutos.c.estado, brutos.c.tentativas).order_by(brutos.c.id)
            novos = select(eventos.c.tipo).where(eventos.c.entidade == A).distinct()
            return (
                _sem_relogio(ficha["consolidado"]),
                ficha["falta"],
                [tuple(x) for x in _ler(c, q)],
                {x.tipo for x in _ler(c, novos)},
            )

        return usar

    *separadas, passo_a_passo = _em(tmp_path / "s", settings, rodar(False))
    *juntas, resumidos = _em(tmp_path / "j", settings, rodar(True))
    assert juntas == separadas
    # O estado do meio, que ninguém chegou a ler, não vira novidade para o cliente.
    assert "processo_novo" in resumidos and resumidos < passo_a_passo
    assert len(separadas[0]["listas"]["movimentos"]) == 3


def test_a_ficha_e_montada_uma_vez_so(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    montadas = []
    original = pipeline.atualizar_entidade

    async def contar(conn: Any, entidade: str, *a: Any, **k: Any) -> Any:
        montadas.append((entidade, k.get("historico_em") is not None))
        return await original(conn, entidade, *a, **k)

    monkeypatch.setattr(pipeline, "atualizar_entidade", contar)
    for chave, conteudo, extra in ENVIOS:
        cliente.enviar(chave, conteudo, **extra)
    cliente.enviar(f"jusbr:{B}:captura", _capa(B))
    cliente.processar()
    # Um grupo antes do histórico, o histórico, e um depois dele.
    assert [x for x in montadas if x[0] == A] == [(A, False), (A, True), (A, False)]
    assert [x for x in montadas if x[0] == B] == [(B, False)]


def test_captura_que_quebra_nao_leva_as_do_mesmo_processo(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = pipeline._publicar_limpos

    async def quebrar(conn: Any, bruto: Any, *a: Any, **k: Any) -> Any:
        if bruto.fonte == "tjrn-pje-1g":
            raise KeyError("campo")
        return await original(conn, bruto, *a, **k)

    cliente.enviar(f"jusbr:{A}:captura", _movimentos(1, 2))
    cliente.enviar(f"tjrn-pje-1g:{A}:capa", HTML.replace(CNJ, A))
    cliente.enviar(f"tjrn-pje-2g:{A}:capa", HTML.replace(CNJ, A))
    monkeypatch.setattr(pipeline, "_publicar_limpos", quebrar)
    for _ in range(pipeline.TROPECOS):
        with pytest.raises(KeyError):
            cliente.processar()
        assert len(cliente.get(f"/v1/entidades/{A}").json()["registros"]) >= 2
    assert cliente.processar() == 0
    situacoes = dict(map(tuple, _ler(cliente, select(brutos.c.fonte, brutos.c.estado))))
    assert situacoes["jusbr"] == situacoes["tjrn-pje-2g"] == "limpo"
    assert situacoes["tjrn-pje-1g"] == "falhou"


def test_fila_cheia_traz_as_irmas(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "LOTE", 2)
    cliente.enviar(f"jusbr:{A}:captura", _movimentos(1))
    cliente.enviar(f"jusbr:{B}:captura", _capa(B))
    outro = _cnj("0800003", "2024.8.20.0001")
    cliente.enviar(f"jusbr:{outro}:captura", _capa(outro))
    cliente.enviar(f"tjrn-pje-1g:{A}:capa", HTML.replace(CNJ, A))
    portal = cliente.http.portal
    assert portal
    lote = cliente.servicos.pipeline.processar_lote
    assert portal.call(lote) == 3  # as duas da vez e a outra captura de A
    assert portal.call(lote) == 1
    assert portal.call(lote) == 0


def test_leitura_da_esteira_nao_segura_quem_grava(settings: Settings, cliente: Cliente) -> None:
    solta = threading.Event()

    async def rodar() -> None:
        db = Database(settings)

        async def demorar(_: Any) -> bool:
            return solta.wait(10)

        async def gravar(conn: Any) -> None:
            await conn.execute(insert(auditoria).values(quando=1.0, quem="teste", acao="x"))

        try:
            leitura = asyncio.create_task(db.num_passo(demorar, fundo=True))
            await asyncio.sleep(0.05)
            await asyncio.wait_for(db.gravar_num_passo(gravar), 5)
            assert not leitura.done()
            solta.set()
            assert await leitura
        finally:
            solta.set()
            await db.close()

    asyncio.run(rodar())


def test_gravar_num_passo_e_tudo_ou_nada(settings: Settings, cliente: Cliente) -> None:
    linha = {"quando": 1.0, "quem": "teste", "acao": "passo"}
    quantas = select(func.count()).where(auditoria.c.acao == "passo")

    async def rodar() -> None:
        db = Database(settings)

        async def contar() -> int:
            async with db.leitura() as conn:
                return int(await conn.scalar(quantas) or 0)

        async def gravar(conn: Any) -> str:
            await conn.execute(insert(auditoria).values(**linha))
            return "ok"

        async def quebrar(conn: Any) -> None:
            await gravar(conn)
            raise KeyError("no meio")

        async def esperar_fora(conn: Any) -> None:
            await gravar(conn)
            await asyncio.sleep(0)

        try:
            assert await db.gravar_num_passo(gravar) == "ok"
            assert await contar() == 1
            with pytest.raises(KeyError):
                await db.gravar_num_passo(quebrar)
            with pytest.raises(RuntimeError, match="não é o banco"):
                await db.gravar_num_passo(esperar_fora)
            assert await contar() == 1

            # Quem desiste no meio não deixa a próxima gravação passar por cima da dele.
            tarefa = asyncio.create_task(db.gravar_num_passo(gravar))
            await asyncio.sleep(0.001)
            tarefa.cancel()
            await asyncio.gather(tarefa, return_exceptions=True)
            depois = await contar()
            assert depois in (1, 2)
            await asyncio.gather(*(db.gravar_num_passo(gravar) for _ in range(20)))
            assert await contar() == depois + 20
        finally:
            await db.close()

    asyncio.run(rodar())
