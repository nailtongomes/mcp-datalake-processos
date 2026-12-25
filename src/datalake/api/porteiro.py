"""O corpo da requisição tem prazo, tamanho e dono (D-196).

Sem isto, quem abrisse uma conexão e nunca terminasse de mandar o corpo a deixava aberta para
sempre, e quem não tem código nenhum fazia o serviço guardar dezenas de megabytes por chamada.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from ..config import Settings
from .auth import Autenticador

Escopo = MutableMapping[str, Any]
Receber = Callable[[], Awaitable[MutableMapping[str, Any]]]
Enviar = Callable[[MutableMapping[str, Any]], Awaitable[None]]
App = Callable[[Escopo, Receber, Enviar], Awaitable[None]]

SEM_CONFERIR = 1024 * 1024  # daqui em diante, só com um código que vale
MINIMO_POR_SEGUNDO = 1024  # depois da folga, abaixo disso a conexão está parada, não lenta


ANALISE = "/v1/analises/ficha"


def teto(settings: Settings, caminho: str) -> int:
    """O maior corpo que a rota recebe. A análise sem gravar tem o dela (D-233)."""
    geral = settings.max_requisicao_bytes
    return min(geral, settings.analise_max_bytes) if caminho == ANALISE else geral


class Interrompida(Exception):
    def __init__(self, status: int, detalhe: str) -> None:
        super().__init__(detalhe)
        self.status, self.detalhe = status, detalhe


class Porteiro:
    def __init__(self, app: App, settings: Settings, autenticador: Autenticador) -> None:
        self.app, self.settings, self.autenticador = app, settings, autenticador

    async def _tem_codigo(self, scope: Escopo) -> bool:
        cabecalhos = dict(scope["headers"])
        esquema, _, token = cabecalhos.get(b"authorization", b"").decode("latin-1").partition(" ")
        if esquema.lower() != "bearer" or not token:
            return False
        ip = (scope.get("client") or ("?",))[0]
        try:
            return await self.autenticador.entrar(token.strip(), ip) is not None
        except HTTPException as exc:
            raise Interrompida(exc.status_code, str(exc.detail)) from exc

    async def __call__(self, scope: Escopo, receive: Receber, send: Enviar) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        inicio, folga = time.monotonic(), self.settings.corpo_parado_seconds
        recebido = 0
        acabou = conferido = comecou = False

        async def receber() -> MutableMapping[str, Any]:
            nonlocal recebido, acabou, conferido
            if acabou:
                return await receive()
            resta = folga + recebido / MINIMO_POR_SEGUNDO - (time.monotonic() - inicio)
            try:
                async with asyncio.timeout(max(0.001, min(folga, resta))):
                    parte = await receive()
            except TimeoutError as exc:
                raise Interrompida(408, "o corpo da requisição não chegou inteiro a tempo") from exc
            recebido += len(parte.get("body") or b"")
            acabou = parte["type"] != "http.request" or not parte.get("more_body")
            maximo = teto(self.settings, scope["path"])
            if recebido > maximo:
                raise Interrompida(413, f"requisição maior que {maximo} bytes")
            if recebido > SEM_CONFERIR and not conferido:
                if not await self._tem_codigo(scope):
                    raise Interrompida(401, "envie Authorization: Bearer <token>")
                conferido = True
            return parte

        async def enviar(mensagem: MutableMapping[str, Any]) -> None:
            nonlocal comecou
            comecou = True
            await send(mensagem)

        try:
            await self.app(scope, receber, enviar)
        except Interrompida as exc:
            if comecou:
                raise
            # O resto do corpo ficaria na conexão e viraria a próxima requisição.
            await JSONResponse(
                {"detail": exc.detalhe}, status_code=exc.status, headers={"Connection": "close"}
            )(scope, receive, send)
