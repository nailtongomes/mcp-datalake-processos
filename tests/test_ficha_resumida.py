"""A ficha resumida: sem ruído (D-335), em lote e só com o que mudou (D-336)."""

from __future__ import annotations

from datetime import date

import pytest

from datalake import historico
from datalake.consolidacao import consolidar
from datalake.objetiva import ficha_objetiva, reais

from .conftest import Cliente
from .test_esteira import CNJ, HTML
from .test_fase import BIB, N, _registros
from .test_mcp import OUTRO, _base
from .test_publicacao_junta import _capa

HOJE = "2026-03-01"


def _historico(*andamentos: tuple[str, ...], audiencias: list | None = None, **k) -> list[dict]:
    c = consolidar(_registros(*andamentos, **k), BIB)
    return historico.montar(c, audiencias or [], HOJE, reais)


def _ditos(h: list[dict]) -> list[tuple[str, str]]:
    return [(f["data"], f["o_que"]) for f in h]


def test_a_mesma_sentenca_e_uma_linha_so() -> None:
    """Projeto, homologação e publicação: três andamentos, um julgamento."""
    h = _historico(
        ("2025-01-10", "Distribuído por sorteio"),
        ("2025-05-02", "Conclusos para julgamento"),
        ("2025-05-10", "Projeto de Sentença - Julgado improcedente o pedido"),
        ("2025-05-13", "Homologação de Decisão de Juiz Leigo"),
        pubs=(("2025-05-15", "SENTENÇA. Ante o exposto, julgo improcedente o pedido inicial."),),
    )
    assert _ditos(h) == [
        ("2025-05-10", "Sentença: improcedente"),
        ("2025-01-10", "Distribuição"),
    ]
    assert h[0]["tipo"] == "julgamento" and h[0]["publicado_em"] == "2025-05-15"


def test_expediente_fica_de_fora() -> None:
    h = _historico(
        ("2025-01-10", "Distribuído por sorteio"),
        ("2025-02-01", "Juntada de Petição de contestação"),
        ("2025-02-10", "Decorrido prazo de BANCO EXEMPLO S.A. em 09/02/2025 23:59."),
        ("2025-02-11", "Juntada de Petição de petição"),
        ("2025-02-12", "Expedição de Outros documentos."),
    )
    assert _ditos(h) == [("2025-02-01", "Contestação"), ("2025-01-10", "Distribuição")]


def test_decisao_diz_o_que_decidiu_pelo_diario() -> None:
    h = _historico(
        ("2025-01-10", "Distribuído por sorteio"),
        ("2025-02-01", "Outras Decisões"),
        ("2025-06-01", "Outras Decisões"),
        pubs=(
            (
                "2025-06-20",
                "Vara Cível. AUTOR: FULANA. DECISÃO. Cuida-se de pedido de prova pericial. "
                "Ante o exposto, defiro a perícia e nomeio o perito.",
            ),
        ),
    )
    # A de fevereiro não diz nada em lugar nenhum, e já houve outra depois: não ajuda ninguém.
    assert _ditos(h) == [("2025-06-01", "Decisão"), ("2025-01-10", "Distribuição")]
    assert h[0]["publicado_em"] == "2025-06-20"
    assert h[0]["trecho"].startswith("…Ante o exposto, defiro a perícia")


def test_aguardando_sentenca_so_enquanto_aguarda() -> None:
    conclusos = ("2025-05-02", "Conclusos para julgamento")
    assert _ditos(_historico(conclusos)) == [("2025-05-02", "Aguardando sentença")]
    depois = _historico(conclusos, ("2025-06-01", "Julgado procedente o pedido"))
    assert _ditos(depois) == [("2025-06-01", "Sentença: procedente")]


def test_cada_passo_do_agravo_vira_a_ultima_noticia() -> None:
    dito = "Comunicação eletrônica recebida - {} - Agravo de Instrumento Número: {}/TJXX"
    a, b = "08001111120258205001", "08002222220258205001"
    h = _historico(
        ("2025-02-01", dito.format("distribuído", a)),
        ("2025-02-05", dito.format("decisão proferida em", a)),
        ("2025-03-05", dito.format("baixado", a)),
        ("2025-04-01", dito.format("distribuído", b)),
    )
    assert [f["data"] for f in h] == ["2025-04-01", "2025-03-05"]
    assert "baixado" in h[1]["trecho"]


@pytest.mark.parametrize(
    ("situacao", "quando", "dito"),
    [
        ("realizada", "2025-09-24", "Audiência de conciliação realizada"),
        ("nao_realizada", "2025-09-24", "Audiência de conciliação não realizada"),
        ("marcada", "2025-09-24", "Audiência de conciliação marcada, e nada diz se aconteceu"),
        ("cancelada", "2025-09-24", None),
        ("remarcada", "2025-09-24", None),
        ("marcada", "2026-05-01", None),  # essa está em ``a_seguir``
    ],
)
def test_audiencia_entra_uma_vez_com_o_que_aconteceu(situacao, quando, dito) -> None:
    andamentos = (
        ("2025-08-01", "Audiência Conciliação designada para 24/09/2025 14:00"),
        ("2025-09-24", "Audiência Conciliação realizada para 24/09/2025 14:00"),
    )
    nota = [{"data": quando, "situacao": situacao, "tipo": "Conciliação", "trecho": "t"}]
    h = _historico(*andamentos, audiencias=nota)
    assert [f["o_que"] for f in h] == ([dito] if dito else [])


