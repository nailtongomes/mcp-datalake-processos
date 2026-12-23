"""Processo de controle (D-172): um processo conhecido por fonte, recapturado todo dia.

A nota por fonte (D-162) olha o conjunto e demora a mexer. Aqui a pergunta é outra: este processo,
que já se sabe como é, ainda sai igual? Se a página mudou, o aviso é do mesmo dia.

A ficha não serve para isso: ela acumula, e o que uma captura deixou de trazer continua lá. Por
isso a esteira anota aqui o que cada captura do controle trouxe, antes de juntar com o resto. A
primeira vira o esperado; enquanto as seguintes trouxerem o mesmo ou mais, o esperado cresce junto.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados, pedidos
from .biblioteca import Biblioteca
from .consolidacao import comparavel
from .db import Database, inserir
from .pedidos import DESFECHOS
from .schema import brutos, controles, limpos
from .schema import pedidos as fila

DIA = 86_400
PECAS = ("capa", "movimentos")
CAPA, ANDAMENTOS = "capa", "movimentacao"
NOMES = {CAPA: "a capa", ANDAMENTOS: "os andamentos"}
TIPOS = tuple(NOMES)
CAMPOS = ("classe", "orgao_julgador", "data_distribuicao", "data_autuacao", "valor_causa")
MESMA_CAPTURA = 1_800  # páginas do mesmo processo, enviadas uma a uma, contam juntas
INTERVALO = 0.8 * DIA  # a varredura é de hora em hora: assim o pedido não anda um pouco por dia
SEM_CAPTURA = 1.5 * DIA
AUTOR = "controle"
PRIORIDADE = 3


def _retrato(tipo: str, dados: Any) -> dict[str, Any]:
    dados = dados if isinstance(dados, dict) else {}
    if tipo == ANDAMENTOS:
        movs: Iterable[Any] = dados.get("movimentos") or []
        horas = {
            str(m["data_hora"])[:16] for m in movs if isinstance(m, dict) and m.get("data_hora")
        }
        return {"horas": sorted(horas)}
    partes = dados.get("partes") or []
    return {
        "campos": {c: v for c in CAMPOS if (v := dados.get(c)) not in (None, "", [])},
        "partes": sorted({str(p["nome"]) for p in partes if isinstance(p, dict) and p.get("nome")}),
    }


def _juntar(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    return {
        k: {**v, **b[k]} if isinstance(v, dict) else sorted({*v, *b[k]})
        for k, v in a.items()
        if k != "em"
    }


def _igual(a: Any, b: Any) -> bool:
    if isinstance(a, int | float) and isinstance(b, int | float):
        return abs(a - b) < 0.01
    return comparavel(str(a)) == comparavel(str(b))


def comparar(esperado: dict[str, Any], visto: dict[str, Any]) -> list[str]:
    """O que mudou para pior, em frases. Vazio: a fonte continua trazendo tudo."""
    saida = []
    if (e := esperado.get(CAPA)) and (v := visto.get(CAPA)) is not None:
        for campo, valor in e["campos"].items():
            nome, novo = campo.replace("_", " "), v["campos"].get(campo)
            if novo is None:
                saida.append(f"{nome} sumiu (era {valor})")
            elif not _igual(valor, novo):
                saida.append(f"{nome} mudou de {valor} para {novo}")
        tem = {comparavel(p) for p in v["partes"]}
        if faltam := [p for p in e["partes"] if comparavel(p) not in tem]:
            saida.append(f"{len(faltam)} de {len(e['partes'])} partes sumiram")
    if (e := esperado.get(ANDAMENTOS)) and (v := visto.get(ANDAMENTOS)) is not None:
        antes, agora = set(e["horas"]), set(v["horas"])
        if len(agora) < 0.9 * len(antes):
            saida.append(f"traz andamentos de {len(agora)} horários; eram {len(antes)}")
        elif len(antes & agora) < len(antes) / 2:  # há fonte que só mostra os últimos
            saida.append("os andamentos mudaram de data ou hora")
    return saida


def _cresceu(antes: dict[str, Any], agora: dict[str, Any]) -> bool:
    return len(agora.get("horas", ())) >= len(antes.get("horas", ()))


async def anotar(
    conn: AsyncConnection, fonte: str, entidade: str, tipo: str, dados: Any, agora: float
) -> None:
    """A esteira leu uma captura. Se for a do controle da fonte, guarda o que ela trouxe."""
    if tipo not in TIPOS:
        return
    c = controles.c
    linha = (
        await conn.execute(
            select(c.esperado, c.visto).where(c.fonte == fonte, c.entidade == entidade)
        )
    ).first()
    if linha is None:
        return
    esperado, visto = dict(linha.esperado), dict(linha.visto)
    novo = _retrato(tipo, dados)
    antes, base = visto.get(tipo), esperado.get(tipo)
    if antes and agora - antes["em"] < MESMA_CAPTURA:
        novo = _juntar(antes, novo)
    visto[tipo] = {**novo, "em": agora}
    primeira = base is not None and agora - base["em"] < MESMA_CAPTURA
    if base is None or primeira:
        esperado[tipo] = {
            **(_juntar(base, novo) if base else novo),
            "em": (base or {"em": agora})["em"],
        }
    elif _cresceu(base, novo) and not comparar({tipo: base}, {tipo: novo}):
        esperado[tipo] = {**novo, "em": base["em"]}
    await conn.execute(
        update(controles).where(c.fonte == fonte).values(esperado=esperado, visto=visto)
    )


async def definir(conn: AsyncConnection, fonte: str, entidade: str, autor: str) -> None:
    """Um controle por fonte: definir outro processo recomeça do zero."""
    valores = {
        "entidade": entidade,
        "esperado": {},
        "visto": {},
        "autor": autor,
        "definido_em": time.time(),
    }
    await conn.execute(
        inserir(conn, controles)
        .values(fonte=fonte, **valores)
        .on_conflict_do_update(index_elements=["fonte"], set_=valores)
    )


async def aceitar(conn: AsyncConnection, fonte: str) -> bool:
    """O tribunal mudou mesmo: o que a última captura trouxe passa a ser o esperado."""
    c = (await conn.execute(select(controles).where(controles.c.fonte == fonte))).first()
    if c is None or not c.visto:
        return False
    ultimas, _ = await _capturas(conn, c.entidade, fonte)
    parou = {tipo for tipo, r in ultimas.items() if _sem_a_peca(r, tipo, c.visto)}
    fica = {t: v for t, v in c.visto.items() if t not in parou}
    await conn.execute(
        update(controles).where(controles.c.fonte == fonte).values(esperado=fica, visto=fica)
    )
    return True


async def numero_de(conn: AsyncConnection, fonte: str) -> str | None:
    numero: str | None = await conn.scalar(
        select(controles.c.entidade).where(controles.c.fonte == fonte)
    )
    return numero


async def fonte_de(conn: AsyncConnection, entidade: str, menos: str) -> str | None:
    fonte: str | None = await conn.scalar(
        select(controles.c.fonte).where(
            controles.c.entidade == entidade, controles.c.fonte != menos
        )
    )
    return fonte


async def remover(conn: AsyncConnection, fonte: str) -> str | None:
    alvo: str | None = await conn.scalar(
        delete(controles).where(controles.c.fonte == fonte).returning(controles.c.entidade)
    )
    return alvo


async def _capturas(
    conn: AsyncConnection, entidade: str, fonte: str
) -> tuple[dict[str, Any], list[int]]:
    """A última captura de cada peça, e as que ninguém entendeu."""
    b, p = brutos.c, limpos.c
    publicou = (
        await conn.execute(
            select(b.chave, p.tipo)
            .join(limpos, p.bruto_id == b.id)
            .where(p.entidade == entidade, p.fonte == fonte, p.tipo.in_(TIPOS))
            .distinct()
        )
    ).all()
    ultimas = (
        select(func.max(b.id))
        .where(
            b.entidade == entidade,
            b.historico == 0,
            or_(b.fonte == fonte, b.chave.in_({r.chave for r in publicou})),
        )
        .group_by(b.chave)
    )
    linhas = (
        await conn.execute(
            select(b.id, b.chave, b.estado, b.ultimo_recebimento, b.processado_em).where(
                b.id.in_(ultimas)
            )
        )
    ).all()
    por_chave = {r.chave: r for r in linhas}
    por_tipo: dict[str, Any] = {}
    for r in publicou:
        nova, atual = por_chave.get(r.chave), por_tipo.get(r.tipo)
        if nova and (atual is None or nova.ultimo_recebimento > atual.ultimo_recebimento):
            por_tipo[r.tipo] = nova
    return por_tipo, [r.id for r in linhas if r.estado in estados.PENDENTES]


async def _ultima_resposta(conn: AsyncConnection, entidade: str) -> str | None:
    f = fila.c
    estado: str | None = await conn.scalar(
        select(f.estado)
        .where(f.entidade == entidade, f.solicitante == AUTOR)
        .order_by(f.id.desc())
        .limit(1)
    )
    return estado


def _sem_a_peca(ultima: Any, tipo: str, visto: dict[str, Any]) -> bool:
    """A captura foi lida, mas saiu sem a peça que ela sempre trazia."""
    return (
        tipo in visto
        and ultima.estado in estados.TRATADOS
        and (ultima.processado_em or 0) > visto[tipo]["em"] + MESMA_CAPTURA
    )


async def avaliar(conn: AsyncConnection, agora: float | None = None) -> list[dict[str, Any]]:
    """Cada controle com a situação: ``esperando`` a primeira captura, ``ok``, ``diferente``,
    ``nao_lida`` ou ``sem_captura``."""
    agora = time.time() if agora is None else agora
    saida = []
    for c in (await conn.execute(select(controles).order_by(controles.c.fonte))).all():
        ultimas, sem_leitura = await _capturas(conn, c.entidade, c.fonte)
        # A mais atrasada das duas peças: capa em dia não desculpa andamento parado.
        em = min((r.ultimo_recebimento for r in ultimas.values()), default=None)
        problemas = [
            f"a última captura veio sem {NOMES[tipo]}"
            for tipo, r in ultimas.items()
            if _sem_a_peca(r, tipo, c.visto)
        ] + comparar(c.esperado, c.visto)
        if sem_leitura:
            situacao = "nao_lida"
            problemas = [f"a captura {i} chegou e nenhum parser entendeu" for i in sem_leitura[:3]]
        elif problemas:
            situacao = "diferente"
        elif agora - max(em or 0.0, c.definido_em) > SEM_CAPTURA:
            situacao = "sem_captura"
            resposta = await _ultima_resposta(conn, c.entidade)
            dias = int((agora - max(em or 0.0, c.definido_em)) / DIA)
            motivo = (
                f"; último pedido: {DESFECHOS[resposta]}"
                if resposta in DESFECHOS and resposta != pedidos.ATENDIDO
                else ""
            )
            problemas = [f"sem captura há {dias} dia(s){motivo}"]
        else:
            situacao = "ok" if c.esperado else "esperando"
        capa = c.esperado.get(CAPA, {"campos": {}, "partes": []})
        saida.append(
            {
                "fonte": c.fonte,
                "numero": c.entidade,
                "situacao": situacao,
                "problemas": problemas,
                "ultima_captura": em,
                "definido_em": c.definido_em,
                "esperado": {
                    "campos": sorted(capa["campos"]),
                    "partes": len(capa["partes"]),
                    "horarios_de_andamento": len(c.esperado.get(ANDAMENTOS, {}).get("horas", ())),
                },
            }
        )
    return saida


async def varrer(db: Database, bib: Biblioteca, agora: float | None = None) -> int:
    """Pede de novo cada controle, uma vez por dia, à própria fonte."""
    agora = time.time() if agora is None else agora
    f = fila.c
    async with db.leitura() as conn:
        alvos = (await conn.execute(select(controles.c.fonte, controles.c.entidade))).all()
        pedidos_ja = set(
            await conn.scalars(
                select(f.entidade).where(
                    f.entidade.in_([a.entidade for a in alvos]),
                    f.solicitante == AUTOR,
                    f.estado.in_(pedidos.EM_ABERTO) | (f.criado_em >= agora - INTERVALO),
                )
            )
        )
    novos = [
        pedidos.Novo(a.entidade, peca, sistema=a.fonte, prioridade=PRIORIDADE)
        for a in alvos
        if a.entidade not in pedidos_ja
        for peca in PECAS
        if peca in bib.pecas
    ]
    if not novos:
        return 0
    async with db.escrita() as conn:
        # Vale um dia: controle de ontem não serve, e a fila não acumula com o robô parado.
        r = await pedidos.criar(conn, bib, novos, AUTOR, "controle", DIA)
    return int(r["criados"])
