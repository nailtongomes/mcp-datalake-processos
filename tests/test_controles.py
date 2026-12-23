"""O processo de controle de cada fonte (D-172): ele ainda sai como sempre?"""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from datalake import controles
from datalake.schema import pedidos

from . import carteira_sintetica as base
from .conftest import Cliente, cabecalho
from .test_mcp import _ferramenta

ROTA = "/v1/controles"
HORAS = [f"2026-01-{d:02d}T10:00" for d in range(1, 13)]
CAPA = {
    "campos": {"classe": "Procedimento Comum Cível", "valor_causa": 1000.0},
    "partes": ["Ana Teste", "Banco Teste S.A."],
}


@pytest.mark.parametrize(
    ("capa", "horas", "frases"),
    [
        ({}, HORAS, []),
        ({}, [*HORAS, "2026-02-01T09:00"], []),  # andamento novo não é diferença
        ({}, [*HORAS[1:], "2026-02-01T09:00"], []),  # só mostra os últimos
        ({"campos": {"classe": "PROCEDIMENTO COMUM CIVEL", "valor_causa": 1000}}, HORAS, []),
        ({"partes": [*CAPA["partes"], "União"]}, HORAS, []),
        (
            {"campos": {"classe": "Procedimento Comum Cível"}},
            HORAS,
            ["valor causa sumiu (era 1000.0)"],
        ),
        (
            {"campos": {"classe": "Monitória", "valor_causa": 1000}},
            HORAS,
            ["classe mudou de Procedimento Comum Cível para Monitória"],
        ),
        ({"partes": ["Ana Teste"]}, HORAS, ["1 de 2 partes sumiram"]),
        ({}, HORAS[:5], ["traz andamentos de 5 horários; eram 12"]),
        (
            {},
            [h.replace("T10", "T13") for h in HORAS],
            ["os andamentos mudaram de data ou hora"],
        ),
    ],
)
def test_so_o_que_piorou_e_diferenca(
    capa: dict[str, Any], horas: list[str], frases: list[str]
) -> None:
    visto = {"capa": {**CAPA, **capa}, "movimentacao": {"horas": horas}}
    assert controles.comparar({"capa": CAPA, "movimentacao": {"horas": HORAS}}, visto) == frases
    assert controles.comparar({}, visto) == []  # ainda sem o que comparar


# --- No serviço -------------------------------------------------------------------------------


def _capa(n: str, **mais: Any) -> dict[str, Any]:
    return {
        "numero": n,
        "classe": "Procedimento Comum Cível",
        "orgao_julgador": "3ª Vara Cível",
        "valor_causa": 1000.0,
        "partes": [
            {"polo": "ativo", "nome": "Ana Teste"},
            {"polo": "passivo", "nome": "Banco Teste S.A."},
        ],
        **mais,
    }


def _movs(quantos: int, novos: int = 0) -> dict[str, Any]:
    inicio = date.today() - timedelta(days=200)
    return {
        "movimentos": [
            {
                "id": f"m{i}",
                "data_hora": f"{(inicio + timedelta(days=i)).isoformat()}T10:00:00",
                "descricao": f"Ato {i}",
            }
            for i in range(quantos + novos)
        ]
    }


def _gravar(cliente: Cliente, n: str, capa: dict[str, Any], movs: dict[str, Any]) -> None:
    base.gravar(cliente, [("pje", n, "capa", capa), ("pje", n, "movimentacao", movs)])


def _put(cliente: Cliente, papel: str, json: dict[str, Any]) -> Any:
    return cliente.http.put(ROTA, headers=cabecalho(papel), json=json)


def _tirar(cliente: Cliente, papel: str) -> Any:
    return cliente.http.delete(f"{ROTA}/pje", headers=cabecalho(papel))


def _varrer(cliente: Cliente, agora: float | None = None) -> int:
    async def rodar() -> int:
        return await controles.varrer(cliente.servicos.db, cliente.servicos.biblioteca, agora=agora)

    return cliente.http.portal.call(rodar)  # type: ignore[union-attr]


def _fechar_pedidos(cliente: Cliente) -> None:
    async def rodar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(update(pedidos).values(estado="expirado"))

    cliente.http.portal.call(rodar)  # type: ignore[union-attr]


def _um(cliente: Cliente) -> dict[str, Any]:
    [item] = cliente.get(ROTA, "ia").json()["itens"]
    return item  # type: ignore[no-any-return]


def _na_fila(cliente: Cliente) -> list[str]:
    itens = cliente.get("/v1/curadoria/hoje", "curador").json()["itens"]
    return [e for i in itens if i["tipo"] == "controles" for e in i["exemplos"]]


