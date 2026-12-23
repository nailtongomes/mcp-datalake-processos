"""Teste de script sem gravar nada."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

from ... import reparo
from ..auth import Identidade
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    ia = c.ia

    @app.post("/v1/testes/script")
    async def testar_script(corpo: reparo.Parser, ident: Identidade = ia) -> dict[str, Any]:
        if corpo.referencia_id:
            await auditar(servicos, ident, "testar_referencia", str(corpo.referencia_id))
        if corpo.bruto_id:
            await auditar(servicos, ident, "testar_script", f"bruto:{corpo.bruto_id}")
        if c.vaga_avaliacao.locked():
            raise HTTPException(
                409,
                "Outro ensaio ou avaliação em andamento. Tente novamente.",
                headers={"Retry-After": "2"},
            )
        async with c.vaga_avaliacao, servicos.db.leitura() as conn:
            return await reparo.testar_parser(
                conn, servicos.biblioteca, corpo, settings.script_timeout_seconds
            )
