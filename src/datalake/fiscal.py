"""O fiscal de qualidade: um assento que qualquer agente de IA pode ocupar (D-324).

Ele desconfia de poucos processos por dia, comparando a ficha com o original; mede na base inteira o
defeito que achou; e entrega a correção testada ou o problema anotado. Aqui fica a escolha dos
processos, o que vai junto de cada um e o caderno (D-325). A correção anda em ``esteira.py``.
"""

from __future__ import annotations

import json
import random
import time
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from selectolax.lexbor import LexborHTMLParser
from sqlalchemy import delete, func, insert, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from . import consultas, faltas, reparo, sinais
from .biblioteca import Biblioteca
from .limpeza_html import limpar_html
from .schema import COM_CONFLITO, brutos, cadernos, conferencias, entidades, lacunas, limpos
from .simples import ficha_simples

DIA = 86_400
SORTEADO, CONFLITO, FALTA = "sorteado", "conflito", "falta"
CRITERIOS = (SORTEADO, CONFLITO, FALTA)
CERTO, DEFEITO = "certo", "defeito"
POR_QUE = {
    SORTEADO: "sorteado: a ficha parece boa, e é nela que o defeito que ninguém viu aparece",
    CONFLITO: "as fontes discordam, e a ficha ficou com um dos valores",
    FALTA: "falta um dado que a captura deveria ter trazido",
}
DESCANSA = 90 * DIA  # o mesmo processo não volta antes disso
SORTEIOS = 40  # candidatos por vez: a maioria serve
CAPTURAS = 3
TAMANHO = 26_000  # caracteres da tarefa: cabe inteira numa resposta do MCP
CADERNO_MAX = 4_000
VERSOES = 10
JA_ANOTADOS = 30


# --- Qual processo ---------------------------------------------------------------------------


async def escolher(
    conn: AsyncConnection, vez: int, atende: Callable[..., bool], fora: set[str]
) -> tuple[str, str] | None:
    """``(critério, processo)``. Os três critérios se revezam; acabou um, vale o seguinte."""
    for i in range(len(CRITERIOS)):
        por = CRITERIOS[(vez + i) % len(CRITERIOS)]
        nomes = [n for n in await _candidatos(conn, por) if n not in fora]
        if achado := await _primeiro(conn, nomes, atende):
            return por, achado
    return None


