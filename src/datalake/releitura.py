"""Releitura das fichas depois que um parser muda (D-149).

O parser novo só lê o que chega; o que já estava publicado continua como o antigo deixou. Aqui as
fichas defasadas são refeitas sozinhas, em segundo plano, quando o serviço sobe ou um script é
aprovado. Só vale sem ninguém olhar o que **não tira nada**: chave em que sairia um campo ou um
item fica como está e espera o curador, que decide uma vez para todas. Ficha cuja captura já foi
apagada (D-05) não tem como ser relida: fica anotada, com o que pedir de novo.

Antes de mexer na base, uma amostra espalhada é refeita **sem gravar**, com as regras e com os
parsers de agora (D-298). Se dela saísse dado demais, nada é gravado e o curador decide. A que já
esperava o curador por perder dado não entra na amostra: ela não diz nada da versão nova (D-366).
"""

from __future__ import annotations

import hashlib
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import conhecimento, reanalise
from .biblioteca import Biblioteca
from .consolidacao import consolidar
from .db import Database
from .erros import Conflito
from .executor import Executor
from .pipeline import NaoEncontrado
from .schema import auditoria, entidades, limpos, releituras

log = logging.getLogger(__name__)
MAX_POR_DECISAO = 200
SISTEMA = "sistema"
AMOSTRA = 200  # fichas refeitas sem gravar, antes de mexer na base
TOLERA, POUCAS = 0.05, 3  # para se piorar em mais de 5% da amostra, e em 3 fichas ou mais
AMOSTRADA, PAROU = "amostra_das_fichas", "fichas_pararam"
SEGUIU, FICOU = "fichas_seguiram", "fichas_ficaram"  # o que o curador decidiu
EXEMPLOS = 5
# ``anterior``: esperava o curador por outra versão dos scripts, e esta parou antes de relê-la.
ESPERAVAM = ("espera", "mantida", "anterior")


def assinatura(bib: Biblioteca) -> str:
    """Com que scripts e contratos as fichas são lidas: mudou, tudo o que esperava é relido."""
    partes = [f"{s.nome}@{s.versao}:{s.sha}" for s in bib.scripts.values()]
    partes += [f"{s.tipo}.v{s.versao}" for s in bib.schemas.values()]
    return hashlib.sha256("\n".join(sorted(partes)).encode()).hexdigest()


# --- A amostra, antes da base (D-298) -----------------------------------------------------------


@dataclass
class Amostra:
    """O que aconteceria com algumas fichas. ``etapa``: ``regras`` (como a ficha é montada) ou
    ``parsers`` (como a captura é lida)."""

    etapa: str
    vistas: int = 0
    piores: int = 0
    sai: Counter[str] = field(default_factory=Counter)  # o que sai e de quantas fichas
    exemplos: list[str] = field(default_factory=list)

    def anotar(self, entidade: str, sai: set[str]) -> None:
        self.vistas += 1
        if sai:
            self.piores += 1
            self.sai.update(sai)
            if len(self.exemplos) < EXEMPLOS:
                self.exemplos.append(entidade)

    @property
    def piora(self) -> bool:
        return self.piores >= POUCAS and self.piores > TOLERA * self.vistas


def _marca(bib: Biblioteca) -> str:
    return f"{assinatura(bib)}:{bib.regras_sha}"


async def _decisao(conn: AsyncConnection, bib: Biblioteca) -> Any:
    """A última parada, ou o que se decidiu dela. Regra ou parser novo: vale tentar de novo."""
    a = auditoria.c
    ultima = select(a.quando, a.acao, a.detalhes).where(a.acao.in_((PAROU, SEGUIU, FICOU)))
    r = (await conn.execute(ultima.order_by(a.id.desc()).limit(1))).one_or_none()
    return r if r is not None and r.detalhes["leitura"] == _marca(bib) else None


async def parada(conn: AsyncConnection, bib: Biblioteca) -> dict[str, Any] | None:
    """A releitura que parou e espera o curador."""
    r = await _decisao(conn, bib)
    if r is None or r.acao != PAROU:
        return None
    return {"desde": r.quando} | {k: v for k, v in r.detalhes.items() if k != "leitura"}


async def _registrar(db: Database, acao: str, quem: str, detalhes: dict[str, Any]) -> None:
    async with db.escrita(fundo=True) as conn:
        await conn.execute(
            insert(auditoria).values(quando=time.time(), quem=quem, acao=acao, detalhes=detalhes)
        )


async def pode_seguir(db: Database, bib: Biblioteca, etapa: str, colher: Callable[[], Any]) -> bool:
    """Tira a amostra, a não ser que o curador já tenha decidido."""
    async with db.leitura() as conn:
        dita = await _decisao(conn, bib)
    if dita is not None and dita.acao != SEGUIU:
        return False
    if dita is not None and dita.detalhes["etapa"] == etapa:
        return True
    a: Amostra = await colher()
    if not a.vistas:
        return True
    detalhes = vars(a) | {"sai": dict(a.sai.most_common()), "leitura": _marca(bib)}
    await _registrar(db, PAROU if a.piora else AMOSTRADA, SISTEMA, detalhes)
    if a.piora:
        log.warning(
            "fichas: parei antes de gravar; %d das %d da amostra perderiam dado (%s)",
            *(a.piores, a.vistas, dict(a.sai)),
        )
    return not a.piora


