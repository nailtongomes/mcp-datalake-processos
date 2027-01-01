"""O que chegou no período, por etiqueta: quem se procurava, onde se achou e em que pé está (D-349).

Um processo por linha. A etapa sai do que já existe, a ficha e os pedidos, e não é guardada: nada
para ficar errado.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import inicial, vigias
from .chaves import FONTE_DESCOBERTA
from .leitura import faltam
from .pedidos import EM_ABERTO, EXPIRADO, FALHOU, INEXISTENTE, SEM_ACESSO
from .schema import entidades, etiquetas, limpos, vinculos
from .schema import pedidos as fila
from .schema import vigias as tabela

ETAPAS = {
    "so_numero": "só o número e de onde veio",
    "captura_pedida": "captura pedida",
    "captura_falhou": "a captura não deu certo",
    "incompleta": "chegou parte dos dados",
    "completa": "com capa e andamentos",
    "segredo": "segredo de justiça: só o número",
}
INICIAIS = {
    "pedida": "pedida",
    "falhou": "não veio",
    "na_ficha": "na ficha",
    "listada": "aparece nos autos, sem o texto nem o link",
    "sem_pedido": "ninguém pediu",
}
_PERDIDOS = (FALHOU, SEM_ACESSO, INEXISTENTE, EXPIRADO)
_PECAS = ("capa", "movimentos", "peticao_inicial")
_BLOCO = 500


async def _das_vigias(conn: AsyncConnection, cliente: str | None) -> list[Any]:
    q = select(tabela).where(tabela.c.estado != vigias.PARADA)
    if cliente is not None:
        q = q.where(tabela.c.cliente == cliente)
    return list((await conn.execute(q)).mappings())


def _da_inicial(res: dict[str, Any], estados: set[str]) -> str:
    situacao = (res.get("inicial") or {}).get("situacao")
    if situacao in (inicial.TEXTO, inicial.LINK):
        return "na_ficha"
    if estados & set(EM_ABERTO):
        return "pedida"
    if estados & set(_PERDIDOS):
        return "falhou"
    return "listada" if situacao == inicial.LISTADA else "sem_pedido"


def _quem_se_procurava(
    origens: list[tuple[str, str]],
    procurados: dict[tuple[str, str], Any],
    etiqueta: str,
    *,
    de_fora: bool,
) -> tuple[str | None, str | None, Any]:
    """A busca da vigia desta etiqueta que achou o processo. A ficha é uma só: quem outro cliente
    vigia não aparece para este; para a equipe, sim. Devolve também a vigia, quando é dela."""
    for pesquisa, fonte in origens:
        if v := procurados.get((etiqueta, pesquisa.casefold())):
            return f"{vigias.dito(v)} {v['valor']}", fonte, v
    if de_fora or not origens:
        return None, None, None
    pesquisa, fonte = origens[-1]
    por, _, valor = pesquisa.partition(":")
    return f"{por if por == 'nome' else por.upper()} {valor}", fonte, None


async def _cnpjs(conn: AsyncConnection, nomes: list[str]) -> dict[str, set[str]]:
    """A raiz do CNPJ das partes de cada processo."""
    saida: dict[str, set[str]] = {}
    for i in range(0, len(nomes), _BLOCO):
        linhas = await conn.execute(
            select(vinculos.c.entidade, vinculos.c.chave).where(
                vinculos.c.entidade.in_(nomes[i : i + _BLOCO]),
                vinculos.c.papel == "parte",
                vinculos.c.chave.like("cnpj:%"),
            )
        )
        for nome, chave in linhas:
            saida.setdefault(nome, set()).add(chave.removeprefix("cnpj:")[:8])
    return saida


async def listar(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    proprias: Iterable[str] | None,
    etiqueta: str | None,
    desde: float,
    limite: int = 200,
    agora: float | None = None,
) -> dict[str, Any]:
    """``proprias``: as etiquetas que o cliente enxerga. Sem ``etiqueta``, as das vigias: carga de
    planilha noutra etiqueta não é o que se pergunta aqui."""
    agora = time.time() if agora is None else agora
    todas = await _das_vigias(conn, cliente)
    rotulos = {etiqueta} if etiqueta else {v["etiqueta"] for v in todas} | set(proprias or ())
    t, e = etiquetas.c, entidades.c
    onde = (t.etiqueta.in_(rotulos), t.criado_em >= desde)
    total = await conn.scalar(select(func.count()).select_from(etiquetas).where(*onde)) or 0
    linhas: Any = (
        (
            await conn.execute(
                select(
                    t.entidade,
                    t.etiqueta,
                    t.criado_em,
                    e.tipos,
                    e.fontes,
                    e.resumo,
                )
                .select_from(etiquetas.join(entidades, e.entidade == t.entidade))
                .where(*onde)
                .order_by(t.criado_em.desc(), t.entidade)
                .limit(limite)
            )
        )
        .mappings()
        .all()
    )
    nomes = sorted({r["entidade"] for r in linhas})
    origens: dict[str, list[tuple[str, str]]] = {}
    pedidos: dict[str, dict[str, set[str]]] = {}
    motivos: dict[str, str] = {}
    minhas = {f"vigia-{v['id']}" for v in todas}
    for i in range(0, len(nomes), _BLOCO):
        bloco = nomes[i : i + _BLOCO]
        achadas = await conn.execute(
            select(limpos.c.entidade, limpos.c.dados)
            .where(limpos.c.entidade.in_(bloco), limpos.c.fonte == FONTE_DESCOBERTA)
            .order_by(limpos.c.id)
        )
        for nome, d in achadas:
            origens.setdefault(nome, []).extend(
                (o["pesquisa"], o["fonte"]) for o in (d or {}).get("origens", []) if o["pesquisa"]
            )
        q = select(fila.c.entidade, fila.c.peca, fila.c.estado, fila.c.motivo).where(
            fila.c.entidade.in_(bloco), fila.c.peca.in_(_PECAS)
        )
        if cliente is not None:  # o que outro cliente pediu não é assunto dele (D-197)
            q = q.where(fila.c.lote.in_(minhas))
        for p in await conn.execute(q.order_by(fila.c.id)):
            pedidos.setdefault(p.entidade, {}).setdefault(p.peca, set()).add(p.estado)
            if p.estado in _PERDIDOS and p.motivo and cliente is None:
                motivos[p.entidade] = p.motivo[:160]
    procurados = {
        (v["etiqueta"], f"nome:{v['empresa']}".casefold()): v for v in todas if v["empresa"]
    }
    procurados |= {(v["etiqueta"], f"{v['por']}:{v['valor']}".casefold()): v for v in todas}
    documentos = await _cnpjs(conn, nomes) if any(v["empresa"] for v in todas) else {}
    itens = []
    for r in linhas:
        nome, res = r["entidade"], r["resumo"] or {}
        campos = res.get("campos") or {}
        estados = pedidos.get(nome, {})
        dos_dados = set().union(*(estados.get(x, set()) for x in ("capa", "movimentos")))
        minima = list(r["fontes"] or []) == [FONTE_DESCOBERTA]
        if minima and campos.get("segredo_justica"):
            etapa = "segredo"
        elif not minima and not faltam(nome, r["tipos"] or []):
            etapa = "completa"
        elif dos_dados & set(EM_ABERTO):
            etapa = "captura_pedida"
        elif dos_dados & set(_PERDIDOS):
            etapa = "captura_falhou"
        else:
            etapa = "so_numero" if minima else "incompleta"
        da_inicial = _da_inicial(res, estados.get("peticao_inicial", set()))
        procurado, onde_achou, vigia = _quem_se_procurava(
            origens.get(nome, []), procurados, r["etiqueta"], de_fora=cliente is not None
        )
        conferir = []
        # Veio pela razão social: só o CNPJ nos autos diz que é a mesma empresa (D-359). A filial
        # tem a mesma raiz.
        if vigia and vigia["empresa"] and vigia["valor"][:8] not in documentos.get(nome, set()):
            conferir.append("achado pelo nome, e o CNPJ não aparece na ficha: pode ser homônimo")
        if etapa == "captura_falhou" or da_inicial == "falhou":
            conferir.append("captura: " + motivos.get(nome, "não deu certo"))
        do_texto = res.get("inicial") or {}
        if len(do_texto.get("documentos", [])) > 1 and not do_texto.get("escolhido"):
            conferir.append(f"{len(do_texto['documentos'])} documentos dizem ser a inicial")
        if do_texto.get("truncado"):
            conferir.append("o texto da inicial está cortado")
        itens.append(
            {
                "numero": nome,
                "etiqueta": r["etiqueta"],
                "chegou_em": r["criado_em"],
                "procurado": procurado,
                "onde": onde_achou,
                "classe": campos.get("classe"),
                "etapa": etapa,
                "inicial": da_inicial,
                "conferir": conferir,
            }
        )
    return {
        "desde": desde,
        "ate": agora,
        "total": total,
        "cortado": total > len(itens),
        "etapas": dict(Counter(i["etapa"] for i in itens)),
        "itens": itens,
    }


def em_texto(d: dict[str, Any]) -> str:
    if not d["itens"]:
        return "Nenhum processo novo no período."
    etapas = ", ".join(f"{n} {ETAPAS[e]}" for e, n in d["etapas"].items())
    linhas = [f"{d['total']} processo(s) chegaram: {etapas}."]
    for i in d["itens"]:
        texto = f"- {i['numero']} ({i['etiqueta']})"
        if i["procurado"]:
            texto += f", por {i['procurado']} em {i['onde']}"
        texto += f": {ETAPAS[i['etapa']]}"
        if i["inicial"] != "sem_pedido":
            texto += f"; inicial {INICIAIS[i['inicial']]}"
        if i["conferir"]:
            texto += f". CONFERIR: {'; '.join(i['conferir'])}"
        linhas.append(texto)
    if d["cortado"]:
        linhas.append(f"Só os {len(d['itens'])} mais novos: diminua o período para ver os outros.")
    return "\n".join(linhas)
