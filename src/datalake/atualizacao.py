"""O aviso único depois de trocar a imagem (D-191): o que a versão nova fez com as fichas.

A versão que sobe fica na auditoria. Se a base já existia e a versão é outra, **Hoje** mostra um
resumo até alguém dizer que viu, ou por uma semana. As fichas são relidas em segundo plano
(D-149), então os números crescem até a releitura acabar. Base nova não tem o que avisar.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from . import __version__, releitura
from .schema import auditoria, entidades

ACAO, VISTO = "versao", "versao_vista"
PRAZO = 7 * 86_400
EXEMPLOS = 5


async def ultima(conn: AsyncConnection) -> Any:
    a = auditoria.c
    q = select(auditoria).where(a.acao == ACAO).order_by(a.id.desc()).limit(1)
    return (await conn.execute(q)).one_or_none()


async def registrar(conn: AsyncConnection) -> bool:
    """Ao subir, antes de ler a biblioteca: tudo o que a versão nova fizer vem depois."""
    antes = await ultima(conn)
    if antes is not None and antes.alvo == __version__:
        return False
    # Em que formato ela deixou o banco: é para onde o ``voltar`` leva (D-297).
    banco = await conn.scalar(text("SELECT version_num FROM alembic_version"))
    base_nova = antes is None and not await conn.scalar(select(entidades.c.entidade).limit(1))
    await conn.execute(
        insert(auditoria).values(
            quando=time.time(),
            quem="sistema",
            acao=ACAO,
            alvo=__version__,
            detalhes={"de": antes.alvo if antes else None, "base_nova": base_nova, "banco": banco},
        )
    )
    return True


async def aviso(
    conn: AsyncConnection,
    relendo: bool,
    decisoes: int = 0,
    agora: float | None = None,
    faltam: int = 0,
    parada: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """O resumo, ou nada: a base é nova, alguém já viu ou passou uma semana."""
    agora = time.time() if agora is None else agora
    v = await ultima(conn)
    if v is None or v.detalhes["base_nova"] or v.quando < agora - PRAZO:
        return None
    a = auditoria.c
    if await conn.scalar(select(a.id).where(a.acao == VISTO, a.id > v.id).limit(1)):
        return None
    relidas = (
        select(a.alvo)
        .where(
            a.acao == "reanalise",
            a.id > v.id,
            a.quem == releitura.SISTEMA,
            a.detalhes["gravadas"].as_integer() > 0,
        )
        .distinct()
    )
    melhoraram = await conn.scalar(select(func.count()).select_from(relidas.subquery())) or 0
    novos = await conn.scalar(
        select(a.detalhes).where(a.acao == "scripts_registrados", a.id > v.id)
    )
    espera = await releitura.pendentes(conn, EXEMPLOS)
    saida: dict[str, Any] = {
        "versao": v.alvo,
        "de": v.detalhes["de"],
        "desde": v.quando,
        "relendo": relendo,
        "faltam": faltam if relendo else 0,
        "parada": parada,
        "scripts_novos": novos or [],
        "melhoraram": melhoraram,
        "exemplos": list((await conn.execute(relidas.limit(EXEMPLOS))).scalars()),
        "em_espera": espera["total"],
        "sem_captura": espera["sem_captura"]["total"],
        "decisoes": decisoes,
    }
    return {**saida, "texto": em_palavras(saida)}


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _fichas(n: int, um: str, muitos: str) -> str:
    return f"{n} {um if n == 1 else muitos}"


def em_palavras(a: dict[str, Any]) -> str:
    partes = []
    if a["melhoraram"]:
        partes.append(_fichas(a["melhoraram"], "ficha melhorou", "fichas melhoraram"))
    if a["em_espera"]:
        partes.append(
            _fichas(a["em_espera"], "ficha espera", "fichas esperam") + " a decisão do curador"
        )
    if a["sem_captura"]:
        partes.append(
            _fichas(a["sem_captura"], "ficha antiga precisa", "fichas antigas precisam")
            + " de nova captura"
        )
    if not partes and not a["relendo"] and not a["parada"]:
        partes.append("nenhuma ficha precisou mudar")
    frases = [f"Versão {a['versao']} no ar" + (f" (antes, {a['de']})" if a["de"] else "")]
    if partes:
        frases.append("; ".join(partes))
    if a["relendo"]:
        faltam = f": faltam {_milhar(a['faltam'])}" if a["faltam"] else ""
        frases.append(f"a releitura das fichas ainda está rodando{faltam}")
    if p := a["parada"]:
        frases.append(
            f"parei antes de refazer as fichas: {p['piores']} das {p['vistas']} da amostra "
            "perderiam dado"
        )
    if a["decisoes"]:
        frases.append(
            _fichas(a["decisoes"], "item da fila pede", "itens da fila pedem")
            + " a decisão do curador"
        )
    return " ".join(f"{f[0].upper()}{f[1:]}." for f in frases)


async def marcar_visto(conn: AsyncConnection, quem: str) -> None:
    await conn.execute(insert(auditoria).values(quando=time.time(), quem=quem, acao=VISTO))
