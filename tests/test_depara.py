"""O formato do cliente por exemplo ou tabela de para (D-165)."""

from __future__ import annotations

import copy
import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest

from datalake import depara, modelos
from datalake.biblioteca import Biblioteca, carregar

from .conftest import PACOTE, Cliente, cabecalho
from .test_compartilhamentos import headers, rpc
from .test_consumo_cliente import MODELO, emitir
from .test_esteira import CNJ
from .test_mcp import OUTRO, _base, _ferramenta

NUMERO = "0801234-56.2024.8.20.0001"
CONSOLIDADO: dict[str, Any] = {
    "fontes": ["pje"],
    "campos": {
        "classe": {"valor": "Procedimento Comum Cível"},
        "orgao_julgador": {"valor": "3ª Vara Cível de Natal"},
        "comarca": {"valor": "Natal"},
        "data_distribuicao": {"valor": "2024-03-07T10:20:00"},
        "valor_causa": {"valor": 15234.5},
        "assuntos": {"valor": ["Indenização por Dano Moral", "Consumidor"]},
        "segredo_justica": {"valor": False},
    },
    "listas": {
        "partes": [
            {
                "polo": "ativo",
                "nome": "Joana Exemplo da Silva",
                "papel": "AUTOR",
                "documento": "111.444.777-35",
                "advogados": [{"nome": "Advogada Modelo", "oab": "RN12345"}],
            },
            {
                "polo": "passivo",
                "nome": "Banco Fictício S.A.",
                "papel": "RÉU",
                "documento": "11.222.333/0001-81",
                "advogados": [],
            },
            {
                "polo": "passivo",
                "nome": "Seguradora Inventada Ltda",
                "papel": "RÉU",
                "documento": "22.333.444/0001-81",
                "advogados": [],
            },
        ],
        "movimentos": [
            {"data_hora": "2024-03-07T10:20:00", "descricao": "Distribuído por sorteio"},
            {"data_hora": "2024-05-02T09:00:00", "descricao": "Conclusos para despacho"},
        ],
        "publicacoes": [
            {"data_disponibilizacao": "2024-05-10", "texto": "Intime-se a parte autora."}
        ],
    },
}


@pytest.fixture(scope="module")
def bib() -> Biblioteca:
    return carregar([Path(PACOTE)])


def _aprender(
    bib: Biblioteca, exemplo: dict[str, Any], **certas: Any
) -> tuple[depara.Proposta, dict[str, Any], list[str]]:
    ficha = modelos.ficha_plana(NUMERO, CONSOLIDADO)
    p = depara.inferir(exemplo, ficha, bib, certas)
    m = modelos.preparar(depara.compilar(p.de_para), bib)
    dados, _ = modelos.aplicar(m, NUMERO, CONSOLIDADO)
    return p, dados, m.sem_origem


ESCRITORIO = {
    "NUM_PROC": "08012345620248200001",
    "DS_CLASSE": "PROCEDIMENTO COMUM CÍVEL",
    "DS_VARA": "3ª Vara Cível de Natal",
    "NM_COMARCA": "NATAL",
    "DT_DISTRIB": "07/03/2024",
    "VL_CAUSA": "15.234,50",
    "NM_CLIENTE": "Joana Exemplo da Silva",
    "NM_ADVERSO": "Banco Fictício S.A. / Seguradora Inventada Ltda",
    "NM_ADVOGADO": "Advogada Modelo",
    "DT_ULT_ANDAMENTO": "02/05/2024 09:00",
    "DS_ULT_ANDAMENTO": "Conclusos para despacho",
}


def test_exemplo_de_sistema_de_escritorio_sai_igual(bib: Biblioteca) -> None:
    p, dados, sem_origem = _aprender(bib, ESCRITORIO)
    assert dados == ESCRITORIO and sem_origem == []
    assert p.de_para["NUM_PROC"] == {"de": "numero", "ajuste": "digitos"}
    assert p.de_para["NM_ADVERSO"] == {"de": "partes[polo=passivo].nome", "juntar": " / "}
    # O polo do cliente muda de um processo para outro: quem lê precisa confirmar.
    assert {c["campo"] for c in p.confira} == {"NM_CLIENTE", "NM_ADVERSO", "NM_ADVOGADO"}


