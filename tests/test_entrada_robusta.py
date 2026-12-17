"""Entrada robusta (D-46): corpo cru do n8n, charset de tribunal, dado corrompido e grande.

Nada disso pode derrubar a captura nem o serviço: o que dá para aproveitar entra (cortado e
marcado, se for o caso); o que não dá volta com uma mensagem que diz o que fazer.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from datalake.api.app import create_app
from datalake.config import Settings
from datalake.higiene import MAX_CHARS_CAMPO, limpar_texto
from datalake.servicos import Servicos

from .conftest import Cliente, cabecalho
from .test_esteira import CNJ, HTML_NOVO

ROTA = f"/v1/brutos/tjrn-pje-1g/{CNJ}"


def _cru(cliente: Cliente, tipo: str, corpo: bytes, content_type: str, **params: str) -> object:
    return cliente.http.post(
        f"{ROTA}/{tipo}",
        content=corpo,
        params=params,
        headers={**cabecalho("robo"), "Content-Type": content_type},
    )


def _bruto(cliente: Cliente, bruto_id: int) -> dict:
    r = cliente.get(f"/v1/brutos/{bruto_id}?conteudo=true", "ia")
    assert r.status_code == 200, r.text
    dado: dict = r.json()
    return dado


def test_corpo_cru_html_json_e_texto(cliente: Cliente) -> None:
    r = _cru(
        cliente,
        "capa",
        HTML_NOVO.encode(),
        "text/html; charset=utf-8",
        origem="https://pje.exemplo/consulta",
        etiquetas="cliente_a;novo_processo",
        clientes="a",
    )
    assert r.status_code == 202, r.text  # type: ignore[attr-defined]
    item = _bruto(cliente, r.json()["id"])  # type: ignore[attr-defined]
    assert item["formato"] == "html" and item["conteudo"] == HTML_NOVO
    assert item["origem"] == "https://pje.exemplo/consulta"

    acesso = b'{"sistema": "pje-tjrn-1g", "id_interno": "123"}'
    r = _cru(cliente, "acesso", acesso, "application/json")
    assert _bruto(cliente, r.json()["id"])["formato"] == "json"  # type: ignore[attr-defined]
    # JSON quebrado não é recusado: entra como texto (o script dirá se serve).
    r = _cru(cliente, "andamento", b'{"quebrado": ', "application/json")
    assert r.status_code == 202  # type: ignore[attr-defined]
    assert _bruto(cliente, r.json()["id"])["formato"] == "texto"  # type: ignore[attr-defined]

    cliente.processar()
    acessos = cliente.get(f"/v1/entidades/{CNJ}", "curador").json()
    assert "acesso" in acessos["tipos"]


def test_charset_de_tribunal(cliente: Cliente) -> None:
    texto = "Ação de cobrança — 3ª Vara Cível"
    # Declarado no Content-Type.
    r = _cru(cliente, "nota", texto.encode("cp1252"), "text/plain; charset=windows-1252")
    assert _bruto(cliente, r.json()["id"])["conteudo"] == texto  # type: ignore[attr-defined]
    # Sem charset e não é UTF-8: cai para Windows-1252 em vez de recusar.
    r = _cru(cliente, "nota2", texto.encode("cp1252"), "text/plain")
    assert _bruto(cliente, r.json()["id"])["conteudo"] == texto  # type: ignore[attr-defined]
    # Charset inventado: ignora e tenta UTF-8.
    r = _cru(cliente, "nota3", texto.encode(), "text/plain; charset=nao-existe")
    assert _bruto(cliente, r.json()["id"])["conteudo"] == texto  # type: ignore[attr-defined]


def test_dado_corrompido_nao_derruba(cliente: Cliente) -> None:
    # Escapes JSON válidos que viram nulo e surrogate solto em Python.
    escapes = r"antes\u0000depois \ud800 fim"
    corpo = json.dumps({"chave": f"x:{CNJ}:nota", "conteudo": "@"}).replace("@", escapes)
    r = cliente.http.post(
        "/v1/brutos",
        content=corpo.encode(),
        headers={**cabecalho("robo"), "Content-Type": "application/json"},
    )
    assert r.status_code == 202, r.text
    conteudo = _bruto(cliente, r.json()["id"])["conteudo"]
    assert "\x00" not in conteudo and conteudo.startswith("antesdepois")
    vazio = cliente.post("/v1/brutos", "robo", json={"chave": f"x:{CNJ}:nota", "conteudo": ""})
    assert vazio.status_code == 422
    so_nulos = _cru(cliente, "nota", b"\x00\x00", "text/plain")
    assert so_nulos.status_code == 422  # type: ignore[attr-defined]
    # Rota crua com fonte inválida: 422 com a mensagem, não 500.
    r = cliente.http.post(
        f"/v1/brutos/FONTE INVALIDA/{CNJ}/nota",
        content=b"oi",
        headers={**cabecalho("robo"), "Content-Type": "text/plain"},
    )
    assert r.status_code == 422 and "fonte" in r.text


@pytest.fixture
def pequeno(settings: Settings) -> Iterator[Cliente]:
    s = settings.model_copy(update={"max_bruto_bytes": 2000, "max_requisicao_bytes": 50_000})
    servicos = Servicos(s)
    with TestClient(create_app(s, servicos, tarefas=False)) as client:
        yield Cliente(client, servicos)


def test_texto_grande_e_cortado_json_grande_e_recusado(pequeno: Cliente) -> None:
    grande = "linha de andamento\n" * 500  # ~9,5 KB
    r = _cru(pequeno, "andamento", grande.encode(), "text/plain")
    assert r.status_code == 202, r.text  # type: ignore[attr-defined]
    resposta = r.json()  # type: ignore[attr-defined]
    assert resposta["truncado_de_bytes"] == len(grande.encode())
    item = _bruto(pequeno, resposta["id"])
    assert len(item["conteudo"].encode()) <= 2000
    assert item["metadados"]["truncado_de_bytes"] == len(grande.encode())

    lista = [{"sistema": f"s{i}", "id_interno": str(i)} for i in range(200)]
    r = pequeno.post("/v1/brutos", "robo", json={"chave": f"x:{CNJ}:acesso", "conteudo": lista})
    assert r.status_code == 422 and "envie em partes" in r.text


def test_requisicao_grande_demais(pequeno: Cliente) -> None:
    r = _cru(pequeno, "andamento", b"x" * 60_000, "text/plain")
    assert r.status_code == 413  # type: ignore[attr-defined]
    telemetria = pequeno.get("/v1/telemetria", "ia").json()
    texto = str(telemetria)
    assert (
        "grande demais" in texto and CNJ not in texto
    )  # o caminho (com o CNJ) não vai para a telemetria


def test_campo_gigante_e_cortado_e_marcado() -> None:
    limpo, feito = limpar_texto("a" * (MAX_CHARS_CAMPO + 10))
    assert "truncado" in feito
    assert limpo.startswith("a" * 100) and limpo.endswith(f"{MAX_CHARS_CAMPO + 10} caracteres]")
    assert len(limpo) < MAX_CHARS_CAMPO + 60
