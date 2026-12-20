"""Adaptadores JSON. Cada execução recebe só uma ficha e um filho descartável."""

import asyncio
import hashlib
import json
import time
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import insert, select, update

from .biblioteca import Candidato
from .db import Database
from .isolamento import AvaliacaoInterrompida, Isolado
from .pipeline import Conflito, NaoEncontrado
from .propostas import usos_proibidos
from .schema import adaptadores as tabela
from .schema import auditoria, visoes


class Caso(BaseModel):
    entrada: dict[str, Any]
    esperado: dict[str, Any] | list[Any]


class Proposta(BaseModel):
    nome: str = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$")
    cliente: str = Field(min_length=1, max_length=80)
    versao: int = Field(ge=1, le=2147483647)
    codigo: str = Field(min_length=1, max_length=50000)
    casos: list[Caso] = Field(min_length=1, max_length=10)


class Decisao(BaseModel):
    acao: Literal["aprovar", "reverter", "recusar"]
    motivo: str = Field(min_length=1, max_length=500, pattern=r"\S")


async def transformar(codigo: str, ficha: dict[str, Any], limite: float) -> Any:
    fonte = (
        codigo
        + """
import json as _json
def reconhece(item):
    return True
def extrai(item):
    return transformar(_json.loads(item))
"""
    )
    c = Candidato("adaptador", 1, hashlib.sha256(fonte.encode()).hexdigest(), fonte, (1, 0))
    filho = Isolado(limite)
    try:
        r = await filho.executar(json.dumps(ficha), [c])
    except (AvaliacaoInterrompida, TimeoutError) as exc:
        raise Conflito("adaptador interrompido pelo isolamento ou tempo limite") from exc
    finally:
        await filho.fechar()
    if r["status"] != "ok" or not isinstance(r["dados"], (dict, list)):
        raise Conflito("o adaptador precisa retornar objeto ou lista JSON")
    return r["dados"]


async def validar(db: Database, p: Proposta) -> int:
    try:
        if usos_proibidos(p.codigo):
            raise Conflito("operação proibida no adaptador")
    except (SyntaxError, RecursionError) as e:
        raise ValueError("código inválido") from e
    if len(p.model_dump_json()) > 200000:
        raise ValueError("reduza a proposta para 200 KB")
    a = tabela.c
    async with db.leitura() as conn:
        if not await conn.scalar(select(visoes.c.cliente).where(visoes.c.cliente == p.cliente)):
            raise Conflito("cliente sem visão")
        anteriores = (
            await conn.execute(
                select(a.casos, a.versao).where(
                    a.cliente == p.cliente, a.nome == p.nome, a.estado.in_(["ativa", "substituida"])
                )
            )
        ).all()
    casos = [c.model_dump() for c in p.casos]
    for linha in anteriores:
        if p.versao <= linha.versao:
            raise Conflito("aumente a versão")
        casos.extend(linha.casos)
    try:
        async with asyncio.timeout(90):
            for i, caso in enumerate(casos, 1):
                saida = await transformar(
                    p.codigo, caso["entrada"], db.settings.script_timeout_seconds
                )
                if json.dumps(saida, sort_keys=True) != json.dumps(
                    caso["esperado"], sort_keys=True
                ):
                    raise Conflito(f"regressão na fixture {i}")
    except TimeoutError as e:
        raise Conflito("tempo de avaliação excedido") from e
    return len(casos)


async def propor(db: Database, p: Proposta, quem: str) -> dict[str, Any]:
    a = tabela.c
    n = await validar(db, p)
    async with db.escrita() as conn:
        if await conn.scalar(
            select(a.id).where(a.cliente == p.cliente, a.nome == p.nome, a.versao == p.versao)
        ):
            raise Conflito("versão já registrada")
        res = await conn.execute(
            insert(tabela).values(**p.model_dump(), autor=quem, estado="avaliada")
        )
        chave = res.inserted_primary_key
        assert chave is not None
        pid = chave[0]
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(), quem=quem, acao="propor_adaptador", alvo=f"adaptador:{pid}"
            )
        )
    return {"id": pid, "estado": "avaliada", "fixtures": n, "isolamento": "seccomp-v1"}


async def decidir(db: Database, pid: int, d: Decisao, quem: str) -> dict[str, Any]:
    a = tabela.c
    async with db.leitura() as conn:
        row = (await conn.execute(select(tabela).where(a.id == pid))).mappings().first()
    if not row:
        raise NaoEncontrado("adaptador não encontrado")
    if d.acao != "reverter" and row.estado != "avaliada":
        raise Conflito("proposta já decidida")
    p = Proposta.model_validate(dict(row))
    if d.acao == "aprovar":
        await validar(db, p)
    async with db.escrita() as conn:
        vigente = await conn.scalar(
            select(a.id).where(a.cliente == p.cliente, a.nome == p.nome, a.estado == "ativa")
        )
        if d.acao == "reverter":
            if vigente != pid:
                raise Conflito("somente a versão ativa pode ser revertida")
            estado = "revertida"
            if row.anterior:
                await conn.execute(
                    update(tabela).where(a.id == row.anterior).values(estado="ativa")
                )
        else:
            estado = "ativa" if d.acao == "aprovar" else "recusada"
            if estado == "ativa" and vigente:
                await conn.execute(
                    update(tabela).where(a.id == vigente).values(estado="substituida")
                )
        await conn.execute(
            update(tabela)
            .where(a.id == pid)
            .values(estado=estado, anterior=vigente if estado == "ativa" else row.anterior)
        )
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(),
                quem=quem,
                acao=d.acao + "_adaptador",
                alvo=f"adaptador:{pid}",
                detalhes={"motivo": d.motivo},
            )
        )
    return {"id": pid, "estado": estado}
