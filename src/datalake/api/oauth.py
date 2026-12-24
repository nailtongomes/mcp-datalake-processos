"""Conectar colando só o endereço: OAuth 2.1 em cima do código de acesso (D-140).

O aplicativo descobre estes endereços sozinho a partir do 401 de ``/mcp``, se registra, abre a
página onde a pessoa digita o código de acesso e recebe um acesso próprio. Não há cadastro de
usuário: quem tem o código, entra; quem gera e revoga o código é o curador, no painel.

O registro não grava nada: o ``client_id`` carrega o nome e os endereços de retorno. Registrar é
aberto a qualquer um, então guardar não protegeria nada, e uma rota aberta que grava é convite a
encher o banco. A defesa é a página, que mostra para onde o acesso vai, e o PKCE obrigatório.
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select

from .. import conexoes
from ..erros import NaoEncontrado
from ..schema import compartilhamentos
from ..servicos import Servicos
from .auth import Autenticador, Identidade, exigir, ip_de

MAX_CORPO = 32_768
MAX_RETORNOS = 12
MAX_CLIENT_ID = 4_000
LOCAL = ("localhost", "127.0.0.1", "::1")
_ESQUEMA = re.compile(r"[a-z][a-z0-9+.-]{1,40}")
# Nenhum destes é um aplicativo esperando a resposta: executam ou mostram o que vem no endereço.
_PROIBIDOS = {"javascript", "data", "vbscript", "file", "about", "blob", "ftp", "ws", "wss"}
_DESAFIO = re.compile(r"[A-Za-z0-9_-]{43}")
_SEM_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
# Sem form-action: o navegador o aplica também ao redirecionamento que devolve a pessoa ao
# aplicativo, e a volta seria bloqueada. A página só escreve o que passou por html.escape.
_CSP = (
    "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; "
    "frame-ancestors 'none'"
)


def origem(request: Request) -> str:
    """``https://endereco`` deste serviço, sem barra no fim."""
    fixa: str = request.app.state.settings.url_publica
    return (fixa or str(request.base_url)).rstrip("/")


# --- Aplicativo -----------------------------------------------------------------------------


def _retorno_ok(uri: Any) -> bool:
    if not isinstance(uri, str) or not 8 <= len(uri) <= 500 or not uri.isascii():
        return False
    if any(c <= " " or c in "\\\"'<>`" for c in uri):
        return False
    try:
        u = urlsplit(uri)
        maquina = u.hostname
    except ValueError:
        return False
    if u.fragment or u.username or u.password or not _ESQUEMA.fullmatch(u.scheme):
        return False
    if u.scheme == "https":
        return bool(maquina)
    if u.scheme == "http":
        return maquina in LOCAL
    return u.scheme not in _PROIBIDOS


def _montar_id(nome: str, retornos: list[str]) -> str:
    texto = json.dumps([nome, retornos], ensure_ascii=False, separators=(",", ":"))
    return "app_" + base64.urlsafe_b64encode(texto.encode()).decode().rstrip("=")


def _ler_id(client_id: str) -> tuple[str, list[str]] | None:
    if not client_id.startswith("app_") or len(client_id) > MAX_CLIENT_ID:
        return None
    try:
        miolo = client_id[4:]
        texto = base64.b64decode(miolo + "=" * (-len(miolo) % 4), altchars=b"-_", validate=True)
        nome, retornos = json.loads(texto)
    except (binascii.Error, ValueError, TypeError):
        return None
    if not isinstance(nome, str) or not isinstance(retornos, list) or not retornos:
        return None
    return (_nome(nome), retornos) if all(map(_retorno_ok, retornos)) else None


def _nome(texto: Any) -> str:
    limpo = " ".join("".join(c for c in str(texto or "") if c.isprintable()).split())
    return limpo[:80] or "Aplicativo sem nome"


def _combina(pedido: str, registrado: str) -> bool:
    """Igual, ou na própria máquina da pessoa, onde a porta muda a cada vez (RFC 8252)."""
    if pedido == registrado:
        return True
    a, b = urlsplit(pedido), urlsplit(registrado)
    return (
        a.scheme == b.scheme == "http"
        and a.hostname == b.hostname
        and a.hostname in LOCAL
        and (a.path, a.query) == (b.path, b.query)
    )


