"""O que cada acesso usa, por dia, e o que ninguém chama (D-241)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from sqlalchemy import insert, select

from datalake import uso
from datalake.api.declaracao import FERRAMENTAS
from datalake.manutencao import descartar_corpos
from datalake.schema import usos

from .conftest import TOKENS, Cliente
from .test_autonomia import chamar
from .test_compartilhamentos import rpc
from .test_consumo_cliente import emitir
from .test_esteira import CNJ
from .test_mcp import _base


def _contador(c: Cliente) -> uso.Contador:
    contador: uso.Contador = c.http.app.state.uso  # type: ignore[attr-defined]
    return contador


def _gravar(c: Cliente) -> int:
    return asyncio.run(_contador(c).gravar(c.servicos.db))


def _uso(c: Cliente, **filtros: Any) -> dict[str, Any]:
    r = c.http.get(
        "/v1/telemetria/consumo",
        params=filtros,
        headers={"Authorization": f"Bearer {TOKENS['ia']}"},
    )
    r.raise_for_status()
    corpo: dict[str, Any] = r.json()["uso"]
    return corpo


def _item(u: dict[str, Any], nome: str) -> dict[str, Any] | None:
    return next((i for i in u["itens"] if i["nome"] == nome), None)


def test_conta_rota_e_ferramenta_por_acesso_sem_guardar_conteudo(cliente: Cliente) -> None:
    _base(cliente)
    acesso = emitir(cliente, pedidos="nao")
    ficha = {"Authorization": f"Bearer {acesso['token']}"}
    for _ in range(2):
        assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=ficha).status_code == 200
    assert cliente.http.get("/v1/auditoria", headers=ficha).status_code == 403
    chamar(cliente, acesso, "obter_processos", numeros=[CNJ])

    for gravado in (False, True, False):  # na memória, no banco, e somando os dois
        if gravado:
            assert _gravar(cliente) > 0
        u = _uso(cliente)
        [dele] = [a for a in u["acessos"] if a["quem"] == "leitor@a"]
        assert dele["n"] == 4 and dele["erros"] == 1 and "nome" in dele
        # A rota que a ferramenta chamou por dentro não conta de novo.
        rota = _item(u, "GET /v1/entidades/{entidade:path}") or _item(
            u, "GET /v1/entidades/{entidade}"
        )
        assert rota is not None and (rota["n"], rota["acessos"]) == (2, 1)
        ferramenta = _item(u, "obter_processos")
        assert ferramenta is not None and (ferramenta["canal"], ferramenta["n"]) == ("mcp", 1)

    chamar(cliente, acesso, "obter_processos", numeros=[CNJ])
    _gravar(cliente)
    assert (_item(_uso(cliente), "obter_processos") or {})["n"] == 2
    _gravar(cliente)

    async def linhas() -> str:
        async with cliente.servicos.db.leitura() as conn:
            return str((await conn.execute(select(usos))).all())

    texto = asyncio.run(linhas())
    assert CNJ not in texto and acesso["token"] not in texto and "{entidade" in texto

    # A lista de acessos do painel mostra o mesmo número, que não zera ao reiniciar.
    [ativo] = cliente.get("/v1/compartilhamentos", "curador").json()["ativos"]
    assert ativo["usos"] == 5


def test_o_que_ninguem_chama(cliente: Cliente) -> None:
    _base(cliente)
    antes = _uso(cliente)["sem_uso"]
    assert set(antes["ferramentas"]) == set(FERRAMENTAS)
    assert "GET /v1/auditoria" in antes["rotas"]
    assert "GET /v1/telemetria" not in antes["rotas"], "pública: atende sem dizer quem chamou"
    acesso = {"token": TOKENS["ia"]}
    chamar(cliente, acesso, "ver_operacao", visao="auditoria")
    depois = _uso(cliente)["sem_uso"]
    assert "ver_operacao" not in depois["ferramentas"]
    assert "GET /v1/auditoria" not in depois["rotas"], "a ferramenta em uso depende dela"
    assert "GET /v1/telemetria/consumo" not in depois["rotas"]


def test_nome_antigo_e_nome_inventado(cliente: Cliente) -> None:
    acesso = {"token": TOKENS["ia"]}
    for nome in ("buscar_pessoa", f"ler_{CNJ}"):
        rpc(cliente, acesso, "tools/call", name=nome, arguments={})
    u = _uso(cliente)
    antigo, inventado = _item(u, "buscar_pessoa"), _item(u, uso.OUTRA)
    assert antigo and inventado and antigo["erros"] == inventado["erros"] == 1
    assert CNJ not in json.dumps(u)


def test_o_mcp_mostra_o_uso_sem_endereco_de_ninguem(cliente: Cliente) -> None:
    acesso = {"token": TOKENS["ia"]}
    chamar(cliente, acesso, "o_que_mudou")
    texto = chamar(cliente, acesso, "ver_operacao", visao="uso", dias=7)
    assert "o_que_mudou" in texto and '"dias": 7' in texto and "testclient" not in texto


def test_falha_ao_gravar_nao_perde_a_conta(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    cliente.get("/v1/entidades", "ia")

    def cheio(*_: Any, **__: Any) -> Any:
        raise OSError("disco cheio")

    with monkeypatch.context() as m:
        m.setattr(cliente.servicos.db, "escrita", cheio)
        with pytest.raises(OSError):
            _gravar(cliente)
        cliente.get("/v1/entidades", "ia")
    _gravar(cliente)
    assert (_item(_uso(cliente), "GET /v1/entidades") or {})["n"] == 2


def test_janela_e_prazo(cliente: Cliente) -> None:
    dias = cliente.servicos.settings.retencao_eventos_dias

    async def semear() -> None:
        async with cliente.servicos.db.escrita() as conn:
            for n, dia in enumerate((uso.desde(1), uso.desde(31), uso.desde(dias + 1))):
                base = {"dia": dia, "token": "token:x", "canal": "api", "quem": "robo"}
                await conn.execute(insert(usos).values(**base, nome=f"GET /v1/{n}", n=1, erros=0))

    asyncio.run(semear())
    u = _uso(cliente)
    assert [_item(u, f"GET /v1/{n}") is not None for n in range(3)] == [True, False, False]
    assert u["contando_desde"] == uso.desde(dias + 1)
    assert _item(_uso(cliente, dias=31), "GET /v1/1")
    asyncio.run(descartar_corpos(cliente.servicos.db, time.time()))
    assert _uso(cliente)["contando_desde"] == uso.desde(31)
