"""As ferramentas do agente que trabalha sozinho (D-178) e a do trabalho para um cliente (D-265).
Só chamam a API (D-49)."""

from __future__ import annotations

import json
from typing import Any, Literal
from urllib.parse import quote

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
        tipo: Literal["pedidos", "parser", "fonte", "leitura", "fiscal"] | None = None,
        sistema: str | None = None,
        n: int = 5,
        exceto: list[str] | None = None,
    ) -> str | CallToolResult:
        """O trabalho mais útil, reservado para você, com tudo e o ``como``:
        ``pedidos``, ``parser`` quebrado, ``fonte`` que piorou, ``leitura`` de textos ou
        ``fiscal``, um processo a conferir. ``n``: quantos por vez; ``exceto``: chaves que não quer.
        ``tarefa`` nula: pare."""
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
            "certo",
            "defeito",
        ]
        | None = None,
        chave: str | None = None,
        motivo: str | None = None,
        reabrir: list[str] | None = None,
        caderno: str | None = None,
    ) -> str | CallToolResult:
        """O que não deu. Pedidos: ``ids`` e ``resultado``: nao_encontrado tenta outro sistema;
        sem_acesso (segredo) e inexistente encerram; erro repete; fora_do_ar e login_vencido
        param a fonte. O resto: ``chave`` e ``motivo``.
        ``reabrir``: pausa:<sistema> que voltou ou, só curador, tarefa devolvida. Fiscal:
        ``chave``, certo ou defeito, ``motivo``; e o ``caderno`` inteiro."""
        return await postar(
            ctx,
            "/v1/tarefas:devolver",
            ids=ids,
            resultado=resultado,
            chave=chave,
            motivo=motivo,
            reabrir=reabrir,
            caderno=caderno,
        )

    @declarar(
        servidor,
        "registro",
        "listar_trabalhos",
        "salvar_trabalho",
        "ver_trabalho",
        "o_que_falta_no_trabalho",
        "responder_trabalho",
        "planilha_do_trabalho",
        "entregar_trabalho",
        perfis="curadoria",
        longa=True,
    )
    async def trabalho(
        ctx: Context,
        nome: str | None = None,
        cliente: str | None = None,
        processos: list[str] | None = None,
        perguntas: list[dict[str, Any] | str] | None = None,
        ver: Literal["situacao", "respostas", "capturas", "planilha"] = "situacao",
        respostas: list[dict[str, Any]] | None = None,
        entregar: bool = False,
    ) -> str | CallToolResult:
        """Lista de processos com perguntas de um cliente, aproveitando o que já se respondeu. Sem
        ``nome``: os trabalhos e as perguntas guardadas. ``processos`` e ``perguntas`` abrem ou
        mudam; pergunta: o nome de uma guardada ou {nome, texto, tipo, opcoes, le, usa}. ``ver``:
        o que falta em ``respostas`` (10 por vez) ou ``capturas``, ou a ``planilha``.
        ``respostas``: [{numero, pergunta, valor, trecho, marca}], com a frase copiada; valor
        nulo: não consta. ``entregar``: guarda o que foi ao cliente. Muitos processos:
        receitas(caso="trabalho"), na máquina da pessoa."""
        if nome is None:
            r = (await api.chamar(ctx, "GET", "/v1/trabalhos"))[1]
            return r.text if r.status_code == 200 else erro(r)
        base = "/v1/trabalhos/" + quote(nome, safe="")
        if respostas:
            itens = {"fonte": "ia-mcp", "itens": respostas}
            return await postar(ctx, base + "/respostas", **itens)
        if entregar:
            r = (await api.chamar(ctx, "POST", base + "/entregas"))[1]
            if r.status_code != 200:
                return erro(r)
            d = r.json()
            guardar = ("entrega", "repetida", "sem_resposta", "mudou", "entraram", "sairam")
            return json.dumps({k: d[k] for k in guardar if k in d}, ensure_ascii=False)
        if cliente or processos or perguntas:
            return await postar(
                ctx,
                "/v1/trabalhos",
                nome=nome,
                cliente=cliente,
                processos=processos,
                perguntas=perguntas,
            )
        if ver == "situacao":
            r = (await api.chamar(ctx, "GET", base))[1]
        elif ver == "planilha":
            r = (await api.chamar(ctx, "GET", base + "/planilha"))[1]
        else:
            params = {"o_que": ver, "limite": 10 if ver == "respostas" else 200}
            r = (await api.chamar(ctx, "GET", base + "/faltam", params=params))[1]
        return r.text if r.status_code == 200 else erro(r)
