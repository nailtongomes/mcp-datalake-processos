"""O que a IA lê igual em vários processos vira sugestão de regra (D-169)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from datalake import regras
from datalake.aprendizado import MINIMO, frases

from .carteira_sintetica import ficha, gravar, numero, publicacoes
from .conftest import Cliente
from .test_mcp import _ferramenta

RAIZ = "/v1/indicadores/regras"
# A regra do pacote não conhece esta forma de conceder a gratuidade.
DECISOES = [
    "Vistos. Faz a autora jus à benesse pretendida, que ora lhe reconheço. Cite-se.",
    "Diante dos documentos, o autor faz jus à benesse postulada. Cite-se a ré.",
    "A requerente, idosa, tem jus à benesse. Aguarde-se a contestação.",
    "Anote-se que há jus, à  Benesse requerida pela parte. Intimem-se.",
]


def _texto(cliente: Cliente, cnj: str, texto: str) -> None:
    dados = {"publicacoes": publicacoes([("2024-05-01", texto)], "")}
    gravar(cliente, [("djen", cnj, "publicacao", dados)])


def _ler(cliente: Cliente, cnj: str, trecho: str, valor: Any = "concedida", **mais: Any) -> None:
    lido = {"indicador": "gratuidade", "valor": valor, "data": "2024-05-01", "trecho": trecho}
    item = {"numero": cnj, "indicadores": [lido | {"confianca": "alta"} | mais]}
    r = cliente.post("/v1/classificacoes", "ia", json={"itens": [item], "aplicar": True})
    assert r.status_code == 200, r.text
    assert r.json()["itens"][0]["leitura"][0]["situacao"] == "completou", r.json()


def _carteira(cliente: Cliente, quantos: int = 4) -> list[str]:
    numeros = []
    for n, texto in enumerate(DECISOES[:quantos]):
        cnj = numero(700 + n)
        _texto(cliente, cnj, texto)
        _ler(cliente, cnj, texto.split(". ")[1] if n in (0,) else texto.split(". ")[0])
        numeros.append(cnj)
    return numeros


def _sugestoes(cliente: Cliente) -> list[dict[str, Any]]:
    r = cliente.get("/v1/indicadores/sugestoes", "ia")
    assert r.status_code == 200, r.text
    lista: list[dict[str, Any]] = r.json()["sugestoes"]
    return lista


def _gratuidade(cliente: Cliente, cnj: str) -> dict[str, Any]:
    achado: dict[str, Any] = ficha(cliente, cnj)["consolidado"]["indicadores"].get("gratuidade", {})
    return achado


def test_frase_em_comum() -> None:
    achadas = frases({str(n): t for n, t in enumerate(DECISOES)})
    padrao, processos = achadas[0]
    assert len(processos) == 4 and re.search(padrao, "tem jus, a benesse")
    assert not re.search(padrao, "tem jus ao beneficio")
    assert regras.repeticao_perigosa(padrao) is None


def test_frase_so_de_palavras_soltas_nao_serve() -> None:
    praxe = {str(n): f"Intimem-se as partes para o processo. Caso {n}" for n in range(5)}
    assert frases(praxe) == []
    diferentes = {"1": "defiro a benesse", "2": "concedo o favor legal", "3": "tem isenção"}
    assert frases(diferentes) == []


def test_da_leitura_repetida_a_regra(cliente: Cliente) -> None:
    lidos = _carteira(cliente)
    [s] = _sugestoes(cliente)
    assert (s["indicador"], s["valor"], s["processos"]) == ("gratuidade", "concedida", 4)
    assert s["teste"] == {"total": 4, "acertou": 4, "erros": []}
    assert s["regra"]["em"] == ["publicacoes"]

    # A fila do dia aponta a ferramenta certa, com os argumentos prontos.
    hoje = cliente.get("/v1/curadoria/hoje", "ia").json()["itens"]
    item = next(i for i in hoje if i["tipo"] == "regra_da_ia")
    assert item["argumentos"] == {"indicador": "gratuidade", "da_ia": True}
    ensaio = _ferramenta(cliente, "ia", item["ferramenta"], **item["argumentos"])
    assert "Teste, nada foi gravado." in ensaio and "acerta 4 de 4" in ensaio
    texto = _ferramenta(cliente, "ia", item["ferramenta"], **item["argumentos"], gravar=True)
    codigo = int(re.search(r"Proposta (\d+)", texto)[1])  # type: ignore[index]
    # Esperando o curador, não é sugerida de novo.
    assert _sugestoes(cliente) == []
    detalhe = cliente.get(f"{RAIZ}/gratuidade", "ia").json()
    assert detalhe["versoes"][0]["avaliacao"]["casos"]["acertou"] == 4
    assert "4 processos" in detalhe["versoes"][0]["motivo"]

    novo = numero(710)
    _texto(cliente, novo, "Vistos. Provada a pobreza, tem o autor jus à benesse. Cite-se.")
    nega = numero(711)
    _texto(cliente, nega, "Vistos. O autor não faz jus à benesse, pois tem renda. Cite-se.")
    assert _gratuidade(cliente, novo) == {}
    r = cliente.post(f"/v1/indicadores/propostas/{codigo}/decidir", json={"acao": "aprovar"})
    assert r.status_code == 200, r.text
    # O processo que nenhuma IA leu passa a ter o indicador; o que nega continua sem.
    assert _gratuidade(cliente, novo)["valor"] == "concedida"
    assert "origem" not in _gratuidade(cliente, novo) and _gratuidade(cliente, nega) == {}
    assert _gratuidade(cliente, lidos[0])["valor"] == "concedida"
    assert _sugestoes(cliente) == []


def test_poucos_processos_nao_viram_regra(cliente: Cliente) -> None:
    _carteira(cliente, MINIMO - 1)
    assert _sugestoes(cliente) == []
    r = cliente.post(f"{RAIZ}/gratuidade", "ia", json={"da_ia": True})
    assert r.status_code == 422 and "leituras repetidas" in r.text


def test_frase_que_tambem_nega_nao_vira_regra(cliente: Cliente) -> None:
    """A mesma frase onde a regra de hoje já lê o contrário não distingue nada."""
    _carteira(cliente)
    for n in range(2):
        texto = "Indefiro a gratuidade de justiça, embora alegue ter jus à benesse. Intime-se."
        _texto(cliente, numero(720 + n), texto)
        assert _gratuidade(cliente, numero(720 + n))["valor"] == "indeferida"
    [s] = _sugestoes(cliente)
    assert s["regra"] is None and "outras decisões" in s["por_que"]
    r = cliente.post(f"{RAIZ}/gratuidade", "ia", json={"da_ia": True})
    assert r.status_code == 422 and "escreva a regra" in r.text


def test_recusada_nao_volta(cliente: Cliente) -> None:
    _carteira(cliente)
    r = cliente.post(f"{RAIZ}/gratuidade", "ia", json={"da_ia": True})
    assert r.status_code == 201, r.text
    url = f"/v1/indicadores/propostas/{r.json()['id']}/decidir"
    assert cliente.post(url, json={"acao": "recusar"}).status_code == 200
    assert _sugestoes(cliente) == []
    tipos = {i["tipo"] for i in cliente.get("/v1/curadoria/hoje", "ia").json()["itens"]}
    assert "regra_da_ia" not in tipos


def test_leituras_testam_qualquer_mudanca_do_indicador(cliente: Cliente) -> None:
    """Quem escreve a regra à mão também vê se ela contraria o que a IA leu."""
    _carteira(cliente)
    atual = cliente.get(f"{RAIZ}/gratuidade", "ia").json()["em_uso"]
    errada = {"padrao": r"\bbenesse\b", "valor": "indeferida"}
    corpo = {**atual, "regras": [errada, *atual["regras"]]}
    d = cliente.post(f"{RAIZ}/gratuidade/testar", "ia", json=corpo).json()
    assert d["casos"]["acertou"] == 0 and d["casos"]["erros"][0]["a_regra_diria"] == "indeferida"
    sem_motivo = cliente.post(f"{RAIZ}/gratuidade", "ia", json=corpo)
    assert sem_motivo.status_code == 422 and "motivo" in sem_motivo.text
    os_dois = cliente.post(f"{RAIZ}/gratuidade/testar", "ia", json=corpo | {"da_ia": True})
    assert os_dois.status_code == 422


@pytest.mark.parametrize("papel", ["leitor_a", "robo"])
def test_quem_pode(cliente: Cliente, papel: str) -> None:
    assert cliente.get("/v1/indicadores/sugestoes", papel).status_code == 403


def test_pelo_mcp_mostra_os_casos(cliente: Cliente) -> None:
    _carteira(cliente)
    d = json.loads(_ferramenta(cliente, "ia", "regras_de_indicador", da_ia=True))
    assert len(d["sugestoes"][0]["casos"]) == 4 and "definicao" not in d["sugestoes"][0]


def test_frase_curta_vale_mesmo_com_muitas_leituras(cliente: Cliente) -> None:
    """Os processos que a IA já leu não contam como texto de praxe: a regra fica com a frase que
    está em todos, e não com um pedaço comprido de cada decisão."""
    itens, leituras = [], []
    for n in range(60):
        texto, cnj = DECISOES[n % 4], numero(800 + n)
        if n >= 48:
            texto = "Vistos. Aguarde-se a contestação no prazo legal. Intime-se."
        else:
            trecho = texto.split(". ")[1 if n % 4 == 0 else 0]
            lido = {"indicador": "gratuidade", "valor": "concedida", "trecho": trecho}
            leituras.append({"numero": cnj, "indicadores": [lido | {"confianca": "alta"}]})
        dados = {"publicacoes": publicacoes([("2024-05-01", texto)], "")}
        itens.append(("djen", cnj, "publicacao", dados))
    gravar(cliente, itens)
    r = cliente.post("/v1/classificacoes", "ia", json={"itens": leituras, "aplicar": True})
    assert r.status_code == 200, r.text
    [s] = _sugestoes(cliente)
    assert s["regra"]["padrao"] == r"\bjus\W{1,3}a\W{1,3}benesse\b"
    assert s["teste"]["acertou"] == s["teste"]["total"] == 40