def _destino(uri: str) -> str:
    u = urlsplit(uri)
    if u.scheme == "https":
        return u.netloc
    return "um programa neste computador" if u.scheme == "http" else f"o aplicativo {u.scheme}:"


async def _corpo(request: Request) -> bytes:
    corpo = b""
    async for pedaco in request.stream():
        corpo += pedaco
        if len(corpo) > MAX_CORPO:
            raise HTTPException(413, "pedido grande demais")
    return corpo


async def _formulario(request: Request) -> dict[str, str]:
    campos = parse_qs((await _corpo(request)).decode("utf-8", "replace"), keep_blank_values=False)
    return {k: v[0] for k, v in campos.items()}


# --- Página ---------------------------------------------------------------------------------

_PAGINA = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>Conectar · Datalake de processos</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg"><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f8fafc;color:#101d33;
font:17px/1.5 Arial,sans-serif}}main{{width:min(460px,92%);margin:8vh auto;background:#fff;
border:1px solid #cdd4e0;border-radius:12px;padding:28px}}h1{{font-size:26px;line-height:1.15;
margin:0 0 14px;letter-spacing:-.5px;overflow-wrap:anywhere}}p{{margin:0 0 16px;color:#485971}}
b{{color:#101d33;overflow-wrap:anywhere}}label{{display:block;font-weight:700}}
input{{width:100%;margin:8px 0 16px;padding:13px;font:inherit;border:1px solid #8a97ab;
border-radius:8px}}button{{width:100%;padding:14px;font:inherit;font-weight:700;color:#fff;
background:#1547cb;border:0;border-radius:8px;cursor:pointer}}
:focus-visible{{outline:3px solid #b24b05;outline-offset:3px}}.erro{{color:#a11212;font-weight:700}}
small{{display:block;margin-top:16px;color:#485971}}.cancelar{{display:block;text-align:center;
margin-top:14px;color:#1547cb}}</style></head><body><main>{miolo}</main></body></html>"""


def _pagina(miolo: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        _PAGINA.format(miolo=miolo),
        status,
        headers={"Content-Security-Policy": _CSP, **_SEM_CACHE},
    )


def _recusa(texto: str) -> HTMLResponse:
    return _pagina(
        f"<h1>Não deu para conectar</h1><p>{html.escape(texto)}</p>"
        "<p>Volte ao aplicativo e tente conectar de novo.</p>",
        400,
    )


def _pedir_codigo(p: dict[str, str], nome: str, retorno: str, erro: str = "") -> HTMLResponse:
    escondidos = "".join(
        f'<input type="hidden" name="{k}" value="{html.escape(p[k])}">' for k in _CAMPOS if k in p
    )
    cancelar = _voltar(retorno, {"error": "access_denied", "state": p.get("state")})
    return _pagina(
        f"<h1>Conectar {html.escape(nome)}</h1>"
        f"<p>Este aplicativo vai poder consultar os processos do seu acesso e pedir capturas. "
        f"O acesso será entregue a <b>{html.escape(_destino(retorno))}</b>.</p>"
        + (f'<p class="erro" role="alert">{html.escape(erro)}</p>' if erro else "")
        + f'<form method="post" action="/oauth/autorizar">{escondidos}'
        '<label for="codigo">Código de acesso</label>'
        '<input id="codigo" name="codigo" type="password" autocomplete="off" required '
        'autofocus spellcheck="false" placeholder="dlr_...">'
        "<button>Conectar</button></form>"
        f'<a class="cancelar" href="{html.escape(cancelar)}">Cancelar</a>'
        "<small>Só continue se foi você quem começou esta conexão, agora, no aplicativo acima. "
        "O código foi enviado por quem compartilhou os processos com você. O aplicativo não o "
        "recebe: ganha um acesso próprio, que pode ser desligado sem trocar o código.</small>",
        401 if erro else 200,
    )


_CAMPOS = (
    "response_type",
    "client_id",
    "redirect_uri",
    "code_challenge",
    "code_challenge_method",
    "state",
    "scope",
    "resource",
)


def _voltar(retorno: str, campos: dict[str, str | None]) -> str:
    junta = "&" if urlsplit(retorno).query else "?"
    return retorno + junta + urlencode({k: v for k, v in campos.items() if v})


def _erro_token(codigo: str, texto: str, status: int = 400) -> JSONResponse:
    return JSONResponse(
        {"error": codigo, "error_description": texto}, status_code=status, headers=_SEM_CACHE
    )


def registrar(app: FastAPI, servicos: Servicos, auditar: Callable[..., Awaitable[None]]) -> None:
    db = servicos.db

    async def conhecido(segredo: str) -> bool:
        async with db.leitura() as conn:
            return await conexoes.conhecido(conn, segredo)

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    @app.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    def recurso_protegido(request: Request) -> dict[str, Any]:
        base = origem(request)
        return {
            "resource": f"{base}/mcp",
            "authorization_servers": [base],
            "bearer_methods_supported": ["header"],
            "resource_name": "Datalake de processos",
            "resource_documentation": f"{base}/conectar",
        }

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    @app.get("/.well-known/oauth-authorization-server/mcp", include_in_schema=False)
    def servidor_de_autorizacao(request: Request) -> dict[str, Any]:
        base = origem(request)
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/autorizar",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/registrar",
            "revocation_endpoint": f"{base}/oauth/revogar",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "authorization_response_iss_parameter_supported": True,
            "service_documentation": f"{base}/conectar",
        }

    @app.post("/oauth/registrar", include_in_schema=False)
    async def registrar_aplicativo(request: Request) -> JSONResponse:
        """RFC 7591. Todo aplicativo é público: quem prova que é o mesmo é o PKCE."""
        try:
            corpo = json.loads(await _corpo(request))
        except ValueError:
            corpo = None
        retornos = corpo.get("redirect_uris") if isinstance(corpo, dict) else None
        if not isinstance(retornos, list) or not 1 <= len(retornos) <= MAX_RETORNOS:
            return _erro_token("invalid_redirect_uri", f"informe de 1 a {MAX_RETORNOS} endereços")
        if not all(map(_retorno_ok, retornos)):
            return _erro_token(
                "invalid_redirect_uri",
                "use https, http só em localhost, ou o esquema próprio do aplicativo",
            )
        assert isinstance(corpo, dict)
        nome = _nome(corpo.get("client_name"))
        client_id = _montar_id(nome, retornos)
        if len(client_id) > MAX_CLIENT_ID:
            return _erro_token("invalid_client_metadata", "endereços de retorno longos demais")
        return JSONResponse(
            {
                "client_id": client_id,
                "client_id_issued_at": int(time.time()),
                "client_name": nome,
                "redirect_uris": retornos,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
            status_code=201,
            headers=_SEM_CACHE,
        )

    def conferir(p: dict[str, str], base: str) -> tuple[str, str] | Response:
        """(nome, retorno) ou a resposta de erro. Endereço de retorno que não confere nunca
        recebe nada: o erro aparece aqui mesmo."""
        aplicativo = _ler_id(p.get("client_id", ""))
        if aplicativo is None:
            return _recusa("O aplicativo não se identificou.")
        nome, registrados = aplicativo
        retorno = p.get("redirect_uri") or (registrados[0] if len(registrados) == 1 else "")
        if not _retorno_ok(retorno) or not any(_combina(retorno, r) for r in registrados):
            return _recusa("O endereço de retorno não é o que o aplicativo registrou.")
        erro = ""
        if p.get("response_type") != "code":
            erro = "unsupported_response_type"
        elif p.get("code_challenge_method") != "S256" or not _DESAFIO.fullmatch(
            p.get("code_challenge", "")
        ):
            erro = "invalid_request"
        if erro:
            campos = {"error": erro, "state": p.get("state"), "iss": base}
            if erro == "invalid_request":
                campos["error_description"] = "PKCE S256 obrigatorio"
            return RedirectResponse(_voltar(retorno, campos), 303, headers=_SEM_CACHE)
        return nome, retorno

    @app.get("/oauth/autorizar", include_in_schema=False)
    def pagina_de_autorizacao(request: Request) -> Response:
        p = {k: v[:MAX_CLIENT_ID] for k, v in request.query_params.items() if v}
        certo = conferir(p, origem(request))
        return certo if isinstance(certo, Response) else _pedir_codigo(p, *certo)

    @app.post("/oauth/autorizar", include_in_schema=False)
    async def autorizar(request: Request) -> Response:
        p = await _formulario(request)
        base = origem(request)
        certo = conferir(p, base)
        if isinstance(certo, Response):
            return certo
        nome, retorno = certo
        codigo = p.pop("codigo", "").strip().removeprefix("Bearer ").strip()
        autenticador: Autenticador = request.app.state.autenticador
        ident = await autenticador.entrar(codigo, ip_de(request))
        if (
            ident is None
            or not (ident.compartilhado or ident.agente)
            or not codigo.startswith("dlr_")
        ):
            request.app.state.medidor.falha_autenticacao(ip_de(request))
            motivo = "Código não reconhecido. Confira se copiou inteiro."
            if ident is not None:
                motivo = "Este é um token da equipe: use-o no cabeçalho, como diz /conectar."
            elif (vencido := await autenticador.motivo_recusa(codigo)).startswith("token vencido"):
                motivo = vencido.replace("token", "Código", 1) + "."
            return _pedir_codigo(p, nome, retorno, motivo)
        async with db.escrita() as conn:
            dono = await conn.scalar(
                select(compartilhamentos.c.id).where(
                    compartilhamentos.c.digest == conexoes.resumo(codigo)
                )
            )
            assert dono is not None
            resposta = await conexoes.iniciar(
                conn,
                compartilhamento_id=dono,
                aplicativo=nome,
                destino=_destino(retorno)[:200],
                client_id=p["client_id"],
                desafio=p["code_challenge"],
                retorno=retorno,
            )
        await auditar(servicos, ident, "conectar_aplicativo", nome, {"destino": _destino(retorno)})
        volta = _voltar(retorno, {"code": resposta, "state": p.get("state"), "iss": base})
        return RedirectResponse(volta, 303, headers=_SEM_CACHE)

    @app.post("/oauth/token", include_in_schema=False)
    async def emitir_token(request: Request) -> JSONResponse:
        p = await _formulario(request)
        client_id = p.get("client_id") or _do_basic(request.headers.get("authorization", ""))
        if _ler_id(client_id) is None:
            return _erro_token("invalid_client", "aplicativo não registrado", 401)
        tipo = p.get("grant_type")
        if tipo not in ("authorization_code", "refresh_token"):
            return _erro_token("unsupported_grant_type", "authorization_code ou refresh_token")
        segredo = p.get("code" if tipo == "authorization_code" else "refresh_token", "")
        r = None
        if await conhecido(segredo):
            async with db.escrita() as conn:
                if tipo == "authorization_code":
                    r = await conexoes.trocar(
                        conn, segredo, client_id, p.get("redirect_uri"), p.get("code_verifier", "")
                    )
                else:
                    r = await conexoes.renovar(conn, segredo, client_id)
        if r is None:
            return _erro_token("invalid_grant", "vencido, já usado ou revogado: conecte de novo")
        return JSONResponse(r, headers=_SEM_CACHE)

    @app.post("/oauth/revogar", include_in_schema=False)
    async def revogar_token(request: Request) -> Response:
        """RFC 7009: responde igual, exista o token ou não."""
        p = await _formulario(request)
        if await conhecido(p.get("token", "")):
            async with db.escrita() as conn:
                await conexoes.revogar(conn, p.get("token", ""))
        return Response(status_code=200, headers=_SEM_CACHE)

    @app.delete("/v1/conexoes/{codigo}", tags=["clientes"])
    async def desligar_conexao(
        codigo: int, ident: Identidade = Depends(exigir())
    ) -> dict[str, Any]:
        """Curador. Desliga um aplicativo; o código de acesso e os outros continuam valendo."""
        async with db.escrita() as conn:
            aplicativo = await conexoes.encerrar(conn, codigo)
        if aplicativo is None:
            raise NaoEncontrado("conexão não encontrada")
        await auditar(servicos, ident, "desligar_conexao", aplicativo)
        return {"desligada": codigo, "aplicativo": aplicativo}


def _do_basic(cabecalho: str) -> str:
    """Há aplicativo que manda o client_id no Basic mesmo sem ter segredo."""
    esquema, _, valor = cabecalho.partition(" ")
    if esquema.lower() != "basic":
        return ""
    try:
        return unquote(base64.b64decode(valor).decode().partition(":")[0])
    except (binascii.Error, UnicodeDecodeError):
        return ""
