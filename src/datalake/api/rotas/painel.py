"""A tela única de curadoria e da carteira. O código dela fica em ``api/ui/``, um arquivo por
assunto, e sai daqui numa página só: sem etapa de build e sem pedido extra do navegador."""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from .apoio import Contexto, versao_em_texto

PASTA = Path(__file__).parent.with_name("ui")
# A ordem importa: ``comum`` declara OPERACAO, as ``telas-*`` a preenchem e ``partida`` liga tudo.
SCRIPTS = (
    "base",
    "processos",
    "ficha",
    "resumida",
    "comum",
    "telas-processos",
    "telas-clientes",
    "telas-agentes",
    "telas-vigilancia",
    "telas-scripts",
    "telas-operacao",
    "partida",
)


@lru_cache(maxsize=1)
def pagina() -> str:
    def ler(nome: str) -> str:
        return (PASTA / nome).read_text(encoding="utf-8").rstrip("\n")

    script = "\n\n".join(ler(f"{nome}.js") for nome in SCRIPTS)
    html = ler("pagina.html").replace("__ESTILO__", ler("estilo.css"))
    return html.replace("__SCRIPT__", script).replace("__VERSAO__", versao_em_texto())


def registrar(app: FastAPI, c: Contexto) -> None:
    @app.get("/ui", include_in_schema=False)
    async def ui() -> HTMLResponse:
        """Tela única para curadoria e para a carteira do cliente: o token fica só na aba do
        navegador (sessionStorage), a página só chama a própria API. A CSP com nonce barra
        script injetado por dado de tribunal exibido na tela (D-77)."""
        nonce = secrets.token_urlsafe(16)
        html = pagina().replace("<script>", f'<script nonce="{nonce}">')
        csp = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'"
        )
        return HTMLResponse(
            html, headers={"Content-Security-Policy": csp, "Cache-Control": "no-store"}
        )
