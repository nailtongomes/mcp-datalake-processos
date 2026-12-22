"""Publicações na ficha: identidade, órgão, partes e indicadores do dispositivo (D-123, D-124)."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar
from datalake.pipeline import _mesclar

from .conftest import PACOTE, Cliente
from .test_djen_amostras_regressao import _caso, _cnj
from .test_esteira import CNJ

BIB = carregar([PACOTE])
SCHEMA = BIB.schemas["publicacao"]


def _pub(texto: str, data: str | None = "2026-03-10", **extra: Any) -> dict[str, Any]:
    base = f"{data}|{texto.casefold()}" if data else texto.casefold()
    pid = "t" + hashlib.sha256(base.encode()).hexdigest()[:16]
    return {"id": pid, "data_disponibilizacao": data, "texto": texto, **extra}


def _reg(fonte: str, tipo: str, dados: dict[str, Any], quando: float = 1_770_000_000.0) -> Registro:
    assert not BIB.schemas[tipo].erros(dados), BIB.schemas[tipo].erros(dados)
    return Registro(f"{fonte}:{CNJ}:{tipo}", fonte, tipo, dados, quando)


def _ficha(*pubs: dict[str, Any], outros: tuple[Registro, ...] = ()) -> dict[str, Any]:
    dados = {"numero_processo": CNJ, "publicacoes": list(pubs)}
    return consolidar([_reg("djen", "publicacao", dados), *outros], BIB)


# --- Identidade -----------------------------------------------------------------------------


def _antiga(texto: str, data: str, origem: str) -> dict[str, Any]:
    """Como a v5 do parser guardava: id só do texto."""
    pid = "t" + hashlib.sha256(texto.casefold().encode()).hexdigest()[:16]
    return {"id": pid, "id_origem": origem, "data_disponibilizacao": data, "texto": texto}


def test_recaptura_nao_duplica_o_que_ja_estava_guardado() -> None:
    texto = "Intimação das partes para manifestação no prazo de 15 dias."
    antes = {"publicacoes": [_antiga(texto, "2026-03-10", "2")]}
    novas = {
        "publicacoes": [
            _pub(texto, "2026-01-05", id_origem="1"),
            _pub(texto, "2026-03-10", id_origem="2", destinatarios=["A"]),
            _pub(texto, "2026-03-10", id_origem="3", destinatarios=["B"]),
        ]
    }
    depois = _mesclar(antes, novas, SCHEMA)
    assert [p["data_disponibilizacao"] for p in depois["publicacoes"]] == [
        "2026-01-05",
        "2026-03-10",
    ]
    recente = depois["publicacoes"][1]
    assert recente["id"] == antes["publicacoes"][0]["id"]  # o id que já circulou continua
    assert recente["destinatarios"] == ["A", "B"]
    assert _mesclar(depois, novas, SCHEMA) == depois  # e recapturar de novo não muda nada


def test_texto_que_o_parser_passou_a_limpar_continua_o_mesmo_item() -> None:
    sujo = "body { color: red } Intimação das partes para manifestação."
    antes = {"publicacoes": [_antiga(sujo, "2026-03-10", "9")]}
    novas = {"publicacoes": [_pub("Intimação das partes para manifestação.", id_origem="9")]}
    [item] = _mesclar(antes, novas, SCHEMA)["publicacoes"]
    assert item["id"] == antes["publicacoes"][0]["id"]
    assert item["texto"] == "Intimação das partes para manifestação."


def test_os_dois_caminhos_do_djen_dao_o_mesmo_id(cliente: Cliente) -> None:
    caso = _caso("caso_multi_orgao_datas_acordo")
    cnj = _cnj(caso)
    cliente.enviar(f"djen:{cnj}:publicacao", caso, motor="djen")
    cliente.enviar(f"n8n:{cnj}:captura", caso, motor="n8n")
    cliente.processar()
    ficha = cliente.get(f"/v1/entidades/{cnj}", "ia").json()["consolidado"]
    assert len(ficha["listas"]["publicacoes"]) == 3
    # A capa que sai da captura usa a publicação mais nova, não a primeira da resposta.
    assert ficha["campos"]["orgao_julgador"]["valor"] == "3ª Vara Cível da Comarca de Natal"
    assert len(ficha["listas"]["partes"]) == 2


# --- Órgão e partes -------------------------------------------------------------------------

PARTES = [{"nome": "ZENTRA LTDA", "polo": "ativo"}, {"nome": "BETA", "polo": "passivo"}]
TEXTO = "Ficam as partes intimadas para manifestação."


def _capa(orgao: str, **extra: Any) -> dict[str, Any]:
    return {"numero": CNJ, "classe": "Cível", "orgao_julgador": orgao, **extra}


def test_captura_firme_vence_a_publicacao_sem_abrir_conflito() -> None:
    capa = _capa(
        "1ª Vara Cível", partes=[{"nome": "ZENTRA SERVIÇOS LTDA", "polo": "ativo", "papel": None}]
    )
    # 2026-02-02 é a data da captura; a publicação é de 10 de março.
    ficha = _ficha(
        _pub(TEXTO, orgao="3ª Vara Cível da Comarca de Natal", partes=PARTES),
        outros=(_reg("pje-1g", "capa", capa),),
    )
    campo = ficha["campos"]["orgao_julgador"]
    assert campo["valor"] == "1ª Vara Cível" and not campo["conflito"] and not ficha["conflitos"]
    assert campo["possivel_mudanca"] == {
        "valor": "3ª Vara Cível da Comarca de Natal",
        "data": "2026-03-10",
        "fonte": "djen",
    }
    assert [p["nome"] for p in ficha["listas"]["partes"]] == ["ZENTRA SERVIÇOS LTDA"]


@pytest.mark.parametrize(
    ("data", "orgao"),
    [("2026-03-10", "1ª VARA CÍVEL DA COMARCA DE NATAL"), ("2025-12-01", "9ª Vara Cível")],
)
def test_mesmo_orgao_ou_publicacao_antiga_nao_avisam_mudanca(data: str, orgao: str) -> None:
    ficha = _ficha(
        _pub(TEXTO, data, orgao=orgao), outros=(_reg("pje-1g", "capa", _capa("1ª Vara Cível")),)
    )
    assert "possivel_mudanca" not in ficha["campos"]["orgao_julgador"]


def test_partes_da_publicacao_nao_apagam_o_cnpj_da_descoberta() -> None:
    achado = {
        "numero": CNJ,
        "partes": [
            {"nome": "BETA COMERCIO S.A.", "polo": "passivo", "documento": "11222333000181"}
        ],
    }
    ficha = _ficha(_pub(TEXTO, partes=PARTES), outros=(_reg("descoberta", "descoberta", achado),))
    partes = ficha["listas"]["partes"]
    assert {p["nome"] for p in partes} == {"ZENTRA LTDA", "BETA", "BETA COMERCIO S.A."}
    assert any(p.get("documento") == "11222333000181" for p in partes)


def test_polo_e_o_da_publicacao_mais_antiga() -> None:
    """No recurso o DJEN inverte os polos: vale o da primeira publicação."""
    trocado = [{"nome": "BETA", "polo": "ativo"}, {"nome": "ZENTRA LTDA", "polo": "passivo"}]
    ficha = _ficha(
        _pub("Primeira intimação do processo.", "2024-01-10", partes=PARTES),
        _pub("Acórdão do recurso publicado hoje.", "2026-01-10", partes=trocado),
    )
    assert {p["nome"]: p["polo"] for p in ficha["listas"]["partes"]} == {
        "ZENTRA LTDA": "ativo",
        "BETA": "passivo",
    }
    assert all("partes" not in p for p in ficha["listas"]["publicacoes"])


# --- Indicadores ----------------------------------------------------------------------------

LONGO = "Relatório dos fatos narrados na inicial. " * 150


@pytest.mark.parametrize(
    ("texto", "indicador", "valor"),
    [
        (
            "Ante o exposto, DEFIRO A TUTELA PROVISÓRIA DE URGÊNCIA pleiteada.",
            "liminar",
            "deferida",
        ),
        ("Isto posto, indefiro o pedido de liminar.", "liminar", "indeferida"),
        ("Ante o exposto, não concedo a liminar.", "liminar", "indeferida"),
        ("Pelo exposto, defiro, em parte, a tutela de urgência.", "liminar", "deferida em parte"),
        ("Diante do exposto, julgo procedente o pedido.", "desfecho", "procedente"),
        (
            "Ante o exposto, julgo improcedente o pedido e condeno a requerente nas custas.",
            "desfecho",
            "improcedente",
        ),
        (
            "Isto posto, homologo, por sentença, para que produza efeitos, o acordo das partes.",
            "desfecho",
            "acordo",
        ),
        (
            "Ante o exposto, extingo o processo sem resolução do mérito.",
            "desfecho",
            "extinto sem mérito",
        ),
        (
            "Certifico que a sentença transitou em julgado em 10/02/2026.",
            "transito_em_julgado",
            True,
        ),
        ("Isto posto, arquivem-se os autos com baixa.", "arquivamento", "determinado"),
        ("Ante o exposto, designo o dia 10/05 para audiência de instrução.", "audiencia", True),
        ("Acordam os desembargadores: nego provimento ao recurso.", "recurso", True),
        ("Sentença curta. Julgo procedente o pedido.", "desfecho", "procedente"),
    ],
)
def test_dispositivo_vira_indicador_inferido(texto: str, indicador: str, valor: Any) -> None:
    achado = _ficha(_pub(LONGO + texto))["indicadores"][indicador]
    assert achado["valor"] == valor and achado["inferido"] is True
    assert achado["lista"] == "publicacoes" and achado["data"] == "2026-03-10"


@pytest.mark.parametrize(
    "texto",
    [
        # Fundamentação citando o que outro juízo decidiu, longe do dispositivo.
        "O juízo de origem escreveu: julgo procedente o pedido. " + LONGO + "Intimem-se.",
        # Ementa entre aspas e com referência de tribunal.
        "Ante o exposto, cito: “APELAÇÃO. TUTELA. DEFIRO A LIMINAR E JULGO PROCEDENTE O PEDIDO.” "
        "Intimem-se.",
        "Ante o exposto, cito: 'APELAÇÃO CÍVEL. DEFIRO A LIMINAR E JULGO PROCEDENTE O PEDIDO.' "
        "Intimem-se.",
        "Isto posto, colaciono EMENTA: AGRAVO. DEFIRO A LIMINAR. HOMOLOGO O ACORDO. "
        "(TJSP; Agravo 2; Rel. Fulano). Digam as partes.",
        # Outro processo na mesma frase.
        "Ante o exposto, nos autos nº 0800999-10.2023.8.20.0001 defiro a liminar já apreciada.",
        # Condição futura não é fato.
        "Isto posto, com o trânsito em julgado, arquivem-se os autos definitivamente.",
        "Isto posto, certifique-se o trânsito em julgado, se for o caso.",
        # Aspas curtas (alínea) não podem engolir nem inventar nada.
        "Isto posto, nos termos do art. 487, III, 'b', do CPC, digam as partes 'sim' ou 'não'.",
    ],
)
def test_citacao_condicao_e_outro_processo_nao_contam(texto: str) -> None:
    achados = _ficha(_pub(texto))["indicadores"]
    fase = {"desfecho", "liminar", "transito_em_julgado", "arquivamento"}
    assert not fase & set(achados), achados


def test_despacho_nao_da_desfecho_e_alinea_nao_esconde_o_dispositivo() -> None:
    texto = "Isto posto, julgo procedente o pedido."
    assert "desfecho" not in _ficha(_pub(texto, tipo_documento="Despacho"))["indicadores"]
    sentenca = (
        "Isto posto, nos termos do art. 487, III, 'b', do CPC, homologo o pacto celebrado e, "
        "nos termos do 'caput', julgo extinto o processo com resolução do mérito."
    )
    desfecho = _ficha(_pub(sentenca, tipo_documento="Sentença"))["indicadores"]["desfecho"]
    assert desfecho["valor"] == "acordo"


def test_extincao_com_resolucao_do_merito_nao_e_sem_merito() -> None:
    texto = "Ante o exposto, julgo extinto o processo, com resolução do mérito, pela prescrição."
    assert "desfecho" not in _ficha(_pub(texto))["indicadores"]


def test_andamento_continua_sem_a_marca_de_inferido() -> None:
    mov = {
        "movimentos": [
            {"id": "m1", "data_hora": "2026-01-01T10:00:00", "descricao": "Deferida a liminar"}
        ]
    }
    ficha = consolidar([_reg("pje-1g", "movimentacao", mov)], BIB)
    assert "inferido" not in ficha["indicadores"]["liminar"]


def test_bruto_guarda_o_texto_inteiro(cliente: Cliente) -> None:
    caso = _caso("caso_html_longo_liminar_final")
    cnj = _cnj(caso)
    bid = cliente.enviar(f"djen:{cnj}:publicacao", caso, motor="djen")["id"]
    cliente.processar()
    corpo = cliente.get(f"/v1/brutos/{bid}?conteudo=true", "curador")
    assert corpo.status_code == 200, corpo.text
    assert "Relatório de fatos" in corpo.text and len(corpo.text) > 50_000