async def _candidatos(conn: AsyncConnection, por: str) -> list[str]:
    e = entidades.c
    if por == CONFLITO:
        q = select(e.entidade).where(text(COM_CONFLITO)).order_by(func.random())
    elif por == FALTA:
        # ``peca`` nula: a peça que traria o dado já veio, e veio sem ele. É aí que o parser falha.
        f = lacunas.c
        q = select(f.entidade).where(
            f.peca.is_(None), f.codigo.not_in((faltas.MINIMA, "documento_partes"))
        )
        q = q.distinct().order_by(func.random())
    else:
        # A partir de uma linha ao acaso: sortear na tabela toda leria a base inteira.
        linha: Any = literal_column("entidades.rowid")
        ultima = await conn.scalar(select(func.max(linha)).select_from(entidades)) or 0
        nomes: list[str] = []
        # Quatro pontos da tabela e o começo dela: em base pequena, isso já é a base toda.
        partidas = [random.randint(1, max(ultima, 1)) for _ in range(4)]  # noqa: S311
        for a_partir in (*partidas, 0):
            q = select(e.entidade).where(linha >= a_partir).order_by(linha)
            nomes += await conn.scalars(q.limit(SORTEIOS // 4))
        return list(dict.fromkeys(nomes))
    return list(await conn.scalars(q.limit(SORTEIOS)))


async def _primeiro(
    conn: AsyncConnection, nomes: list[str], atende: Callable[..., bool]
) -> str | None:
    """O primeiro que tem original guardado, é das fontes do agente e não foi visto há pouco."""
    b, c = brutos.c, conferencias.c
    desde = time.time() - DESCANSA
    vistos = set(
        await conn.scalars(select(c.entidade).where(c.entidade.in_(nomes), c.quando > desde))
    )
    fontes: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for r in await conn.execute(
        select(b.entidade, b.fonte, b.motor)
        .where(
            b.entidade.in_(nomes),
            b.corpo_descartado_em.is_(None),
            select(limpos.c.id).where(limpos.c.bruto_id == b.id).exists(),
        )
        .distinct()
    ):
        fontes[r.entidade].append((r.fonte, r.motor))
    return next(
        (n for n in nomes if n not in vistos and any(atende(*f) for f in fontes.get(n, []))), None
    )


# --- O que vai junto -------------------------------------------------------------------------


async def pacote(conn: AsyncConnection, bib: Biblioteca, entidade: str) -> dict[str, Any]:
    """A ficha, o que cada parser leu e o original, tudo cortado para caber numa resposta."""
    nota = await consultas.nota_entidade(conn, entidade, cliente=None, bib=bib)
    nota["falta"] = faltas.da_ficha(nota)
    lidas = (await reparo.inspecionar(conn, bib, entidade, None, False))["capturas"]
    capturas: list[dict[str, Any]] = []
    vistas: set[tuple[str, str]] = set()
    for c in lidas:
        if len(capturas) == CAPTURAS or (c["fonte"], c["tipo"]) in vistas or not c["entrada"]:
            continue
        vistas.add((c["fonte"], c["tipo"]))
        capturas.append(
            {
                "bruto_id": c["bruto_id"],
                "fonte": c["fonte"],
                "tipo": c["tipo"],
                "capturado_em": c["capturado_em"],
                "parser": ", ".join(sorted({f"{s['nome']}@{s['versao']}" for s in c["scripts"]})),
                "leu": [f["dados"] for f in c["fragmentos"]],
                "original": legivel(c["entrada"]),
            }
        )
    ficha = ficha_simples(nota)
    for k in ("pelo_numero", "arquivos", "confianca", "etiquetas", "anotacoes", "origens"):
        ficha.pop(k, None)
    return caber(ficha, capturas)


def legivel(original: str) -> str:
    """O que a página diz, sem as marcas: comparar dado pede o texto, e não o HTML. O arquivo como
    chegou está em ``inspecionar_captura``."""
    limpo = limpar_html(original)
    if not limpo.lstrip().startswith("<"):
        return original.strip()
    corpo = LexborHTMLParser(limpo).body
    if corpo is None:
        return original.strip()
    linhas = (" ".join(x.split()) for x in corpo.text(separator="\n").splitlines())
    return "\n".join(x for x in linhas if x)


def enxugar(valor: Any, itens: int, texto: int) -> Any:
    """Lista longa mostra o começo e diz quanto falta; texto longo é cortado."""
    if isinstance(valor, dict):
        return {k: enxugar(v, itens, texto) for k, v in valor.items() if v not in (None, [], {})}
    if isinstance(valor, list):
        curta = [enxugar(v, itens, texto) for v in valor[:itens]]
        return [*curta, f"… mais {len(valor) - itens}"] if len(valor) > itens else curta
    if isinstance(valor, str) and len(valor) > texto:
        return valor[:texto] + "…"
    return valor


def caber(ficha: dict[str, Any], capturas: list[dict[str, Any]]) -> dict[str, Any]:
    """Aperta as listas primeiro; o original fica com o espaço que sobrar, dividido."""
    for itens, texto in ((12, 400), (6, 250), (3, 160), (2, 80)):
        saida = {
            "ficha": enxugar(ficha, itens, texto),
            "capturas": [
                {**c, "leu": enxugar(c["leu"], itens, texto), "original": ""} for c in capturas
            ],
        }
        sobra = TAMANHO - len(json.dumps(saida, ensure_ascii=False))
        if sobra > TAMANHO // 3:
            break
    faltam = len(capturas)
    # Do menor ao maior: o que um não usa fica para o seguinte.
    for i in sorted(range(len(capturas)), key=lambda i: len(capturas[i]["original"])):
        inteiro = capturas[i]["original"]
        # Aspas e quebras viram duas letras na resposta: a conta é a do texto já em JSON.
        parte = max(sobra // faltam, 500)
        corte = min(len(inteiro), parte)
        while corte > 500 and len(json.dumps(inteiro[:corte], ensure_ascii=False)) > parte:
            corte = corte * 9 // 10
        saida["capturas"][i]["original"] = inteiro[:corte]
        if corte < len(inteiro):
            saida["capturas"][i]["cortado"] = f"{corte} de {len(inteiro)} caracteres"
        sobra -= len(json.dumps(inteiro[:corte], ensure_ascii=False))
        faltam -= 1
    return saida


async def ja_anotados(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Os problemas em aberto, para ele não anotar o mesmo com outras palavras. A lentidão, que o
    serviço anota sozinho, fica fora."""
    abertos = (await sinais.listar(conn, sinais.ABERTO, 60, curto=True))["sinais"]
    dele = [s for s in abertos if s["categoria"] != "lento"][:JA_ANOTADOS]
    return [{"id": s["id"], "texto": enxugar(s["texto"], 1, 160)} for s in dele]


# --- O que ele achou --------------------------------------------------------------------------


async def anotar(
    conn: AsyncConnection, assento: str, entidade: str, por: str, resultado: str, nota: str
) -> None:
    await conn.execute(
        insert(conferencias).values(
            assento=assento,
            entidade=entidade,
            por=por,
            resultado=resultado,
            nota=nota[:1000],
            quando=time.time(),
        )
    )


# --- O caderno -------------------------------------------------------------------------------


async def caderno(conn: AsyncConnection, assento: str) -> str:
    c = cadernos.c
    q = select(c.texto).where(c.assento == assento).order_by(c.id.desc()).limit(1)
    return await conn.scalar(q) or ""


async def versoes(conn: AsyncConnection, assento: str) -> list[dict[str, Any]]:
    """Da mais nova para a mais antiga; a primeira é a que vale."""
    c = cadernos.c
    q = select(c.id, c.texto, c.quem, c.quando).where(c.assento == assento).order_by(c.id.desc())
    return [dict(r) for r in (await conn.execute(q)).mappings()]


async def escrever(conn: AsyncConnection, assento: str, texto: str, quem: str) -> None:
    """Guarda a versão nova e as anteriores, até ``VERSOES``. Igual à de agora: nada muda."""
    texto = texto.strip()
    if texto == await caderno(conn, assento):
        return
    c = cadernos.c
    await conn.execute(
        insert(cadernos).values(assento=assento, texto=texto, quem=quem, quando=time.time())
    )
    ficam = select(c.id).where(c.assento == assento).order_by(c.id.desc()).limit(VERSOES)
    await conn.execute(delete(cadernos).where(c.assento == assento, c.id.not_in(ficam)))
