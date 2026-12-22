"""Conectar colando só o endereço, com o código de acesso (D-140)."""

from __future__ import annotations

import json
import re
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import httpx2  # o cliente do SDK usa este
import pytest
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.shared.auth import OAuthClientMetadata
from sqlalchemy import select, update

from datalake import conexoes as regra
from datalake.schema import auditoria, conexoes

from .conftest import TOKENS, Cliente
from .test_consumo_cliente import emitir
from .test_esteira import CNJ
from .test_mcp import ACEITA, OUTRO, _base

VOLTA = "https://claude.ai/api/mcp/auth_callback"
LISTAR = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


def registrar(c: Cliente, *voltas: Any, nome: str = "Claude") -> httpx.Response:
    corpo = {"client_name": nome, "redirect_uris": list(voltas or (VOLTA,))}
    return c.http.post("/oauth/registrar", json=corpo)


def pedido(c: Cliente, volta: str = VOLTA, **extra: str) -> tuple[dict[str, str], str]:
    """Os parâmetros que o aplicativo põe no endereço, e o segredo do PKCE."""
    verificador = secrets.token_urlsafe(48)
    return {
        "response_type": "code",
        "client_id": registrar(c, volta).json()["client_id"],
        "redirect_uri": volta,
        "code_challenge": regra.desafio_de(verificador),
        "code_challenge_method": "S256",
        "state": "estado-do-aplicativo",
        **extra,
    }, verificador


def aprovar(c: Cliente, p: dict[str, str], codigo: str) -> httpx.Response:
    r: httpx.Response = c.http.post(
        "/oauth/autorizar", data={**p, "codigo": codigo}, follow_redirects=False
    )
    return r


def volta_de(r: httpx.Response) -> dict[str, str]:
    assert r.status_code == 303, r.text
    return dict(parse_qsl(urlsplit(r.headers["location"]).query))


def trocar(c: Cliente, p: dict[str, str], code: str, verificador: str) -> httpx.Response:
    return token(
        c,
        grant_type="authorization_code",
        code=code,
        client_id=p["client_id"],
        redirect_uri=p["redirect_uri"],
        code_verifier=verificador,
    )


def token(c: Cliente, **campos: str) -> httpx.Response:
    r: httpx.Response = c.http.post("/oauth/token", data=campos)
    assert r.headers["cache-control"] == "no-store"
    return r


def conectar(c: Cliente, acesso: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    p, verificador = pedido(c)
    code = volta_de(aprovar(c, p, acesso["token"]))["code"]
    r = trocar(c, p, code, verificador)
    assert r.status_code == 200, r.text
    return r.json(), p


def status(c: Cliente, chave: str, caminho: str = "/v1/quem-sou") -> int:
    r = c.http.get(caminho, headers={"Authorization": f"Bearer {chave}"})
    return int(r.status_code)


def banco(c: Cliente, comando: Any) -> Any:
    async def fazer() -> Any:
        async with c.servicos.db.escrita() as conn:
            r = await conn.execute(comando)
            return r.mappings().all() if r.returns_rows else None

    return c.http.portal.call(fazer)  # type: ignore[union-attr]


# --- O caminho inteiro ------------------------------------------------------------------------


def test_o_cliente_oficial_do_mcp_conecta_so_com_o_endereco(cliente: Cliente) -> None:
    """O cliente OAuth do SDK faz a descoberta, o registro, a troca e a chamada sozinho."""
    _base(cliente)
    acesso = emitir(cliente)
    ida: list[str] = []

    class Guarda:
        tokens: Any = None
        aplicativo: Any = None

        async def get_tokens(self) -> Any:
            return self.tokens

        async def set_tokens(self, tokens: Any) -> None:
            self.tokens = tokens

        async def get_client_info(self) -> Any:
            return self.aplicativo

        async def set_client_info(self, client_info: Any) -> None:
            self.aplicativo = client_info

    async def abrir(url: str) -> None:
        ida.append(url)

    async def usar() -> tuple[int, dict[str, Any]]:
        base = "http://localhost"
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=cliente.http.app), base_url=base
        ) as navegador:

            async def pessoa() -> AuthorizationCodeResult:
                pagina = await navegador.get(ida[0])
                assert pagina.status_code == 200 and "Conectar Agente" in pagina.text
                campos = dict(re.findall(r'name="(\w+)" value="([^"]*)"', pagina.text))
                campos = {k: v.replace("&amp;", "&") for k, v in campos.items()}
                r = await navegador.post(
                    "/oauth/autorizar", data={**campos, "codigo": acesso["token"]}
                )
                q = dict(parse_qsl(urlsplit(r.headers["location"]).query))
                return AuthorizationCodeResult(code=q["code"], state=q["state"], iss=q["iss"])

            auth = OAuthClientProvider(
                f"{base}/mcp",
                OAuthClientMetadata(
                    client_name="Agente", redirect_uris=["http://localhost:3030/callback"]
                ),
                Guarda(),
                abrir,
                pessoa,
            )
            r = await navegador.post("/mcp", json=LISTAR, headers=ACEITA, auth=auth)
            return r.status_code, r.json()

    codigo, corpo = cliente.http.portal.call(usar)
    assert codigo == 200 and len(ida) == 1
    assert "obter_processos" in {t["name"] for t in corpo["result"]["tools"]}


