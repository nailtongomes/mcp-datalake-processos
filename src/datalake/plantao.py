"""Plantão interno: um sinal aberto por fonte e tipo, sem decisões automáticas."""

from typing import Any

from sqlalchemy import ColumnElement, and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados, sinais
from .db import Database, inserir
from .schema import adaptadores, brutos, grupos, propostas, relatorios, trilha_sinais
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
        volume = a["afetados"] if a["motivo"] != "pendencias" else a["atual"]["falhas"]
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
        if a["motivo"] != "pendencias" or a["atual"]["percentual"] >= 50:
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


def _decidivel() -> ColumnElement[bool]:
    """Proposta que o curador pode aprovar: sem bloqueio, ou só com a perda a aceitar (D-150)."""
    a = propostas.c.avaliacao
    return and_(
        or_(a["aprovavel"].as_boolean().is_(True), a["so_perda"].as_boolean().is_(True)),
        a["_entradas"]["amostra"].as_integer().is_not(None),
    )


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
            _decidivel().label("ok"),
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
        acao = "listar_sinais"
        if ctx:
            acao = (
                "preparar_reparo" if any(i["script"] for i in ctx["indicios"]) else "ver_operacao"
            )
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
            cond = cond & _decidivel()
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


# O motivo é o último registrado pelo grupo. Não reproduzir erros ou conteúdo externo.
_ORIENTACOES = {
    "sem_script": (
        "Nenhum parser reconheceu a captura",
        "Confira o formato e as regras de reconhecimento",
    ),
    "sem_schema": ("Tipo sem schema", "Confira o tipo enviado e a biblioteca"),
    "ambiguo": ("Mais de um parser reconheceu a captura", "Compare as regras de reconhecimento"),
    "excecao": ("Falha de execução", "Confira o erro e reproduza com a amostra mascarada"),
    "timeout": ("Tempo de execução excedido", "Investigue o custo do parser na amostra"),
    "schema_invalido": ("Saída incompatível com o schema", "Compare campos e tipos com o schema"),
    "entidade_divergente": (
        "Identidade divergente",
        "Verifique a chave e a origem antes de reprocessar",
    ),
    "implausivel": ("Dados em quarentena", "Confira se a página contém erro ou sessão expirada"),
    "cnj_invalido": ("Número CNJ inválido", "Confira o número na fonte de origem"),
}
_RISCO_IDENTIDADE = ("entidade_divergente", "cnj_invalido")


async def diagnostico(conn: AsyncConnection, limite: int) -> dict[str, Any]:
    plantao = await resumo(conn, limite)
    g, b = grupos.c, brutos.c
    risco = case((g.motivo.in_(_RISCO_IDENTIDADE), 1), else_=0)
    volume = func.count()
    q = (
        select(
            g.id,
            g.fonte,
            g.tipo,
            g.formato,
            g.motivo,
            volume.label("itens"),
            func.count().over().label("total"),
            func.sum(volume).over().label("retidos"),
        )
        .select_from(grupos.join(brutos, b.grupo_id == g.id))
        .where(b.estado.in_(estados.PENDENTES))
        .group_by(g.id, g.fonte, g.tipo, g.formato, g.motivo)
        .order_by(risco.desc(), volume.desc(), func.min(b.recebido_em), g.id)
        .limit(limite)
    )
    linhas = (await conn.execute(q)).all()
    pendencias = []
    for r in linhas:
        causa, acao = _ORIENTACOES.get(r.motivo, ("Motivo desconhecido", "Confira a amostra"))
        pendencias.append(
            dict(
                grupo_id=r.id,
                fonte=r.fonte,
                tipo=r.tipo,
                formato=r.formato,
                itens=r.itens,
                prioridade="alta" if r.motivo in _RISCO_IDENTIDADE else "normal",
                ultimo_motivo=r.motivo,
                causa_provavel=causa,
                acao=acao,
                proxima_chamada=dict(
                    ferramenta="amostra_pendencia",
                    argumentos=dict(grupo_id=r.id, n=2, sanitizar=True),
                ),
            )
        )
    return dict(
        plantao=plantao,
        total_grupos=linhas[0].total if linhas else 0,
        retidos=linhas[0].retidos if linhas else 0,
        grupos=pendencias,
    )
