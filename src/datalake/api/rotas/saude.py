"""Vida do serviço, quem é o token e as receitas."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import Depends, FastAPI, Query, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from ... import receitas, sobreposicao
from ...db import current_revision, head_revision
from ...pipeline import NaoEncontrado
from .. import capacidades
from ..auth import Identidade, exigir
from .apoio import Contexto, versao

# Quem lê também os guias de quem cuida do serviço (D-352).
EQUIPE = ("ia", "curador", "supervisor", "agente")


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    todos = c.todos

    @app.get("/health", tags=["saúde"])
    async def health() -> JSONResponse:
        """Vivo, com a versão e o commit da imagem (D-77): diz o que estava no ar. 503 se uma
        leitura ou gravação achou defeito no arquivo da base (D-259)."""
        if servicos.db.estragada:
            return JSONResponse({"status": "base_com_defeito", **versao()}, status_code=503)
        aviso = sobreposicao.resumo(servicos.biblioteca)
        return JSONResponse({"status": "ok", **versao(), **({"aviso": aviso} if aviso else {})})

    @app.get("/ready", tags=["saúde"])
    async def ready() -> JSONResponse:
        atual = await asyncio.to_thread(current_revision, settings)
        alvo = await asyncio.to_thread(head_revision, settings)
        pronto = atual == alvo and bool(servicos.biblioteca.scripts or servicos.biblioteca.schemas)
        corpo = {"status": "ready" if pronto else "not_ready", "migracao": atual, "alvo": alvo}
        return JSONResponse(corpo, status_code=200 if pronto else 503)

    @app.get("/v1/capacidades", tags=["saúde"])
    async def minhas_capacidades(
        response: Response,
        ident: Identidade = Depends(exigir("robo", "leitor", "ia", "supervisor")),
    ) -> dict[str, Any]:
        """Ferramentas MCP do token atual, sujeitas ao escopo e às condições de cada recurso."""
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Authorization"
        fora = c.servicos.fora_do_mcp.nomes
        return capacidades.catalogo(ident, settings, c.indice_perfis, fora)

    @app.get("/v1/quem-sou", tags=["saúde"])
    async def quem_sou(
        ident: Identidade = Depends(exigir("robo", "leitor", "ia", "supervisor")),
    ) -> dict[str, Any]:
        """De quem é o acesso e o que ele pode. ``avisos``: por que está lento, ou o que o programa
        repete sem ganhar nada (D-299, D-300)."""
        avisos = c.servicos.ritmo.avisos(ident.conta)
        if ident.papel == "supervisor":
            return {
                "papel": ident.papel,
                "nome": ident.cliente,
                "cliente": None,
                "token": ident.impressao,
            }
        if ident.agente:
            return {
                "papel": "agente",
                "nome": ident.agente.nome,
                "cliente": None,
                "permissoes": sorted(ident.agente.permissoes),
                "fontes": list(ident.agente.fontes),
                "por_dia": ident.agente.por_dia,
                "token": ident.impressao,
                "expira_em": ident.expira_em,
                "dias_restantes": ident.dias_restantes,
                "aviso": ident.aviso_validade,
                "avisos": avisos,
            }
        if ident.compartilhado:
            return {
                "papel": "leitor",
                "cliente": ident.cliente,
                "geral": ident.geral,
                "token": ident.impressao,
                "solicitar": ident.solicitar,
                "pedidos": ident.pedidos,
                "contribuir": ident.contribui,
                "expira_em": ident.expira_em,
                "dias_restantes": ident.dias_restantes,
                "aviso": ident.aviso_validade,
                "avisos": avisos,
                "travado": c.servicos.travas.mensagem(ident.cliente),
            }
        return {
            "papel": ident.papel,
            "cliente": ident.cliente,
            "token": ident.impressao,
            "avisos": avisos,
        }

    @app.get("/v1/receitas", tags=["saúde"], response_model=None)
    async def ver_receitas(
        formato: Literal["md", "json"] = "md",
        q: str | None = Query(
            None, min_length=2, max_length=200, description="o que se quer fazer, em palavras"
        ),
        ident: Identidade = todos,
    ) -> PlainTextResponse | dict[str, Any]:
        """Como fazer cada tarefa comum (enviar dados, cadastrar lote, descoberta, pessoa,
        advogado, IA, exportar e devolver, links...), com o pedido pronto para copiar.

        ``q``: procura por palavras, também nos guias, e traz os cinco mais perto (D-352). O
        ``caso`` de cada um se lê em ``/v1/receitas/{caso}``."""
        if q is not None:
            achadas = receitas.buscar(q, ident.compartilhado, ident.papel in EQUIPE)
            if formato == "json":
                return {"receitas": achadas}
            linhas = [f"- {i['caso']}: {i['titulo']}" for i in achadas] or ["Nada encontrado."]
            return PlainTextResponse("\n".join(linhas) + "\n", media_type="text/markdown")
        if formato == "json":
            return {"receitas": receitas.indice(ident.compartilhado)}
        guia = receitas.do_cliente() if ident.compartilhado else receitas.texto()
        return PlainTextResponse(guia, media_type="text/markdown")

    @app.get("/v1/receitas/{caso}", tags=["saúde"], response_model=None)
    async def ver_receita(caso: str, ident: Identidade = todos) -> PlainTextResponse:
        """Uma receita só (o ``caso`` vem do índice de ``/v1/receitas?formato=json``)."""
        trecho = receitas.receita(caso, ident.compartilhado, ident.papel in EQUIPE)
        if trecho is None:
            raise NaoEncontrado(
                f"receita {caso!r}: procure com /v1/receitas?q=o que você quer fazer"
            )
        return PlainTextResponse(trecho, media_type="text/markdown")
