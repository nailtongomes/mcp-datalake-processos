"""Uma fonte veio cortada? Só dá para saber perto de outra (D-171)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.dialects import sqlite

from datalake import consultas
from datalake.conferencia import conferir, em_palavras
from datalake.consolidacao import Registro

from . import carteira_sintetica as base
from .conftest import Cliente
from .test_mcp import _ferramenta

DIA = 86_400
INICIO = date(2026, 1, 1)
AGORA = datetime(2026, 12, 20, tzinfo=UTC).timestamp()


def _lista(n: int, menos: range | set[int] = range(0), **mais: Any) -> list[dict[str, Any]]:
    """Um andamento a cada cinco dias, às 10:mm."""
    return [
        {
            "data_hora": f"{(INICIO + timedelta(days=5 * i)).isoformat()}T10:{i % 60:02d}:07",
            "descricao": f"Ato {i}",
            **mais,
        }
        for i in range(n)
        if i not in menos
    ]


def _fonte(nome: str, itens: list[dict[str, Any]], em: float = AGORA, tipo: str = "movimentacao"):  # type: ignore[no-untyped-def]
    return Registro(f"{nome}:x:{tipo}", nome, tipo, {"movimentos": itens}, em)


def _incompletas(*registros: Registro) -> list[tuple[str, str, int]]:
    r = conferir(list(registros))
    assert r is not None
    return [(i["fonte"], i["onde"], i["faltam"]) for i in r["incompletas"]]


@pytest.mark.parametrize(
    ("menos", "esperado"),
    [
        (range(0), []),
        (range(37, 40), [("pje", "no_fim", 3)]),
        (range(38, 40), []),  # dois a menos no fim: pode ter saído depois da captura
        (range(10, 20), [("pje", "no_meio", 10)]),
        (range(0, 8), [("pje", "no_comeco", 8)]),
        ({3, 9, 14, 20, 26, 33}, []),  # soltos: é o que esta fonte não mostra
    ],
)
def test_so_trecho_seguido_e_captura_cortada(
    menos: range | set[int], esperado: list[tuple[str, str, int]]
) -> None:
    assert _incompletas(_fonte("pdpj", _lista(40)), _fonte("pje", _lista(40, menos))) == esperado


def test_o_que_nao_da_para_comparar() -> None:
    assert conferir([_fonte("pje", _lista(40))]) is None
    assert conferir([_fonte("pje", _lista(40)), _fonte("djen", [], tipo="publicacao")]) is None
    # Texto diferente não importa; a que foi capturada antes não tinha como saber.
    antiga = datetime(2026, 1, 1, tzinfo=UTC).timestamp() + 5 * 30 * DIA
    velha = _fonte("pje", _lista(30, descricao="Outro nome"), em=antiga)
    assert _incompletas(_fonte("pdpj", _lista(40)), velha) == []


def test_o_recurso_nao_e_falta_de_quem_so_mostra_a_origem() -> None:
    recurso = [{**m, "grau": "G2"} for m in _lista(40, range(0, 30))]
    completa = _fonte("jusbr", [{**m, "grau": "G1"} for m in _lista(30)] + recurso)
    assert _incompletas(completa, _fonte("pje", _lista(30))) == []
    assert _incompletas(completa, _fonte("pje", _lista(30, grau="G1"))) == []
    # Quem mostra os dois graus e parou no meio do recurso veio cortada.
    parou = _fonte("pdpj", [{**m, "grau": "G1"} for m in _lista(30)] + recurso[:4])
    assert _incompletas(completa, parou) == [("pdpj", "no_fim", 6)]


def test_fuso_e_data_sem_hora_comparam_por_dia() -> None:
    def outro_fuso(m: dict[str, Any]) -> dict[str, Any]:
        return {**m, "data_hora": m["data_hora"].replace("T10", "T13")}

    assert (
        _incompletas(_fonte("a", _lista(40)), _fonte("b", [outro_fuso(m) for m in _lista(40)]))
        == []
    )
    so_dia = [{**m, "data_hora": m["data_hora"][:10]} for m in _lista(40, range(10, 20))]
    assert _incompletas(_fonte("a", _lista(40)), _fonte("b", so_dia)) == [("b", "no_meio", 10)]


def test_em_palavras() -> None:
    r = conferir([_fonte("pdpj", _lista(40)), _fonte("pje", _lista(40, range(30, 40)))])
    assert r is not None and r["andamentos"] == {"pdpj": 40, "pje": 30}
    assert em_palavras(r["incompletas"][0]) == (
        "pje não traz os mais novos: faltam andamentos de 10 horários que pdpj mostra "
        "(31/05/2026 a 15/07/2026)"
    )


# --- No serviço -------------------------------------------------------------------------------


def _movs(n: int, menos: range = range(0)) -> dict[str, Any]:
    hoje = date.today()
    return {
        "movimentos": [
            {
                "id": f"m{i}",
                "data_hora": f"{(hoje - timedelta(days=3 + 2 * i)).isoformat()}T10:{i % 60:02d}:00",
                "descricao": f"Ato {i}",
            }
            for i in range(n)
            if i not in menos
        ]
    }


def _plano(cliente: Cliente) -> str:
    """A fila do dia abre a cada visita: achar os cortados não pode ler a base inteira."""

    async def rodar() -> str:
        q = consultas.com_fonte_incompleta()
        sql = str(q.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))
        async with cliente.servicos.db.leitura() as conn:
            return str((await conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql)).all())

    return cliente.http.portal.call(rodar)  # type: ignore[union-attr]


def test_da_ficha_ao_pedido(cliente: Cliente) -> None:
    n, bom = base.numero(701), base.numero(702)
    base.gravar(
        cliente,
        [
            ("pje", n, "capa", {"numero": n, "classe": "Procedimento Comum Cível"}),
            ("pje", n, "movimentacao", _movs(30, range(0, 6))),
            ("pdpj", n, "movimentacao", _movs(30)),
            ("pje", bom, "movimentacao", _movs(20)),
            ("pdpj", bom, "movimentacao", _movs(20)),
        ],
    )
    r = cliente.get("/v1/qualidade/conferencia", "ia").json()
    assert (r["total"], r["fontes"]) == (1, {"pje": 1})
    [item] = r["itens"]
    assert (item["numero"], item["onde"], item["faltam"]) == (n, "no_fim", 6)
    assert cliente.get("/v1/qualidade/conferencia?fonte=pdpj", "ia").json()["total"] == 0
    assert "pje não traz" in _ferramenta(cliente, "ia", "ver_operacao", visao="conferencia")

    # A ficha continua completa, com o que as duas trouxeram, e avisa a equipe.
    nota = cliente.get(f"/v1/entidades/{n}", "ia").json()
    assert len(nota["consolidado"]["listas"]["movimentos"]) == 30
    assert nota["conferencia"]["incompletas"][0]["fonte"] == "pje"
    assert "vieram cortadas" in cliente.get(f"/v1/entidades/{n}?formato=md", "ia").text
    assert cliente.get("/v1/qualidade/conferencia", "leitor_a").status_code == 403
    assert "ix_entidades_incompletas" in _plano(cliente)

    def na_fila() -> dict[str, Any] | None:
        itens = cliente.get("/v1/curadoria/hoje", "curador").json()["itens"]
        return next((i for i in itens if i["tipo"] == "fontes_incompletas"), None)

    item = na_fila()
    assert item is not None and item["argumentos"] == {"incompletas": "pje"}
    # Do jeito que a fila manda, o pedido vai para a fonte que veio cortada.
    ensaio = _ferramenta(cliente, "ia", item["ferramenta"], **item["argumentos"])
    assert "aplicar=true" in ensaio
    _ferramenta(cliente, "ia", item["ferramenta"], **item["argumentos"], aplicar=True)
    pedidos = cliente.get(f"/v1/pedidos?entidade={n}", "ia").json()["pedidos"]
    assert {(p["peca"], p["sistema"]) for p in pedidos} == {("capa", "pje"), ("movimentos", "pje")}
    assert na_fila() is None  # já foi pedido
    ruim = {"incompletas": "pje", "pecas": ["capa"]}
    assert cliente.post("/v1/pedidos:lote", "ia", json=ruim).status_code == 422
    nada = cliente.post("/v1/pedidos:lote", "ia", json={"incompletas": "eproc"})
    assert nada.json()["criados"] == 0

    # Chegou inteira: o aviso some sozinho.
    base.gravar(cliente, [("pje", n, "movimentacao", _movs(30))])
    assert cliente.get("/v1/qualidade/conferencia", "ia").json()["total"] == 0