def test_exemplo_aninhado_com_listas_e_troca(bib: Biblioteca) -> None:
    exemplo = {
        "processo": {"cnj": NUMERO, "valor": 15234.5},
        "litigantes": [
            {"NOME": "JOANA EXEMPLO DA SILVA", "DOC": "11144477735", "TP_POLO": "A"},
            {"NOME": "BANCO FICTÍCIO S.A.", "DOC": "11222333000181", "TP_POLO": "P"},
            {"NOME": "SEGURADORA INVENTADA LTDA", "DOC": "22333444000181", "TP_POLO": "P"},
        ],
        "reus": ["Banco Fictício S.A.", "Seguradora Inventada Ltda"],
        "historico": [
            {"quando": "07/03/2024", "o_que": "Distribuído por sorteio"},
            {"quando": "02/05/2024", "o_que": "Conclusos para despacho"},
        ],
    }
    p, dados, sem_origem = _aprender(bib, exemplo)
    assert dados == exemplo and sem_origem == []
    assert p.de_para["litigantes"]["itens"]["TP_POLO"]["troca"] == {"ativo": "A", "passivo": "P"}


def test_o_que_a_ficha_nao_tem_sai_vazio_e_e_dito(bib: Biblioteca) -> None:
    exemplo = {"NUM_PROC": NUMERO, "PASTA_FISICA": "Armário 7", "RESPONSAVEL": "Fulana"}
    _, dados, sem_origem = _aprender(bib, exemplo)
    assert sem_origem == ["PASTA_FISICA", "RESPONSAVEL"] and dados["PASTA_FISICA"] is None
    ficha = modelos.ficha_plana(NUMERO, CONSOLIDADO)
    assert ficha["campos"]["classe"] == "Procedimento Comum Cível"  # nada foi mudado na ficha
    assert depara.diferencas(exemplo, dados)[0] == {
        "campo": "PASTA_FISICA",
        "seu": "Armário 7",
        "nosso": None,
    }


def test_valor_curto_nao_adivinha_a_origem(bib: Biblioteca) -> None:
    """``A``, ``1`` e ``false`` casariam com meia ficha: sem o nome para confirmar, não valem."""
    _, _, sem_origem = _aprender(bib, {"NUM_PROC": NUMERO, "X1": "1", "X2": False, "X3": "RN"})
    assert sem_origem == ["X1", "X2", "X3"]


def test_troca_so_com_o_que_foi_visto_pede_confirmacao(bib: Biblioteca) -> None:
    p, dados, _ = _aprender(bib, {"NUM_PROC": NUMERO, "SEGREDO_JUSTICA": "N"})
    assert p.de_para["SEGREDO_JUSTICA"] == {"de": "segredo_justica", "troca": {"false": "N"}}
    assert dados["SEGREDO_JUSTICA"] == "N" and p.confira[0]["troca"] == {"false": "N"}


def test_correcao_vale_mais_que_a_descoberta(bib: Biblioteca) -> None:
    exemplo = {
        "NUM_PROC": NUMERO,
        "NM_CLIENTE": "Joana Exemplo da Silva",
        "partes": [{"NOME": "Joana Exemplo da Silva", "TP_POLO": "A"}],
        "ORIGEM": "SISTEMA",
    }
    certas = {
        "NM_CLIENTE": "partes[polo=passivo].nome",
        "partes[].TP_POLO": {"de": "polo", "troca": {"ativo": "AT", "*": "OUTRO"}},
        "ORIGEM": {"fixo": "SISTEMA"},
        "COLUNA_NOVA": "comarca",
    }
    p, dados, sem_origem = _aprender(bib, exemplo, **certas)
    assert sem_origem == [] and dados["COLUNA_NOVA"] == "Natal"
    assert dados["NM_CLIENTE"] == "Banco Fictício S.A.; Seguradora Inventada Ltda"
    assert {i["TP_POLO"] for i in dados["partes"]} <= {"AT", "OUTRO"}
    assert not [c for c in p.confira if c["campo"] in certas]
    with pytest.raises(ValueError, match="não existe no exemplo"):
        depara.inferir(exemplo, None, bib, {"partes[].X.Y": "nome"})