def test_o_401_diz_por_onde_entrar(cliente: Cliente) -> None:
    r = cliente.http.post("/mcp", json=LISTAR, headers=ACEITA)
    onde = re.search(r'resource_metadata="([^"]+)"', r.headers["www-authenticate"])
    assert r.status_code == 401 and onde and "invalid_token" not in r.headers["www-authenticate"]
    recurso = cliente.http.get(urlsplit(onde[1]).path).json()
    assert recurso["resource"].endswith("/mcp")
    raiz = cliente.http.get("/.well-known/oauth-protected-resource").json()
    assert raiz == recurso
    servidor = cliente.http.get("/.well-known/oauth-authorization-server").json()
    assert servidor["issuer"] == recurso["authorization_servers"][0]
    assert servidor["code_challenge_methods_supported"] == ["S256"]
    assert servidor["token_endpoint_auth_methods_supported"] == ["none"]
    r = cliente.http.post("/mcp", json=LISTAR, headers={**ACEITA, "Authorization": "Bearer nada"})
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]


def test_endereco_publico_configurado_vence_o_da_chamada(cliente: Cliente) -> None:
    cliente.servicos.settings.url_publica = "https://datalake.exemplo/"
    d = cliente.http.get("/.well-known/oauth-protected-resource").json()
    assert d["resource"] == "https://datalake.exemplo/mcp"


def test_a_conexao_enxerga_o_mesmo_que_o_codigo(cliente: Cliente) -> None:
    _base(cliente)
    acesso = emitir(cliente)
    t, _ = conectar(cliente, acesso)
    assert (
        t["token_type"] == "Bearer" and regra.VALE_ACESSO - 5 < t["expires_in"] <= regra.VALE_ACESSO
    )
    eu = {k: cliente.http.get("/v1/quem-sou", headers={"Authorization": f"Bearer {k}"}).json()
          for k in (acesso["token"], t["access_token"])}  # fmt: skip
    assert eu[acesso["token"]] == eu[t["access_token"]]
    assert status(cliente, t["access_token"], f"/v1/entidades/{CNJ}") == 200
    assert status(cliente, t["access_token"], f"/v1/entidades/{OUTRO}") == 404
    assert status(cliente, t["access_token"], "/v1/compartilhamentos") == 403
    # A renovação não abre a API, e nenhum segredo fica no banco ou na auditoria.
    assert status(cliente, t["refresh_token"]) == 401
    guardado = json.dumps([dict(r) for r in banco(cliente, select(conexoes))], default=str)
    feitos = json.dumps([dict(r) for r in banco(cliente, select(auditoria))], default=str)
    for segredo in (acesso["token"], t["access_token"], t["refresh_token"]):
        assert segredo not in guardado and segredo not in feitos
    assert "conectar_aplicativo" in feitos


