"""Navegação do robô (D-31), anotações de fora (D-32), financeiro (D-33) e itens em formato
longo (D-34)."""

from __future__ import annotations

import gzip
import json
from typing import Any

from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar, quantia

from .conftest import PACOTE, Cliente, cabecalho, fixture_texto

CNJ = "1000004-41.2025.8.19.0001"
SO_ANOTADO = "1000006-74.2026.8.19.0001"
PDPJ = json.loads(fixture_texto("captura_jusbr_json/caso_pdpj.json"))
ACESSO = json.loads(fixture_texto("acesso_json/caso_dois_sistemas.json"))
BIB = carregar([PACOTE])


def test_quantia_brasileira() -> None:
    assert quantia("1.234,56") == 1234.56
    assert quantia("340,00") == 340.0
    assert quantia("10") == 10.0
    assert quantia("1,098.37") is None  # formato americano: não adivinha


def test_quantias_nos_textos_viram_financeiro() -> None:
    pubs = [
        {
            "id": "t1",
            "data_disponibilizacao": "2025-08-01",
            "texto": "Ante o exposto, JULGO PROCEDENTE e condeno a ré ao pagamento de indenização"
            " por danos morais no valor de R$ 5.000,00, com correção.",
        },
        {
            "id": "t2",
            "data_disponibilizacao": "2025-10-01",
            "texto": "Defiro a penhora via SISBAJUD até o limite de R$ 7.250,10.",
        },
    ]
    movs = [
        {
            "id": "m0000000000000001",
            "data_hora": "2025-11-01T10:00:00",
            "descricao": "Juntada de Guia Depósito Judicial - Comprovante de Depósito Judicial",
        }
    ]
    regs = [
        Registro("djen:x:publicacao", "djen", "publicacao", {"publicacoes": pubs}, 1),
        Registro("jusbr:x:movimentacao", "jusbr", "movimentacao", {"movimentos": movs}, 1),
    ]
    anot = [
        {
            "id": 1,
            "campo": "provisao_estimada",
            "valor": "R$ 6.000,00",
            "fonte": "ia-local",
            "categoria": "financeiro",
            "confianca": "media",
            "gerado_em": "2025-12-01",
        }
    ]
    c = consolidar(regs, BIB, anotacoes=anot)
    assert c["indicadores"]["valor_condenacao"]["montante"] == 5000.0
    assert c["indicadores"]["desfecho"]["valor"] == "procedente"
    assert c["indicadores"]["bloqueio_judicial"]["montante"] == 7250.10
    assert "montante" not in c["indicadores"]["deposito_judicial"]  # fato sem quantia
    itens = {f["item"]: f for f in c["financeiro"]}
    assert itens["valor_condenacao"]["origem"] == "indicador"
    assert "R$ 5.000,00" in itens["valor_condenacao"]["evidencia"]
    assert itens["provisao_estimada"] == {
        "item": "provisao_estimada",
        "valor": 6000.0,
        "data": "2025-12-01",
        "origem": "anotação",
        "fonte": "ia-local",
        "confianca": "media",
    }