@pytest.mark.parametrize(
    ("valor", "ajuste", "saida"),
    [
        ("0801234-56.2024.8.20.0001", "digitos", "08012345620248200001"),
        ("2024-03-07T10:20:00", "data", "2024-03-07"),
        ("2024-03-07T10:20:00", "data_br", "07/03/2024"),
        ("2024-03-07T10:20:00", "data_hora_br", "07/03/2024 10:20"),
        ("07/03/2024", "data", "2024-03-07"),
        ("sem data", "data_br", "sem data"),
        ("2024-13-45", "data_br", "2024-13-45"),
        (1234567.5, "moeda_br", "1.234.567,50"),
        ("não é número", "moeda_br", "não é número"),
        ("Execução", "sem_acento", "Execucao"),
        ("Execução", "maiusculas", "EXECUÇÃO"),
        (None, "digitos", None),
    ],
)
def test_ajustes(valor: Any, ajuste: Any, saida: Any) -> None:
    assert modelos.ajustar(valor, (ajuste,)) == saida


def test_troca_que_falta_vira_aviso(bib: Biblioteca) -> None:
    esquema = depara.compilar({"POLO": {"de": "partes.polo", "troca": {"ativo": "A"}}})
    dados, avisos = modelos.aplicar(modelos.preparar(esquema, bib), NUMERO, CONSOLIDADO)
    assert dados == {"POLO": "A; passivo"} and "passivo" in avisos[0]


@pytest.mark.parametrize(
    ("regras", "erro"),
    [
        ({"A": "campo_que_nao_existe"}, "x-origem"),
        ({"A": "partes[polo"}, "não entendi"),
        ({"A": {"de": "classe", "fixo": "x"}}, "informe um"),
        ({"A": {}}, "informe um"),
        ({"A": {"de": "classe", "ajuste": "eval"}}, "ajuste"),
        ({"A": {"de": "classe", "codigo": "import os"}}, "codigo"),
        ({}, "nenhum campo"),
    ],
)
def test_tabela_recusada(bib: Biblioteca, regras: dict[str, Any], erro: str) -> None:
    with pytest.raises(ValueError, match=erro):
        modelos.preparar(depara.compilar(regras), bib)


@pytest.mark.parametrize(
    "texto",
    [
        "NUM_PROC;DS_VARA\n08012345620248200001;3ª Vara Cível de Natal",
        "NUM_PROC\tDS_VARA\n08012345620248200001\t3ª Vara Cível de Natal\nsegunda\tlinha",
        '{"NUM_PROC": "08012345620248200001", "DS_VARA": "3ª Vara Cível de Natal"}',
        '[{"NUM_PROC": "08012345620248200001", "DS_VARA": "3ª Vara Cível de Natal"}]',
    ],
)
def test_exemplo_colado_de_varios_jeitos(texto: str) -> None:
    lido = depara.ler_exemplo(texto)
    assert lido == {"NUM_PROC": "08012345620248200001", "DS_VARA": "3ª Vara Cível de Natal"}
    assert depara.numero_no_exemplo(lido) == NUMERO


@pytest.mark.parametrize("texto", ["", "uma frase qualquer", "{quebrado", [], 7, "[" * 90_000])
def test_exemplo_recusado(texto: Any) -> None:
    with pytest.raises(ValueError):
        depara.ler_exemplo(texto)


def test_nome_de_coluna_abreviado_acha_sozinho(bib: Biblioteca) -> None:
    """Sem processo para comparar, os nomes comuns de sistema de escritório ainda se acham."""
    exemplo = dict.fromkeys(ESCRITORIO, "")
    p = depara.inferir(exemplo, None, bib)
    achados = {k for k, v in p.de_para.items() if v}
    assert achados >= set(ESCRITORIO) - {"NM_CLIENTE", "NM_ADVERSO", "NM_ADVOGADO"}


# --- Pela API e pelo MCP ----------------------------------------------------------------------


