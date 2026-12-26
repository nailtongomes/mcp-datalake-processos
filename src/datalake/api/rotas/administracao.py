"""Configuração, manutenção e auditoria."""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from ...manutencao import descartar_corpos
from ...schema import auditoria, brutos
from ..auth import Autenticador, Identidade
from .apoio import Contexto, auditar, versao


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    leitura_operacional = c.leitura_operacional
    curador = c.curador
    publicador = c.publicador

    async def nomes_para(ident: Identidade, conn: AsyncConnection) -> dict[str, str]:
        """De quem é cada acesso, só para o curador: identifica clientes."""
        if ident.papel != "curador":
            return {}
        autenticador: Autenticador = app.state.autenticador
        return await autenticador.nomes(conn)

    @app.get("/v1/configuracao", tags=["saúde"])
    async def ver_configuracao(_: Identidade = curador) -> dict[str, Any]:
        """Versão no ar e a configuração arriscada (D-77), o mesmo de
        ``datalake verificar-config``. Nunca mostra token."""
        from ...verificacao import como_dict, verificar_config

        return {
            **versao(),
            "avisos": como_dict(verificar_config(settings, c.medidor.endereco_errado)),
        }

    @app.post("/v1/biblioteca/recarregar", tags=["biblioteca"])
    async def recarregar(ident: Identidade = publicador) -> dict[str, Any]:
        """Relê os pacotes (depois de um ``git pull``) sem reiniciar."""
        info = await servicos.recarregar_biblioteca()
        await auditar(servicos, ident, "recarregar_biblioteca", None, info["scripts_novos"])
        return info

    @app.post("/v1/manutencao", tags=["biblioteca"])
    async def manutencao(ident: Identidade = curador) -> dict[str, Any]:
        resultado = await descartar_corpos(servicos.db)
        await auditar(servicos, ident, "manutencao", None, resultado)
        return resultado

    @app.get("/v1/auditoria", tags=["biblioteca"])
    async def ver_auditoria(
        limite: int = Query(100, ge=1, le=1000),
        acao: str | None = Query(None, description="só esta ação (ex.: suspeito, higiene)"),
        alvo: str | None = Query(None, description="só este alvo (chave ou entidade)"),
        quem: str | None = Query(None, description="só este acesso (token:… ou sistema)"),
        ident: Identidade = leitura_operacional(),
    ) -> dict[str, Any]:
        """O que foi feito, do mais novo para o mais antigo. ``nome`` diz de quem é o acesso."""
        consulta = select(auditoria).order_by(auditoria.c.id.desc()).limit(limite)
        if acao:
            consulta = consulta.where(auditoria.c.acao == acao)
        if alvo:
            consulta = consulta.where(auditoria.c.alvo == alvo)
        if quem:
            consulta = consulta.where(auditoria.c.quem == quem)
        async with servicos.db.leitura() as conn:
            linhas = (await conn.execute(consulta)).all()
            nomes = await nomes_para(ident, conn)
        return {"itens": [{**x._mapping, "nome": nomes.get(x.quem)} for x in linhas]}

    @app.get("/v1/auditoria/resumo", tags=["biblioteca"])
    async def resumo_da_auditoria(
        dias: int = Query(7, ge=1, le=30), ident: Identidade = curador
    ) -> dict[str, Any]:
        """O que cada acesso fez nos últimos dias: ações e capturas entregues, do mais recente para
        o mais antigo (D-245). Conta até as 5.000 ações mais novas; o painel mostra em Hoje."""
        desde = time.time() - dias * 86_400
        a, b = auditoria.c, brutos.c
        novas = select(a.quem, a.acao, a.quando).order_by(a.id.desc()).limit(5_000).subquery().c
        n = func.count().label("n")
        feito = (
            select(novas.quem, novas.acao, n, func.max(novas.quando).label("ultima"))
            .where(novas.quando >= desde, novas.quem != "sistema")
            .group_by(novas.quem, novas.acao)
        )
        capturas = (
            select(b.robo.label("quem"), n, func.max(b.recebido_em).label("ultima"))
            .where(b.recebido_em >= desde, b.robo.is_not(None))
            .group_by(b.robo)
        )
        acessos: dict[str, dict[str, Any]] = {}
        async with servicos.db.leitura() as conn:
            nomes = await nomes_para(ident, conn)
            linhas = [
                *(await conn.execute(feito)).mappings(),
                *({**r, "acao": "capturas"} for r in (await conn.execute(capturas)).mappings()),
            ]
        for r in linhas:
            x = acessos.setdefault(
                r["quem"],
                {"quem": r["quem"], "nome": nomes.get(r["quem"]), "acoes": {}, "ultima": 0},
            )
            x["acoes"][r["acao"]] = r["n"]
            x["ultima"] = max(x["ultima"], r["ultima"])
        return {"dias": dias, "acessos": sorted(acessos.values(), key=lambda x: -x["ultima"])}
