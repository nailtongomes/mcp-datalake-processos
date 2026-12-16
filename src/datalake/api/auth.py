"""Tokens por papel (D-10)."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request

from ..config import Settings


@dataclass(frozen=True)
class Identidade:
    papel: str
    cliente: str | None  # só para leitor: escopo de leitura
    impressao: str  # "token:" + 10 hex do SHA-256, nunca o token

    @property
    def escopo(self) -> str | None:
        """Cliente para filtrar leituras; ``None`` quando vê tudo (ia, curador)."""
        return self.cliente if self.papel == "leitor" else None


def impressao(token: str) -> str:
    return "token:" + hashlib.sha256(token.encode()).hexdigest()[:10]


class Autenticador:
    def __init__(self, settings: Settings) -> None:
        self._tokens: list[tuple[bytes, Identidade]] = []
        for entrada in settings.tokens:
            papel, _, token = entrada.partition(":")
            nome, _, cliente = papel.partition("@")
            self._tokens.append(
                (token.encode(), Identidade(nome, cliente or None, impressao(token)))
            )

    def identificar(self, token: str) -> Identidade | None:
        recebido = token.encode()
        achado = None
        for valor, ident in self._tokens:  # percorre todos: tempo constante
            if hmac.compare_digest(valor, recebido):
                achado = ident
        return achado


def exigir(*papeis: str) -> Callable[[Request], Awaitable[Identidade]]:
    """Dependência FastAPI. O curador passa em tudo."""

    async def dependencia(request: Request) -> Identidade:
        cabecalho = request.headers.get("authorization", "")
        esquema, _, token = cabecalho.partition(" ")
        if esquema.lower() != "bearer" or not token:
            raise HTTPException(401, "envie Authorization: Bearer <token>")
        autenticador: Autenticador = request.app.state.autenticador
        ident = autenticador.identificar(token.strip())
        if ident is None:
            raise HTTPException(401, "token inválido")
        if ident.papel != "curador" and ident.papel not in papeis:
            raise HTTPException(403, f"o papel {ident.papel} não pode fazer isto")
        return ident

    return dependencia