# --- Quem desliga -----------------------------------------------------------------------------


def test_revogar_o_codigo_derruba_as_conexoes(cliente: Cliente) -> None:
    _base(cliente)
    acesso = emitir(cliente)
    t, p = conectar(cliente, acesso)
    r = cliente.post(f"/v1/compartilhamentos/{acesso['id']}/revogar")
    assert r.status_code == 200 and banco(cliente, select(conexoes)) == []
    assert status(cliente, t["access_token"]) == 401
    r = token(
        cliente,
        grant_type="refresh_token",
        refresh_token=t["refresh_token"],
        client_id=p["client_id"],
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_codigo_vencido_para_a_conexao_e_renovar_volta(cliente: Cliente) -> None:
    from datalake.schema import compartilhamentos as t_comp

    _base(cliente)
    acesso = emitir(cliente)
    t, p = conectar(cliente, acesso)
    banco(cliente, update(t_comp).values(expira=int(time.time()) - 60))
    assert status(cliente, t["access_token"]) == 401
    r = aprovar(cliente, p, acesso["token"])
    assert r.status_code == 401 and "vencido" in r.text
    url = f"/v1/compartilhamentos/{acesso['id']}"
    curador = {"Authorization": f"Bearer {TOKENS['curador']}"}
    assert cliente.http.patch(url, headers=curador, json={"dias": 30}).status_code == 200
    assert status(cliente, t["access_token"]) == 200


def test_o_curador_ve_e_desliga_um_aplicativo_so(cliente: Cliente) -> None:
    _base(cliente)
    acesso = emitir(cliente)
    um, _ = conectar(cliente, acesso)
    outro, _ = conectar(cliente, acesso)
    [ativo] = cliente.get("/v1/compartilhamentos").json()["ativos"]
    assert [a["aplicativo"] for a in ativo["aplicativos"]] == ["Claude", "Claude"]
    assert ativo["aplicativos"][0]["destino"] == "claude.ai"
    alvo = min(a["id"] for a in ativo["aplicativos"])
    for papel, esperado in (("ia", 403), ("curador", 200), ("curador", 404)):
        r = cliente.http.delete(
            f"/v1/conexoes/{alvo}", headers={"Authorization": f"Bearer {TOKENS[papel]}"}
        )
        assert r.status_code == esperado, papel
    assert status(cliente, um["access_token"]) == 401
    assert status(cliente, outro["access_token"]) == 200
    # O próprio aplicativo também se desliga; token desconhecido recebe a mesma resposta.
    for chave in (outro["access_token"], "dla_nada"):
        assert cliente.http.post("/oauth/revogar", data={"token": chave}).status_code == 200
    assert status(cliente, outro["access_token"]) == 401
    assert status(cliente, acesso["token"]) == 200


# --- Renovar ----------------------------------------------------------------------------------


def _renovar(c: Cliente, p: dict[str, str], renovacao: str) -> httpx.Response:
    return token(c, grant_type="refresh_token", refresh_token=renovacao, client_id=p["client_id"])


def test_renovar_troca_os_dois_e_repetir_logo_devolve_o_mesmo(cliente: Cliente) -> None:
    """Dois processos do mesmo agente renovam ao mesmo tempo: os dois têm de continuar dentro."""
    _base(cliente)
    t, p = conectar(cliente, emitir(cliente))
    a = _renovar(cliente, p, t["refresh_token"]).json()
    b = _renovar(cliente, p, t["refresh_token"]).json()
    assert a["access_token"] == b["access_token"] and a["refresh_token"] == b["refresh_token"]
    assert a["access_token"] != t["access_token"]
    assert status(cliente, t["access_token"]) == 401 and status(cliente, a["access_token"]) == 200
    assert _renovar(cliente, p, a["refresh_token"]).status_code == 200


def test_reusar_renovacao_antiga_encerra_a_conexao(cliente: Cliente) -> None:
    _base(cliente)
    t, p = conectar(cliente, emitir(cliente))
    a = _renovar(cliente, p, t["refresh_token"]).json()
    banco(cliente, update(conexoes).values(renovada_em=time.time() - regra.TOLERANCIA - 1))
    assert _renovar(cliente, p, t["refresh_token"]).status_code == 400
    assert status(cliente, a["access_token"]) == 401


def test_acesso_vence_e_outro_aplicativo_nao_renova(cliente: Cliente) -> None:
    _base(cliente)
    t, p = conectar(cliente, emitir(cliente))
    banco(cliente, update(conexoes).values(acesso_expira=time.time() - 1))
    assert status(cliente, t["access_token"]) == 401
    outro = {**p, "client_id": registrar(cliente, VOLTA, nome="Outro").json()["client_id"]}
    assert _renovar(cliente, outro, t["refresh_token"]).status_code == 400
    assert _renovar(cliente, p, t["refresh_token"]).status_code == 200


# --- O que não entra --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "volta",
    [
        "http://site.exemplo/volta",
        "javascript:alert(1)//",
        "data:text/html,oi",
        "https://a@b.exemplo/",
        "https://exemplo.com/#x",
        "https://exemplo.com/a b",
        'https://exemplo.com/"onload',
        "https:///sem-maquina",
        "nada",
        7,
    ],
)
def test_endereco_de_retorno_perigoso_e_recusado(cliente: Cliente, volta: Any) -> None:
    r = registrar(cliente, volta)
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize("corpo", [b"", b"[]", b"{", b'{"redirect_uris": []}'])
def test_registro_malformado(cliente: Cliente, corpo: bytes) -> None:
    r = cliente.http.post("/oauth/registrar", content=corpo)
    assert r.status_code == 400


