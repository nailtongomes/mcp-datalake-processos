"""Escala (D-47): busca por CNJ e por índice de texto, filtros por subconsulta e contagem no SQL.

A contagem rápida tem de dar exatamente o mesmo que o caminho linha a linha."""

from __future__ import annotations

import json
from typing import Any

import pytest

from datalake.analises import Colunas, Filtro, contar, contar_sql, linhas

from .conftest import Cliente, fixture_texto

CNJ = "1000004-49.2025.8.19.0001"
CNJ_V2 = "1000003-33.2020.8.20.0001"
CNJ_CAPA = "0801234-56.2024.8.20.0001"
PDPJ = json.loads(fixture_texto("captura_jusbr_json/caso_pdpj.json"))
JUSBR = json.loads(fixture_texto("captura_jusbr_json/caso_jusbr_v2.json"))
HTML = fixture_texto("pje_capa_html/caso_basico.html")


@pytest.fixture
def base(cliente: Cliente) -> Cliente:
    cliente.enviar(f"n8n:{CNJ}:captura", PDPJ, etiquetas=["cliente_a"])
    cliente.enviar(f"n8n:{CNJ_V2}:captura", JUSBR, etiquetas=["cliente_a", "cliente_b"])
    cliente.enviar(f"tjrn-pje-1g:{CNJ_CAPA}:capa", HTML, etiquetas=["cliente_b"])
    cliente.processar()
    return cliente


def _buscar(cliente: Cliente, q: str) -> list[str]:
    r = cliente.get("/v1/entidades", "ia", params={"q": q})
    assert r.status_code == 200, r.text
    return sorted(e["entidade"] for e in r.json()["itens"])


def test_busca_por_cnj_inteiro_sem_mascara_e_comeco(base: Cliente) -> None:
    assert _buscar(base, CNJ) == [CNJ]
    assert _buscar(base, CNJ.replace("-", "").replace(".", "")) == [CNJ]
    assert _buscar(base, "1000004-49") == [CNJ]
    assert _buscar(base, "10000") == sorted([CNJ, CNJ_V2])
    assert _buscar(base, "9999999-99.2099") == []


def test_busca_por_palavras_sem_acento_e_prefixo(base: Cliente) -> None:
    assert "MARIA DE TESTE" in HTML  # autora da fixture (anonimizada)
    assert _buscar(base, "maria") == [CNJ_CAPA]
    assert _buscar(base, "mar tes") == [CNJ_CAPA]  # prefixo de cada palavra
    assert _buscar(base, "maria palavrainexistente") == []
    assert _buscar(base, "vara civel natal") == _buscar(base, "Vara Cível Natal") == [CNJ_CAPA]


def test_indice_de_texto_segue_a_reconsolidacao(base: Cliente) -> None:
    html = HTML.replace("MARIA DE TESTE", "JOANA NOVA DA SILVA")
    assert "JOANA" in html
    base.enviar(f"tjrn-pje-1g:{CNJ_CAPA}:capa", html)
    base.processar()
    assert _buscar(base, "joana nova") == [CNJ_CAPA]


def test_filtros_seletivos(base: Cliente) -> None:
    r = base.get("/v1/entidades", "ia", params={"novidades_desde": "1900-01-01"})
    assert {e["entidade"] for e in r.json()["itens"]} >= {CNJ, CNJ_V2}
    r = base.get("/v1/entidades", "ia", params={"conflitos": "true"})
    assert all(e["conflitos"] > 0 for e in r.json()["itens"])


@pytest.mark.parametrize(
    "por",
    [
        ["classe"],
        ["tribunal", "classe"],
        ["citacao"],
        ["contestacao"],
        ["qtd_partes"],
        ["ultimo_marco"],
    ],
)
@pytest.mark.parametrize("etiqueta", [None, "cliente_a", "cliente_b;!cliente_a"])
def test_contagem_no_sql_igual_a_linha_a_linha(
    base: Cliente, por: list[str], etiqueta: str | None
) -> None:
    bib = base.servicos.biblioteca
    filtro = Filtro(etiqueta=etiqueta)
    cols = Colunas(bib, list(dict.fromkeys([*por, "valor_causa"])), None)

    async def calcular() -> tuple[Any, Any]:
        rapido = await contar_sql(base.servicos.db, filtro, cols, por)
        itens = [x async for x in linhas(base.servicos.db, filtro, cols)]
        return rapido, contar(itens, por)

    rapido, lento = base.http.portal.call(calcular)  # type: ignore[union-attr]
    assert rapido is not None
    assert rapido == lento


def test_contagem_com_parte_ou_coluna_derivada_usa_o_caminho_linha_a_linha(base: Cliente) -> None:
    bib = base.servicos.biblioteca
    for por, parte in ((["classe"], "banco"), (["polo_ativo"], None), (["dias_parado"], None)):
        cols = Colunas(bib, [*por, "valor_causa"], parte)
        resultado = base.http.portal.call(contar_sql, base.servicos.db, Filtro(), cols, por)  # type: ignore[union-attr]
        assert resultado is None
    r = base.get("/v1/analises/contagem", "ia", params={"por": "polo_ativo"})
    assert r.status_code == 200 and r.json()["total"] == 3