def _nota(c: dict, **k) -> dict:
    return {"entidade": N, "consolidado": c, "falta": [], "confianca": {}, **k}


def test_grupos_da_resumida() -> None:
    capa = {
        "valor_causa": 15000.0,
        "partes": [
            {"polo": "passivo", "nome": "BANCO EXEMPLO S.A."},
            {
                "polo": "ativo",
                "nome": "FULANA DE TAL",
                "advogados": [{"nome": "BELTRANO ADVOGADO", "oab": "RN12345"}],
            },
        ],
    }
    c = consolidar(
        _registros(
            ("2025-01-10", "Distribuído por sorteio", "G1"),
            ("2025-06-01", "Julgado procedente o pedido", "G1"),
            capa=capa,
        ),
        BIB,
    )
    f = ficha_objetiva(_nota(c))
    assert f["partes"][0]["nome"] == "FULANA DE TAL"
    assert f["partes"][0]["advogados"][0]["nome"] == "BELTRANO ADVOGADO"
    assert f["valores"] == [{"o_que": "Valor da causa", "valor": 15000.0}]
    assert [p["etapa"] for p in f["caminho"]] == ["Conhecimento", "Sentenciado"]
    assert (f["ganhou"]["quem"], f["ganhou"]["nomes"]) == ("parte autora", ["FULANA DE TAL"])
    assert f["ganhou"]["definitivo"] is False


def test_prazo_que_ja_passou_com_folga_e_o_repetido_nao_aparecem() -> None:
    from datetime import UTC, datetime

    agora = datetime(2026, 3, 1, 12, tzinfo=UTC).timestamp()

    def intimacao(dia: str, dias: int, trecho: str) -> dict:
        prazo = {"prazo": f"{dias} dias", "quantidade": dias, "unidade": "dias", "para": "autor"}
        return {"data": dia, "prazos": [{**prazo, "trecho": trecho}], "intimados": []}

    c = consolidar(_registros(("2025-01-10", "Distribuído por sorteio")), BIB)
    f = ficha_objetiva(
        _nota(
            c,
            intimacoes=[
                intimacao("2026-02-20", 15, "manifeste-se em 15 dias"),
                intimacao("2026-02-20", 15, "manifeste-se em 15 dias"),
                intimacao("2026-02-01", 5, "junte em 5 dias"),  # vencido, mesmo em dias úteis
                intimacao("2026-01-25", 30, "conteste em 30 dias"),
            ],
        ),
        agora,
    )
    assert [p["trecho"] for p in f["a_seguir"]["prazos"]] == [
        "manifeste-se em 15 dias",
        "conteste em 30 dias",
    ]
    assert date.fromisoformat(f["a_seguir"]["prazos"][0]["publicado_em"])


# --- Em lote, e só o que mudou (D-336) --------------------------------------------------------


