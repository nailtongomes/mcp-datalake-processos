"""O acesso de cada agente da equipe: o que pode fazer, em que fontes e quanto por dia (D-176).

É um código de acesso como o do cliente (mesma validade, renovação e conexão por OAuth), com uma
diferença: em vez de uma carteira, dá permissões de trabalho. O que não está na permissão não
existe para ele. Decidir continua sendo só do curador.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados, pedidos
from .db import inserir
from .pausas import BRASIL
from .schema import agentes_dia, brutos, propostas
from .schema import pedidos as fila

DIA = 86_400
PREFIXO = "agente:"
CAPTURAR, ENVIAR, PROPOR, LER = "capturar", "enviar", "propor", "ler"
OPERAR, FISCALIZAR = "operar", "fiscalizar"
PERMISSOES = {
    CAPTURAR: "pegar pedidos, capturar e entregar",
    ENVIAR: "mandar páginas, planilhas e documentos que já tem",
    PROPOR: "consertar e propor parser, coletor e roteiro",
    LER: "ler fichas e textos e devolver o que entendeu",
    OPERAR: "cuidar do dia a dia: consultar, organizar, pedir captura e anotar problemas",
    FISCALIZAR: "conferir a ficha com o original, medir o defeito e propor a correção",
}
# O que conta no limite do dia. Entregar o que foi pedido não gasta: pegar o pedido já gastou.
GASTOS = {
    "pedidos": "pedidos pegos",
    "avulsas": "capturas que ninguém pediu",
    "propostas": "parsers, coletores e roteiros enviados",
    "leituras": "processos lidos",
    "solicitados": "capturas que ele pediu",
    "conferidos": "processos que o fiscal comparou com o original",
}
# A meta do fiscal é à parte (D-324): conferir não pode gastar o que ele tem para corrigir.
CONFERIDOS = "conferidos"
META = 10


class LimiteDoDia(RuntimeError):
    """O agente já fez o que podia hoje (vira 429)."""


class ForaDoAcesso(PermissionError):
    """Fonte que este agente não atende (vira 403)."""


@dataclass(frozen=True)
class Agente:
    id: int
    nome: str
    permissoes: frozenset[str]
    fontes: tuple[str, ...] = ()  # com curinga: tjrn-*; vazio: todas
    por_dia: int | None = None

    @property
    def quem(self) -> str:
        """Como ele aparece em ``pedidos.reservado_por`` e nas tarefas."""
        return PREFIXO + self.nome

    def pode(self, permissao: str) -> bool:
        return permissao in self.permissoes

    def atende(self, *nomes: str | None) -> bool:
        """Alguma das ``nomes`` (sistema, fonte, motor) está entre as fontes dele?"""
        return not self.fontes or any(fnmatchcase(n, f) for n in nomes if n for f in self.fontes)

    def conferir_fonte(self, *nomes: str | None) -> None:
        if not self.atende(*nomes):
            pedida = next((n for n in nomes if n), "sem fonte")
            raise ForaDoAcesso(
                f"a fonte {pedida} está fora do acesso deste agente ({', '.join(self.fontes)})"
            )


def montar(codigo: int, cliente: str, dados: dict[str, Any]) -> Agente:
    return Agente(
        codigo,
        cliente.removeprefix(PREFIXO),
        frozenset(dados.get("permissoes") or ()),
        tuple(dados.get("fontes") or ()),
        dados.get("por_dia"),
    )


def hoje(agora: float | None = None) -> str:
    return datetime.fromtimestamp(agora or time.time(), UTC).astimezone(BRASIL).date().isoformat()


async def gasto(conn: AsyncConnection, a: Agente, conferidos: bool = False) -> int:
    t = agentes_dia.c
    do_tipo = t.tipo == CONFERIDOS if conferidos else t.tipo != CONFERIDOS
    q = select(func.coalesce(func.sum(t.total), 0))
    return int(await conn.scalar(q.where(t.agente_id == a.id, t.dia == hoje(), do_tipo)) or 0)


async def restam(conn: AsyncConnection, a: Agente, tipo: str = "") -> int | None:
    """Quanto falta para o limite de hoje. ``None``: sem limite."""
    fiscal = tipo == CONFERIDOS
    limite = a.por_dia or (META if fiscal else None)
    return None if limite is None else max(0, limite - await gasto(conn, a, fiscal))


async def gastar(conn: AsyncConnection, a: Agente, tipo: str, n: int = 1) -> None:
    """Conta ``n`` no dia do agente, na mesma transação do trabalho: ou os dois, ou nada."""
    if n <= 0:
        return
    sobra = await restam(conn, a, tipo)
    if sobra is not None and n > sobra:
        raise LimiteDoDia(
            f"limite de {a.por_dia} por dia deste agente: restam {sobra} hoje. "
            "Volte amanhã ou peça mais ao curador"
        )
    dados = {"agente_id": a.id, "dia": hoje(), "tipo": tipo, "total": n}
    novo = inserir(conn, agentes_dia).values(**dados)
    await conn.execute(
        novo.on_conflict_do_update(
            index_elements=["agente_id", "dia", "tipo"],
            set_={"total": agentes_dia.c.total + novo.excluded.total},
        )
    )


async def conferir_entrega(
    conn: AsyncConnection, a: Agente, capturas: Iterable[tuple[str, str, str | None]]
) -> None:
    """Capturas ``(fonte, entidade, motor)`` que o agente vai entregar. A do processo que ele pegou
    na fila passa; a que ninguém pediu precisa ser de uma fonte dele e conta no limite."""
    por_entidade: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for fonte, entidade, motor in capturas:
        por_entidade[entidade].append((fonte, motor))
    f = fila.c
    nomes = list(por_entidade)
    pegos: set[str] = set()
    for i in range(0, len(nomes), 500):
        pegos |= set(
            await conn.scalars(
                select(f.entidade).where(
                    f.reservado_por == a.quem,
                    f.entidade.in_(nomes[i : i + 500]),
                    f.atualizado_em >= time.time() - DIA,
                )
            )
        )
    avulsas = [e for e in nomes if e not in pegos]
    for e in avulsas:
        for fonte, motor in por_entidade[e]:
            a.conferir_fonte(fonte, motor)
    await gastar(conn, a, "avulsas", len(avulsas))


async def resultados(
    conn: AsyncConnection, donos: dict[str, str], dias: int = 30, agora: float | None = None
) -> dict[str, dict[str, Any]]:
    """O que cada um fez e acertou em ``dias``. ``donos``: impressão do token -> nome."""
    agora = time.time() if agora is None else agora
    desde = agora - dias * DIA
    saida: dict[str, dict[str, Any]] = {
        nome: {
            "pedidos": {"pegos": 0, "entregues": 0, "sem_resposta": 0},
            "capturas": {"total": 0, "nao_entendidas": 0},
            "propostas": {"enviadas": 0, "aprovadas": 0, "recusadas": 0},
        }
        for nome in donos.values()
    }
    f, b, p = fila.c, brutos.c, propostas.c
    por_nome = {PREFIXO + n: n for n in saida}
    for r in await conn.execute(
        select(f.reservado_por, f.estado, func.count().label("n"))
        .where(f.reservado_por.in_(por_nome), f.atualizado_em >= desde)
        .group_by(f.reservado_por, f.estado)
    ):
        feito = saida[por_nome[r.reservado_por]]["pedidos"]
        feito["pegos"] += r.n
        feito["entregues"] += r.n if r.estado == pedidos.ATENDIDO else 0
        # Fila de novo ou esgotado: a reserva venceu ou deu erro. "Sem acesso" é resposta.
        feito["sem_resposta"] += r.n if r.estado in (pedidos.ABERTO, pedidos.FALHOU) else 0
    for r in await conn.execute(
        select(
            b.robo,
            func.count().label("n"),
            func.count().filter(b.estado.in_(estados.PENDENTES)).label("ruins"),
        )
        .where(b.recebido_em >= desde, b.robo.in_(donos))
        .group_by(b.robo)
    ):
        c = saida[donos[r.robo]]["capturas"]
        c["total"] += r.n
        c["nao_entendidas"] += r.ruins
    for r in await conn.execute(
        select(p.autor, p.estado, func.count().label("n"))
        .where(p.criado_em >= desde, p.autor.in_(por_nome))
        .group_by(p.autor, p.estado)
    ):
        c = saida[por_nome[r.autor]]["propostas"]
        c["enviadas"] += r.n
        if r.estado in ("aprovada", "recusada"):
            c[r.estado + "s"] += r.n
    return saida


async def gasto_de_hoje(conn: AsyncConnection) -> dict[int, dict[str, int]]:
    t = agentes_dia.c
    saida: dict[int, dict[str, int]] = defaultdict(dict)
    for r in await conn.execute(select(agentes_dia).where(t.dia == hoje())):
        saida[r.agente_id][r.tipo] = r.total
    return saida
