"""O que a IA lê igual em vários processos vira sugestão de regra (D-169).

A leitura da IA custa uma chamada por processo; a regra, nenhuma. Quando ela dá o mesmo valor ao
mesmo indicador em vários processos, com o trecho achado no texto, o serviço procura a frase que
esses trechos têm em comum, monta a regra e a testa nos próprios casos. Quem propõe confere o efeito
na base, e quem aprova é o curador, pelo mesmo caminho das outras regras (D-125).
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import classificacao, medicao, regras
from .acentos import sem_acento
from .biblioteca import Biblioteca
from .compactado import em_texto
from .consolidacao import Registro, normalizar
from .executor import Executor
from .schema import entidades, limpos, regras_indicadores

MINIMO = 3  # processos com a mesma leitura: menos que isso é coincidência
MAX_LIDOS = 5_000  # leituras de IA olhadas, da mais nova à mais antiga
MAX_CASOS = 40  # por teste
NA_FILA = 12  # casos olhados por leitura só para dizer, na fila do dia, que há o que ver
BASE = 200  # fichas em que se vê se a frase também aparece onde o valor é outro
PRAXE, PRAXE_MINIMO = 0.5, 20  # em mais fichas que isso, a frase é texto de praxe
LOTE = 40  # fichas por ida ao processo filho, que tem tempo contado
MAX_FRASES = 12
MENOR, MAIOR = 2, 8  # palavras da frase
_PALAVRA = re.compile(r"\w+")
_DITAS = (classificacao.COMPLETOU, classificacao.CORRIGIU)
# Palavras que não dizem nada sozinhas: uma frase só com elas casaria com qualquer decisão.
_SOLTAS = """que com para por uma dos das aos nos nas ora lhe ser foi sao seu sua pela pelo esta
este isso isto como mais nao sem sob art autos autor autora reu parte partes processo pedido
presente juizo justica lei codigo civil direito termos intime intimem cite citem"""
_VAZIAS = frozenset(_SOLTAS.split())


@dataclass
class Caso:
    """Uma leitura da IA que uma regra poderia fazer: o texto está numa lista da ficha."""

    entidade: str
    indicador: str
    valor: Any
    trecho: str
    situacao: str
    listas: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    onde: str = ""


async def casos(
    conn: AsyncConnection,
    bib: Biblioteca,
    indicador: str | None = None,
    por_grupo: int = MAX_CASOS,
) -> list[Caso]:
    """As leituras de confiança alta cujo trecho está no texto, da mais nova à mais antiga, até
    ``por_grupo`` de cada indicador e valor. Não se exige que o trecho repita o valor
    (``confere``): o que a regra ainda não conhece é justamente o jeito novo de dizer."""
    if not bib.indicadores_pacote:
        return []
    # Primeiro só as leituras, que são pequenas: a ficha inteira só é lida quando há repetição.
    ultimas = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .where(limpos.c.tipo.in_(sorted(classificacao.tipos(bib))))
        .group_by(limpos.c.chave)
        .subquery()
    )
    q = (
        select(limpos.c.chave, limpos.c.entidade, limpos.c.fonte, limpos.c.tipo, limpos.c.dados)
        .join(ultimas, (ultimas.c.chave == limpos.c.chave) & (ultimas.c.versao == limpos.c.versao))
        .order_by(limpos.c.id.desc())
        .limit(MAX_LIDOS)
    )
    por: dict[tuple[str, str], list[str]] = defaultdict(list)
    for r in (await conn.execute(q)).all():
        _, lidos = classificacao.itens(Registro(r.chave, r.fonte, r.tipo, r.dados, 0.0), bib)
        for i in lidos:
            if i["valor"] == classificacao.OUTRO:
                continue  # não cabe na lista: quem diz o tipo novo é gente
            if i["confianca"] == "alta" and i["trecho"] and indicador in (None, i["campo"]):
                por[(i["campo"], json.dumps(i["valor"]))].append(r.entidade)
    quais = {
        e
        for lista in por.values()
        if len(set(lista)) >= MINIMO
        for e in list(dict.fromkeys(lista))[:por_grupo]
    }
    return await _com_textos(conn, bib, quais, indicador) if quais else []


async def _com_textos(
    conn: AsyncConnection, bib: Biblioteca, quais: set[str], indicador: str | None
) -> list[Caso]:
    listas = bib.indicadores_pacote["listas"]
    ficha = em_texto(entidades.c.consolidado)
    q = select(
        entidades.c.entidade,
        func.json_extract(ficha, "$.classificacao"),
        *(func.json_extract(ficha, f"$.listas.{n}") for n in listas),
    )
    q = q.where(entidades.c.entidade.in_(sorted(quais)), entidades.c.consolidado.is_not(None))
    saida: list[Caso] = []
    for entidade, pareceres, *textos in (await conn.execute(q)).all():
        ditos = [
            p
            for p in json.loads(pareceres or "[]")
            if p["campo"].startswith(classificacao.INDICADOR)
            and p["situacao"] in (*_DITAS, classificacao.CONFIRMA)
            and p.get("confianca") == "alta"
            and p.get("trecho")
        ]
        if indicador:
            ditos = [p for p in ditos if p["campo"] == classificacao.INDICADOR + indicador]
        if not ditos:
            continue
        dela = {n: json.loads(t) for n, t in zip(listas, textos, strict=True) if t}
        formas = {
            n: [normalizar(i.get(listas[n]["texto"]) or "") for i in itens]
            for n, itens in dela.items()
        }
        for p in ditos:
            pedacos = [normalizar(x) for x in classificacao.RETICENCIAS.split(p["trecho"])]
            pedaco = max(pedacos, key=len)
            if len(pedaco) < classificacao.PEDACO:
                continue
            onde = next((n for n, f in formas.items() if any(pedaco in t for t in f)), None)
            if onde is None:
                continue  # está num arquivo ou num campo que as regras não leem
            nome = p["campo"].removeprefix(classificacao.INDICADOR)
            saida.append(Caso(entidade, nome, p["valor"], p["trecho"], p["situacao"], dela, onde))
    return saida


# --- A frase em comum ------------------------------------------------------------------------


def _padrao(palavras: tuple[str, ...]) -> str:
    """As palavras em ordem, com até três sinais ou espaços entre elas; número vale qualquer um."""
    return r"\b" + r"\W{1,3}".join(palavras) + r"\b"


def frases(trechos: dict[str, str]) -> list[tuple[str, set[str]]]:
    """``trechos``: processo -> o que a IA citou. Devolve ``(expressão, processos)``, primeiro a
    que está em mais processos e, entre iguais, a mais longa, que é a menos ambígua."""
    onde: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for processo, trecho in trechos.items():
        palavras = [
            r"\d{1,20}" if p.isdigit() else re.escape(p)
            for p in _PALAVRA.findall(sem_acento(trecho))
        ]
        for tamanho in range(MENOR, MAIOR + 1):
            for i in range(len(palavras) - tamanho + 1):
                onde[tuple(palavras[i : i + tamanho])].add(processo)
    por_grupo: dict[frozenset[str], tuple[str, ...]] = {}
    for frase, processos in onde.items():
        cheias = {p for p in frase if len(p) > 2 and p.isalpha() and p not in _VAZIAS}
        if len(processos) < MINIMO or len(cheias) < 2:
            continue
        grupo = frozenset(processos)
        atual = por_grupo.get(grupo)
        # Entre as do mesmo tamanho, a que começa e termina em palavra que diz algo.
        if atual is None or _peso(frase) > _peso(atual):
            por_grupo[grupo] = frase
    ordem = sorted(por_grupo.items(), key=lambda x: (-len(x[0]), -len(x[1]), x[1]))
    return [(_padrao(f), set(g)) for g, f in ordem[:MAX_FRASES]]


def _peso(frase: tuple[str, ...]) -> tuple[int, int]:
    pontas = (frase[0] not in _VAZIAS and len(frase[0]) > 2) + (
        frase[-1] not in _VAZIAS and len(frase[-1]) > 2
    )
    return len(frase), pontas


def _regra(padroes: list[str], valor: Any, onde: list[str]) -> dict[str, Any]:
    junto = "|".join(padroes)
    regra: dict[str, Any] = {"padrao": junto, "em": onde}
    if valor is not True:
        regra["valor"] = valor
    if r"\bnao" not in junto:  # "não faz jus à benesse" diz o contrário
        regra["ignorar"] = "|".join(rf"\b(?:nao|nem|sem)\b[^.;]{{0,40}}{p}" for p in padroes)
    return regra


# --- Teste nos casos -------------------------------------------------------------------------


async def nos_casos(
    executor: Executor,
    bib: Biblioteca,
    indicador: str,
    definicao: dict[str, Any],
    lidos: list[Caso],
) -> dict[str, Any] | None:
    """O que estas regras diriam nos processos que a IA já leu, comparado com o que ela leu."""
    alvo = [c for c in lidos if c.indicador == indicador][:MAX_CASOS]
    if not alvo:
        return None
    r = await regras._rodar(
        executor, bib, indicador, definicao, [(c.entidade, c.listas) for c in alvo]
    )
    erros = [
        {
            "entidade": c.entidade,
            "a_ia_leu": c.valor,
            "a_regra_diria": i["depois"]["valor"] if i["depois"] else None,
            "trecho": c.trecho[:200],
        }
        for c, i in zip(alvo, r["itens"], strict=True)
        if i["depois"] is None or i["depois"]["valor"] != c.valor
    ]
    return {"total": len(alvo), "acertou": len(alvo) - len(erros), "erros": erros[:10]}


# --- Sugestões -------------------------------------------------------------------------------


async def grupos(conn: AsyncConnection, lidos: list[Caso]) -> list[list[Caso]]:
    """As leituras repetidas que ainda não são regra nem esperam o curador."""
    t = regras_indicadores.c
    linhas = await conn.execute(
        select(t.indicador, t.estado, t.avaliacao).where(
            t.estado.in_((regras.RASCUNHO, regras.RECUSADA))
        )
    )
    fora: set[tuple[str, str]] = set()
    esperando: set[str] = set()
    for r in linhas:
        if r.estado == regras.RASCUNHO:
            esperando.add(r.indicador)
        elif "da_ia" in (r.avaliacao or {}):
            fora.add((r.indicador, json.dumps(r.avaliacao["da_ia"])))
    por: dict[tuple[str, str], dict[str, Caso]] = defaultdict(dict)
    for c in lidos:
        if c.situacao in _DITAS and c.indicador not in esperando:
            por[(c.indicador, json.dumps(c.valor))].setdefault(c.entidade, c)
    return [
        list(g.values())
        for chave, g in sorted(por.items(), key=lambda x: -len(x[1]))
        if chave not in fora and len(g) >= MINIMO
    ]


async def repetidas(conn: AsyncConnection, bib: Biblioteca) -> list[dict[str, Any]]:
    """Para a fila do dia. Só o que tem frase em comum: sem ela, o item voltaria sem solução."""
    return [
        {"indicador": g[0].indicador, "valor": g[0].valor, "processos": len(g)}
        for g in await grupos(conn, await casos(conn, bib, por_grupo=NA_FILA))
        if frases({c.entidade: c.trecho for c in g})
    ]


async def _da_base(conn: AsyncConnection, bib: Biblioteca) -> list[Any]:
    """Fichas que nenhuma IA leu: as lidas já entram como casos, a favor ou contra."""
    lidas = select(limpos.c.entidade).where(limpos.c.tipo.in_(sorted(classificacao.tipos(bib))))
    listas = list(bib.indicadores_pacote["listas"])
    q = (
        select(
            entidades.c.entidade,
            *(
                func.json_extract(em_texto(entidades.c.consolidado), f"$.listas.{n}")
                for n in listas
            ),
        )
        .where(entidades.c.consolidado.is_not(None), entidades.c.entidade.not_in(lidas))
        .order_by(entidades.c.atualizado_em.desc(), entidades.c.entidade)
        .limit(BASE)
    )
    return [
        (r[0], {n: json.loads(v) for n, v in zip(listas, r[1:], strict=True) if v})
        for r in (await conn.execute(q)).all()
    ]


async def sugestoes(
    conn: AsyncConnection,
    executor: Executor,
    bib: Biblioteca,
    indicador: str | None = None,
    lidos: list[Caso] | None = None,
) -> list[dict[str, Any]]:
    """Cada leitura repetida, com a regra que a substitui, já testada nos casos. Sem frase em
    comum que sirva, vai só com os trechos: a IA escreve a regra e testa."""
    lidos = await casos(conn, bib, indicador) if lidos is None else lidos
    repetidos = await grupos(conn, lidos)
    if not repetidos:
        return []
    base = await _da_base(conn, bib)
    return [await _sugerir(executor, bib, g, lidos, base) for g in repetidos[:10]]


async def _sugerir(
    executor: Executor, bib: Biblioteca, grupo: list[Caso], lidos: list[Caso], base: list[Any]
) -> dict[str, Any]:
    nome, valor = grupo[0].indicador, grupo[0].valor
    saida: dict[str, Any] = {
        "indicador": nome,
        "valor": valor,
        "processos": len(grupo),
        "casos": [{"entidade": c.entidade, "trecho": c.trecho[:300]} for c in grupo[:10]],
        "regra": None,
    }
    achadas = frases({c.entidade: c.trecho for c in grupo})
    if not achadas:
        return saida | {"por_que": "os trechos não têm uma frase em comum: escreva a regra"}
    # A frase que também aparece onde o indicador é outro não distingue nada.
    iguais = {c.entidade for c in lidos if c.indicador == nome and c.valor == valor}
    outras = [(c.entidade, c.listas) for c in lidos if c.indicador == nome]
    fichas = [f for f in [*base, *outras] if f[0] not in iguais]
    contra, vezes = Counter[int](), Counter[int]()
    for i in range(0, len(fichas), LOTE):
        r = await executor.rodar(
            medicao.contrastar,
            bib.indicadores_pacote,
            bib.trocas,
            nome,
            valor,
            [p for p, _ in achadas],
            fichas[i : i + LOTE],
        )
        if r["status"] != "ok":
            return saida | {"por_que": "não deu para testar agora: tente de novo"}
        contra.update(dict(enumerate(r["contra"])))
        vezes.update(dict(enumerate(r["vezes"])))
    # A que está em muitas fichas é texto de praxe, não a decisão. Um processo em que a decisão
    # mudou tem a frase e o valor oposto: com muitos casos, uns poucos assim não a derrubam.
    praxe = max(PRAXE_MINIMO, len(fichas) * PRAXE)
    boas = [f for n, f in enumerate(achadas) if contra[n] <= len(f[1]) // 10 and vezes[n] < praxe]
    escolhidas: list[str] = []
    cobertos: set[str] = set()
    for padrao, processos in boas:
        if len(processos - cobertos) >= (MINIMO if not escolhidas else 2):
            escolhidas.append(padrao)
            cobertos |= processos
    if not escolhidas:
        return saida | {
            "por_que": "a frase em comum aparece também em outras decisões: escreva a regra"
        }
    em_uso = bib.trocas.get(nome) or regras.do_pacote(bib, nome) or {"regras": []}
    regra = _regra(escolhidas, valor, sorted({c.onde for c in grupo}))
    melhor: dict[str, Any] | None = None
    # No fim ela só vale onde nenhuma outra achou; no começo, também corrige as outras.
    for lista in ([*em_uso["regras"], regra], [regra, *em_uso["regras"]]):
        definicao = regras.conferir(bib, nome, {**em_uso, "regras": lista})
        teste = await nos_casos(executor, bib, nome, definicao, lidos)
        if teste and (melhor is None or teste["acertou"] > melhor["teste"]["acertou"]):
            melhor = {"definicao": definicao, "teste": teste}
    if melhor is None or melhor["teste"]["acertou"] < MINIMO:
        return saida | {"por_que": "a regra montada não acerta os casos: escreva a regra"}
    return saida | {"regra": regra, **melhor}