def _mudadas(cliente: Cliente, papel: str, **params) -> dict:
    r = cliente.get("/v1/fichas", papel, params={"formato": "resumida", **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_resumida_e_a_mesma_de_um_em_um_e_em_lote(cliente: Cliente) -> None:
    _base(cliente)
    uma = cliente.get(f"/v1/entidades/{CNJ}?formato=resumida", "leitor_a").json()
    assert uma == cliente.get(f"/v1/entidades/{CNJ}?formato=objetiva", "leitor_a").json()
    assert _mudadas(cliente, "leitor_a", numeros=CNJ)["itens"] == [
        {"numero": CNJ, "estado": "ok", "ficha": uma}
    ]


def test_a_carteira_em_paginas_e_depois_so_o_que_mudou(cliente: Cliente) -> None:
    _base(cliente)
    primeira = _mudadas(cliente, "ia", limite=1)
    assert primeira["mais"] is True and "na_carteira" not in primeira
    segunda = _mudadas(cliente, "ia", limite=1, depois_de=primeira["proximo"])
    assert (segunda["mais"], segunda["na_carteira"]) == (False, 2)
    vieram = {primeira["itens"][0]["numero"], segunda["itens"][0]["numero"]}
    assert vieram == {CNJ, OUTRO}
    # Nada mudou: vem vazio, e o cursor continua valendo.
    nada = _mudadas(cliente, "ia", depois_de=segunda["proximo"])
    assert (nada["itens"], nada["mais"], nada["proximo"]) == ([], False, segunda["proximo"])


def test_o_cliente_recebe_so_a_carteira_dele_e_o_que_entra_nela(cliente: Cliente) -> None:
    _base(cliente)
    antes = _mudadas(cliente, "leitor_a")
    assert [i["numero"] for i in antes["itens"]] == [CNJ] and antes["na_carteira"] == 1
    # Processo antigo, posto agora na carteira: não mudou, mas para este cliente é novo.
    corpo = {"entidades": [OUTRO], "etiquetas": ["cliente_a"], "avisar_clientes": False}
    assert cliente.post("/v1/etiquetas", json=corpo).status_code == 200
    depois = _mudadas(cliente, "leitor_a", depois_de=antes["proximo"])
    assert [i["numero"] for i in depois["itens"]] == [OUTRO] and depois["na_carteira"] == 2
    # Saiu: não vem mais nada, e a contagem conta que saiu.
    cliente.post("/v1/etiquetas", json={**corpo, "remover": True})
    fim = _mudadas(cliente, "leitor_a", depois_de=depois["proximo"])
    assert (fim["itens"], fim["na_carteira"]) == ([], 1)


def test_o_acervo_antigo_que_chega_hoje_tambem_vem(cliente: Cliente) -> None:
    """A captura de 2020 mudou a ficha hoje: quem segue o que mudou não pode pular (D-336)."""
    _base(cliente)
    cursor = _mudadas(cliente, "ia")["proximo"]
    corpo = {
        "chave": f"tjrn-pje-2g:{CNJ}:capa",
        "conteudo": HTML.replace("Vara", "Câmara"),
        "capturado_em": "2020-01-01T10:00:00Z",
        "historico": True,
    }
    assert cliente.post("/v1/brutos", papel="robo", json=corpo).status_code < 300
    cliente.processar()
    depois = _mudadas(cliente, "ia", depois_de=cursor)
    assert [i["numero"] for i in depois["itens"]] == [CNJ]


@pytest.mark.parametrize(
    "params",
    [
        {"depois_de": "ontem"},
        {"depois_de": "nan~x"},
        {"depois_de": "12.5"},
        {"depois_de": "1.0~a", "numeros": CNJ},
        {"numeros": ""},
        {"limite": 101},
    ],
)
def test_cursor_errado_e_erro_e_nao_a_carteira_toda(cliente: Cliente, params: dict) -> None:
    r = cliente.get("/v1/fichas", "ia", params=params)
    assert r.status_code == 422


def test_o_teto_corta_a_pagina_sem_perder_ninguem(cliente: Cliente, monkeypatch) -> None:
    from datalake.api import agentes

    _base(cliente)
    monkeypatch.setitem(agentes.TETO, "resumida", 10)
    primeira = _mudadas(cliente, "ia")
    assert len(primeira["itens"]) == 1 and primeira["mais"] is True
    assert primeira["faltam"] == []
    segunda = _mudadas(cliente, "ia", depois_de=primeira["proximo"])
    assert len(segunda["itens"]) == 1 and segunda["mais"] is False


def test_quem_ganhou_filtra_conta_e_sai_no_sql(cliente: Cliente) -> None:
    julgado = {
        **_capa(CNJ),
        "partes": [
            {"nome": "MARIA DE TESTE", "tipo": "AUTOR", "polo": "ATIVO"},
            {"nome": "EMPRESA EXEMPLO LTDA", "tipo": "REU", "polo": "PASSIVO"},
        ],
        "movimentos": [
            {"dataHora": "2024-01-10T10:00:00", "descricao": "Distribuído por sorteio"},
            {"dataHora": "2024-05-10T10:00:00", "descricao": "Julgado improcedente o pedido"},
        ],
    }
    cliente.enviar(f"jusbr:{CNJ}:captura", julgado)
    cliente.enviar(f"tjrn-pje-1g:{OUTRO}:capa", HTML.replace(CNJ, OUTRO))
    cliente.processar()
    achados = cliente.get("/v1/entidades?vencedor=parte%20ré", papel="ia").json()["itens"]
    assert [(i["entidade"], i["vencedor"]) for i in achados] == [(CNJ, "parte ré")]
    assert not cliente.get("/v1/entidades?vencedor=parte%20autora", papel="ia").json()["itens"]
    assert cliente.get("/v1/entidades?vencedor=ninguem", papel="ia").status_code == 422
    colunas = "campos=entidade,vencedor,vencedor_data&formato=json"
    planilha = cliente.get(f"/v1/analises/tabela?{colunas}", papel="ia")
    assert "parte ré" in planilha.text and CNJ in planilha.text, planilha.text
    contagem = cliente.get("/v1/analises/contagem?por=vencedor", papel="ia")
    assert "parte ré" in contagem.text, contagem.text
    sql = {"sql": f"SELECT vencedor FROM processos WHERE cnj = '{CNJ}'"}
    r = cliente.post("/v1/consultas:sql", json=sql).json()
    assert r["linhas"] == [["parte ré"]], r
