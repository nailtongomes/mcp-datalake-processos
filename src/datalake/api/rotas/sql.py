"""Consulta SQL sobre as visões do token (D-75)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Response
from sqlalchemy import select

from ... import analises, conhecimento, consulta_sql
from ...schema import auditoria
from ..auth import Identidade
from ..entradas import ConsultaSqlIn
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    curador = c.curador
    todos = c.todos

    @app.get("/v1/consultas/lentas", tags=["consulta SQL"])
    async def consultas_lentas(
        dias: int = Query(7, ge=1, le=90),
        limite: int = Query(20, ge=1, le=100),
        _: Identidade = curador,
    ) -> dict[str, Any]:
        """As consultas SQL mais lentas (da auditoria): onde vale um índice ou uma coluna nova
        na visão (D-77). Também as recusadas por tempo."""
        desde = time.time() - dias * 86_400
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(
                    select(auditoria.c.quando, auditoria.c.quem, auditoria.c.detalhes)
                    .where(auditoria.c.acao == "consulta_sql", auditoria.c.quando >= desde)
                    .order_by(auditoria.c.id.desc())
                    .limit(5000)
                )
            ).all()
        itens = []
        for quando, quem, d in linhas:
            d = d or {}
            estourou = "passou de" in str(d.get("erro", ""))
            if "ms" not in d and not estourou:
                continue
            ms = d.get("ms") or int(settings.consulta_sql_segundos * 1000)
            itens.append(
                {
                    "quando": quando,
                    "quem": quem,
                    "ms": ms,
                    "linhas": d.get("linhas"),
                    "estourou": estourou,
                    "sql": d.get("sql", ""),
                }
            )
        itens.sort(key=lambda i: i["ms"], reverse=True)
        ms = sorted(i["ms"] for i in itens)
        return {
            "total": len(itens),
            "p95_ms": ms[int(len(ms) * 0.95)] if ms else None,
            "estouradas": sum(i["estourou"] for i in itens),
            "itens": itens[:limite],
        }

    @app.get("/v1/consultas/esquema", tags=["consulta SQL"])
    async def consulta_esquema(ident: Identidade = todos) -> dict[str, Any]:
        """As visões que o SELECT enxerga (colunas e descrição), exemplos e funções aceitas."""
        return {
            **consulta_sql.esquema(),
            "permitido": consulta_sql.permitido(ident.rotulo, ident.papel, settings.consulta_sql),
            "limites": {
                "segundos": settings.consulta_sql_segundos,
                "linhas": settings.consulta_sql_linhas,
            },
        }

    @app.post("/v1/consultas:sql", tags=["consulta SQL"], response_model=None)
    async def consultar_sql(
        corpo: ConsultaSqlIn, ident: Identidade = todos
    ) -> dict[str, Any] | Response:
        """``SELECT`` livre sobre as visões ``processos``, ``partes``, ``etiquetas``,
        ``eventos`` e ``itens`` (D-75), só para tokens listados em ``DATALAKE_CONSULTA_SQL``
        (curador sempre). Leitor: as visões já vêm limitadas à carteira dele. Só leitura, um
        comando, tempo e linhas limitados; tabela interna, PRAGMA e ATTACH são recusados."""
        if not consulta_sql.permitido(ident.rotulo, ident.papel, settings.consulta_sql):
            raise HTTPException(403, "este token não tem permissão de consulta SQL")
        if ident.escopo is None:
            escopo = consulta_sql.Escopo(None, [])
        else:
            async with servicos.db.leitura() as conn:
                carteira = sorted(
                    set(
                        (
                            await conn.execute(conhecimento.entidades_do_cliente(ident.escopo))
                        ).scalars()
                    )
                    | set(
                        (
                            await conn.execute(conhecimento.entidades_da_visao(ident.escopo))
                        ).scalars()
                    )
                )
                rotulos = sorted(await conhecimento.etiquetas_do_cliente(conn, ident.escopo))
            escopo = consulta_sql.Escopo(carteira, rotulos)
        try:
            r = await servicos.consulta_sql.executar(
                corpo.sql,
                escopo,
                corpo.limite,
                None if ident.papel == "curador" else ident.impressao,
            )
        except consulta_sql.CotaEsgotada as exc:
            raise HTTPException(429, str(exc), headers={"Retry-After": "5"}) from exc
        except consulta_sql.ConsultaInvalida as exc:
            await auditar(
                servicos,
                ident,
                "consulta_sql",
                None,
                {"sql": corpo.sql[:2000], "erro": str(exc)[:300]},
            )
            raise HTTPException(422, str(exc)) from exc
        await auditar(
            servicos,
            ident,
            "consulta_sql",
            None,
            {"sql": corpo.sql[:2000], "linhas": r["total"], "ms": r["ms"]},
        )
        if corpo.formato == "csv":
            texto = (
                ";".join(r["colunas"])
                + "\r\n"
                + analises.csv_linhas(
                    [dict(zip(r["colunas"], linha, strict=True)) for linha in r["linhas"]],
                    r["colunas"],
                    ";",
                )
            )
            return Response(texto, media_type="text/csv; charset=utf-8")
        resultado: dict[str, Any] = r
        return resultado