def _exemplo_da_base(cliente: Cliente, h: dict[str, str]) -> dict[str, Any]:
    ficha = cliente.http.get(f"/v1/entidades/{CNJ}", headers=h).json()["consolidado"]
    return {
        "NUM_PROC": "".join(filter(str.isdigit, CNJ)),
        "DS_CLASSE": ficha["campos"]["classe"]["valor"].upper(),
        "DS_VARA": ficha["campos"]["orgao_julgador"]["valor"],
    }


def test_do_exemplo_ao_consumo(cliente: Cliente) -> None:
    _base(cliente)
    acesso = emitir(cliente, "a")
    h, http = headers(acesso), cliente.http
    exemplo = _exemplo_da_base(cliente, h)
    ensaio = http.put(MODELO, headers=h, json={"exemplo": exemplo}).json()
    assert ensaio["gravado"] is False and ensaio["diferencas"] == []
    assert ensaio["exemplo"] == exemplo and ensaio["sem_origem"] == []
    assert http.get(MODELO, headers=h).status_code == 404  # ensaiar não grava
    texto = rpc(
        cliente,
        acesso,
        "tools/call",
        name="definir_formato",
        arguments={
            "exemplo": exemplo,
            "de_para": {"ORIGEM": {"fixo": "datalake"}},
            "aplicar": True,
        },
    ).json()["result"]["content"][0]["text"]
    assert json.loads(texto)["gravado"] is True
    esperado = {**exemplo, "ORIGEM": "datalake"}
    assert http.get(f"/v1/entidades/{CNJ}?formato=modelo", headers=h).json() == esperado
    guardado = http.get(MODELO, headers=h).json()
    assert guardado["de_para"]["ORIGEM"] == {"fixo": "datalake"} and guardado["esquema"] is None
    # O que voltou serve para mandar de novo, sem o exemplo.
    de_novo = http.put(MODELO, headers=h, json={"de_para": guardado["de_para"], "numero": CNJ})
    assert de_novo.json()["exemplo"] == esperado

    planilha = http.get("/v1/analises/fichas?formato=modelo_csv", headers=h)
    assert planilha.headers["content-type"].startswith("text/csv")
    linhas = list(csv.DictReader(io.StringIO(planilha.text.lstrip("\ufeff")), delimiter=";"))
    assert linhas == [esperado] and OUTRO not in planilha.text
    # A equipe baixa no formato de um cliente dizendo qual.
    url = "/v1/analises/fichas?formato=modelo_csv"
    assert cliente.get(url, "ia").status_code == 422
    da_equipe = cliente.get(url + "&cliente=a", "ia")
    assert da_equipe.text == planilha.text and OUTRO not in da_equipe.text


def test_exemplo_nao_fura_a_carteira(cliente: Cliente) -> None:
    """O exemplo com o número de outro cliente não vira oráculo dos valores dele."""
    _base(cliente)
    h = headers(emitir(cliente, "a"))
    alheio = {"NUM_PROC": OUTRO, "DS_VARA": "qualquer"}
    r = cliente.http.put(MODELO, headers=h, json={"exemplo": alheio}).json()
    assert "não está na carteira" in r["avisos"][0]
    assert "diferencas" not in r and r["confira"] == [] and OUTRO not in json.dumps(r["exemplo"])


def test_um_jeito_de_cada_vez(cliente: Cliente) -> None:
    _base(cliente)
    h = {**cabecalho("ia")}
    url = MODELO + "?cliente=a"
    esquema = {"type": "object", "properties": {"numero": {"type": "string"}}}
    for corpo in ({}, {"esquema": esquema, "exemplo": {"numero": CNJ}}, {"exemplo": {"A": "zz"}}):
        assert cliente.http.put(url, headers=h, json=corpo).status_code == 422
    assert cliente.http.put(url, headers=h, json={"esquema": esquema}).status_code == 200


def test_a_saida_nao_muda_a_ficha(bib: Biblioteca) -> None:
    antes = copy.deepcopy(CONSOLIDADO)
    _aprender(bib, ESCRITORIO)
    assert antes == CONSOLIDADO


def test_ferramenta_antiga_diz_a_nova(cliente: Cliente) -> None:
    _base(cliente)
    assert "definir_formato" in _ferramenta(cliente, "ia", "propor_adaptador", nome="x")
