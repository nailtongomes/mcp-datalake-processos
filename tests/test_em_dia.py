"""Por quanto tempo a captura vale (D-291) e quem recapturar primeiro (D-292)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, update

from datalake import acompanhar
from datalake.leitura import arquivado
from datalake.schema import entidades, etiquetas

from .conftest import Cliente, cabecalho
from .test_agentes import _executar
from .test_autonomia import _cnj
from .test_descoberta import _capa
from .test_mcp import _ferramenta

DIA = 86_400
LOTE = "/v1/pedidos:lote"
BAIXA = "Arquivado Definitivamente"


def _ficha(c: Cliente, numero: str, ha: int, *andamentos: tuple[str, str], **extra: Any) -> None:
    movs = [{"dataHora": f"{d}T10:00:00", "descricao": t} for d, t in andamentos]
    visto = (datetime.now(UTC) - timedelta(days=ha)).isoformat()
    corpo = {**_capa(numero), "movimentos": movs or _capa(numero)["movimentos"], **extra}
    c.enviar(f"jusbr:{numero}:captura", corpo, capturado_em=visto)


def _atualidade(c: Cliente) -> dict[str, int]:
    async def contar() -> dict[str, int]:
        async with c.servicos.db.leitura() as conn:
            return await acompanhar.em_dia(conn, time.time())

    r: dict[str, int] = c.http.portal.call(contar)  # type: ignore[union-attr]
    return r


@pytest.mark.parametrize(
    ("andamentos", "ha", "situacao"),
    [
        ((("2024-05-01", BAIXA),), 60, "em_dia"),
        ((("2024-05-01", BAIXA),), 200, "recapturar"),
        ((("2024-05-01", BAIXA), ("2024-06-01", "Processo Desarquivado")), 60, "recapturar"),
        ((("2024-05-01", "Arquivado Provisoriamente"),), 60, "recapturar"),
        ((("2024-05-01", "Conclusos para despacho"),), 60, "recapturar"),
    ],
)
def test_arquivado_em_definitivo_vale_por_180_dias(
    cliente: Cliente, andamentos: tuple[tuple[str, str], ...], ha: int, situacao: str
) -> None:
    n = _cnj(1)
    _ficha(cliente, n, ha, *andamentos)
    cliente.processar()
    em_dia = situacao == "em_dia"
    ficha = cliente.get(f"/v1/entidades/{n}").json()["confianca"]
    [na_lista] = cliente.get("/v1/entidades").json()["itens"]
    assert ficha["situacao"] == situacao, ficha
    assert na_lista.get("confianca", ficha)["situacao"] == situacao
    r = cliente.post("/v1/entidades:frescor", json={"entidades": [n]}).json()
    assert r["itens"][0]["estado"] == ("fresca" if em_dia else "velha")
    # A telemetria só cobra o que alguém mandou acompanhar (D-354), e pelo mesmo prazo.
    assert _atualidade(cliente) == {"total": 0, "em_dia": 0}
    marcar = {"entidades": [n], "etiquetas": ["projeto_mensal"]}
    cliente.post("/v1/etiquetas", json=marcar).raise_for_status()
    regra = {"etiqueta": "projeto_mensal", "dias": 30, "pecas": ["dados"]}
    cliente.http.put(
        "/v1/acompanhamentos", headers=cabecalho("curador"), json=regra
    ).raise_for_status()
    assert _atualidade(cliente) == {"total": 1, "em_dia": int(em_dia)}
    # Quem diz o prazo recebe o prazo que disse.
    r = cliente.post("/v1/entidades:frescor", json={"entidades": [n], "dias": 30}).json()
    assert r["itens"][0]["estado"] == "velha"


def test_a_baixa_no_tribunal_nao_arquiva_o_processo() -> None:
    assert arquivado({"fase": {"valor": "Arquivado"}, "arquivamento": {"valor": "definitivo"}})
    assert not arquivado({"fase": {"valor": "Recursal"}, "arquivamento": {"valor": "definitivo"}})
    assert not arquivado({})


def test_pede_primeiro_o_que_mais_importa(cliente: Cliente) -> None:
    velho, novo, audiencia, baixado, recente, segredo = (_cnj(i) for i in range(1, 7))
    _ficha(cliente, velho, 60, ("2023-01-10", "Conclusos para despacho"))
    _ficha(cliente, novo, 60, ("2024-09-10", "Conclusos para despacho"))
    _ficha(cliente, audiencia, 60, ("2022-01-10", "Conclusos para despacho"))
    _ficha(cliente, baixado, 200, ("2024-10-10", BAIXA))
    _ficha(cliente, recente, 1, ("2024-10-10", "Conclusos para despacho"))
    _ficha(cliente, segredo, 60, ("2024-10-10", "Conclusos para despacho"))
    cliente.post("/v1/descobertas:lote", "robo", json={"itens": [{"numero": _cnj(7)}]})
    cliente.processar()
    e = entidades.c

    async def resumo(numero: str) -> dict[str, Any]:
        from sqlalchemy import select

        async with cliente.servicos.db.leitura() as conn:
            r: dict[str, Any] = await conn.scalar(select(e.resumo).where(e.entidade == numero))
            return r

    def mudar(numero: str, **campos: Any) -> None:
        atual = cliente.http.portal.call(resumo, numero)  # type: ignore[union-attr]
        for k, v in campos.items():
            atual[k] = {**atual[k], **v} if isinstance(v, dict) else v
        _executar(cliente, update(entidades).where(e.entidade == numero).values(resumo=atual))

    amanha = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%d")
    mudar(audiencia, audiencias=[{"data": amanha}])
    mudar(segredo, campos={"segredo_justica": True})

    async def achar(quantas: int) -> tuple[list[str], int]:
        async with cliente.servicos.db.leitura() as conn:
            return await acompanhar.velhas(conn, quantas)

    portal = cliente.http.portal
    assert portal is not None
    assert portal.call(achar, 10) == ([audiencia, novo, velho, baixado], 0)
    r = cliente.post(LOTE, "ia", json={"velhas": 2, "simular": True}).json()
    assert (r["criados"], r["restam"]) == (4, 2)
    assert "Restam 2" in _ferramenta(cliente, "ia", "pedir_capturas", velhas=2, aplicar=True)
    # O que já foi pedido sai da frente: o próximo clique traz os seguintes.
    assert portal.call(achar, 10) == ([velho, baixado], 0)
    assert cliente.post(LOTE, "ia", json={"velhas": 9}).json()["criados"] == 4
    r = cliente.post(LOTE, "ia", json={"velhas": 9}).json()
    assert (r["criados"], r["restam"]) == (0, 0)


def test_velhas_nao_se_mistura_e_nao_e_do_cliente(cliente: Cliente) -> None:
    corpo = {"velhas": 5, "pecas": ["capa"]}
    assert cliente.post(LOTE, "ia", json=corpo).status_code == 422
    assert cliente.post(LOTE, "leitor_a", json={"velhas": 5}).status_code == 403


def test_manter_atualizado_espera_mais_pelo_arquivado(cliente: Cliente) -> None:
    vivo, baixado = _cnj(1), _cnj(2)
    _ficha(cliente, vivo, 60, ("2024-09-10", "Conclusos para despacho"))
    _ficha(cliente, baixado, 60, ("2024-10-10", BAIXA))
    cliente.processar()
    linhas = [
        {"entidade": n, "etiqueta": "cliente_x", "autor": "t", "criado_em": 1.0}
        for n in (vivo, baixado)
    ]
    _executar(cliente, insert(etiquetas).values(linhas))

    def regra(**alvo: str) -> dict[str, Any]:
        corpo = {**alvo, "dias": 30, "pecas": ["capa"]}
        r = cliente.http.put("/v1/acompanhamentos", headers=cabecalho("curador"), json=corpo)
        assert r.status_code == 200, r.text
        d: dict[str, Any] = r.json()
        return d

    d = regra(etiqueta="cliente_x")
    assert d["arquivados"] == 1

    def pedidos() -> set[str]:
        return {p["entidade"] for p in cliente.get("/v1/pedidos").json()["pedidos"]}

    assert pedidos() == {vivo}
    # Quem escolheu o processo sabe por que quer: vale o prazo que disse.
    regra(numero=baixado)
    assert pedidos() == {vivo, baixado}
