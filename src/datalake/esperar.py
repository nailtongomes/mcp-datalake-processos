"""O que esperar de um processo, pelo que já aconteceu com os parecidos (D-340, D-341).

De cada ficha sai o percurso: as etapas por que o processo passou, com a data. Juntando a base:
quanto tempo se fica em cada etapa, o que costuma vir depois e com que frequência o tribunal muda
a sentença. A comparação começa na vara; com poucos casos ali, vai para a classe no tribunal e
depois para o tribunal inteiro. Com menos de 20 casos não se diz nada.

É retrato do passado: não calcula vencimento (D-157) nem a chance de ganhar (D-339).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from functools import lru_cache
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import leitura, numero, trajeto
from .config import DIA
from .consolidacao import _orgao, comparavel
from .db import Database
from .schema import entidades
from .trajeto import ARQUIVADO, DE_VOLTA, RECURSAL, SENTENCIADO, percurso

log = logging.getLogger(__name__)
MINIMO = 20  # com menos casos que isso, percentual e tempo enganam (D-339)
POUCOS = 5  # com menos processos ainda na etapa, um só que sai decide o prazo sozinho
RARO = 5  # %: saída mais rara que isso não é o que "costuma" vir
SAIDAS = 3
ALEM = 30  # dias depois do comum: um dia a mais não é demora
LOTE = 500  # fichas por leitura: outra tarefa passa entre um lote e outro
UMA_HORA, FOLGA, OLHAR = 3600.0, 500, 5.0

_VEM = {
    SENTENCIADO: "sentença",
    RECURSAL: "recurso",
    DE_VOLTA: "volta do recurso",
    "Transitado": "trânsito em julgado",
    ARQUIVADO: "arquivamento",
    "Conhecimento": "volta para nova sentença",
}
_ESTA = {
    "Conhecimento": "Espera a sentença",
    SENTENCIADO: "Está com sentença, sem recurso julgado",
    RECURSAL: "Está no recurso",
    DE_VOLTA: "Voltou do recurso",
    "Transitado": "Está em definitivo, sem cobrança",
    "Cumprimento de Sentença": "Está em cumprimento de sentença",
    "Execução": "Está em execução",
}

Chave = tuple[str, ...]
Contas = dict[tuple[Chave, str], Counter[tuple[int, str | None]]]


# --- Com quem comparar ------------------------------------------------------------------------


# As mesmas varas e classes se repetem aos milhares: reconhecer o nome uma vez basta.
_da_vara = lru_cache(20_000)(_orgao)
_da_classe = lru_cache(2_000)(comparavel)


def _niveis(nome: str, p: dict[str, Any], etapa: str) -> list[tuple[Chave, str]]:
    """Com quem comparar, do mais parecido para o mais geral, e como chamar cada recorte."""
    _, tribunal, origem = numero.partes(nome)
    if not tribunal:
        return []
    sigla = numero.TRIBUNAIS.get(tribunal, tribunal)
    saida: list[tuple[Chave, str]] = []
    # O número traz a comarca de origem: há uma "1ª Vara Cível" em cada uma.
    if (vara := p.get("vara")) and etapa != RECURSAL:
        saida.append(((tribunal, origem, _da_vara(vara, p.get("comarca"))), str(vara)))
    if classe := p.get("classe"):
        saida.append(((tribunal, _da_classe(classe)), f"{sigla}, {classe}"))
    return [*saida, ((tribunal,), sigla)]


def _dias(de: str | None, ate: str | None) -> int | None:
    try:
        dias = (date.fromisoformat(str(ate)[:10]) - date.fromisoformat(str(de)[:10])).days
    except ValueError:
        return None
    return dias if dias >= 0 else None


# --- As contas da base ------------------------------------------------------------------------


def somar(contas: Contas, nome: str, p: dict[str, Any], visto: str) -> None:
    """Cada etapa uma vez por processo. ``None`` na saída: ainda estava nela quando foi visto."""
    vistas: set[str] = set()
    etapas = p["etapas"]
    for n, (etapa, desde) in enumerate(etapas):
        if etapa in vistas or etapa == ARQUIVADO:
            continue
        vistas.add(etapa)
        saiu, ate = etapas[n + 1] if n + 1 < len(etapas) else (None, visto)
        if (dias := _dias(desde, ate)) is None:
            continue
        for chave, _ in _niveis(nome, p, etapa):
            contas.setdefault((chave, etapa), Counter())[dias, saiu] += 1


def tempos(casos: Counter[tuple[int, str | None]]) -> dict[str, Any] | None:
    """Em quantos dias metade, e 3 de cada 4, saem da etapa.

    Olhar só quem já saiu daria tempo curto demais: os demorados ainda estão lá. Quem espera conta
    até o dia em que foi visto (Kaplan-Meier). ``None`` no prazo: ainda não dá para saber."""
    saidas = Counter[str]()
    for (_, saiu), n in casos.items():
        if saiu:
            saidas[saiu] += n
    sairam = sum(saidas.values())
    if sairam < MINIMO:
        return None
    por_dia: dict[int, list[int]] = {}
    for (dias, saiu), n in casos.items():
        por_dia.setdefault(dias, [0, 0])[0 if saiu else 1] += n
    restam, ficam = casos.total(), 1.0
    metade = tres_quartos = None
    for dias in sorted(por_dia):
        if restam < POUCOS:
            break
        foram, sumiram = por_dia[dias]
        ficam *= 1 - foram / restam
        restam -= foram + sumiram
        if metade is None and ficam <= 0.5:
            metade = dias
        if ficam <= 0.25:
            tres_quartos = dias
            break
    depois = [(e, round(100 * n / sairam)) for e, n in saidas.most_common(SAIDAS)]
    return {
        "casos": casos.total(),
        "metade": metade,
        "tres_quartos": tres_quartos,
        "depois": [{"etapa": e, "pct": pct} for e, pct in depois if pct >= RARO],
    }


def mudancas(casos: Counter[str]) -> dict[str, int] | None:
    """De quantos recursos julgados o tribunal mudou a sentença, em parte ou no todo."""
    if (total := casos.total()) < MINIMO:
        return None
    return {"casos": total, "pct": round(100 * sum(casos[r] for r in trajeto.MUDARAM) / total)}


class Esperar:
    """As contas prontas, na memória: refeitas em segundo plano."""

    def __init__(self) -> None:
        self.tempos: dict[tuple[Chave, str], dict[str, Any]] = {}
        self.recursos: dict[Chave, dict[str, int]] = {}
        self.processos = 0

    async def calcular(self, db: Database) -> int:
        contas: Contas = {}
        recursos: dict[Chave, Counter[str]] = {}
        ultima, processos = "", 0

        async def ler(conn: AsyncConnection) -> list[Any]:
            r = entidades.c.resumo
            linhas = await conn.execute(
                select(
                    entidades.c.entidade,
                    entidades.c.ultimo_evento,
                    func.json_extract(r, "$.percurso").label("percurso"),
                    func.json_extract(r, "$.indicadores.sentenca_revista.valor").label("revista"),
                )
                .where(entidades.c.entidade > ultima)
                .order_by(entidades.c.entidade)
                .limit(LOTE)
            )
            achadas = linhas.all()
            vistas = await leitura.ultimas_capturas(conn, [x.entidade for x in achadas])
            return [(x, vistas.get(x.entidade)) for x in achadas]

        while pagina := await db.num_passo(ler, fundo=True):
            ultima = pagina[-1][0].entidade
            for x, vista in pagina:
                if not x.percurso:
                    continue
                p = json.loads(x.percurso)
                processos += 1
                somar(contas, x.entidade, p, dia_visto(vista, x.ultimo_evento))
                if x.revista in (*trajeto.MUDARAM, "mantida"):
                    for chave, _ in _niveis(x.entidade, p, RECURSAL):
                        recursos.setdefault(chave, Counter())[x.revista] += 1

        def fechar() -> tuple[dict[tuple[Chave, str], Any], dict[Chave, Any]]:
            return (
                {k: t for k, c in contas.items() if (t := tempos(c))},
                {k: m for k, c in recursos.items() if (m := mudancas(c))},
            )

        self.tempos, self.recursos = await asyncio.to_thread(fechar)
        self.processos = processos
        return processos

    async def laco(
        self, db: Database, parar: asyncio.Event, refazendo: Callable[[], bool] = lambda: False
    ) -> None:
        """De hora em hora na base pequena; na grande, menos, até uma vez por dia: o que se gasta
        contando não passa de um segundo a cada oito minutos. Fichas em ``refazendo``, como depois
        de atualizar: conta de novo assim que acabam."""
        while not parar.is_set():
            inicio, pela_metade = time.monotonic(), refazendo()
            try:
                await self.calcular(db)
            except Exception:
                log.exception("falha nas contas do que esperar")
            agora = time.monotonic()
            ate = agora + min(max(FOLGA * (agora - inicio), UMA_HORA), DIA)
            while (falta := ate - time.monotonic()) > 0 and not parar.is_set():
                if refazendo():
                    pela_metade = True
                elif pela_metade:
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(parar.wait(), min(falta, OLHAR))

    # --- A comparação ---

    def recurso(self, nome: str, p: dict[str, Any]) -> dict[str, Any] | None:
        for chave, onde in _niveis(nome, p, RECURSAL):
            if achado := self.recursos.get(chave):
                return {"muda_pct": achado["pct"], "casos": achado["casos"], "onde": onde}
        return None

    def comparar(self, nome: str, p: dict[str, Any] | None, visto: str) -> dict[str, Any] | None:
        """O processo ao lado dos parecidos. ``None``: arquivado, suspenso ou poucos casos."""
        if not p or p.get("suspenso"):
            return None
        etapa, desde = p["etapas"][-1]
        achado = next(
            (
                (t, onde)
                for chave, onde in _niveis(nome, p, etapa)
                if (t := self.tempos.get((chave, etapa)))
            ),
            None,
        )
        if achado is None:
            return None
        t, onde = achado
        ha, limite = _dias(desde, visto), t["tres_quartos"]
        return {
            "etapa": etapa,
            "desde": desde,
            "ha_dias": ha,
            "metade_em_dias": t["metade"],
            "tres_quartos_em_dias": limite,
            "demorando": ha is not None and limite is not None and ha > limite + ALEM,
            "depois": t["depois"],
            "recurso": self.recurso(nome, p) if etapa in (SENTENCIADO, RECURSAL) else None,
            "casos": t["casos"],
            "onde": onde,
        }

    def na_ficha(self, nota: dict[str, Any]) -> dict[str, Any] | None:
        """Para a ficha resumida. O tempo vai até a última vez em que o tribunal foi visto."""
        c = nota["consolidado"]
        if not (p := percurso(c)):
            return None
        ultimo = max(str(m.get("data_hora") or "")[:10] for m in c["listas"]["movimentos"])
        visto = dia_visto((nota.get("confianca") or {}).get("ultima_captura"), ultimo)
        e = self.comparar(nota["entidade"], p, visto)
        return e and {"dito": _dito(e), **e}


def dia_visto(captura: float | None, evento: Any) -> str:
    """O último dia de que se sabe algo: o da última consulta ou o do último andamento."""
    dia = str(evento or "")[:10]
    if captura is None:
        return dia
    return max(dia, datetime.fromtimestamp(captura, UTC).date().isoformat())


# --- Em palavras ------------------------------------------------------------------------------


def tempo(dias: int) -> str:
    if dias < 60:
        return "1 dia" if dias == 1 else f"{dias} dias"
    meses = round(dias / 30.44)
    if meses < 24:
        return f"{meses} meses"
    anos, resto = divmod(meses, 12)
    return f"{anos} anos" + (f" e {resto} {'mês' if resto == 1 else 'meses'}" if resto else "")


def _ou(itens: Iterable[str]) -> str:
    *antes, ultimo = itens
    return f"{', '.join(antes)} ou {ultimo}" if antes else ultimo


def _dito(e: dict[str, Any]) -> str:
    frases = []
    ha = f" há {tempo(e['ha_dias'])}" if e["ha_dias"] is not None else ""
    frases.append(_ESTA.get(e["etapa"], e["etapa"]) + ha)
    if (metade := e["metade_em_dias"]) is not None:
        tres = e["tres_quartos_em_dias"]
        dos = f"Dos parecidos ({e['onde']}), "
        if tres is not None and tempo(tres) == tempo(metade):
            frases.append(f"{dos}3 de cada 4 saem desta etapa em até {tempo(tres)}")
        else:
            resto = f", e 3 de cada 4 em até {tempo(tres)}" if tres is not None else ""
            frases.append(f"{dos}metade sai desta etapa em até {tempo(metade)}{resto}")
    if e["demorando"]:
        frases.append("Este demora mais que o comum")
    if e["depois"]:
        depois = _ou(
            f"{_VEM.get(d['etapa'], d['etapa'].lower())} ({d['pct']}%)" for d in e["depois"]
        )
        frases.append(f"Depois costuma vir {depois}")
    if r := e["recurso"]:
        frases.append(f"O recurso muda a sentença em {r['muda_pct']}% dos casos ({r['onde']})")
    return ". ".join(frases) + "."
