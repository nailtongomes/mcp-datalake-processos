"""Plantão interno: um sinal aberto por fonte e tipo, sem decisões automáticas."""

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import sinais
from .db import Database, inserir
from .schema import adaptadores, propostas, relatorios, trilha_sinais
from .schema import sinais as fila

AUTOR = "sistema:plantao"


def agrupar(boletim: dict[str, Any]) -> list[dict[str, Any]]:
    grupos: dict[tuple[str, str], dict[str, Any]] = {}
    for a in boletim["alertas"]:
        chave = (a["fonte"], a["tipo"])
        g = grupos.setdefault(
            chave, dict(fonte=chave[0], tipo=chave[1], fim=boletim["fim"], impacto=0, indicios=[])
        )
        # Não somar total, versões e campos, que podem contar a mesma captura.
        volume = a["afetados"] if a["motivo"] == "preenchimento" else a["atual"]["falhas"]
        g["impacto"] = max(g["impacto"], volume)
        ids = (
            a.get("amostras")
            or [
                f["id"]
                for f in boletim["falhas_recentes"]
                if (f["fonte"], f["tipo"]) == chave
                and (not a["script"] or f["script"] == a["script"])
            ][:3]
        )
        g["indicios"].append(
            dict(
                motivo=a["motivo"],
                script=a["script"],
                campo=a.get("campo"),
                versao=a.get("versao"),
                anterior=a["anterior"],
                atual=a["atual"],
                ids=ids,
            )
        )
        if a["motivo"] == "preenchimento" or a["atual"]["percentual"] >= 50:
            g["urgente"] = True
    return list(grupos.values())


async def executar(db: Database, boletim: dict[str, Any], autor: str) -> dict[str, Any]:
    """A marca de execução e os sinais são confirmados juntos."""
    fim = boletim["fim"]
    grupos = agrupar(boletim)
    async with db.escrita() as conn:
        res = await conn.execute(
            inserir(conn, relatorios)
            .values(destino="plantao", fim=fim, dados={"grupos": len(grupos), "autor": autor})
            .on_conflict_do_nothing()
        )
        if not res.rowcount:
            return {"fim": fim, "repetido": True, "criados": 0, "atualizados": 0}
        await conn.execute(
            delete(relatorios).where(
                relatorios.c.destino == "plantao", relatorios.c.fim < fim - 30 * 86400
            )
        )
        s = fila.c
        abertos = {
            (ctx["fonte"], ctx["tipo"]): sid
            for sid, ctx in await conn.execute(
                select(s.id, s.contexto).where(s.autor == AUTOR, s.estado == sinais.ABERTO)
            )
        }
        criados = 0
        for g in grupos:
            sid = abertos.get((g["fonte"], g["tipo"]))
            texto = f"Radar de {g['fonte']} / {g['tipo']} — {len(g['indicios'])} alerta(s)"
            if sid is None:
                sid = await sinais.registrar(conn, "erro", texto, AUTOR, "sistema", contexto=g)
                await sinais.registrar_evento(conn, sid, AUTOR, "aberto", texto)
                criados += 1
            else:
                await conn.execute(update(fila).where(s.id == sid).values(contexto=g, texto=texto))
        return {
            "fim": fim,
            "repetido": False,
            "criados": criados,
            "atualizados": len(grupos) - criados,
        }


async def resumo(conn: AsyncConnection, limite: int) -> dict[str, Any]:
    s = fila.c
    t = trilha_sinais.c
    p = propostas.c
    # Eventos sem proposta não apagam o vínculo durante a validação.
    ultimo = (
        select(t.id)
        .where(t.sinal_id == s.id)
        .order_by(t.id.desc())
        .limit(1)
        .correlate(fila)
        .scalar_subquery()
    )
    vinculo = (
        select(t.proposta_id)
        .where(t.sinal_id == s.id, t.proposta_id.is_not(None))
        .order_by(t.id.desc())
        .limit(1)
        .correlate(fila)
        .scalar_subquery()
    )
    q = (
        select(
            s.id,
            s.categoria,
            s.autor,
            s.criado_em,
            s.contexto,
            t.fase,
            p.id.label("pid"),
            p.estado,
            (
                p.avaliacao["aprovavel"].as_boolean().is_(True)
                & p.avaliacao["_entradas"]["amostra"].as_integer().is_not(None)
            ).label("ok"),
            p.avaliacao["reversao"]["quando"].as_float().label("reversao"),
        )
        .select_from(
            fila.outerjoin(trilha_sinais, t.id == ultimo).outerjoin(propostas, p.id == vinculo)
        )
        .where(s.estado == sinais.ABERTO)
    )
    itens = []
    async for r in await conn.stream(q):
        ctx = r.contexto if r.autor == AUTOR else {}
        alta = ctx.get("urgente") or r.categoria in ("dado_errado", "dado_faltando")
        acao = "acompanhar_sinal"
        if ctx:
            acao = "pacote_reparo" if any(i["script"] for i in ctx["indicios"]) else "listar_falhas"
        if r.estado == "avaliada" and r.ok:
            acao = "revisao_curador"
        elif r.estado == "aprovada" and not r.reversao:
            acao = "validar_correcao"
        elif r.pid:
            acao = "revisar_diagnostico"
        itens.append(
            dict(
                sinal_id=r.id,
                prioridade="alta" if alta else "normal",
                categoria=r.categoria,
                criado_em=r.criado_em,
                fase=r.fase or "aberto",
                proposta_id=r.pid,
                acao=acao,
                radar=ctx or None,
            )
        )
    itens.sort(
        key=lambda i: (
            i["prioridade"],
            -(i["radar"] or {}).get("impacto", 0),
            i["criado_em"],
            i["sinal_id"],
        )
    )
    decisoes = {}
    for nome, tabela in (("parsers", propostas), ("adaptadores", adaptadores)):
        c = tabela.c
        cond = c.estado == "avaliada"
        if nome == "parsers":
            cond = (
                cond
                & p.avaliacao["aprovavel"].as_boolean().is_(True)
                & p.avaliacao["_entradas"]["amostra"].as_integer().is_not(None)
            )
        decisoes[nome] = {
            "total": await conn.scalar(select(func.count()).select_from(tabela).where(cond)),
            "ids": list(
                (
                    await conn.execute(select(c.id).where(cond).order_by(c.id).limit(limite))
                ).scalars()
            ),
        }
    fim = await conn.scalar(
        select(func.max(relatorios.c.fim)).where(relatorios.c.destino == "plantao")
    )
    return dict(
        ultimo_fechamento=fim,
        abertos=len(itens),
        alta=sum(i["prioridade"] == "alta" for i in itens),
        fila=itens[:limite],
        decisoes=decisoes,
    )