def test_robo_navega_e_ia_devolve_anotacoes(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", PDPJ)
    cliente.enviar(f"robo-x:{CNJ}:acesso", ACESSO)
    cliente.processar()

    # 1. O robô logou no sistema: onde está o processo e o documento?
    robo = cabecalho("robo")
    docs = cliente.http.get(f"/v1/entidades/{CNJ}/documentos?tipo=contestacao", headers=robo)
    assert docs.status_code == 200, docs.text
    corpo = docs.json()
    assert (corpo["total"], corpo["encontrados"]) == (2, 1)
    doc = corpo["documentos"][0]
    assert doc["ids"] == {"origem": "d2", "codex": "11"}
    assert doc["links"]["texto"] == "https://sistema.exemplo.jus.br/documento/texto?idDocumento=2"
    assert {a["id"] for a in corpo["acessos"]} == {"pje-tjxx-1g@g1", "portal-tjxx"}
    por_id = cliente.http.get(f"/v1/entidades/{CNJ}/documentos?id=11", headers=robo).json()
    assert [d["id"] for d in por_id["documentos"]] == ["d2"]
    datas = cliente.http.get(
        f"/v1/entidades/{CNJ}/documentos?desde=2025-01-01&ate=2025-02-03", headers=robo
    ).json()
    assert [d["id"] for d in datas["documentos"]] == ["d1"]

    achado = cliente.http.get(
        "/v1/localizar?sistema=PJe-TJXX-1g&id_interno=4455667", headers=robo
    ).json()
    assert achado["entidade"] == CNJ
    assert cliente.http.get("/v1/localizar?sistema=x&id_interno=1", headers=robo).status_code == 404
    # Leitor vê documentos só da carteira dele (D-53): fora dela, como se não existisse.
    assert cliente.get(f"/v1/entidades/{CNJ}/documentos", "leitor_a").status_code == 404

    # 2. Baixa em formato longo, analisa fora e devolve o que descobriu.
    r = cliente.get(f"/v1/analises/itens?lista=documentos&q={CNJ}", "ia")
    assert r.status_code == 200, r.text
    linhas = [json.loads(x) for x in gzip.decompress(r.content).decode().splitlines() if x]
    assert [(x["entidade"], x["id"]) for x in linhas] == [(CNJ, "d1"), (CNJ, "d2")]
    r = cliente.get("/v1/analises/itens?lista=indicadores&gzip=false", "ia")
    assert {json.loads(x)["indicador"] for x in r.text.splitlines()} >= {"citacao"}
    assert cliente.get("/v1/analises/itens?lista=nada", "ia").status_code == 422

    anotacoes: list[dict[str, Any]] = [
        {
            "entidade": CNJ,
            "campo": "valor_pedido_danos_morais",
            "valor": 10000,
            "fonte": "ia-local",
            "documento": "d1",
            "categoria": "financeiro",
            "evidencia": "requer indenização de R$ 10.000,00",
            "confianca": "alta",
            "gerado_em": "2026-12-17",
        },
        {
            "entidade": "10000067420268190001",
            "campo": "cliente_ciente",
            "valor": True,
            "fonte": "planilha-cliente",
        },
    ]
    r = cliente.post("/v1/anotacoes:lote", "ia", json={"itens": anotacoes})
    assert r.json() == {"gravadas": 2, "sem_mudanca": 0, "entidades": 2}, r.text
    r = cliente.post("/v1/anotacoes:lote", "ia", json={"itens": anotacoes})
    assert r.json() == {"gravadas": 0, "sem_mudanca": 2, "entidades": 0}
    anotacoes[0]["valor"] = 12000
    assert (
        cliente.post("/v1/anotacoes:lote", "ia", json={"itens": anotacoes[:1]}).json()["gravadas"]
        == 1
    )
    hist = cliente.get(f"/v1/entidades/{CNJ}/anotacoes?historico=true", "ia").json()
    assert [a["valor"] for a in hist["anotacoes"]] == [12000, 10000]
    assert hist["anotacoes"][1]["substituida_em"] is not None

    # A ficha mostra o financeiro com a origem, as anotações e onde acessar.
    md = cliente.get(f"/v1/entidades/{CNJ}?formato=md").text
    assert "## Financeiro" in md and "| Valor pedido danos morais | R$ 12.000,00 |" in md
    assert (
        "## Anotações (de fora)" in md
        and "| valor_pedido_danos_morais | R$ 12.000,00 | ia-local (2026-12-17) | d1 |" in md
    )
    assert "**pje-tjxx-1g** (G1) · id interno `4455667`" in md
    assert "token" not in md and "jsessionid" not in md

    # Processo que só existe por fora: a ficha começa pela anotação.
    nota = cliente.get(f"/v1/entidades/{SO_ANOTADO}").json()
    assert nota["consolidado"]["anotacoes"]["cliente_ciente"][0]["valor"] is True

    # A tabela traz anotações e financeiro como colunas; tem= filtra por anotação.
    r = cliente.get(
        "/v1/analises/tabela?campos=entidade,anot_valor_pedido_danos_morais,fin_valor_causa"
        "&tem=anot_valor_pedido_danos_morais&formato=json",
        "ia",
    ).json()
    assert r["itens"] == [
        {"entidade": CNJ, "anot_valor_pedido_danos_morais": 12000, "fin_valor_causa": 15000.5}
    ]

    # Retirar uma anotação: some da ficha, fica no histórico.
    atual = cliente.get(f"/v1/entidades/{CNJ}/anotacoes", "ia").json()["anotacoes"][0]
    assert cliente.http.delete(f"/v1/anotacoes/{atual['id']}", headers=cabecalho("ia")).is_success
    assert cliente.get(f"/v1/entidades/{CNJ}/anotacoes", "ia").json()["anotacoes"] == []
    assert (
        cliente.http.delete(f"/v1/anotacoes/{atual['id']}", headers=cabecalho("ia")).status_code
        == 404
    )
