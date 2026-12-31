"""O que cada acesso usa, por dia: rota da API ou ferramenta do MCP (D-241).

Só contagem. O que entra é o endereço declarado da rota (``/v1/entidades/{entidade}``) ou o nome da
ferramenta, nunca o número do processo, a pergunta ou a resposta. Soma na memória e vai para o
banco uma vez por minuto: ler uma ficha não vira escrita. Uma queda perde no máximo esse minuto.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .db import Database, inserir
from .pausas import hoje
from .schema import compartilhamentos, usos

log = logging.getLogger(__name__)

API, MCP = "api", "mcp"
JANELA_DIAS = 30
INTERVALO_SECONDS = 60
OUTRA = "(nome que não existe)"  # ferramenta inventada: o texto é de quem chamou

# Ligado enquanto uma ferramenta do MCP trabalha: conta a ferramenta, e as rotas que ela chama por
# dentro não contam de novo.
NO_MCP: ContextVar[Callable[[str, bool], None] | None] = ContextVar("uso_no_mcp", default=None)


class Chave(NamedTuple):
    dia: str
    token: str  # a impressão, nunca o token
    canal: str
    nome: str


class Contador:
    def __init__(self) -> None:
        self._soma: dict[Chave, list[int]] = defaultdict(lambda: [0, 0])
        self._quem: dict[str, str] = {}

    def contar(self, ident: Any, canal: str, nome: str, erro: bool) -> None:
        soma = self._soma[Chave(hoje(), ident.impressao, canal, nome)]
        soma[0] += 1
        soma[1] += erro
        self._quem[ident.impressao] = ident.rotulo[:100]

    def pendentes(self) -> list[dict[str, Any]]:
        return [
            {**c._asdict(), "quem": self._quem[c.token], "n": n, "erros": erros}
            for c, (n, erros) in self._soma.items()
        ]

    async def gravar(self, db: Database) -> int:
        if not (linhas := self.pendentes()):
            return 0
        levadas, self._soma = self._soma, defaultdict(lambda: [0, 0])
        try:
            async with db.escrita(fundo=True) as conn:
                novo = inserir(conn, usos)
                await conn.execute(
                    novo.on_conflict_do_update(
                        index_elements=list(Chave._fields),
                        set_={
                            "n": usos.c.n + novo.excluded.n,
                            "erros": usos.c.erros + novo.excluded.erros,
                            "quem": novo.excluded.quem,
                        },
                    ),
                    linhas,
                )
        except BaseException:
            for chave, (n, erros) in levadas.items():  # disco cheio ou parada: fica para a próxima
                soma = self._soma[chave]
                soma[0] += n
                soma[1] += erros
            raise
        return len(linhas)

    async def laco(self, db: Database, parar: asyncio.Event) -> None:
        while not parar.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(parar.wait(), INTERVALO_SECONDS)
            try:
                await self.gravar(db)
            except Exception:
                log.exception("falha ao gravar o uso")


def desde(dias: int) -> str:
    """O primeiro dia de uma janela que termina hoje."""
    return (datetime.fromisoformat(hoje()) - timedelta(days=dias - 1)).date().isoformat()


async def podar(conn: AsyncConnection, dias: int) -> int:
    return (await conn.execute(delete(usos).where(usos.c.dia < desde(dias)))).rowcount


async def _somas(
    conn: AsyncConnection, contador: Contador, dias: int
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Por acesso, canal e nome: o que está no banco e o minuto que ainda não foi para lá."""
    u = usos.c
    q = (
        select(
            *(u.token, u.canal, u.nome, func.max(u.quem).label("quem")),
            *(func.sum(u.n).label("n"), func.sum(u.erros).label("erros")),
            func.max(u.dia).label("dia"),
        )
        .where(u.dia >= desde(dias))
        .group_by(u.token, u.canal, u.nome)
    )
    somas = {(r.token, r.canal, r.nome): dict(r._mapping) for r in await conn.execute(q)}
    for p in contador.pendentes():
        s = somas.setdefault((p["token"], p["canal"], p["nome"]), {**p, "n": 0, "erros": 0})
        s.update(n=s["n"] + p["n"], erros=s["erros"] + p["erros"], dia=max(s["dia"], p["dia"]))
    return somas


async def por_acesso(conn: AsyncConnection, contador: Contador) -> dict[str, int]:
    """Quantas chamadas cada acesso fez em 30 dias, pela impressão do token."""
    total: dict[str, int] = defaultdict(int)
    for (token, _, _), s in (await _somas(conn, contador, JANELA_DIAS)).items():
        total[token] += s["n"]
    return total


async def das_ferramentas(
    conn: AsyncConnection, contador: Contador, dias: int
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Desde quando se conta e, de cada ferramenta do MCP chamada, quantas vezes, por quantos
    acessos e o último dia."""
    primeiro = await conn.scalar(select(func.min(usos.c.dia))) or hoje()
    itens: dict[str, dict[str, Any]] = {}
    for (_, canal, nome), s in (await _somas(conn, contador, dias)).items():
        if canal != MCP:
            continue
        i = itens.setdefault(nome, {"n": 0, "acessos": 0, "ultimo_dia": s["dia"]})
        i["n"] += s["n"]
        i["acessos"] += 1
        i["ultimo_dia"] = max(i["ultimo_dia"], s["dia"])
    return max(primeiro, desde(dias)), itens


async def resumo(
    conn: AsyncConnection,
    contador: Contador,
    dias: int,
    ferramentas: Mapping[str, Iterable[str]],
    rotas: Mapping[str, str],
) -> dict[str, Any]:
    """``ferramentas``: nome -> funções da API que ela chama. ``rotas``: endereço -> função. Rota
    que só uma ferramenta em uso chama não entra em ``sem_uso``."""
    somas = await _somas(conn, contador, dias)
    primeiro = await conn.scalar(select(func.min(usos.c.dia)))
    t = compartilhamentos.c
    nomes = {f"token:{r.digest[:10]}": r.nome for r in await conn.execute(select(t.digest, t.nome))}
    acessos: dict[str, dict[str, Any]] = {}
    itens: dict[tuple[str, str], dict[str, Any]] = {}
    for (token, canal, nome), s in sorted(somas.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        novo = {"quem": s["quem"], "nome": nomes.get(token), "token": token}
        a = acessos.setdefault(
            token, {**novo, "n": 0, "erros": 0, "ultimo_dia": s["dia"], "mais_usados": []}
        )
        i = itens.setdefault(
            (canal, nome), {"canal": canal, "nome": nome, "n": 0, "erros": 0, "acessos": 0}
        )
        for alvo in (a, i):
            alvo["n"] += s["n"]
            alvo["erros"] += s["erros"]
        i["acessos"] += 1
        a["ultimo_dia"] = max(a["ultimo_dia"], s["dia"])
        if len(a["mais_usados"]) < 5:
            a["mais_usados"].append({"canal": canal, "nome": nome, "n": s["n"]})
    usadas = {nome for canal, nome in itens if canal == MCP}
    por_dentro = {f for nome in usadas for f in ferramentas.get(nome, ())}
    return {
        "dias": dias,
        "contando_desde": min(d for d in (primeiro, hoje()) if d),
        "acessos": sorted(acessos.values(), key=lambda a: -a["n"]),
        "itens": sorted(itens.values(), key=lambda i: -i["n"]),
        "sem_uso": {
            "ferramentas": sorted(set(ferramentas) - usadas),
            "rotas": sorted(
                r for r, f in rotas.items() if (API, r) not in itens and f not in por_dentro
            ),
        },
    }
