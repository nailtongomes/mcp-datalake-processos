"""DataJud na ficha (D-135): completa o que falta e não disputa com o tribunal."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from .conftest import FIXTURES, Cliente

NUMERO = "1000003-05.2020.8.20.0001"
RESPOSTA = json.loads((FIXTURES / "datajud_json/caso_dois_graus.json").read_text(encoding="utf-8"))
CHAVE = f"datajud:{NUMERO}:captura"
JUSBR = {
    "numero_processo": NUMERO,
    "tribunal": "TJRN",
    "classe": "Procedimento Comum Cível",
    "valor_acao": 1000,
    "orgao_julgador": "1ª Vara Cível de Natal",
    "partes": [
        {"polo": "ATIVO", "nome": "FULANA DE TAL", "documento": "CPF 52998224725"},
        {"polo": "PASSIVO", "nome": "EMPRESA DE TESTE LTDA", "documento": "11222333000181"},
    ],
    "movimentos": [
        {"dataHora": "2026-02-18T06:41:00", "descricao": "Distribuído por sorteio"},
        {"dataHora": "2026-10-14T09:00:00", "descricao": "Conclusos para julgamento"},
    ],
}


def _nota(cliente: Cliente) -> dict[str, Any]:
    r = cliente.get(f"/v1/entidades/{NUMERO}", "ia")
    assert r.status_code == 200, r.text
    nota: dict[str, Any] = r.json()
    return nota


def _pedir(cliente: Cliente, *pecas: str) -> None:
    corpo = {"itens": [{"entidade": NUMERO, "peca": p} for p in pecas]}
    cliente.post("/v1/pedidos:lote", "ia", json=corpo).raise_for_status()


def _estados(cliente: Cliente) -> dict[str, str]:
    pedidos = cliente.get(f"/v1/pedidos?entidade={NUMERO}", "ia").json()["pedidos"]
    return {p["peca"]: p["estado"] for p in pedidos}


def test_sozinho_preenche_a_ficha(cliente: Cliente) -> None:
    cliente.enviar(CHAVE, RESPOSTA, coletor="datajud")
    cliente.processar()
    nota = _nota(cliente)
    c = nota["consolidado"]
    assert c["campos"]["classe"]["valor"] == "Recurso Inominado Cível"
    assert c["campos"]["orgao_julgador"]["valor"].startswith("1ª TURMA")
    assert c["campos"]["data_distribuicao"]["valor"] == "2026-02-18"
    assert len(c["campos"]["assuntos"]["valor"]) == 2 and not c["conflitos"]
    assert len(c["listas"]["movimentos"]) == 36 and not nota["pendentes"]
    assert {"distribuição", "acórdão"} <= {m["marco"] for m in c["marcos"]}


def test_ao_lado_do_tribunal_so_traz_o_que_e_mais_novo(cliente: Cliente) -> None:
    cliente.enviar(CHAVE, RESPOSTA)
    cliente.enviar(f"jusbr:{NUMERO}:captura", JUSBR)
    cliente.processar()
    c = _nota(cliente)["consolidado"]
    assert c["campos"]["classe"]["valor"] == "Procedimento Comum Cível" and not c["conflitos"]
    assert c["campos"]["orgao_julgador"]["valor"] == "1ª Vara Cível de Natal"
    movimentos = c["listas"]["movimentos"]
    novos = [m for m in movimentos if m["fontes"] == ["datajud"]]
    assert len(movimentos) == len(novos) + 2, "o mesmo andamento não aparece duas vezes"
    assert novos and all(m["data_hora"] > "2026-10-14T09:00" for m in novos)


def test_nao_encerra_o_pedido_de_capa(cliente: Cliente) -> None:
    _pedir(cliente, "capa", "movimentos")
    d = cliente.get("/v1/pedidos/a-capturar", "robo").json()
    assert [g["coletor"]["nome"] for g in d["grupos"]] == ["datajud"]
    assert [s["peca"] for s in d["sem_coletor"]] == ["capa"]
    cliente.enviar(CHAVE, RESPOSTA)
    cliente.processar()
    assert _estados(cliente) == {"capa": "aberto", "movimentos": "atendido"}
    cliente.enviar(CHAVE, RESPOSTA)  # repetido também não encerra
    assert _estados(cliente)["capa"] == "aberto"
    falta = {f["codigo"]: f["peca"] for f in _nota(cliente)["falta"]}
    assert falta == {"valor_causa": "capa", "partes": "capa"}
    carteira = {i["codigo"]: i for i in cliente.get("/v1/faltas", "ia").json()["itens"]}
    assert carteira["partes"]["da_para_pedir"] == carteira["valor_causa"]["da_para_pedir"] == 1

    cliente.enviar(f"jusbr:{NUMERO}:captura", JUSBR)
    cliente.processar()
    assert _estados(cliente)["capa"] == "atendido" and not _nota(cliente)["falta"]


def test_ter_so_a_capa_do_datajud_nao_dispensa_pedir_a_capa(cliente: Cliente) -> None:
    cliente.enviar(CHAVE, RESPOSTA)
    cliente.processar()
    corpo = {
        "itens": [{"entidade": NUMERO, "peca": p} for p in ("capa", "movimentos")],
        "se_mais_velho_que_dias": 30,
    }
    r = cliente.post("/v1/pedidos:lote", "ia", json=corpo)
    assert r.status_code == 200, r.text
    assert _estados(cliente) == {"capa": "aberto"}


@pytest.mark.parametrize("forma", ["resposta inteira", "lista", "um processo"])
def test_outras_formas_da_resposta(cliente: Cliente, forma: str) -> None:
    corpo: Any = {
        "resposta inteira": {"took": 5, "timed_out": False, "hits": RESPOSTA},
        "lista": RESPOSTA["hits"],
        "um processo": RESPOSTA["hits"][0]["_source"],
    }[forma]
    cliente.enviar(f"minha-api:{NUMERO}:captura", corpo)
    cliente.processar()
    nota = _nota(cliente)
    assert nota["fontes"] == ["datajud"], "a fonte é o DataJud, qualquer que seja quem mandou"


def test_processo_de_outro_numero_fica_pendente(cliente: Cliente) -> None:
    outro = copy.deepcopy(RESPOSTA)
    outro["hits"][1]["_source"]["numeroProcesso"] = "00000033420265210001"
    cliente.enviar(CHAVE, outro)
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{NUMERO}", "ia").json()["pendentes"]


def test_sigilo_vira_segredo_de_justica(cliente: Cliente) -> None:
    sigiloso = copy.deepcopy(RESPOSTA)
    sigiloso["hits"][0]["_source"]["nivelSigilo"] = 1
    cliente.enviar(CHAVE, sigiloso)
    cliente.processar()
    assert _nota(cliente)["consolidado"]["campos"]["segredo_justica"]["valor"] is True
