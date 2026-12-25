"""Releitura das fichas depois que um parser muda (D-149).

O parser novo só lê o que chega; o que já estava publicado continua como o antigo deixou. Aqui as
fichas defasadas são refeitas sozinhas, em segundo plano, quando o serviço sobe ou um script é
aprovado. Só vale sem ninguém olhar o que **não tira nada**: chave em que sairia um campo ou um
item fica como está e espera o curador, que decide uma vez para todas. Ficha cuja captura já foi
apagada (D-05) não tem como ser relida: fica anotada, com o que pedir de novo.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections import Counter
from typing import Any

from sqlalchemy import Select, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import reanalise
from .biblioteca import Biblioteca
from .db import Database
from .executor import Executor
from .pipeline import NaoEncontrado
from .schema import auditoria, limpos, releituras

log = logging.getLogger(__name__)
LOTE = 100
MAX_POR_DECISAO = 200
SISTEMA = "sistema"


def assinatura(bib: Biblioteca) -> str:
    """Com que scripts e contratos as fichas são lidas: mudou, tudo o que esperava é relido."""
    partes = [f"{s.nome}@{s.versao}:{s.sha}" for s in bib.scripts.values()]
    partes += [f"{s.tipo}.v{s.versao}" for s in bib.schemas.values()]
    return hashlib.sha256("\n".join(sorted(partes)).encode()).hexdigest()


async def reler(db: Database, bib: Biblioteca, executor: Executor) -> dict[str, int]:
    """Relê todas as defasadas, uma por vez, para não disputar os processos com o que chega."""
    feito = Counter[str]()
    leitura = assinatura(bib)
    async with db.escrita(fundo=True) as conn:
        # O que esperava por outra versão dos scripts é relido com a de agora.
        await conn.execute(delete(releituras).where(releituras.c.leitura != leitura))
    cursor: str | None = None
    while True:
        d = await reanalise.defasadas(db, bib, None, LOTE, depois_de=cursor)
        for entidade in d["entidades"]:
            try:
                r = await reanalise.reanalisar(
                    db, bib, executor, entidade, aplicar=True, quem=SISTEMA, so_sem_perda=True
                )
                feito["atualizadas" if r["gravadas"] else "iguais"] += 1
                feito["esperando"] += await _anotar(db, leitura, r)
            except Exception:
                # Uma ficha estranha não pode impedir as outras; ela continua na conta.
                log.exception("releitura de uma ficha falhou")
                feito["falharam"] += 1
        cursor = d["proximo"]
        if cursor is None:
            break
    if feito:
        async with db.escrita(fundo=True) as conn:
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=SISTEMA,
                    acao="releitura",
                    alvo=None,
                    detalhes=dict(feito),
                )
            )
        log.info("releitura: %s", dict(feito))
    return dict(feito)


async def _anotar(db: Database, leitura: str, r: dict[str, Any]) -> int:
    """Guarda por que a ficha não ficou em dia. Em dia: nada a anotar."""
    chaves = [
        c for c in r["chaves"] if c["situacao"] in ("espera", "incompleta", "sem_dados_validos")
    ]
    if not chaves:
        return 0
    perdas = [f"{c['tipo']}: {p}" for c in chaves for p in c.get("perdas", [])]
    perdas += [
        f"{c['tipo']}: tudo, porque a leitura nova recusa a captura"
        for c in chaves
        if c["situacao"] == "sem_dados_validos"
    ]
    async with db.escrita(fundo=True) as conn:
        await conn.execute(delete(releituras).where(releituras.c.entidade == r["entidade"]))
        await conn.execute(
            insert(releituras).values(
                entidade=r["entidade"],
                leitura=leitura,
                estado="espera" if perdas else "sem_captura",
                perdas=perdas[: reanalise.MAX_DIFERENCAS],
                total=sum(
                    c.get("total_perdas", 1) for c in chaves if c["situacao"] != "incompleta"
                ),
                pecas=r["pecas_para_recapturar"],
                criado_em=time.time(),
            )
        )
    return int(bool(perdas))


def _por_tipo(perdas: list[str]) -> set[str]:
    """``movimentacao: movimentos[m1]`` -> ``movimentos``: o que sai, sem o nome de ninguém."""
    return {p.split(": ", 1)[1].split("[")[0].split(".")[0].split(",")[0] for p in perdas}


def _sem_captura() -> Select[Any]:
    """As que não têm mais o original. Captura nova depois da releitura resolve sozinha."""
    t = releituras.c
    novas = (
        select(limpos.c.id)
        .where(limpos.c.entidade == t.entidade, limpos.c.publicado_em > t.criado_em)
        .exists()
    )
    return select(t.entidade, t.pecas).where(t.estado == "sem_captura", ~novas)


async def pendentes(conn: AsyncConnection, limite: int = 50, inicio: int = 0) -> dict[str, Any]:
    """O que espera o curador, com o que sairia de cada ficha."""
    t = releituras.c
    linhas = (
        await conn.execute(select(releituras).where(t.estado == "espera").order_by(t.entidade))
    ).all()
    contagem = Counter(campo for x in linhas for campo in _por_tipo(x.perdas))
    sem = (await conn.execute(_sem_captura().order_by(t.entidade))).all()
    fim = inicio + limite
    return {
        "total": len(linhas),
        "sai": dict(contagem.most_common()),
        "itens": [
            {"entidade": x.entidade, "perdas": x.perdas, "total": x.total}
            for x in linhas[inicio:fim]
        ],
        "sem_captura": {
            "total": len(sem),
            "entidades": [x.entidade for x in sem[inicio:fim]],
            "pecas": sorted({p for x in sem for p in x.pecas}),
        },
        # As duas listas andam juntas: acaba quando a maior acabar.
        "proximo": fim if fim < max(len(linhas), len(sem)) else None,
    }


async def decidir(
    db: Database,
    bib: Biblioteca,
    executor: Executor,
    *,
    aceitar: bool,
    motivo: str,
    entidades: list[str],
    quem: str,
) -> dict[str, Any]:
    """``aceitar``: grava a leitura nova, com o que ela tira. ``manter``: a ficha fica como está
    até outra versão dos scripts. Sem ``entidades``, todas as que esperam."""
    t = releituras.c
    condicoes = [t.estado == "espera"]
    if entidades:
        condicoes.append(t.entidade.in_(entidades))
    async with db.leitura() as conn:
        alvos = list(
            (
                await conn.execute(select(t.entidade).where(*condicoes).order_by(t.entidade))
            ).scalars()
        )
    if entidades and (fora := sorted(set(entidades) - set(alvos))):
        raise NaoEncontrado(f"não espera(m) decisão: {', '.join(fora[:5])}")
    agora = alvos[:MAX_POR_DECISAO] if aceitar else alvos
    gravadas = 0
    if aceitar:
        for e in agora:
            r = await reanalise.reanalisar(db, bib, executor, e, aplicar=True, quem=quem)
            gravadas += r["gravadas"]
    async with db.escrita() as conn:
        # Aceita e gravada, a ficha já saiu da tabela. Sobra a que a leitura nova recusa por
        # inteiro: nada é apagado por isso, e ela deixa de perguntar.
        await conn.execute(update(releituras).where(t.entidade.in_(agora)).values(estado="mantida"))
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(),
                quem=quem,
                acao="aceitar_releitura" if aceitar else "manter_fichas",
                alvo=None,
                detalhes={"motivo": motivo, "fichas": len(agora), "entidades": agora[:200]},
            )
        )
    return {
        "acao": "aceitar" if aceitar else "manter",
        "fichas": len(agora),
        "chaves_gravadas": gravadas,
        "restantes": len(alvos) - len(agora),
    }
