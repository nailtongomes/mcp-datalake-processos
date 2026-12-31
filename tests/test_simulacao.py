"""A carteira sintética, com a forma das amostras reais, passando pelo serviço inteiro."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, event

from .carteira_sintetica import carteira, ficha, gravar, numero
from .conftest import Cliente


@pytest.fixture
def base(cliente: Cliente) -> dict[str, str]:
    processos = carteira(4)
    gravar(cliente, [i for itens in processos.values() for i in itens])
    return dict(zip(("execucao", "gratuidade", "juizado", "diario"), processos, strict=True))


def test_a_mesma_vara_escrita_de_tres_jeitos_nao_e_conflito(
    cliente: Cliente, base: dict[str, str]
) -> None:
    c = ficha(cliente, base["execucao"])["consolidado"]
    assert c["conflitos"] == []
    assert set(c["campos"]["orgao_julgador"]["fontes"]) == {"jusbr", "pdpj"}
    assert len(c["listas"]["movimentos"]) == 101 and len(c["listas"]["documentos"]) == 235


def test_vale_a_ultima_decisao_sobre_a_gratuidade(cliente: Cliente, base: dict[str, str]) -> None:
    c = ficha(cliente, base["gratuidade"])["consolidado"]
    campo = c["campos"]["justica_gratuita"]
    assert campo["valor"] is True and campo["criterio"] == "decisão"
    assert campo["decisao"] == "concedida" and campo["data"].startswith("2024-09-28")
    assert "anote-se" in campo["evidencia"]
    # A fonte que dizia o contrário continua à vista, sem virar conflito.
    assert campo["alternativas"][0]["fontes"] == ["pdpj"] and c["conflitos"] == []
    md = cliente.get(f"/v1/entidades/{base['gratuidade']}?formato=md").text
    assert "decisão de 2024-09-28: concedida" in md


def test_marca_da_capa_sem_decisao_no_juizado_e_a_dispensa_de_custas(
    cliente: Cliente, base: dict[str, str]
) -> None:
    c = ficha(cliente, base["juizado"])["consolidado"]
    campo = c["campos"]["justica_gratuita"]
    assert campo["valor"] is True and campo["decisao"].startswith("dispensada: no 1º grau")
    assert "gratuidade" not in c["indicadores"]


def test_gratuidade_negada_ao_reu_nao_e_a_do_processo(
    cliente: Cliente, base: dict[str, str]
) -> None:
    c = ficha(cliente, base["diario"])["consolidado"]
    assert "justica_gratuita" not in c["campos"] and "gratuidade" not in c["indicadores"]


def test_em_dia_so_com_capa_e_andamentos(cliente: Cliente, base: dict[str, str]) -> None:
    situacao = {nome: ficha(cliente, cnj)["confianca"] for nome, cnj in base.items()}
    assert {n: s["situacao"] for n, s in situacao.items()} == {
        "execucao": "em_dia",
        "gratuidade": "em_dia",
        "juizado": "em_dia",
        "diario": "recapturar",
    }
    assert situacao["diario"]["parcial"] is True
    assert "faltam a capa e os andamentos" in situacao["diario"]["motivos"][0]
    r = cliente.post(
        "/v1/entidades:frescor", "ia", json={"entidades": list(base.values()), "dias": 30}
    ).json()
    estados = {i["entidade"]: i["estado"] for i in r["itens"]}
    assert estados[base["diario"]] == "incompleta" and estados[base["execucao"]] == "fresca"


def test_processo_que_mudou_de_vara_nao_e_conflito(cliente: Cliente, base: dict[str, str]) -> None:
    c = ficha(cliente, base["diario"])["consolidado"]
    orgao = c["campos"]["orgao_julgador"]
    assert orgao["valor"].startswith("3ª Vara") and not orgao["conflito"]
    assert orgao["alternativas"][0]["valor"].startswith("1ª Vara")


def test_redistribuicao_explica_a_vara_antiga_na_outra_fonte(cliente: Cliente) -> None:
    cnj = numero(77)
    capa = {"numero": cnj, "tribunal": "TJRJ", "classe": "Execução"}
    velha, nova = "2ª Vara Cível de Serra", "5ª Vara Cível de Serra"
    gravar(cliente, [("pje", cnj, "capa", {**capa, "orgao_julgador": velha})], "2024-01-05T12:00Z")
    gravar(cliente, [("eproc", cnj, "capa", {**capa, "orgao_julgador": nova})], "2024-06-05T12:00Z")
    assert [x["campo"] for x in ficha(cliente, cnj)["consolidado"]["conflitos"]] == [
        "orgao_julgador"
    ]
    mudou = {
        "id": "r1",
        "data_hora": "2024-03-01T10:00:00",
        "descricao": "Redistribuído por sorteio em razão de incompetência",
    }
    gravar(cliente, [("pje", cnj, "movimentacao", {"movimentos": [mudou]})])
    c = ficha(cliente, cnj)["consolidado"]
    assert c["conflitos"] == [] and c["campos"]["orgao_julgador"]["valor"] == nova
    assert c["marcos"][0]["marco"] == "redistribuição"


def test_carteira_responde_sem_abrir_cada_ficha(cliente: Cliente) -> None:
    """Resumo, fila da IA e lista leem em bloco: contar as consultas diz isso melhor que o relógio,
    e com menos processos. O tempo com muitos fica no estresse e em provas.py."""
    processos = carteira(60)
    gravar(cliente, [i for itens in processos.values() for i in itens])
    consultas: list[str] = []
    ouvinte = ("before_cursor_execute", lambda *a: consultas.append(a[2]))
    event.listen(Engine, *ouvinte)
    try:
        dia = cliente.get("/v1/eventos/resumo").json()
        fila = cliente.get("/v1/classificacoes/pendentes?limite=50", "ia").json()
        lista = cliente.get("/v1/entidades?limite=60").json()
    finally:
        event.remove(Engine, *ouvinte)
    assert consultas and len(consultas) < 20, len(consultas)
    assert len(lista["itens"]) == 60
    assert dia["total"] == 60 and dia["grupos"][0]["grupo"] == "processos_novos"
    assert len(dia["grupos"][0]["itens"]) == 20
    assert len(fila["itens"]) == 50 and fila["proximo"]
    conflitos = cliente.get("/v1/conflitos").json()
    assert conflitos["processos_com_conflito"] == 0, conflitos["itens"][:3]
