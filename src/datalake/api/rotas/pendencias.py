"""O que nenhum parser entendeu e o retrato da esteira."""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import FastAPI, Query
from sqlalchemy import func, select

from ... import consultas, estados, propostas, sinais
from ...pipeline import NaoEncontrado
from ...schema import brutos, relatorios, scripts
from ...schema import propostas as tabela_propostas
from ...schema import sinais as tabela_sinais
from ..auth import Identidade
from ..entradas import ClassificacaoIn, DescarteIn
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    operacao = c.operacao
    ia = c.ia
    curador = c.curador

    @app.get("/v1/operacao/lote")
    async def acompanhar_lote(
        ids: list[int] = Query(min_length=1, max_length=500), _: Identidade = operacao
    ) -> dict[str, Any]:
        if any(i < 1 or i > 2**63 - 1 for i in ids):
            raise ValueError("IDs inválidos")
        async with servicos.db.leitura() as conn:
            return await consultas.acompanhar_lote(conn, ids)

    @app.get("/v1/operacao/falhas-similares")
    async def falhas_similares(_: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await consultas.falhas_similares(conn)

    @app.get("/v1/operacao/saude-parsers")
    async def saude_parsers(_: Identidade = operacao) -> dict[str, Any]:
        b = brutos.c
        falhas = func.count().filter(b.estado == "falhou")
        q = (
            select(
                b.script,
                b.script_versao,
                func.count().label("total"),
                falhas.label("falhas"),
                func.max(b.processado_em).label("ultima"),
            )
            .where(
                b.script.is_not(None),
                b.processado_em >= time.time() - 86400,
                b.historico == 0,
                b.estado.in_(("limpo", "superado", "sem_mudanca", "falhou")),
            )
            .group_by(b.script, b.script_versao)
            .order_by(falhas.desc(), b.script, b.script_versao)
        )
        async with servicos.db.leitura() as conn:
            return {
                "itens": [
                    dict(x, sucesso_pct=round(100 * (1 - x["falhas"] / x["total"]), 1))
                    for x in (await conn.execute(q)).mappings()
                ]
            }

    @app.get("/v1/operacao/resumo")
    async def resumo_operacional(
        janela_horas: int = Query(24, ge=1, le=720), _: Identidade = operacao
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            dados = await consultas.resumo(conn, janela_horas * 3600)
            t = relatorios.c
            ultimo = await conn.scalar(
                select(t.dados).where(t.destino == "operacao").order_by(t.fim.desc()).limit(1)
            )
            dados["radar"] = (
                {"fim": ultimo["fim"], "alertas": len(ultimo["alertas"])} if ultimo else None
            )
            dados["sinais_abertos"] = await conn.scalar(
                select(func.count()).where(tabela_sinais.c.estado == sinais.ABERTO)
            )
            dados["propostas_avaliadas"] = await conn.scalar(
                select(func.count()).where(tabela_propostas.c.estado == propostas.AVALIADA)
            )
            return dados

    @app.get("/v1/operacao/monitoramento")
    async def monitoramento(
        horas: int = Query(24, ge=1, le=168),
        minimo: int = Query(30, ge=1),
        aumento_pp: int = Query(5, ge=1, le=100),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        """Compara duas janelas fechadas. Script nulo indica o total por fonte e tipo."""
        async with servicos.db.leitura() as conn:
            return await consultas.monitoramento(conn, horas, minimo, aumento_pp, time.time())

    @app.get("/v1/operacao/falhas")
    async def falhas(
        horas: int = Query(24, ge=1, le=720),
        fonte: str | None = None,
        script: str | None = None,
        motivo: str | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {
                "falhas": await consultas.falhas_operacionais(conn, horas, fonte, script, motivo)
            }

    @app.get("/v1/operacao/scripts/{nome}")
    async def script_atual(nome: str, _: Identidade = operacao) -> dict[str, Any]:
        bib = servicos.biblioteca
        script = bib.scripts.get(nome)
        if script is None:
            raise NaoEncontrado("script inexistente")
        async with servicos.db.leitura() as conn:
            historico = await conn.execute(
                select(scripts.c.versao, scripts.c.sha, scripts.c.registrado_em)
                .where(scripts.c.nome == nome)
                .order_by(scripts.c.versao.desc())
                .limit(30)
            )
        return {
            "historico": [dict(r) for r in historico.mappings()],
            "nome": nome,
            "versao": script.versao,
            "sha": script.sha,
            "codigo": script.codigo,
            "schema": bib.schemas[script.tipo].documento,
        }

    @app.get("/v1/resumo", tags=["pendências"])
    async def resumo(
        janela_horas: float = Query(24, gt=0, le=24 * 90), _: Identidade = operacao
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await consultas.resumo(conn, int(janela_horas * 3600))

    @app.get("/v1/grupos", tags=["pendências"])
    async def grupos(
        estado: Literal["aberto", "resolvido"] | None = "aberto",
        limite: int = Query(200, ge=1, le=500),
        inicio: int = Query(0, ge=0, le=1_000_000, description="o ``proximo`` recebido"),
        ident: Identidade = operacao,
    ) -> dict[str, Any]:
        """Formatos que nenhum parser leu, do que segura mais capturas para o que segura menos."""
        teto = min(limite, 50) if ident.papel == "supervisor" else limite
        async with servicos.db.leitura() as conn:
            return await consultas.listar_grupos(conn, estado, teto, inicio)

    @app.post("/v1/grupos/{grupo_id}/reservar", tags=["pendências"])
    async def reservar(
        grupo_id: int, n: int = Query(10, ge=1, le=100), ident: Identidade = ia
    ) -> dict[str, Any]:
        """Bloco de itens do grupo para tratar fora (IA, n8n), com o schema do tipo."""
        itens = await servicos.pipeline.reservar_externo(grupo_id, n, ident.impressao)
        tipo = itens[0]["tipo"] if itens else None
        schema = servicos.biblioteca.schemas.get(tipo) if tipo else None
        await auditar(servicos, ident, "reservar", f"grupo:{grupo_id}", {"itens": len(itens)})
        return {
            "itens": itens,
            "schema": schema.documento if schema else None,
            "reservado_por_seconds": settings.reserva_externa_seconds,
        }

    @app.post("/v1/grupos/{grupo_id}/reprocessar", tags=["pendências"])
    async def reprocessar(
        grupo_id: int, limite: int | None = Query(None, ge=1, le=5000), ident: Identidade = curador
    ) -> dict[str, int]:
        n = await servicos.pipeline.reprocessar_pendentes(grupo_id, limite)
        await auditar(servicos, ident, "reprocessar", f"grupo:{grupo_id}", {"itens": n})
        return {"reprocessados": n}

    @app.get("/v1/brutos/{bruto_id}", tags=["pendências"])
    async def ver_bruto(
        bruto_id: int, conteudo: bool = False, _: Identidade = ia
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            item = await consultas.bruto(conn, bruto_id, conteudo)
        if item is None:
            raise NaoEncontrado("bruto não encontrado")
        return item

    @app.post("/v1/brutos/{bruto_id}/classificacao", tags=["pendências"])
    async def classificar(
        bruto_id: int, corpo: ClassificacaoIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Devolve classificado por fora. Passa pelo mesmo schema; conta como intervenção."""
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        resultado = await servicos.pipeline.classificacao_externa(bruto_id, corpo.dados, autor)
        await auditar(servicos, ident, "classificacao_externa", f"bruto:{bruto_id}", resultado)
        return resultado

    @app.post("/v1/brutos/{bruto_id}/descartar", tags=["pendências"])
    async def descartar(
        bruto_id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, str]:
        await servicos.pipeline.descartar(bruto_id, corpo.motivo, ident.impressao)
        return {"estado": estados.DESCARTADO}
