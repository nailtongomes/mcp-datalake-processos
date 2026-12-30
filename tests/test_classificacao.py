"""O classificador com IA, que roda fora, como mais uma fonte da ficha (D-152)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .carteira_sintetica import ficha, gratuidade_revista, gravar, numero, publicacoes
from .conftest import FIXTURES, Cliente
from .test_mcp import _ferramenta

CNJ = numero(600)
TEXTO = (
    "Os autos tramitam na 3ª Vara Cível de Serra. Faz a autora jus à benesse pretendida, que ora "
    "lhe reconheço. Valor da causa retificado para R$ 20.090,00. Isto posto, julgo procedente em "
    "parte o pedido."
)


def capa(orgao: str, **mais: Any) -> dict[str, Any]:
    return {"numero": CNJ, "tribunal": "TJSP", "classe": "Procedimento Comum Cível"} | {
        "orgao_julgador": orgao,
        **mais,
    }


def em_disputa(cliente: Cliente) -> None:
    gravar(
        cliente,
        [
            ("pje", CNJ, "capa", capa("1ª Vara Cível de Serra")),
            ("eproc", CNJ, "capa", capa("3ª Vara Cível de Serra")),
            ("djen", CNJ, "publicacao", {"publicacoes": publicacoes([("2024-05-01", TEXTO)], "")}),
        ],
    )


def ler(cliente: Cliente, aplicar: bool = True, papel: str = "ia", **item: Any) -> dict[str, Any]:
    fonte = item.pop("fonte", "classificador")
    extra = {k: item.pop(k) for k in ("substituir",) if k in item}
    corpo = {"itens": [{"numero": CNJ, **item}], "fonte": fonte, "aplicar": aplicar, **extra}
    r = cliente.post("/v1/classificacoes", papel, json=corpo)
    assert r.status_code == 200, r.text
    saida: dict[str, Any] = r.json()
    return saida


def situacao(r: dict[str, Any], campo: str) -> str:
    return next(p["situacao"] for p in r["itens"][0]["leitura"] if p["campo"] == campo)


VARA = {
    "campo": "orgao_julgador",
    "valor": "3ª Vara Cível de Serra",
    "trecho": "Os autos tramitam na 3ª Vara Cível de Serra",
    "confianca": "alta",
}


def test_ensaio_nao_grava(cliente: Cliente) -> None:
    em_disputa(cliente)
    r = ler(cliente, aplicar=False, campos=[VARA])
    assert r["gravado"] is False and situacao(r, "orgao_julgador") == "desempatou"
    assert len(ficha(cliente, CNJ)["consolidado"]["conflitos"]) == 1


def test_desempata_quando_o_trecho_confere(cliente: Cliente) -> None:
    em_disputa(cliente)
    ler(cliente, campos=[VARA])
    nota = ficha(cliente, CNJ)
    campo = nota["consolidado"]["campos"]["orgao_julgador"]
    assert campo["valor"] == VARA["valor"] and nota["consolidado"]["conflitos"] == []
    assert campo["fontes"] == ["eproc"]  # o dado é da fonte; a IA só escolheu
    assert campo["desempate"]["por"] == "classificador"
    assert "classificador" not in nota["fontes"]
    md = cliente.get(f"/v1/entidades/{CNJ}?formato=md").text
    assert "desempatado por IA (classificador" in md
    simples = cliente.get(f"/v1/entidades/{CNJ}?formato=simples").json()
    assert simples["lido_por_ia"] == ["orgao_julgador"] and simples["discordam"] == []


@pytest.mark.parametrize(
    "mudar",
    [
        {"trecho": "Os autos tramitam na Vara que inventei agora"},
        {"trecho": None},
        {"confianca": "media"},
        {"valor": "9ª Vara Cível de Serra"},
        # O trecho existe, mas não fala do valor.
        {"trecho": "Faz a autora jus à benesse pretendida"},
    ],
)
def test_sem_prova_vira_sugestao(cliente: Cliente, mudar: dict[str, Any]) -> None:
    em_disputa(cliente)
    r = ler(cliente, campos=[VARA | mudar])
    assert situacao(r, "orgao_julgador") == "sugestao"
    c = ficha(cliente, CNJ)["consolidado"]
    assert c["conflitos"][0]["sugestao_ia"]["valor"] == (VARA | mudar)["valor"]
    hoje = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert next(i for i in hoje if i["tipo"] == "sugestoes_ia")["total"] == 1


def test_dado_de_tribunal_nunca_e_trocado(cliente: Cliente) -> None:
    em_disputa(cliente)
    trecho = "Valor da causa retificado para R$ 20.090,00"
    gravar(cliente, [("pje", CNJ, "capa", capa("1ª Vara Cível de Serra", valor_causa=15940.0))])
    lido = {"campo": "valor_causa", "valor": 20090.0, "trecho": trecho, "confianca": "alta"}
    r = ler(cliente, campos=[lido])
    assert situacao(r, "valor_causa") == "sugestao"
    assert ficha(cliente, CNJ)["consolidado"]["campos"]["valor_causa"]["valor"] == 15940.0
    # O curador decide, e a sugestão sai da fila.
    url = f"/v1/entidades/{CNJ}/resolucoes"
    ok = cliente.post(url, json={"campo": "valor_causa", "valor": 20090.0, "motivo": "retificado"})
    assert ok.status_code == 200, ok.text
    c = ficha(cliente, CNJ)["consolidado"]
    assert c["campos"]["valor_causa"]["valor"] == 20090.0
    assert all(p["situacao"] != "sugestao" for p in c["classificacao"])


def test_completa_campo_vazio_e_a_fonte_vence_depois(cliente: Cliente) -> None:
    em_disputa(cliente)
    trecho = "Valor da causa retificado para R$ 20.090,00"
    lido = {"campo": "valor_causa", "valor": 20090.0, "trecho": trecho, "confianca": "media"}
    assert situacao(ler(cliente, campos=[lido]), "valor_causa") == "completou"
    campo = ficha(cliente, CNJ)["consolidado"]["campos"]["valor_causa"]
    assert campo["origem"] == "ia" and campo["confere"] is True
    gravar(cliente, [("pje", CNJ, "capa", capa("1ª Vara Cível de Serra", valor_causa=20090.0))])
    campo = ficha(cliente, CNJ)["consolidado"]["campos"]["valor_causa"]
    assert campo["fonte"] == "pje" and "origem" not in campo


def test_indicador_que_a_regra_nao_ve(cliente: Cliente) -> None:
    em_disputa(cliente)
    assert "gratuidade" not in ficha(cliente, CNJ)["consolidado"]["indicadores"]
    lido = {
        "indicador": "gratuidade",
        "valor": "concedida",
        "data": "2024-05-01",
        "trecho": "Faz a autora jus à benesse pretendida",
        "confianca": "alta",
    }
    r = ler(cliente, indicadores=[lido, {"indicador": "gratuidade_x", "valor": True}])
    assert situacao(r, "indicador:gratuidade") == "completou"
    assert situacao(r, "indicador:gratuidade_x") == "ignorada"
    c = ficha(cliente, CNJ)["consolidado"]
    assert c["indicadores"]["gratuidade"]["origem"] == "ia"
    assert c["campos"]["justica_gratuita"]["valor"] is True


def test_corrige_o_que_a_regra_leu_errado(cliente: Cliente) -> None:
    em_disputa(cliente)
    antes = ficha(cliente, CNJ)["consolidado"]["indicadores"]["desfecho"]
    assert antes["valor"] == "procedente em parte", antes
    lido = {
        "indicador": "desfecho",
        "valor": "procedente",
        "data": "2024-05-01",
        "trecho": "julgo procedente em parte o pedido",
        "confianca": "alta",
    }
    assert situacao(ler(cliente, indicadores=[lido]), "indicador:desfecho") == "corrigiu"
    depois = ficha(cliente, CNJ)["consolidado"]["indicadores"]["desfecho"]
    assert depois["valor"] == "procedente" and depois["antes"]["valor"] == antes["valor"]
    # O curador tem a última palavra.
    r = cliente.post(
        f"/v1/entidades/{CNJ}/resolucoes",
        json={"campo": "indicador:desfecho", "valor": antes["valor"], "motivo": "li a sentença"},
    )
    assert r.status_code == 200, r.text
    final = ficha(cliente, CNJ)["consolidado"]["indicadores"]["desfecho"]
    assert final["valor"] == antes["valor"] and final["resolvido_por"]


def test_o_que_nao_cabe_na_lista_nao_entra_na_ficha(cliente: Cliente) -> None:
    """“outro” diz que falta um tipo; quem o cria é a regra, com a definição (D-333)."""
    em_disputa(cliente)
    lido = {
        "indicador": "liminar",
        "valor": "outro",
        "data": "2024-05-01",
        "trecho": "julgo procedente em parte o pedido",
        "confianca": "alta",
    }
    lidos = ler(cliente, indicadores=[lido])["itens"][0]["leitura"]
    dito = next(p for p in lidos if p["campo"] == "indicador:liminar")
    assert dito["situacao"] == "sugestao" and "tipo novo" in dito["por_que"]
    assert "liminar" not in ficha(cliente, CNJ)["consolidado"]["indicadores"]
    lido["valor"] = "prejudicada"
    assert situacao(ler(cliente, indicadores=[lido]), "indicador:liminar") == "ignorada"


@pytest.mark.parametrize("caso", ["caso_municipal", "caso_inss"])
def test_formato_da_issue(cliente: Cliente, caso: str) -> None:
    """Produto e valores do pedido viram anotação com origem; valor igual ao da capa não briga."""
    dados = json.loads(
        (FIXTURES / f"classificacao_json/{caso}.json").read_text(encoding="utf-8")
    ) | {"numero_processo": CNJ}
    valor = dados["valor_causa_referencia"]
    gravar(cliente, [("pje", CNJ, "capa", capa("1ª Vara Cível de Serra", valor_causa=valor))])
    cliente.enviar(f"ia:{CNJ}:classificacao", dados)
    cliente.processar()
    c = ficha(cliente, CNJ)["consolidado"]
    assert c["conflitos"] == [] and c["campos"]["valor_causa"]["valor"] == valor
    produto = c["anotacoes"]["produto"][0]
    assert produto["valor"] == dados["produto"] and produto["origem"] == "classificador"
    assert produto["evidencia"] == dados["trecho_fonte"]
    pedido = next(f for f in c["financeiro"] if f["item"] == "valor_pedido_restituicao")
    assert pedido["valor"] == dados["valor_pedido_restituicao"]
    assert pedido["confianca"] == dados["confianca"]


def test_leitura_nova_soma_ou_substitui(cliente: Cliente) -> None:
    em_disputa(cliente)
    ler(cliente, produto="Cartão")
    ler(cliente, campos=[VARA])
    c = ficha(cliente, CNJ)["consolidado"]
    assert c["anotacoes"]["produto"][0]["valor"] == "Cartão" and c["conflitos"] == []
    ler(cliente, produto="Empréstimo", substituir=True)
    c = ficha(cliente, CNJ)["consolidado"]
    assert c["anotacoes"]["produto"][0]["valor"] == "Empréstimo" and len(c["conflitos"]) == 1


def test_itens_ruins_nao_derrubam_o_lote(cliente: Cliente) -> None:
    em_disputa(cliente)
    corpo = {
        "itens": [
            {"numero": "123"},
            {"numero": CNJ},
            {"numero": numero(601), "produto": "Cartão"},
            {"numero": numero(601), "produto": "Outro"},
        ],
        "aplicar": True,
    }
    r = cliente.post("/v1/classificacoes", "ia", json=corpo).json()
    assert [i["status"] for i in r["itens"]] == ["recusado", "recusado", "ok", "recusado"]
    assert r["itens"][2]["na_base"] is False


def test_quem_pode(cliente: Cliente) -> None:
    corpo = {"itens": [{"numero": CNJ, "produto": "Cartão"}]}
    for papel in ("leitor_a", "robo"):
        assert cliente.post("/v1/classificacoes", papel, json=corpo).status_code == 403
        assert cliente.get("/v1/classificacoes/pendentes", papel).status_code == 403


def test_fila_do_que_ler(cliente: Cliente) -> None:
    em_disputa(cliente)
    outro = numero(602)
    gravar(cliente, gratuidade_revista(outro))
    fila = cliente.get("/v1/classificacoes/pendentes", "ia").json()
    assert [i["numero"] for i in fila["itens"]] == [CNJ, outro]
    caso = fila["itens"][0]
    assert caso["conflitos"][0]["campo"] == "orgao_julgador" and "valor_causa" in caso["faltam"]
    assert cliente.get(caso["ler"]["publicacoes"], "ia").json()["itens"]
    assert "concedida" in fila["aceitos"]["indicadores"]["gratuidade"]
    assert "orgao_julgador" in fila["aceitos"]["campos"]
    so = cliente.get("/v1/classificacoes/pendentes?por=conflito", "ia").json()["itens"]
    assert [i["numero"] for i in so] == [CNJ]
    # Lido, sai da fila; captura nova devolve.
    ler(cliente, produto="Cartão")
    fila = cliente.get("/v1/classificacoes/pendentes", "ia").json()["itens"]
    assert [i["numero"] for i in fila] == [outro]
    novo = {"publicacoes": publicacoes([("2024-06-01", "Vista às partes.")], "")}
    gravar(cliente, [("djen", CNJ, "publicacao", novo)])
    fila = cliente.get("/v1/classificacoes/pendentes", "ia").json()["itens"]
    assert [i["numero"] for i in fila] == [CNJ, outro]


def test_leitura_de_ia_nao_conta_como_captura(cliente: Cliente) -> None:
    ler(cliente, produto="Cartão")
    nota = ficha(cliente, CNJ)
    assert nota["confianca"]["situacao"] == "recapturar"
    assert nota["confianca"]["ultima_captura"] is None


def test_pelo_mcp(cliente: Cliente) -> None:
    em_disputa(cliente)
    fila = json.loads(_ferramenta(cliente, "ia", "casos_para_ia", por="conflito"))
    assert fila["itens"][0]["numero"] == CNJ
    itens = [{"numero": CNJ, "campos": [VARA]}]
    ensaio = json.loads(_ferramenta(cliente, "ia", "classificar_processos", itens=itens))
    assert ensaio["contagem"] == {"desempatou": 1} and not ensaio["gravado"]
    feito = _ferramenta(cliente, "ia", "classificar_processos", itens=itens, aplicar=True)
    assert json.loads(feito)["gravado"] is True
    assert ficha(cliente, CNJ)["consolidado"]["conflitos"] == []


# --- O pacote pronto (D-168) ------------------------------------------------------------------


def _pacote(cliente: Cliente, **filtros: Any) -> dict[str, Any]:
    r = cliente.get("/v1/classificacoes/pendentes", "ia", params={"trechos": True, **filtros})
    assert r.status_code == 200, r.text
    saida: dict[str, Any] = r.json()
    return saida


def test_pacote_traz_pergunta_opcoes_e_trecho(cliente: Cliente) -> None:
    em_disputa(cliente)
    caso = _pacote(cliente, por="conflito")["itens"][0]
    por_nome = {p.get("campo") or p.get("indicador"): p for p in caso["perguntas"]}
    vara = por_nome["orgao_julgador"]
    assert vara["por_que"] == "conflito"
    assert {o["valor"] for o in vara["opcoes"]} == {
        "1ª Vara Cível de Serra",
        "3ª Vara Cível de Serra",
    }
    assert "tramitam na 3ª Vara Cível de Serra" in vara["trechos"][0]["texto"]
    assert vara["trechos"][0]["onde"] == "publicacao"
    assert vara["trechos"][0]["data"] == "2024-05-01"
    assert por_nome["valor_causa"]["formato"].startswith("número")
    assert por_nome["desfecho"]["valor"] == "procedente em parte"
    assert "improcedente" in por_nome["desfecho"]["aceitos"]
    # O que nenhum texto menciona é dito, em vez de a IA ler tudo para descobrir.
    assert "data_distribuicao" in caso["sem_trecho"]
    assert "aceitos" not in _pacote(cliente)


def test_trecho_do_pacote_confere_quando_volta(cliente: Cliente) -> None:
    """A IA responde só com o que recebeu, e a resposta é aplicada sem nenhuma outra leitura."""
    em_disputa(cliente)
    perguntas = {p.get("campo"): p for p in _pacote(cliente)["itens"][0]["perguntas"]}
    campos = [
        {"campo": c, "valor": v, "trecho": perguntas[c]["trechos"][0]["texto"]}
        | {"confianca": "alta"}
        for c, v in (("orgao_julgador", "3ª Vara Cível de Serra"), ("valor_causa", 20090.0))
    ]
    r = ler(cliente, campos=campos)
    assert situacao(r, "orgao_julgador") == "desempatou" and situacao(r, "valor_causa") == (
        "completou"
    )


def test_sem_achados_tira_da_fila_ate_a_proxima_captura(cliente: Cliente) -> None:
    em_disputa(cliente)
    antes = ficha(cliente, CNJ)["consolidado"]
    r = ler(cliente, sem_achados=True)
    assert r["itens"][0]["status"] == "ok" and r["itens"][0]["leitura"] == []
    assert _pacote(cliente)["itens"] == []
    depois = ficha(cliente, CNJ)["consolidado"]
    assert depois["campos"] == antes["campos"] and depois["conflitos"] == antes["conflitos"]
    novo = {"publicacoes": publicacoes([("2024-06-01", "Vista às partes.")], "")}
    gravar(cliente, [("djen", CNJ, "publicacao", novo)])
    assert [i["numero"] for i in _pacote(cliente)["itens"]] == [CNJ]


def test_pacote_em_texto_longo_e_curto(cliente: Cliente) -> None:
    """Um texto de 80 mil letras vira trechos curtos, e em bem menos de um segundo."""
    enchimento = "Discorre-se longamente sobre a doutrina aplicável ao caso concreto. " * 600
    texto = f"{enchimento} Dá-se à causa o valor de R$ 12.345,67. {enchimento}"
    dados = {"publicacoes": publicacoes([("2024-05-01", texto)], "")}
    gravar(cliente, [("pje", CNJ, "capa", capa("1ª Vara")), ("djen", CNJ, "publicacao", dados)])
    caso = _pacote(cliente)["itens"][0]
    pergunta = next(p for p in caso["perguntas"] if p.get("campo") == "valor_causa")
    assert "R$ 12.345,67" in pergunta["trechos"][0]["texto"]
    assert len(json.dumps(caso)) < 4_000


def test_pistas_do_schema_sao_validas(cliente: Cliente) -> None:
    """Pista errada no pacote apareceria só na hora de montar a fila."""
    import re

    bib = cliente.servicos.biblioteca
    perguntas = bib.schemas["classificacao"].documento["x-perguntas"]
    assert {"valor_causa", "orgao_julgador", "classe", "data_distribuicao"} <= perguntas.keys()
    for nome, p in perguntas.items():
        re.compile(p["pista"])
        assert p["pista"] == p["pista"].lower() or "\\" in p["pista"], nome
