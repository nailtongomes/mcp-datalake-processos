"""O dono tira do MCP a ferramenta que ninguém usa, pela tela, e a devolve (D-351)."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from sqlalchemy import insert, select

from datalake import uso
from datalake.api.declaracao import CURADORIA, FERRAMENTAS, NA_TELA, ONDE_DEVOLVER, nao_sai
from datalake.fora_do_mcp import ForaDoMcp
from datalake.schema import auditoria, fora_do_mcp, usos

from .conftest import TOKENS, Cliente, cabecalho
from .test_autonomia import ferramentas
from .test_compartilhamentos import rpc

ROTA = "/v1/ferramentas"


def _no_banco(c: Cliente, *comandos: Any) -> list[Any]:
    async def rodar() -> list[Any]:
        async with c.servicos.db.escrita() as conn:
            r = [await conn.execute(q) for q in comandos][-1]
            return list(r) if r.returns_rows else []

    return asyncio.run(rodar())


def _ver(c: Cliente, papel: str = "curador", **filtros: Any) -> dict[str, Any]:
    r = c.http.get(ROTA, params=filtros, headers=cabecalho(papel))
    assert r.status_code == 200, r.text
    corpo: dict[str, Any] = r.json()
    return corpo


def _item(d: dict[str, Any], nome: str) -> dict[str, Any]:
    return next(i for i in d["itens"] if i["nome"] == nome)


def _decidir(c: Cliente, acao: str, *nomes: str, papel: str = "curador") -> Any:
    corpo = {"ferramentas": list(nomes), "acao": acao}
    return c.http.put(ROTA, json=corpo, headers=cabecalho(papel))


def _chamar(c: Cliente, nome: str, papel: str = "ia", **argumentos: Any) -> dict[str, Any]:
    r = rpc(c, {"token": TOKENS[papel]}, "tools/call", name=nome, arguments=argumentos)
    resultado: dict[str, Any] = r.json()["result"]
    return resultado


def test_tirar_some_da_lista_recusa_a_chamada_e_volta(cliente: Cliente) -> None:
    antes = _ver(cliente)
    r = _decidir(cliente, "tirar", "listar_conflitos", "casos_para_ia")
    assert r.status_code == 200 and r.json()["mudou"] == ["casos_para_ia", "listar_conflitos"]
    pesos = sum(_item(antes, n)["peso"] for n in ("listar_conflitos", "casos_para_ia"))
    assert r.json()["peso_da_lista"] == antes["peso_da_lista"] - pesos
    assert _item(r.json(), "listar_conflitos")["fora"]["por"].startswith("curador")

    for papel in ("ia", "curador"):
        assert not {"listar_conflitos", "casos_para_ia"} & ferramentas(cliente, TOKENS[papel])
        capacidades = cliente.http.get("/v1/capacidades", headers=cabecalho(papel)).json()
        assert "listar_conflitos" not in capacidades["ferramentas"]
        dito = _chamar(cliente, "listar_conflitos", papel)
        texto = dito["content"][0]["text"]
        assert dito["isError"] and "Nada foi feito" in texto and ONDE_DEVOLVER in texto
        assert NA_TELA["listar_conflitos"] in texto
    assert "pela API" in _chamar(cliente, "casos_para_ia")["content"][0]["text"]
    # A rota da API e a tela continuam.
    assert cliente.http.get("/v1/conflitos", headers=cabecalho("ia")).status_code == 200

    # Repetir não registra de novo, e devolver traz de volta.
    assert _decidir(cliente, "tirar", "listar_conflitos").json()["mudou"] == []
    r = _decidir(cliente, "devolver", "listar_conflitos", "casos_para_ia")
    assert r.json()["peso_da_lista"] == antes["peso_da_lista"]
    assert "listar_conflitos" in ferramentas(cliente, TOKENS["ia"])
    assert not _chamar(cliente, "listar_conflitos").get("isError")
    feitos = _no_banco(
        cliente,
        select(auditoria.c.acao, auditoria.c.detalhes).where(
            auditoria.c.acao.like("%_ferramentas")
        ),
    )
    assert [a for a, _ in feitos] == ["tirar_ferramentas", "devolver_ferramentas"]
    assert feitos[0].detalhes == {"ferramentas": ["casos_para_ia", "listar_conflitos"]}


def test_o_guia_e_a_fila_do_dia_nao_mandam_usar_o_que_saiu(cliente: Cliente) -> None:
    inicio = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    }

    def guia(papel: str) -> str:
        r = rpc(cliente, {"token": TOKENS[papel]}, "initialize", **inicio).json()
        return str(r["result"]["instructions"])

    assert "O dono tirou do MCP" not in guia("ia")
    solto = "texto que nenhum parser entende"
    cliente.enviar("tjrn-pje-1g:0800001-11.2024.8.20.0001:capa", solto)
    cliente.processar()
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    usada = next(i for i in fila if i["ferramenta"] and not nao_sai(i["ferramenta"]))
    _decidir(cliente, "tirar", usada["ferramenta"])
    assert f"O dono tirou do MCP desta instalação: {usada['ferramenta']}." in guia("ia")
    assert "O dono tirou" not in guia("leitor_a")  # o cliente não precisa saber
    depois = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert [i["ferramenta"] for i in depois if i["tipo"] == usada["tipo"]] == [None]
    texto = _chamar(cliente, "o_que_fazer_hoje", "curador")["content"][0]["text"]
    assert usada["ferramenta"] not in texto and "no painel" in texto


def test_o_que_e_da_rotina_e_do_cliente_nao_sai(cliente: Cliente) -> None:
    fixas = {n for n in FERRAMENTAS if nao_sai(n)}
    assert {"obter_processos", "vigiar", "registrar_busca", "o_que_fazer_hoje"} <= fixas
    do_cliente = ferramentas(cliente, TOKENS["leitor_a"])
    assert do_cliente <= fixas
    r = _decidir(cliente, "tirar", "listar_conflitos", "vigiar")
    assert r.status_code == 409 and "vigiar" in r.text
    assert _item(_ver(cliente), "listar_conflitos")["fora"] is None  # nada saiu pela metade
    assert {i["nome"] for i in _ver(cliente)["itens"] if i["fixa"]} == fixas


def test_so_o_curador_decide_e_nome_errado_nao_passa(cliente: Cliente) -> None:
    for papel in ("ia", "robo", "leitor_a"):
        assert _decidir(cliente, "tirar", "listar_conflitos", papel=papel).status_code == 403
    for papel in ("robo", "leitor_a"):
        assert cliente.http.get(ROTA, headers=cabecalho(papel)).status_code == 403
    r = _decidir(cliente, "tirar", "nao_existe")
    assert r.status_code == 422 and "nao_existe" in r.text
    assert _decidir(cliente, "apagar", "listar_conflitos").status_code == 422
    assert _decidir(cliente, "tirar").status_code == 422


def test_a_tela_mostra_uso_peso_e_desde_quando_conta(cliente: Cliente) -> None:
    d = _ver(cliente, "ia")
    assert d["dias_contados"] == 1 and d["dias"] == 90
    assert not [i["faz"] for i in d["itens"] if i["faz"].startswith(("(", "Curador", "IA"))]
    assert all(i["peso"] > 0 and i["faz"] for i in d["itens"]) and len(d["itens"]) == len(
        FERRAMENTAS
    )
    da_lista = sum(i["peso"] for i in d["itens"] if CURADORIA in FERRAMENTAS[i["nome"]].perfis)
    assert d["peso_da_lista"] == da_lista
    _chamar(cliente, "listar_conflitos")
    _chamar(cliente, "listar_conflitos", "curador")
    i = _item(_ver(cliente), "listar_conflitos")
    assert (i["chamadas"], i["acessos"], i["ultimo_dia"]) == (2, 2, uso.desde(1))

    antigo = {"dia": uso.desde(41), "token": "token:x", "quem": "ia", "erros": 0}
    _no_banco(
        cliente,
        insert(usos).values(**antigo, canal="mcp", nome="casos_para_ia", n=7),
        insert(usos).values(**antigo, canal="api", nome="consultar_sql", n=9),
    )
    d = _ver(cliente)
    assert d["dias_contados"] == 41 and _item(d, "casos_para_ia")["chamadas"] == 7
    assert _item(d, "consultar_sql")["chamadas"] == 0  # rota da API não é ferramenta
    assert _item(_ver(cliente, dias=30), "casos_para_ia")["chamadas"] == 0
    # O que ninguém chama vem primeiro, do mais pesado ao mais leve.
    ordem = [(i["chamadas"], -i["peso"]) for i in d["itens"]]
    assert ordem == sorted(ordem)


def test_fica_guardado_e_o_nome_que_deixou_de_existir_nao_atrapalha(cliente: Cliente) -> None:
    _decidir(cliente, "tirar", "consultar_sql")
    velho = {"nome": "ferramenta_de_antes", "desde": 1.0, "por": "curador"}
    _no_banco(cliente, insert(fora_do_mcp).values(**velho))
    outro = ForaDoMcp(cliente.servicos.db)
    asyncio.run(outro.carregar())
    assert outro.nomes == {"consultar_sql", "ferramenta_de_antes"}
    asyncio.run(cliente.servicos.fora_do_mcp.carregar())
    assert len(_ver(cliente)["itens"]) == len(FERRAMENTAS)
    fora = cliente.http.get("/v1/telemetria/consumo", headers=cabecalho("ia")).json()["uso"]
    assert "consultar_sql" not in fora["sem_uso"]["ferramentas"]  # já se decidiu sobre ela


@pytest.mark.parametrize("nome", sorted(NA_TELA))
def test_cada_endereco_na_tela_existe(cliente: Cliente, nome: str) -> None:
    assert nome in FERRAMENTAS
    html = cliente.http.get("/ui").text
    nomes = set(re.findall(r'data-aba="\w+"[^>]*>([^<]+?)\s*<', html))
    nomes |= set(re.findall(r'"?([\wçãúê ]+)"?: \["\w+"', html)) | {"Hoje"}
    ultimo = NA_TELA[nome].split(" › ")[-1]
    primeira = re.split(r",| e ", ultimo)[0]
    assert primeira in nomes, NA_TELA[nome]