def _saiu(velha: dict[str, Any], nova: dict[str, Any], bib: Biblioteca) -> set[str]:
    """O que a ficha tinha e deixaria de ter. Repetido que sai da lista não é perda (D-166)."""
    unicos = {s.colecao.campo: s.colecao.unico for s in bib.schemas.values() if s.colecao}
    sai = _nomes(reanalise.perdas(_valores(velha, "campos"), _valores(nova, "campos")))
    antes, depois = _valores(velha, "indicadores"), _valores(nova, "indicadores")
    sai |= {f"indicador {n}" for n in _nomes(reanalise.perdas(antes, depois))}
    for lista, itens in velha.get("listas", {}).items():
        agora = nova.get("listas", {}).get(lista, [])
        # Só a que encolheu: comparar item por item as 100 mais longas custaria mais que refazê-las.
        if len(agora) < len(itens) and reanalise.perdas(itens, agora, unicos.get(lista, ())):
            sai.add(lista)
    return sai


def _valores(ficha: dict[str, Any], secao: str) -> dict[str, Any]:
    return {n: i.get("valor") for n, i in ficha.get(secao, {}).items()}


def _nomes(perdas: list[str]) -> set[str]:
    return {p.split("[")[0].split(".")[0] for p in perdas}


async def amostra_das_regras(db: Database, bib: Biblioteca) -> Amostra:
    """Monta de novo, sem gravar, fichas de outra regra, do começo ao fim da base."""
    a = Amostra("regras")

    async def escolher(conn: AsyncConnection) -> list[str]:
        velhas = conhecimento.de_outra_regra(bib)
        total = await conn.scalar(select(func.count()).select_from(entidades).where(velhas)) or 0
        passo = max(total // AMOSTRA, 1)
        numeradas = (
            select(
                entidades.c.entidade,
                func.row_number().over(order_by=entidades.c.entidade).label("n"),
            )
            .where(velhas)
            .subquery()
        )
        q = select(numeradas.c.entidade).where(numeradas.c.n % passo == 0).limit(AMOSTRA)
        return list(await conn.scalars(q))

    for nome in await db.num_passo(escolher, fundo=True):

        async def comparar(conn: AsyncConnection, nome: str = nome) -> set[str]:
            guardada = select(entidades.c.consolidado).where(entidades.c.entidade == nome)
            velha = await conn.scalar(guardada)
            nova = consolidar(
                await conhecimento.registros_atuais(conn, nome),
                bib,
                await conhecimento.resolucoes_de(conn, nome),
                await conhecimento.anotacoes_atuais(conn, nome),
            )
            return _saiu(velha or {}, nova, bib)

        a.anotar(nome, await db.num_passo(comparar, fundo=True))
    return a


async def _amostra_dos_parsers(
    db: Database, bib: Biblioteca, executor: Executor, defasadas: list[str]
) -> Amostra:
    a = Amostra("parsers")
    for nome in defasadas[:: max(len(defasadas) // AMOSTRA, 1)][:AMOSTRA]:
        try:
            r = await reanalise.reanalisar(db, bib, executor, nome, so_sem_perda=True)
            sai = _por_tipo([p for c in r["chaves"] for p in _perdas(c)])
        except Exception:
            log.exception("amostra: a releitura de uma ficha falhou")
            sai = {"a ficha não pôde ser relida"}
        a.anotar(nome, sai)
    return a


# --- A base -------------------------------------------------------------------------------------


async def reler(
    db: Database, bib: Biblioteca, executor: Executor, restam: Callable[[int], None] | None = None
) -> dict[str, int]:
    """Relê todas as defasadas, uma por vez, para não disputar os processos com o que chega."""
    feito = Counter[str]()
    leitura = assinatura(bib)
    de_antes = releituras.c.leitura != leitura
    esperavam = de_antes & releituras.c.estado.in_(ESPERAVAM)
    async with db.leitura() as conn:
        conhecidas = set(await conn.scalars(select(releituras.c.entidade).where(esperavam)))
    # Uma busca só: repetir a cada cem fichas custava mais que relê-las, numa base grande (D-298).
    faltam = (await reanalise.defasadas(db, bib, limite=sys.maxsize, leitura=leitura))["entidades"]
    novas = [e for e in faltam if e not in conhecidas]
    if faltam and not await pode_seguir(
        db, bib, "parsers", lambda: _amostra_dos_parsers(db, bib, executor, novas)
    ):
        async with db.escrita(fundo=True) as conn:
            await conn.execute(update(releituras).where(esperavam).values(estado="anterior"))
        return {}
    async with db.escrita(fundo=True) as conn:
        # O que esperava por outra versão dos scripts é relido com a de agora.
        await conn.execute(delete(releituras).where(de_antes))
    faltam.reverse()
    while faltam:
        entidade = faltam.pop()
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
        if restam:
            restam(len(faltam))
    if feito:
        await _registrar(db, "releitura", SISTEMA, dict(feito))
        log.info("releitura: %s", dict(feito))
    return dict(feito)


async def _anotar(db: Database, leitura: str, r: dict[str, Any]) -> int:
    """Guarda por que a ficha não ficou em dia. Em dia: nada a anotar."""
    chaves = [
        c for c in r["chaves"] if c["situacao"] in ("espera", "incompleta", "sem_dados_validos")
    ]
    if not chaves:
        return 0
    perdas = [p for c in chaves for p in _perdas(c)]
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


def _perdas(chave: dict[str, Any]) -> list[str]:
    if chave["situacao"] == "sem_dados_validos":
        return [f"{chave['tipo']}: tudo, porque a leitura nova recusa a captura"]
    return [f"{chave['tipo']}: {p}" for p in chave.get("perdas", [])]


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


async def decidir_parada(
    db: Database, bib: Biblioteca, *, seguir: bool, motivo: str, quem: str
) -> None:
    async with db.leitura() as conn:
        dela = await parada(conn, bib)
    if dela is None:
        raise Conflito("nenhuma releitura está parada")
    detalhes = {"leitura": _marca(bib), "etapa": dela["etapa"], "motivo": motivo}
    await _registrar(db, SEGUIU if seguir else FICOU, quem, detalhes)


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
