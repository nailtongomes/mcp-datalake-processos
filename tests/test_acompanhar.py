"""Acompanhar o serviço: para quem vai cada item do dia, quando chamar a IA de desenvolvimento e o
que cada acesso fez (D-245)."""

from __future__ import annotations

import inspect
import re
import time
from typing import Any

import pytest
from sqlalchemy import insert

from datalake import curadoria
from datalake.schema import auditoria

from .conftest import Cliente
from .test_agentes import _executar
from .test_compartilhamentos import emitir, headers
from .test_esteira import CAPA, HTML
from .test_mcp import OUTRO, _ferramenta, _rpc

DIA = 86_400
RESUMO = "/v1/auditoria/resumo"


def _hoje(c: Cliente) -> dict[str, Any]:
    r = c.get("/v1/curadoria/hoje")
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def _sinais(c: Cliente, textos: list[str]) -> None:
    for texto in textos:
        r = c.post("/v1/sinais", "ia", json={"categoria": "dado_errado", "texto": texto})
        assert r.status_code in (200, 201), r.text


def test_cada_item_vai_para_quem_resolve(cliente: Cliente) -> None:
    cliente.servicos.settings.backup_diario = False
    cliente.enviar(f"tjrn-pje-2g:{OUTRO}:capa", "<html><p>layout que ninguém conhece</p></html>")
    cliente.processar()
    _sinais(cliente, ["classe trocada"])
    pedido = {"numero": OUTRO}
    r = cliente.http.post(
        "/v1/solicitacoes", headers=headers(emitir(cliente, solicitar=True)), json=pedido
    )
    assert r.status_code == 202, r.text
    itens = {i["tipo"]: i for i in _hoje(cliente)["itens"]}
    assert itens["solicitacoes"]["para"] == "ia"
    assert itens["formatos"]["para"] == itens["avisos"]["para"] == "desenvolvimento"
    assert itens["configuracao"]["para"] == "curador"
    # O que vai para a IA do dia a dia tem ferramenta, e ela enxerga essa ferramenta.
    lista = _rpc(cliente, "ia", "tools/list", {}, "completo").json()["result"]["tools"]
    dela = {t["name"] for t in lista}
    assert all(i["ferramenta"] in dela for i in itens.values() if i["para"] == "ia")


def test_o_que_so_o_curador_decide_nunca_vai_para_uma_ia() -> None:
    fonte = inspect.getsource(curadoria)
    conhecidos = set(re.findall(r'_item\(\s*"(\w+)"', fonte)) | {"erro_interno"}
    assert conhecidos >= curadoria.IA_DO_DIA | curadoria.IA_DE_DESENVOLVIMENTO
    for tipo in curadoria.IA_DO_DIA | curadoria.IA_DE_DESENVOLVIMENTO:
        assert curadoria._item(tipo, 1, "", 1, [], None, {}, decide="curador")["para"] == "curador"
    # Tipo que ninguém classificou espera uma pessoa.
    assert curadoria._item("tipo_novo", 1, "", 1, [], None, {})["para"] == "curador"


def _dev(tipo: str, total: int = 1) -> dict[str, Any]:
    return curadoria._item(tipo, 2, "Algo mudou", total, [], None, {})


@pytest.mark.parametrize(
    ("itens", "paradas", "chamar"),
    [
        ([], 0, "nao"),
        ([_dev("parciais", 50)], 50, "nao"),  # trabalho da outra IA não conta
        ([_dev("formatos")], 9, "pode_esperar"),
        ([_dev("formatos")], 10, "agora"),
        ([_dev("avisos", 4)], 0, "pode_esperar"),
        ([_dev("avisos", 5)], 0, "agora"),
        ([_dev("scripts_fora_do_repositorio", 9)], 0, "pode_esperar"),
        ([_dev("avisos"), _dev("controles")], 0, "agora"),
        ([_dev("erro_interno")], 0, "agora"),
    ],
)
def test_quando_chamar_a_ia_de_desenvolvimento(
    itens: list[dict[str, Any]], paradas: int, chamar: str
) -> None:
    r = curadoria.chamar_desenvolvimento(itens, paradas)
    assert r["chamar"] == chamar and r["motivo"]


def test_a_ia_do_dia_a_dia_avisa_que_vale_chamar(cliente: Cliente) -> None:
    _sinais(cliente, ["um só"])
    assert _hoje(cliente)["desenvolvimento"]["chamar"] == "pode_esperar"
    assert "Vale chamar" not in _ferramenta(cliente, "ia", "o_que_fazer_hoje")
    _sinais(cliente, [f"campo errado de número {i}" for i in range(4)])
    assert _hoje(cliente)["desenvolvimento"]["chamar"] == "agora"
    assert "Vale chamar a IA de desenvolvimento" in _ferramenta(cliente, "ia", "o_que_fazer_hoje")


def test_o_que_cada_acesso_fez(cliente: Cliente) -> None:
    corpo = {"agente": "operador", "permissoes": ["enviar"], "dias": 30}
    r = cliente.post("/v1/compartilhamentos", json=corpo)
    assert r.status_code in (200, 201), r.text
    do_agente = {"Authorization": f"Bearer {r.json()['token']}"}
    envio = {"chave": CAPA, "conteudo": HTML}
    r = cliente.http.post("/v1/brutos", headers=do_agente, json=envio)
    assert r.status_code < 300, r.text
    # Fora da janela, e o que o serviço faz sozinho, não entram.
    velha = {"quem": "token:velho", "acao": "anotar", "quando": time.time() - 9 * DIA}
    _executar(cliente, insert(auditoria).values(**velha))
    _executar(cliente, insert(auditoria).values(quem="sistema", acao="x", quando=time.time()))

    acessos = cliente.get(RESUMO).json()["acessos"]
    por_nome = {a["nome"]: a for a in acessos}
    assert set(por_nome) == {"curador", "agente:operador"}
    assert por_nome["agente:operador"]["acoes"] == {"capturas": 1}
    assert por_nome["curador"]["acoes"]["criar_compartilhamento"] == 1
    assert [a["ultima"] for a in acessos] == sorted((a["ultima"] for a in acessos), reverse=True)
    assert "token:velho" in {a["quem"] for a in cliente.get(f"{RESUMO}?dias=30").json()["acessos"]}
    # A auditoria mostra de quem é e filtra por ele.
    itens = cliente.get(f"/v1/auditoria?quem={por_nome['curador']['quem']}").json()["itens"]
    assert itens and {i["nome"] for i in itens} == {"curador"}
    # De quem é cada acesso, só o curador sabe.
    vistos = cliente.get("/v1/auditoria", "supervisor").json()["itens"]
    assert vistos and {i["nome"] for i in vistos} == {None}
    for papel in ("ia", "robo", "leitor_a"):
        assert cliente.get(RESUMO, papel).status_code == 403
        assert cliente.get("/v1/auditoria", papel).status_code == 403


def test_a_pagina_nao_depende_de_fora(cliente: Cliente) -> None:
    """A CSP barra fonte, imagem e script de outro endereço: o painel tem de viver sem eles."""
    html = cliente.http.get("/ui").text
    estilo = html[html.index("<style>") : html.index("</style>")]
    assert "http" not in estilo and "@import" not in estilo and "@font-face" not in estilo
    assert not re.search(r'<(?:script|link|img)[^>]+(?:src|href)="(?:https?:)?//', html)
