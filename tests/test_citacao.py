"""A citação: feita, deduzida, só ordenada ou frustrada, e como se sabe (D-314)."""

from pathlib import Path
from typing import Any

import pytest

from datalake import biblioteca, regras
from datalake.consolidacao import indicadores_de

BIB = biblioteca.carregar([Path("pacotes/juridico")])


def _ler(*textos: str, documentos: list[dict[str, Any]] | None = None, **ids: str) -> Any:
    movimentos = [
        {
            "descricao": t,
            "data_hora": f"2026-01-{n:02d}T10:00:00",
            **({"id_documento": ids[f"d{n}"]} if f"d{n}" in ids else {}),
        }
        for n, t in enumerate(textos, 1)
    ]
    listas = {"movimentos": movimentos, "documentos": documentos or []}
    return indicadores_de(listas, BIB.indicadores, set())


def _citacao(*textos: str, **extra: Any) -> Any:
    return (_ler(*textos, **extra).get("citacao") or {}).get("valor")


@pytest.mark.parametrize(
    ("texto", "valor"),
    [
        ("Determinada a citação de EMPRESA EXEMPLO LTDA", "ordenada"),
        ("Expedida/certificada a citação eletrônica", "ordenada"),
        ("Publicado Citação em 10/02/2026", "ordenada"),
        ("Expedição de carta precatória", "ordenada"),
        ("Cite-se", "ordenada"),
        ("Não confirmada a citação eletrônica", "frustrada"),
        ("Ausência de confirmação de citação eletrônica", "frustrada"),
        ("Leitura de citação ausente", "frustrada"),
        ("Citação frustrada (não realizada)", "frustrada"),
        ("Mandado de citação devolvido não cumprido", "frustrada"),
        ("Confirmada a citação eletrônica - Refer. ao Evento: 9", "realizada"),
        ("Citação efetivada", "realizada"),
        ("Leitura de citação realizada", "realizada"),
        ("Citado(a) EMPRESA EXEMPLO LTDA", "realizada"),
        ("Citação em secretaria ou por comparecimento espontâneo", "realizada"),
        ("Solicitação de dia para julgamento", None),
        ("Suscitado conflito de competência", None),
        ("Juntada de entregue (ecarta)", None),
    ],
)
def test_o_que_o_andamento_diz(texto: str, valor: str | None) -> None:
    assert _citacao(texto) == valor


def test_ordem_nova_nao_desfaz_a_citacao_feita() -> None:
    assert _citacao("Citação efetivada", "Determinada a citação de FULANO") == "realizada"
    assert _citacao("Citação efetivada", "Não confirmada a citação") == "realizada"
    # Sem ela, vale a última notícia.
    assert _citacao("Determinada a citação", "Não confirmada a citação") == "frustrada"
    assert _citacao("Não confirmada a citação", "Determinada a citação") == "ordenada"


def test_deduzida_da_contestacao_da_revelia_e_da_procedencia() -> None:
    lido = _ler("Determinada a citação", "Juntada de Petição de contestação")
    assert lido["citacao"]["valor"] == "deduzida"
    assert lido["citacao"]["deduzido_de"] == "contestacao"
    assert "contestação" in lido["citacao"]["evidencia"]
    assert lido["citacao"]["data"].startswith("2026-01-02")
    assert _citacao("Não confirmada a citação", "Decretada a revelia") == "deduzida"
    assert _citacao("Julgado procedente em parte o pedido") == "deduzida"
    contestacao = [{"id": "9", "tipo": "Contestação", "data_juntada": "2026-01-05"}]
    assert _citacao("Conclusos para despacho", documentos=contestacao) == "deduzida"


@pytest.mark.parametrize(
    "textos",
    [
        ["Extinto o processo por desistência"],
        ["Indeferida a petição inicial"],
        ["Julgado improcedente o pedido"],
        ["Homologado o acordo"],
        ["Decorrido o prazo para contestação"],
        ["Intimação para apresentar contestação"],
        ["Certidão de não apresentação de contestação"],
    ],
)
def test_nao_deduz_onde_o_reu_pode_nao_ter_sido_citado(textos: list[str]) -> None:
    assert _citacao(*textos) is None


def test_aviso_entregue_so_conta_para_a_carta_de_citacao() -> None:
    documentos = [
        {"id": "71", "tipo": "Citação"},
        {"id": "a", "ids": {"origem": "72"}, "tipo": "Citação"},
        {"id": "73", "tipo": "Intimação"},
    ]
    textos = ("Expedição de Aviso de recebimento (AR).", "Juntada de entregue (ecarta)")
    assert _citacao(*textos, documentos=documentos, d1="71") == "realizada"
    assert _citacao(*textos, documentos=documentos, d1="72") == "realizada"
    assert _citacao(*textos, documentos=documentos, d1="73") is None
    assert _citacao(*textos, documentos=documentos) is None
    # O último aviso expedido foi o da intimação.
    assert _citacao(textos[0], *textos, documentos=documentos, d1="71", d2="73") is None
    devolvida = (textos[0], "Juntada de não entregue (ecarta)")
    assert _citacao(*devolvida, documentos=documentos, d1="71") is None


def test_regra_da_producao_pode_usar_apos() -> None:
    assert BIB.indicadores_pacote
    do_pacote = regras.do_pacote(BIB, "citacao")
    assert do_pacote and regras.conferir(BIB, "citacao", do_pacote) == do_pacote
    lenta = {"padrao": "(a+)+", "documento": "x"}
    with pytest.raises(regras.RegraInvalida, match=r"apos\.padrao"):
        regras.conferir(BIB, "citacao", {"regras": [{"padrao": "ar", "apos": lenta}]})
    with pytest.raises(regras.RegraInvalida, match="apos"):
        regras.conferir(BIB, "citacao", {"regras": [{"padrao": "ar", "apos": {"padrao": "a"}}]})


@pytest.mark.parametrize(
    "conclui",
    [
        [],
        {"citacao": {"feito": "realizada", "deduzido": "x", "de": ["contestacao"]}},
        {"citacao": {"feito": "realizada", "deduzido": "x", "de": {"nao_existe": []}}},
    ],
)
def test_conclui_mal_escrito_e_recusado(conclui: Any) -> None:
    with pytest.raises(biblioteca.BibliotecaInvalida, match="conclui"):
        biblioteca.trocar_regras({**BIB.indicadores_pacote, "conclui": conclui}, {})