def test_registro_aceita_programa_local_e_esquema_proprio(cliente: Cliente) -> None:
    voltas = ("http://127.0.0.1:8080/cb", "cursor://anysphere.cursor-mcp/oauth/callback")
    r = registrar(cliente, *voltas)
    assert r.status_code == 201 and r.json()["token_endpoint_auth_method"] == "none"
    p, _ = pedido(cliente)
    p["client_id"] = r.json()["client_id"]
    # A porta do programa local muda a cada vez; o caminho e a máquina, não.
    for volta, certo in (
        ("http://127.0.0.1:51234/cb", True),
        ("http://127.0.0.1:51234/outro", False),
        ("http://localhost:8080/cb", False),
        (voltas[1], True),
        ("cursor://outro/oauth/callback", False),
    ):
        r = cliente.http.get("/oauth/autorizar", params={**p, "redirect_uri": volta})
        assert r.status_code == (200 if certo else 400), volta


def test_retorno_que_nao_confere_nunca_recebe_nada(cliente: Cliente) -> None:
    acesso = emitir(cliente)
    p, _ = pedido(cliente)
    for troca in (
        {"redirect_uri": "https://golpe.exemplo/"},
        {"client_id": "app_invalido"},
        {"client_id": "outro"},
        {"client_id": "app_" + "A" * 5000},
    ):
        for r in (
            cliente.http.get("/oauth/autorizar", params={**p, **troca}, follow_redirects=False),
            aprovar(cliente, {**p, **troca}, acesso["token"]),
        ):
            assert r.status_code == 400 and "location" not in r.headers


def test_erro_do_aplicativo_volta_para_ele(cliente: Cliente) -> None:
    p, _ = pedido(cliente)
    for troca, erro in (
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": "curto"}, "invalid_request"),
    ):
        r = cliente.http.get("/oauth/autorizar", params={**p, **troca}, follow_redirects=False)
        q = volta_de(r)
        assert q["error"] == erro and q["state"] == p["state"]


def test_a_pagina_mostra_para_quem_e_escapa_o_nome(cliente: Cliente) -> None:
    r = registrar(cliente, "https://app.exemplo/volta", nome="<script>x</script>\n" + "a" * 200)
    p, _ = pedido(cliente)
    p |= {"client_id": r.json()["client_id"], "redirect_uri": "https://app.exemplo/volta"}
    p["state"] = '"><img src=x>'
    pagina = cliente.http.get("/oauth/autorizar", params=p)
    assert "app.exemplo" in pagina.text and "&lt;script&gt;" in pagina.text
    assert "<script" not in pagina.text and "<img" not in pagina.text
    assert "default-src 'none'" in pagina.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in pagina.headers["content-security-policy"]
    assert "access_denied" in pagina.text


