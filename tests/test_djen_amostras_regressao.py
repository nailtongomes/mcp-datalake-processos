"""Regressão das amostras DJEN anonimizadas (Issue #67).

Datas, órgão, partes, indicadores restritos ao dispositivo e limpeza do texto (D-123, D-124).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from datalake.chaves import problema_cnj

from .conftest import FIXTURES, Cliente
from .test_coletores import _modulo

PASTA = FIXTURES / "djen_publicacao_json"
CASOS = (
    "caso_multi_orgao_datas_acordo",
    "caso_falso_positivo_citacao_outro_caso",
    "caso_html_longo_liminar_final",
)
INDICADORES_DE_FASE = (
    "desfecho",
    "liminar",
    "transito_em_julgado",
    "arquivamento",
)


def _caso(nome: str) -> dict[str, Any]:
    dados: dict[str, Any] = json.loads((PASTA / f"{nome}.json").read_text(encoding="utf-8"))
    return dados


def _cnj(caso: dict[str, Any]) -> str:
    numero = str(caso["items"][0]["numeroprocessocommascara"])
    assert problema_cnj(numero) is None
    return numero


def _publicar(cliente: Cliente, caso: dict[str, Any]) -> dict[str, Any]:
    cnj = _cnj(caso)
    cliente.enviar(f"djen:{cnj}:publicacao", caso, motor="djen")
    assert cliente.processar() == 1
    nota = cliente.get(f"/v1/entidades/{cnj}", "ia").json()
    assert nota["tipos"] == ["publicacao"]
    return nota  # type: ignore[no-any-return]


@pytest.mark.parametrize("nome", CASOS)
def test_amostra_e_envelope_djen(nome: str) -> None:
    caso = _caso(nome)
    assert caso["status"] == "success"
    assert caso["count"] == len(caso["items"]) >= 1
    assert all("siglaTribunal" in i and "numeroprocessocommascara" in i for i in caso["items"])
    _cnj(caso)


@pytest.mark.parametrize("nome", CASOS)
def test_pipeline_parseia_amostra_sem_erro(cliente: Cliente, nome: str) -> None:
    caso = _caso(nome)
    nota = _publicar(cliente, caso)
    pubs = nota["consolidado"]["listas"]["publicacoes"]
    assert pubs
    assert all(p.get("texto") for p in pubs)
    limpo = next(r for r in nota["registros"] if r["tipo"] == "publicacao")
    assert limpo["script"]["nome"] == "djen_publicacao_json"
    assert limpo["dados"]["numero_processo"] == _cnj(caso)


def test_multi_orgao_extrai_partes_advogados_e_orgao_por_item(cliente: Cliente) -> None:
    """O parser lê os 4 itens; a coleção junta pelo hash do texto (Issue #67)."""
    caso = _caso("caso_multi_orgao_datas_acordo")
    esperado = json.loads(
        (PASTA / "caso_multi_orgao_datas_acordo.esperado.json").read_text(encoding="utf-8")
    )
    assert len(esperado["publicacoes"]) == 4
    assert [p["orgao"] for p in esperado["publicacoes"]] == [
        "1ª Vara Cível da Comarca de Natal",
        "1ª Vara Cível da Comarca de Natal",
        "3ª Vara Cível da Comarca de Natal",
        "3ª Vara Cível da Comarca de Natal",
    ]
    nota = _publicar(cliente, caso)
    pubs = nota["consolidado"]["listas"]["publicacoes"]
    assert {p["orgao"] for p in pubs} == {
        "1ª Vara Cível da Comarca de Natal",
        "3ª Vara Cível da Comarca de Natal",
    }
    intimacao = next(p for p in pubs if p["data_disponibilizacao"] in {"2024-03-26", "2025-08-26"})
    assert set(intimacao["destinatarios"]) >= {"ZENTRA SERVICOS LTDA", "BETA COMERCIO EIRELI"}
    oabs = {a["oab"] for p in pubs for a in p["advogados"]}
    assert oabs >= {"RN99101", "RN99202"}
    sentenca = next(p for p in pubs if p["tipo_documento"] == "Sentença")
    assert "homologo o pacto celebrado" in sentenca["texto"]
    assert "arquivem-se os autos" in sentenca["texto"]


def test_falso_positivo_parseia_despacho_e_ementa_citada(cliente: Cliente) -> None:
    """O texto cita outro CNJ; o dispositivo deste feito só pede especificação de provas."""
    caso = _caso("caso_falso_positivo_citacao_outro_caso")
    nota = _publicar(cliente, caso)
    texto = nota["consolidado"]["listas"]["publicacoes"][0]["texto"]
    assert "1009999-82.2022.8.26.0100" in texto
    assert "LIMINAR DEFERIDA" in texto
    assert "HOMOLOGO O ACORDO" in texto
    assert "especifiquem as partes" in texto
    assert caso["items"][0]["tipoDocumento"] == "Despacho"


def test_html_longo_remove_tags_e_preserva_dispositivo(cliente: Cliente) -> None:
    caso = _caso("caso_html_longo_liminar_final")
    bruto = caso["items"][0]["texto"]
    assert len(bruto) > 50_000
    assert "<style>" in bruto and "<script>" in bruto
    nota = _publicar(cliente, caso)
    texto = nota["consolidado"]["listas"]["publicacoes"][0]["texto"]
    assert "<" not in texto
    assert "DEFIRO A TUTELA PROVISÓRIA DE URGÊNCIA" in texto
    assert texto.rstrip().endswith("Cite-se a parte ré para audiência de conciliação.")


def test_coletor_agrupa_amostra_multi_orgao_por_processo() -> None:
    caso = _caso("caso_multi_orgao_datas_acordo")
    lote = _modulo("djen").por_processo(caso["items"])
    assert len(lote) == 1
    item = lote[0]
    assert item["fonte"] == "djen" and item["tipo"] == "publicacao" and item["motor"] == "djen"
    assert item["entidade"] == _cnj(caso)
    assert item["conteudo"]["count"] == 4


def test_mesmo_texto_em_datas_diferentes_permanece_no_historico(cliente: Cliente) -> None:
    nota = _publicar(cliente, _caso("caso_multi_orgao_datas_acordo"))
    pubs = nota["consolidado"]["listas"]["publicacoes"]
    datas = [p["data_disponibilizacao"] for p in pubs]
    assert datas == ["2024-03-26", "2025-08-26", "2026-11-13"]
    ids = [p["id"] for p in pubs]
    assert len(ids) == len(set(ids)) == 3


def test_orgao_julgador_mais_recente_com_rastro_da_vara_anterior(cliente: Cliente) -> None:
    nota = _publicar(cliente, _caso("caso_multi_orgao_datas_acordo"))
    campos = nota["consolidado"]["campos"]
    assert campos["orgao_julgador"]["valor"] == "3ª Vara Cível da Comarca de Natal"
    alternativas = campos["orgao_julgador"].get("alternativas") or []
    assert any("1ª Vara" in str(a.get("valor", a)) for a in alternativas) or campos[
        "orgao_julgador"
    ].get("conflito")


def test_partes_saem_dos_destinatarios_quando_nao_ha_capa(cliente: Cliente) -> None:
    nota = _publicar(cliente, _caso("caso_multi_orgao_datas_acordo"))
    nomes = {p["nome"] for p in nota["consolidado"]["listas"]["partes"]}
    assert nomes >= {"ZENTRA SERVICOS LTDA", "BETA COMERCIO EIRELI"}


def test_sentenca_de_acordo_marca_desfecho_acordo(cliente: Cliente) -> None:
    nota = _publicar(cliente, _caso("caso_multi_orgao_datas_acordo"))
    desfecho = nota["consolidado"]["indicadores"]["desfecho"]
    assert desfecho["valor"] == "acordo"
    assert desfecho["lista"] == "publicacoes"


def test_citacao_de_outro_caso_nao_marca_fase_deste_feito(cliente: Cliente) -> None:
    """Falso positivo: a ementa citada não é o dispositivo deste despacho."""
    nota = _publicar(cliente, _caso("caso_falso_positivo_citacao_outro_caso"))
    indicadores = nota["consolidado"]["indicadores"]
    presentes = [nome for nome in INDICADORES_DE_FASE if nome in indicadores]
    assert presentes == []


def test_tutela_no_dispositivo_final_marca_liminar(cliente: Cliente) -> None:
    nota = _publicar(cliente, _caso("caso_html_longo_liminar_final"))
    liminar = nota["consolidado"]["indicadores"]["liminar"]
    assert liminar["valor"] == "deferida"
    assert liminar["lista"] == "publicacoes"


def test_html_longo_limpa_css_js_e_recorta_miolo(cliente: Cliente) -> None:
    nota = _publicar(cliente, _caso("caso_html_longo_liminar_final"))
    texto = nota["consolidado"]["listas"]["publicacoes"][0]["texto"]
    assert "font-family" not in texto
    assert "console.log" not in texto
    assert "DEFIRO A TUTELA PROVISÓRIA DE URGÊNCIA" in texto
    assert len(texto) <= 50_000
    assert "TRUNC" in texto.upper() or "…" in texto or "[...]" in texto


@pytest.mark.parametrize("nome", [*CASOS, "caso_varias_publicacoes"])
def test_a_mesma_publicacao_por_dois_caminhos_e_uma_so(cliente: Cliente, nome: str) -> None:
    """A captura do processo e a das publicações passam por parsers diferentes: o mesmo ato tem
    de sair igual nos dois, senão a ficha o mostra em dobro (0.15.0)."""
    pasta = PASTA if nome in CASOS else FIXTURES / "djen_captura_json"
    caso = json.loads((pasta / f"{nome}.json").read_text(encoding="utf-8"))
    cnj = _cnj(caso)

    def publicacoes(tipo: str) -> dict[str, str]:
        cliente.enviar(f"djen:{cnj}:{tipo}", caso, motor="djen")
        cliente.processar()
        ficha = cliente.get(f"/v1/entidades/{cnj}").json()["consolidado"]
        assert ficha["campos"]["orgao_julgador"]
        lista = ficha["listas"]["publicacoes"]
        assert len({p["id"] for p in lista}) == len(lista)
        return {p["id"]: p["texto"] for p in lista}

    pela_captura = publicacoes("captura")
    assert pela_captura and publicacoes("publicacao") == pela_captura
