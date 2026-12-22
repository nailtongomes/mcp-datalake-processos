"""Aplicativos conectados com o código de acesso (D-140).

Quem conecta um agente digita o código de acesso uma vez, numa página nossa, e o aplicativo recebe
um acesso só dele, que se renova sozinho. A conexão pende do código: revogado ou vencido, ela para
na hora. No banco ficam só resumos (SHA-256): quem o lê não consegue entrar.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Any

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .schema import compartilhamentos, conexoes

CODIGO, ACESSO, RENOVACAO = "dlc_", "dla_", "dlf_"
VALE_CODIGO = 300
VALE_ACESSO = 86_400
# O aplicativo pode renovar duas vezes ao mesmo tempo, ou perder a resposta: nesse intervalo a
# renovação antiga devolve exatamente a mesma resposta. Depois disso, reusar é sinal de cópia.
TOLERANCIA = 120
MAX_POR_CODIGO = 30  # acima disso, sai a que está há mais tempo sem uso


def resumo(segredo: str) -> str:
    return hashlib.sha256(segredo.encode()).hexdigest()


def desafio_de(verificador: str) -> str:
    """PKCE S256."""
    digest = hashlib.sha256(verificador.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _derivar(sal: str, uso: str, segredo: str) -> str:
    mac = hmac.new(bytes.fromhex(sal), f"{uso}|{segredo}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def _par(sal: str, segredo: str) -> tuple[str, str]:
    """(acesso, renovação) que saem deste código ou desta renovação, sempre os mesmos."""
    return (
        ACESSO + _derivar(sal, "acesso", segredo),
        RENOVACAO + _derivar(sal, "renovacao", segredo),
    )


async def iniciar(
    conn: AsyncConnection,
    *,
    compartilhamento_id: int,
    aplicativo: str,
    destino: str,
    client_id: str,
    desafio: str,
    retorno: str,
) -> str:
    """O código de uso único que volta para o aplicativo."""
    c = conexoes.c
    agora = time.time()
    await conn.execute(delete(conexoes).where(c.acesso.is_(None), c.codigo_expira < agora))
    uso = func.coalesce(c.renovada_em, c.criada_em).desc()
    sobram = (
        select(c.id)
        .where(c.compartilhamento_id == compartilhamento_id)
        .order_by(uso)
        .limit(1000)
        .offset(MAX_POR_CODIGO - 1)
    )
    if velhas := list(await conn.scalars(sobram)):
        await conn.execute(delete(conexoes).where(c.id.in_(velhas)))
    codigo = CODIGO + secrets.token_urlsafe(32)
    await conn.execute(
        insert(conexoes).values(
            compartilhamento_id=compartilhamento_id,
            aplicativo=aplicativo,
            destino=destino,
            client_id=resumo(client_id),
            sal=secrets.token_hex(32),
            codigo=resumo(codigo),
            desafio=desafio,
            retorno=retorno,
            codigo_expira=agora + VALE_CODIGO,
            criada_em=agora,
        )
    )
    return codigo


def _validas() -> Any:
    """Conexões cujo código de acesso ainda vale."""
    t = compartilhamentos.c
    return (
        select(conexoes)
        .join(compartilhamentos, t.id == conexoes.c.compartilhamento_id)
        .where(t.revogado == 0, t.expira > time.time())
    )


async def trocar(
    conn: AsyncConnection, codigo: str, client_id: str, retorno: str | None, verificador: str
) -> dict[str, Any] | None:
    """Código por acesso. Uma tentativa só: errar a prova ou repetir o código encerra a conexão."""
    c = conexoes.c
    r = (await conn.execute(_validas().where(c.codigo == resumo(codigo)))).first()
    if r is None:
        return None
    certo = (
        r.acesso is None
        and r.codigo_expira >= time.time()
        and r.client_id == resumo(client_id)
        and retorno in (None, r.retorno)
        and hmac.compare_digest(desafio_de(verificador), r.desafio)
    )
    if not certo:
        await conn.execute(delete(conexoes).where(c.id == r.id))
        return None
    return await _emitir(conn, r, codigo, None)


async def renovar(conn: AsyncConnection, renovacao: str, client_id: str) -> dict[str, Any] | None:
    c = conexoes.c
    digest = resumo(renovacao)
    r = (await conn.execute(_validas().where(c.renovacao == digest))).first()
    if r is not None:
        if r.client_id != resumo(client_id):
            return None
        return await _emitir(conn, r, renovacao, digest)
    r = (await conn.execute(_validas().where(c.renovacao_anterior == digest))).first()
    if r is None or r.client_id != resumo(client_id):
        return None
    if r.renovada_em >= time.time() - TOLERANCIA:
        return _resposta(*_par(r.sal, renovacao), r.acesso_expira)
    await conn.execute(delete(conexoes).where(c.id == r.id))
    return None


async def _emitir(
    conn: AsyncConnection, r: Any, segredo: str, anterior: str | None
) -> dict[str, Any]:
    acesso, renovacao = _par(r.sal, segredo)
    agora = time.time()
    await conn.execute(
        update(conexoes)
        .where(conexoes.c.id == r.id)
        .values(
            acesso=resumo(acesso),
            acesso_expira=agora + VALE_ACESSO,
            renovacao=resumo(renovacao),
            renovacao_anterior=anterior,
            renovada_em=agora,
        )
    )
    return _resposta(acesso, renovacao, agora + VALE_ACESSO)


def _resposta(acesso: str, renovacao: str, expira: float) -> dict[str, Any]:
    return {
        "access_token": acesso,
        "token_type": "Bearer",
        "expires_in": max(1, int(expira - time.time())),
        "refresh_token": renovacao,
    }


async def conhecido(conn: AsyncConnection, segredo: str) -> bool:
    """Existe conexão com este segredo? As rotas são abertas: só quem tem um ocupa a escrita."""
    c, digest = conexoes.c, resumo(segredo)
    guardados = (c.codigo, c.acesso, c.renovacao, c.renovacao_anterior)
    q = select(c.id).where(or_(*(g == digest for g in guardados))).limit(1)
    return (await conn.scalar(q)) is not None


async def revogar(conn: AsyncConnection, token: str) -> None:
    """O próprio aplicativo se desconectou."""
    c, digest = conexoes.c, resumo(token)
    await conn.execute(delete(conexoes).where((c.acesso == digest) | (c.renovacao == digest)))


async def encerrar(conn: AsyncConnection, codigo: int) -> str | None:
    q = delete(conexoes).where(conexoes.c.id == codigo).returning(conexoes.c.aplicativo)
    aplicativo: str | None = await conn.scalar(q)
    return aplicativo


async def do_compartilhamento(conn: AsyncConnection) -> dict[int, list[dict[str, Any]]]:
    """Compartilhamento -> aplicativos conectados, os de uso mais recente primeiro."""
    c = conexoes.c
    q = (
        select(c.id, c.compartilhamento_id, c.aplicativo, c.destino, c.criada_em, c.renovada_em)
        .where(c.acesso.is_not(None))
        .order_by(c.renovada_em.desc())
    )
    saida: dict[int, list[dict[str, Any]]] = {}
    for r in (await conn.execute(q)).mappings():
        item = dict(r)
        saida.setdefault(item.pop("compartilhamento_id"), []).append(item)
    return saida
