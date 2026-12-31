"""Fonte que ninguém deve tentar agora: o site caiu ou o login venceu (D-177).

Sem isto, cada robô descobria sozinho que o tribunal estava fora do ar e gastava as tentativas dos
pedidos em minutos. Fora do ar tem hora para tentar de novo, e a espera cresce a cada queda
seguida. Login vencido espera uma pessoa. Uma entrega daquela fonte tira a pausa.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .db import inserir
from .schema import pausas

BRASIL = timezone(timedelta(hours=-3))
FORA_DO_AR, LOGIN_VENCIDO = "fora_do_ar", "login_vencido"
MOTIVOS = (FORA_DO_AR, LOGIN_VENCIDO)
ESPERA = 15 * 60  # a primeira; dobra a cada queda seguida
ESPERA_MAX = 6 * 3600
COLETOR = "coletor:"  # o token vencido é do coletor, e não do tribunal que ele consulta (D-348)
SEGUIDAS = 86_400  # queda depois de um dia sem nenhuma é a primeira de novo


# Em "8.20.0401" e em "line 401" não é resposta de servidor.
_VENCIDO = re.compile(
    r"(?i)(?<!line )\b401\b|unauthorized|n[aã]o autorizado|token (?:foi )?(?:expir|venc|inv[aá]lid)"
)


def token_vencido(erro: str) -> bool:
    """O erro diz que a credencial não vale mais. O 403 sozinho não: pode ser segredo de justiça."""
    return bool(_VENCIDO.search(erro))


def valendo(agora: float) -> ColumnElement[bool]:
    return or_(pausas.c.ate.is_(None), pausas.c.ate > agora)


async def pausar(
    conn: AsyncConnection,
    sistema: str,
    motivo: str,
    detalhe: str | None,
    quem: str,
    agora: float | None = None,
) -> dict[str, Any]:
    """Dois robôs avisando da mesma queda contam uma vez só: a segunda não aumenta a espera."""
    agora = time.time() if agora is None else agora
    p = (await conn.execute(select(pausas).where(pausas.c.sistema == sistema))).first()
    ja = p is not None and p.motivo == motivo and (p.ate is None or p.ate > agora)
    if ja:
        assert p is not None
        return {"sistema": sistema, "motivo": motivo, "ate": p.ate}
    falhas, ate, desde = 1, None, agora
    if motivo == FORA_DO_AR:
        if p is not None and p.motivo == FORA_DO_AR and p.ate and agora - p.ate < SEGUIDAS:
            falhas, desde = p.falhas + 1, p.desde
        ate = agora + min(ESPERA * 2 ** (falhas - 1), ESPERA_MAX)
    if p is not None and p.motivo == LOGIN_VENCIDO and p.ate is None:
        return {"sistema": sistema, "motivo": p.motivo, "ate": None}  # o login vem antes
    dados = {
        "motivo": motivo,
        "detalhe": (detalhe or "")[:500] or None,
        "falhas": falhas,
        "desde": desde,
        "ate": ate,
        "quem": quem[:80],
    }
    await conn.execute(
        inserir(conn, pausas)
        .values(sistema=sistema, **dados)
        .on_conflict_do_update(index_elements=["sistema"], set_=dados)
    )
    return {"sistema": sistema, "motivo": motivo, "ate": ate}


async def retomar(conn: AsyncConnection, sistemas: list[str]) -> int:
    r = await conn.execute(delete(pausas).where(pausas.c.sistema.in_(sistemas)))
    return r.rowcount


async def atuais(conn: AsyncConnection, agora: float | None = None) -> list[dict[str, Any]]:
    agora = time.time() if agora is None else agora
    linhas = await conn.execute(select(pausas).where(valendo(agora)).order_by(pausas.c.sistema))
    return [dict(r) for r in linhas.mappings()]


def hoje(agora: float | None = None) -> str:
    return datetime.fromtimestamp(agora or time.time(), UTC).astimezone(BRASIL).date().isoformat()


def hora(instante: float) -> str:
    """Hora de Brasília, para quem lê: "14h30" ou, noutro dia, "24/12 às 14h30"."""
    d = datetime.fromtimestamp(instante, UTC).astimezone(BRASIL)
    relogio = f"{d.hour}h{d.minute:02d}"
    if d.date() == datetime.now(BRASIL).date():
        return relogio
    return f"{d:%d/%m} às {relogio}"


def quando(instante: float) -> str:
    """ "às 14h30", ou, noutro dia, "em 24/12 às 14h30"."""
    texto = hora(instante)
    return f"em {texto}" if "/" in texto else f"às {texto}"


def para_o_cliente(motivo: str, ate: float | None = None) -> str:
    if motivo == FORA_DO_AR and ate:
        return f"o site do tribunal está fora do ar; tentamos de novo {quando(ate)}"
    return "estamos renovando o nosso acesso a este tribunal"
