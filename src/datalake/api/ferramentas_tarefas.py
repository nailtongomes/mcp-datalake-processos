"""As duas ferramentas do agente que trabalha sozinho (D-178). Só chamam a API (D-49)."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult

from .declaracao import declarar
from .servidor_mcp import Api, erro


def registrar(servidor: MCPServer, api: Api) -> None:
    async def postar(ctx: Context, caminho: str, **dados: Any) -> str | CallToolResult:
        corpo = {k: v for k, v in dados.items() if v is not None}
        r = (await api.chamar(ctx, "POST", caminho, json=corpo))[1]
        return r.text if r.status_code == 200 else erro(r)

    @declarar(servidor, "registro", "proxima_tarefa", perfis="curadoria parsers")
    async def proxima_tarefa(
        ctx: Context,
        tipo: Literal["pedidos", "parser", "fonte", "leitura"] | None = None,
        sistema: str | None = None,
        n: int = 5,
        exceto: list[str] | None = None,
    ) -> str | CallToolResult:
        """O trabalho mais útil de agora, reservado para você, com tudo junto e o ``como``:
        ``pedidos``, ``parser`` quebrado, ``fonte`` que piorou ou ``leitura`` de textos. ``n``:
        pedidos ou processos por vez; ``exceto``: chaves que não quer. ``tarefa`` nula: pare."""
        return await postar(
            ctx, "/v1/tarefas:proxima", tipo=tipo, sistema=sistema, n=n, exceto=exceto
        )

    @declarar(servidor, "registro", "devolver_tarefa", perfis="curadoria parsers")
    async def devolver_tarefa(
        ctx: Context,
        ids: list[int] | None = None,
        resultado: Literal[
            "nao_encontrado",
            "sem_acesso",
            "inexistente",
            "erro",
            "fora_do_ar",
            "login_vencido",
            "devolvido",
        ]
        | None = None,
        chave: str | None = None,
        motivo: str | None = None,
        reabrir: list[str] | None = None,
    ) -> str | CallToolResult:
        """O que não deu para fazer. Pedidos: ``ids`` e ``resultado``: nao_encontrado tenta outro
        sistema; sem_acesso (segredo de justiça) e inexistente encerram e avisam o cliente; erro
        repete; fora_do_ar e login_vencido param a fonte. O resto: ``chave`` e ``motivo``.
        ``reabrir``: pausa:<sistema> que voltou ou, só curador, tarefa devolvida."""
        return await postar(
            ctx,
            "/v1/tarefas:devolver",
            ids=ids,
            resultado=resultado,
            chave=chave,
            motivo=motivo,
            reabrir=reabrir,
        )