def test_codigo_errado_nao_entra_e_o_da_equipe_e_explicado(cliente: Cliente) -> None:
    p, _ = pedido(cliente)
    for codigo, texto in (
        ("", "não reconhecido"),
        ("dlr_" + "x" * 43, "não reconhecido"),
        (TOKENS["ia"], "token da equipe"),
        (TOKENS["leitor_a"], "token da equipe"),
    ):
        r = aprovar(cliente, p, codigo)
        assert r.status_code == 401 and texto in r.text and "location" not in r.headers
        assert not codigo or codigo not in r.text
    assert banco(cliente, select(conexoes)) == []


def test_o_acesso_de_um_aplicativo_nao_conecta_outro(cliente: Cliente) -> None:
    _base(cliente)
    t, p = conectar(cliente, emitir(cliente))
    assert aprovar(cliente, p, t["access_token"]).status_code == 401


def test_codigo_de_uso_unico(cliente: Cliente) -> None:
    _base(cliente)
    acesso = emitir(cliente)
    p, verificador = pedido(cliente)
    code = volta_de(aprovar(cliente, p, acesso["token"]))["code"]
    # Quem interceptou o código não tem a prova; e a tentativa dele inutiliza o código.
    assert trocar(cliente, p, code, "x" * 64).json()["error"] == "invalid_grant"
    assert trocar(cliente, p, code, verificador).status_code == 400
    # Usado duas vezes: a segunda também derruba o que a primeira recebeu.
    p, verificador = pedido(cliente)
    code = volta_de(aprovar(cliente, p, acesso["token"]))["code"]
    t = trocar(cliente, p, code, verificador).json()
    assert status(cliente, t["access_token"]) == 200
    assert trocar(cliente, p, code, verificador).status_code == 400
    assert status(cliente, t["access_token"]) == 401
    # Vencido, ou com outro endereço de retorno.
    for campos in ({"codigo_expira": time.time() - 1}, {"retorno": "https://outro.exemplo/"}):
        p, verificador = pedido(cliente)
        code = volta_de(aprovar(cliente, p, acesso["token"]))["code"]
        banco(cliente, update(conexoes).values(**campos))
        assert trocar(cliente, p, code, verificador).status_code == 400


def test_token_de_quem_nao_se_registrou_e_tipo_desconhecido(cliente: Cliente) -> None:
    p, _ = pedido(cliente)
    r = token(cliente, grant_type="refresh_token", refresh_token="x")
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    r = token(cliente, grant_type="password", client_id=p["client_id"])
    assert r.json()["error"] == "unsupported_grant_type"
    # Há aplicativo que manda o client_id no Basic, sem segredo.
    r = cliente.http.post(
        "/oauth/token", data={"grant_type": "refresh_token"}, auth=(p["client_id"], "")
    )
    assert r.json()["error"] == "invalid_grant"
    r = cliente.http.post(
        "/oauth/token", data={"grant_type": "x"}, headers={"Authorization": "Basic %%%"}
    )
    assert r.status_code == 401
    grande = "x" * 40_000
    assert cliente.http.post("/oauth/token", data={"a": grande}).status_code == 413
    assert cliente.http.post("/oauth/registrar", json={"a": grande}).status_code == 413


def test_ha_um_teto_de_aplicativos_por_codigo(cliente: Cliente, monkeypatch: Any) -> None:
    monkeypatch.setattr(regra, "MAX_POR_CODIGO", 2)
    _base(cliente)
    acesso = emitir(cliente)
    chaves = [conectar(cliente, acesso)[0]["access_token"] for _ in range(3)]
    assert [status(cliente, k) for k in chaves] == [401, 200, 200]