@pytest.fixture
def um_dia_por_captura(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nos testes as capturas chegam em seguida; aqui cada uma vale como a do dia seguinte."""
    monkeypatch.setattr(controles, "MESMA_CAPTURA", 0)


@pytest.mark.usefixtures("um_dia_por_captura")
def test_do_controle_ao_aviso_no_mesmo_dia(cliente: Cliente) -> None:
    n = base.numero(801)
    texto = _ferramenta(cliente, "ia", "manter_atualizado", controle="pje", numero=n, aplicar=True)
    assert "esperando" in texto and "todo dia" in texto
    # Já pediu, à própria fonte, e não pede duas vezes no mesmo dia.
    feitos = cliente.get(f"/v1/pedidos?entidade={n}", "ia").json()["pedidos"]
    assert {(p["peca"], p["sistema"]) for p in feitos} == {("capa", "pje"), ("movimentos", "pje")}
    assert _varrer(cliente) == 0
    assert (_um(cliente)["situacao"], _na_fila(cliente)) == ("esperando", [])

    _gravar(cliente, n, _capa(n), _movs(12))
    assert _um(cliente)["situacao"] == "ok"
    assert _um(cliente)["esperado"] == {
        "campos": ["classe", "orgao_julgador", "valor_causa"],
        "partes": 2,
        "horarios_de_andamento": 12,
    }
    _fechar_pedidos(cliente)
    assert _varrer(cliente, time.time() + 3_600) == 0
    assert _varrer(cliente, time.time() + 86_400) == 2

    # Andamento novo é normal, e o esperado cresce junto.
    _gravar(cliente, n, _capa(n), _movs(12, novos=8))
    assert _um(cliente)["situacao"] == "ok"
    assert _um(cliente)["esperado"]["horarios_de_andamento"] == 20

    # A página mudou: a capa veio sem o valor e sem uma das partes.
    torta = _capa(n, partes=[{"polo": "ativo", "nome": "Ana Teste"}])
    del torta["valor_causa"]
    _gravar(cliente, n, torta, _movs(12))
    item = _um(cliente)
    problemas = [
        "valor causa sumiu (era 1000.0)",
        "1 de 2 partes sumiram",
        "traz andamentos de 12 horários; eram 20",
    ]
    assert (item["situacao"], item["problemas"]) == ("diferente", problemas)
    assert _na_fila(cliente) == ["pje: " + "; ".join(problemas)]
    assert "sumiu" in _ferramenta(cliente, "ia", "ver_operacao", visao="controles")
    # A ficha não perdeu nada: só o controle enxerga o que a captura deixou de trazer.
    assert base.ficha(cliente, n)["consolidado"]["campos"]["valor_causa"]["valor"] == 1000.0

    # Mudou mesmo no tribunal: só o curador aceita como certo.
    assert _put(cliente, "ia", json={"fonte": "pje"}).status_code == 403
    assert _put(cliente, "curador", json={"fonte": "pje"}).json()["situacao"] == "ok"
    assert _na_fila(cliente) == []

    assert _tirar(cliente, "ia").status_code == 403
    assert _tirar(cliente, "curador").json()["numero"] == n
    assert _tirar(cliente, "curador").status_code == 404
    assert cliente.get(ROTA, "ia").json()["itens"] == []


def test_paginas_do_mesmo_processo_contam_juntas(cliente: Cliente) -> None:
    n = base.numero(805)
    assert _put(cliente, "ia", json={"fonte": "pje", "numero": n}).status_code == 200
    todos = _movs(30)["movimentos"]
    for i in (0, 10, 20):
        pagina = {"movimentos": todos[i : i + 10]}
        base.gravar(cliente, [("pje", n, "movimentacao", pagina)])
    item = _um(cliente)
    assert (item["situacao"], item["esperado"]["horarios_de_andamento"]) == ("ok", 30)


@pytest.mark.usefixtures("um_dia_por_captura")
def test_captura_que_ninguem_leu_e_captura_que_nao_veio(cliente: Cliente) -> None:
    n = base.numero(802)
    assert _put(cliente, "ia", json={"fonte": "pje", "numero": n}).status_code == 200
    _gravar(cliente, n, _capa(n), _movs(12))

    async def daqui_a(dias: float) -> dict[str, Any]:
        async with cliente.servicos.db.leitura() as conn:
            [item] = await controles.avaliar(conn, time.time() + dias * 86_400)
            return item

    def em(dias: float) -> dict[str, Any]:
        return cliente.http.portal.call(daqui_a, dias)  # type: ignore[union-attr,no-any-return]

    assert em(1)["situacao"] == "ok"
    assert em(3)["problemas"] == ["sem captura há 3 dia(s)"]
    # A mesma página, sem mudança, também é captura.
    _gravar(cliente, n, _capa(n), _movs(12))
    assert _um(cliente)["situacao"] == "ok"

    cliente.enviar(f"pje:{n}:capa", "<html><body><h1>Portal novo</h1></body></html>")
    cliente.processar()
    item = _um(cliente)
    assert item["situacao"] == "nao_lida" and "nenhum parser entendeu" in item["problemas"][0]


def test_um_processo_por_fonte(cliente: Cliente) -> None:
    n, outro = base.numero(803), base.numero(804)
    assert _put(cliente, "ia", json={"fonte": "pje", "numero": n}).status_code == 200
    r = _put(cliente, "ia", json={"fonte": "eproc", "numero": n})
    assert r.status_code == 422 and "já é o controle de pje" in r.text
    assert _put(cliente, "ia", json={"fonte": "eproc", "numero": outro}).status_code == 200
    assert _put(cliente, "ia", json={"fonte": "djen"}).status_code == 422
    assert _put(cliente, "ia", json={"fonte": "djen", "numero": "123"}).status_code == 422
    r = _put(cliente, "curador", json={"fonte": "pje"})
    assert r.status_code == 422 and "ainda não foi capturado" in r.text
    assert _put(cliente, "leitor_a", json={"fonte": "djen", "numero": n}).status_code == 403
    assert cliente.get(ROTA, "leitor_a").status_code == 403
    ensaio = _ferramenta(cliente, "ia", "manter_atualizado", controle="pje", numero=n)
    assert "aplicar=true" in ensaio and "Nada foi gravado" in ensaio
