"""As ferramentas que o dono tirou do MCP desta instalação, pelo uso medido (D-351).

Cada ferramenta ocupa a conversa de todo agente, use ou não. O que sai continua na API e na tela,
e volta com um clique. Fica na memória: a lista de ferramentas é lida a cada conversa.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, insert, select

from .db import Database, inserir
from .schema import auditoria, fora_do_mcp

ACOES = ("tirar", "devolver")


class ForaDoMcp:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.linhas: dict[str, dict[str, Any]] = {}

    async def carregar(self) -> None:
        async with self.db.leitura() as conn:
            linhas = await conn.execute(select(fora_do_mcp))
        self.linhas = {r.nome: {"desde": r.desde, "por": r.por} for r in linhas}

    @property
    def nomes(self) -> frozenset[str]:
        return frozenset(self.linhas)

    async def decidir(self, nomes: Iterable[str], acao: str, token: str, quem: str) -> list[str]:
        """Devolve só o que mudou: tirar de novo o que já está fora não conta nem registra."""
        tirar, agora = acao == "tirar", time.time()
        mudam = sorted(n for n in set(nomes) if (n in self.linhas) != tirar)
        if not mudam:
            return []
        async with self.db.escrita() as conn:
            if tirar:
                linhas = [{"nome": n, "desde": agora, "por": quem[:100]} for n in mudam]
                await conn.execute(inserir(conn, fora_do_mcp).on_conflict_do_nothing(), linhas)
            else:
                await conn.execute(delete(fora_do_mcp).where(fora_do_mcp.c.nome.in_(mudam)))
            await conn.execute(
                insert(auditoria).values(
                    quando=agora,
                    quem=token,
                    acao=f"{acao}_ferramentas",
                    alvo=mudam[0] if len(mudam) == 1 else f"{len(mudam)} ferramentas",
                    detalhes={"ferramentas": mudam},
                )
            )
        await self.carregar()
        return mudam
