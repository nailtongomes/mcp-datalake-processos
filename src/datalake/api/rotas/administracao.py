"""Configuração, manutenção e auditoria."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query
from sqlalchemy import select

from ...manutencao import descartar_corpos
from ...schema import auditoria
from ..auth import Identidade
from .apoio import Contexto, auditar, versao


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    leitura_operacional = c.leitura_operacional
    curador = c.curador
    publicador = c.publicador

    @app.get("/v1/configuracao", tags=["saúde"])
    async def ver_configuracao(_: Identidade = curador) -> dict[str, Any]:
        """Versão no ar e a configuração arriscada (D-77), o mesmo de
        ``datalake verificar-config``. Nunca mostra token."""
        from ...verificacao import como_dict, verificar_config

        return {**versao(), "avisos": como_dict(verificar_config(settings))}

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
        _: Identidade = leitura_operacional(),
    ) -> dict[str, Any]:
        consulta = select(auditoria).order_by(auditoria.c.id.desc()).limit(limite)
        if acao:
            consulta = consulta.where(auditoria.c.acao == acao)
        if alvo:
            consulta = consulta.where(auditoria.c.alvo == alvo)
        async with servicos.db.leitura() as conn:
            linhas = (await conn.execute(consulta)).all()
        return {"itens": [dict(linha._mapping) for linha in linhas]}
