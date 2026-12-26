"""Credenciais dinâmicas não podem ampliar sua própria carteira."""

import json
from typing import Any

from sqlalchemy import select, update

from datalake.schema import auditoria, compartilhamentos

from .conftest import Cliente
from .test_esteira import CNJ, HTML
from .test_mcp import ACEITA, OUTRO, _base, _ferramenta

NOVO = "0801235-94.2024.8.20.0001"  # a base não tem

URL = "/v1/compartilhamentos"
FILA = "/v1/solicitacoes"


def emitir(c: Cliente, nome: str = "a", solicitar: bool = False) -> dict[str, Any]:
    return json.loads(
        _ferramenta(
            c,
            "curador",
            "compartilhar",
            cliente=nome,
            pedidos="revisar" if solicitar else "nao",
        )
    )


def headers(r: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": "Bearer " + r["token"]}


def rpc(c: Cliente, r: dict[str, Any], metodo: str, perfil: str = "", **params: Any) -> Any:
    return c.http.post(
        "/mcp" + (f"?perfil={perfil}" if perfil else ""),
        headers={**ACEITA, **headers(r)},
        json=dict(jsonrpc="2.0", id=1, method=metodo, params=params),
    )


def test_leitura_revogavel(cliente: Cliente) -> None:
    _base(cliente)
    r = emitir(cliente)
    h = headers(r)
    assert cliente.http.get("/v1/entidades/" + CNJ, headers=h).status_code == 200
    assert cliente.http.get("/v1/entidades/" + OUTRO, headers=h).status_code == 404
    for url in [URL, FILA, FILA + ":lote", FILA + ":decidir", "/v1/pedidos:lote", "/v1/brutos"]:
        assert cliente.http.post(url, headers=h, json={}).status_code == 403
    ferramentas = cliente.http.post(
        "/mcp?perfil=completo",
        headers={**ACEITA, **h},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    ).json()["result"]["tools"]
    assert "buscar_processos" in {t["name"] for t in ferramentas}
    escrevem = {t["name"] for t in ferramentas if not t["annotations"]["readOnlyHint"]}
    # O formato dele (D-105) e o aviso de erro (D-107); obter_processos só lê (D-143).
    assert escrevem == {
        "definir_formato",
        "reportar_problema",
    }
    assert r["token"] not in cliente.get(URL).text
    assert cliente.post(URL, "ia", json={"cliente": "a"}).status_code == 403
    assert cliente.post(URL, "supervisor", json={"cliente": "a"}).status_code == 403
    assert cliente.post(f"{URL}/{r['id']}/revogar", json={}).status_code == 200
    assert cliente.http.get("/v1/quem-sou", headers=h).status_code == 401
    assert rpc(cliente, r, "tools/list").status_code == 401
    assert not cliente.get(URL).json()["ativos"]


def test_triagem_cliente(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, solicitar=True)
    b = emitir(cliente, "b", True)
    h = headers(a)
    pub = {"numeroprocessocommascara": NOVO, "texto": "Exemplo DJEN"}
    resposta = rpc(
        cliente, a, "tools/call", name="solicitar_captura", arguments={"publicacao": pub}
    )
    retorno = json.loads(resposta.json()["result"]["content"][0]["text"])
    codigo = retorno["id"]
    assert "Terminou aqui" in retorno.pop("proximo_passo")
    assert cliente.http.post(FILA, headers=h, json={"numero": NOVO}).json() == retorno
    assert (
        cliente.http.post(FILA, headers=h, json={"numero": CNJ, "publicacao": pub}).status_code
        == 422
    )
    assert cliente.http.post(FILA, headers=h, json={"numero": "0" * 20}).status_code == 422
    assert (
        cliente.http.post(
            "/v1/pedidos:lote", headers=h, json={"itens": [{"entidade": NOVO, "peca": "capa"}]}
        ).status_code
        == 403
    )
    assert not cliente.http.get(FILA, headers=headers(b)).json()["itens"]
    assert "publicacao" not in cliente.http.get(FILA, headers=h).text
    assert cliente.get(FILA, "ia").json()["itens"][0]["publicacao"] == pub
    url = f"{FILA}/{codigo}/decidir"
    assert cliente.http.post(url, headers=h, json={"acao": "encaminhar"}).status_code == 403
    decisao = json.loads(
        _ferramenta(cliente, "ia", "decidir_solicitacao", codigo=codigo, acao="encaminhar")
    )
    assert decisao["pedido_id"]
    assert cliente.post(url, "ia", json={"acao": "encaminhar"}).status_code == 409
    assert cliente.http.get(FILA, headers=h).json()["itens"][0]["situacao"] == "capturando"
    # A captura chega, e sem ``liberar`` o cliente continua sem ver.
    cliente.enviar(f"tjrn-pje-1g:{NOVO}:capa", HTML.replace(CNJ, NOVO))
    cliente.processar()
    assert cliente.get("/v1/entidades/" + NOVO).status_code == 200
    assert cliente.http.get("/v1/entidades/" + NOVO, headers=h).status_code == 404
    segundo = cliente.http.post(FILA, headers=headers(b), json={"numero": CNJ}).json()
    assert (
        cliente.post(f"{FILA}/{segundo['id']}/decidir", "ia", json={"acao": "recusar"}).json()[
            "estado"
        ]
        == "recusada"
    )


def test_validade_e_segredo(cliente: Cliente) -> None:
    corpo = {"cliente": "novo", "etiqueta": "carteira_nova"}
    for campo in ({"dias": 0}, {"dias": 366}, {"papel": "ia"}):
        assert cliente.post(URL, json={**corpo, **campo}).status_code == 422
    r = cliente.post(URL, json=corpo)
    assert r.status_code == 201 and "no-store" in r.headers["cache-control"]
    # D-104: outro token do mesmo cliente não é conflito; etiqueta trocada é.
    assert cliente.post(URL, json=corpo).status_code == 201
    assert cliente.post(URL, json={**corpo, "etiqueta": "outra"}).status_code == 409

    async def expirar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            for tabela in (compartilhamentos, auditoria):
                assert r.json()["token"] not in str((await conn.execute(select(tabela))).all())
            await conn.execute(update(compartilhamentos).values(expira=1))

    cliente.http.portal.call(expirar)
    assert cliente.http.get("/v1/quem-sou", headers=headers(r.json())).status_code == 401


def test_escopo_atual_e_eventos(cliente: Cliente) -> None:
    _base(cliente)
    r = emitir(cliente)
    h = headers(r)
    for caminho in [
        "/v1/pessoas/oab:RN123/contatos",
        "/v1/consultas/esquema",
        "/v1/eventos?tipo=contato_novo",
        "/v1/visoes",
    ]:
        assert cliente.http.get(caminho, headers=h).status_code == 403
    assert cliente.http.get("/v1/eventos", headers=h).status_code == 200
    resposta = rpc(cliente, r, "tools/call", name="ficha_processo", arguments={"numero": CNJ})
    assert CNJ in resposta.text and OUTRO not in resposta.text
    assert (
        cliente.http.put(
            "/v1/visoes", headers=h, json={"cliente": "a", "etiqueta": "cliente_b"}
        ).status_code
        == 403
    )
    from .conftest import cabecalho

    cliente.http.put(
        "/v1/visoes",
        headers=cabecalho("curador"),
        json={"cliente": "a", "etiqueta": "cliente_a", "ativa": False},
    ).raise_for_status()
    assert cliente.http.get("/v1/entidades/" + CNJ, headers=h).status_code == 404


def test_reaproveita_pedido_e_reverte_decisao_invalida(cliente: Cliente) -> None:
    _base(cliente)
    pedidos = []
    for nome in ["a", "b"]:
        h = headers(emitir(cliente, nome, True))
        item = {"numero_processo": CNJ.replace("-", "").replace(".", ""), "texto": "Publicação"}
        r = cliente.http.post(FILA, headers=h, json={"publicacao": {"items": [item]}})
        assert r.status_code == 202 and r.json()["numero"] == CNJ
        codigo = r.json()["id"]
        url = f"{FILA}/{codigo}/decidir"
        assert (
            cliente.post(url, "ia", json={"acao": "encaminhar", "peca": "inexistente"}).status_code
            == 422
        )
        pedido = cliente.post(url, "ia", json={"acao": "encaminhar"}).json()["pedido_id"]
        assert pedido
        pedidos.append(pedido)
    assert pedidos[0] == pedidos[1]


def test_sem_pedido_nem_leitura_cruzada(cliente: Cliente) -> None:
    _base(cliente)
    r = emitir(cliente)
    h = headers(r)
    assert cliente.http.post(FILA, headers=h, json={"numero": CNJ}).status_code == 403
    mcp = rpc(cliente, r, "tools/call", name="solicitar_captura", arguments={"numero": CNJ})
    assert mcp.json()["result"]["isError"]
    assert cliente.get(FILA, "ia").json()["itens"] == []
    assert cliente.http.get("/v1/carteira?cliente=b", headers=h).json()["cliente"] == "a"
    assert cliente.http.get("/v1/entidades/" + OUTRO, headers=h).status_code == 404
