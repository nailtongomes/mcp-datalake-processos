"""Processos ligados: o recurso, a origem, o apenso (D-159), e o caso que eles formam (D-227).

Duas pistas. A fonte que informa os relacionados é certeza. O texto que cita outro número é
indício, e o tribunal cita número o tempo todo como jurisprudência: só vale quando o número é do
mesmo tribunal, vem junto da palavra que explica a ligação e não está numa citação de julgado.
O que a equipe corrige vale mais que as duas (D-226).
"""

from __future__ import annotations

import re
import time
from typing import Any

from sqlalchemy import delete, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import trajeto
from .acentos import sem_acento
from .chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from .conhecimento import entidades_da_visao, ve_tudo
from .consolidacao import normalizar
from .schema import entidades, ligacoes, ligacoes_decididas

MAX = 30
MAX_CITAM = 500  # fichas que citam o processo: um número muito citado não puxa a base inteira
NIVEIS, MAX_CASO = 3, 50
FONTE, TEXTO, EQUIPE = "fonte", "texto", "equipe"
SEPARADO, AUTOMATICO = "separado", "automatico"
INVERSA = {"origem": "recurso", "recurso": "origem"}
RELACOES = {
    "recurso": "recurso deste processo",
    "origem": "processo de origem",
    "apenso": "apenso ou por dependência",
    "carta": "carta precatória",
    "cumprimento": "cumprimento de sentença",
    "relacionado": "relacionado",
}

_CNJ = re.compile(r"(?<!\d)\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}(?!\d)")
_TIPOS = (
    (
        r"(?:processo|autos) (?:de |d[eo]s? )?(?:origem|originari\ws?|principa(?:l|is)|referencia)",
        "origem",
        "Processo principal",
    ),
    (r"agravo de instrumento", "recurso", "Agravo de Instrumento"),
    (r"agravo interno", "recurso", "Agravo Interno"),
    (r"mandado de seguranca", "recurso", "Mandado de Segurança"),
    (r"habeas corpus", "recurso", "Habeas Corpus"),
    (r"conflito de competencia", "recurso", "Conflito de Competência"),
    (r"recurso inominado", "recurso", "Recurso Inominado"),
    (r"apelacao(?: civel| criminal)?", "recurso", "Apelação"),
    (r"embargos (?:a|de) (?:execucao|terceiros?)", "apenso", "Embargos"),
    (r"carta precatoria", "carta", "Carta Precatória"),
    (r"cumprimento (?:provisorio )?de sentenca", "cumprimento", "Cumprimento de Sentença"),
    (r"apens\w{1,8}|dependencia|conex\w{1,4}|preven\w{1,5}", "apenso", "Apenso"),
    (r"\brecursos?\b", "recurso", "Recurso"),
)
_TIPO = [(re.compile(p), r, nome) for p, r, nome in _TIPOS]
_JULGADO_ANTES = re.compile(
    r"\b(tj[a-z]{2}|stj|stf|tst|jurisprudenc\w*|precedentes?|entendimento|nesse sentido|npu)\b"
)
_JULGADO_DEPOIS = re.compile(
    r"\b(des(emb\w*|\(?[ao]?\)?\.)|rel(\.|ator\w*)|julgad[oa] em|j\. ?em|dje?\b|publicad[oa] em"
    r"|data de julgamento|unanim\w*)"
)


def _segundo_grau(numero: str) -> bool:
    return numero.endswith(".0000") or numero[-4:].startswith("9")


def _da_fonte(entidade: str, item: dict[str, Any]) -> dict[str, Any] | None:
    numero = normalizar_entidade(str(item.get("numero") or ""))
    if not CNJ_FORMATADO.match(numero) or numero == entidade or problema_cnj(numero):
        return None
    dito = normalizar(f"{item.get('tipo_relacao') or ''} {item.get('classe') or ''}")
    relacao = next((r for p, r, _ in _TIPO if p.search(dito)), "relacionado")
    if _segundo_grau(entidade) and not _segundo_grau(numero):
        relacao = "origem"
    return {
        "ligado": numero,
        "relacao": relacao,
        "tipo": str(item.get("classe") or item.get("tipo_relacao") or "")[:120] or None,
        "certeza": FONTE,
        "trecho": None,
    }


def _do_texto(entidade: str, texto: Any) -> list[dict[str, Any]]:
    original = " ".join(str(texto or "").split())
    if not _CNJ.search(original):
        return []
    plano = sem_acento(original).lower()
    if len(plano) != len(original):
        original = plano
    saida = []
    for m in _CNJ.finditer(plano):
        numero = m[0]
        # Outro tribunal: carta ou julgado alheio. Sem certeza, não liga.
        if numero == entidade or numero[16:20] != entidade[16:20] or problema_cnj(numero):
            continue
        antes, depois = plano[max(0, m.start() - 90) : m.start()], plano[m.end() : m.end() + 60]
        if _JULGADO_ANTES.search(antes[-60:]) or _JULGADO_DEPOIS.search(depois):
            continue
        # A palavra mais perto do número é a que o explica.
        perto = max(
            ((x.end(), r, nome) for p, r, nome in _TIPO for x in p.finditer(antes)),
            default=None,
            key=lambda t: t[0],
        )
        if perto is None:
            continue
        relacao = perto[1]
        if _segundo_grau(entidade) and not _segundo_grau(numero):
            relacao = "origem"
        inicio, fim = max(0, m.start() - 110), min(len(original), m.end() + 70)
        saida.append(
            {
                "ligado": numero,
                "relacao": relacao,
                "tipo": perto[2],
                "certeza": TEXTO,
                "trecho": original[inicio:fim].strip(),
            }
        )
    return saida


def _fonte(item: dict[str, Any]) -> str | None:
    return item.get("fonte") or next(iter(item.get("fontes") or []), None)


def achar(entidade: str, consolidado: dict[str, Any]) -> list[dict[str, Any]]:
    """Os processos que esta ficha diz que são ligados a ela, um por número. Pura."""
    if not CNJ_FORMATADO.match(entidade):
        return []
    listas = consolidado.get("listas", {})
    achados: dict[str, dict[str, Any]] = {}
    for item in listas.get("processos_relacionados", []):
        if x := _da_fonte(entidade, item):
            achados.setdefault(x["ligado"], {**x, "fonte": _fonte(item)})
    for lista, campo in (("movimentos", "descricao"), ("publicacoes", "texto")):
        for item in reversed(listas.get(lista, [])):
            for x in _do_texto(entidade, item.get(campo)):
                achados.setdefault(x["ligado"], {**x, "fonte": _fonte(item)})
    return list(achados.values())[:MAX]


def lidos(entidade: str, consolidado: dict[str, Any]) -> list[dict[str, Any]]:
    """Os ligados que o próprio conteúdo diz, sem consultar se estão na base (D-233)."""
    return [
        {"numero": x["ligado"], **{k: x[k] for k in ("relacao", "tipo", "certeza")}}
        for x in achar(entidade, consolidado)
    ]


async def gravar(conn: AsyncConnection, entidade: str, consolidado: dict[str, Any] | None) -> None:
    await conn.execute(delete(ligacoes).where(ligacoes.c.entidade == entidade))
    if consolidado and (achados := achar(entidade, consolidado)):
        await conn.execute(insert(ligacoes), [{"entidade": entidade, **x} for x in achados])


def _par(entidade: str, ligado: str, relacao: str) -> tuple[str, str, str]:
    """O par vale nos dois sentidos: fica gravado uma vez só, com o menor número na frente."""
    if entidade <= ligado:
        return entidade, ligado, relacao
    return ligado, entidade, INVERSA.get(relacao, relacao)


async def _das_fichas(
    conn: AsyncConnection, nomes: list[str], cliente: str | None
) -> dict[str, list[dict[str, Any]]]:
    """Os ligados de cada um dos ``nomes``, nos dois sentidos, já com o que a equipe corrigiu.

    O leitor lê na própria ficha o número que ela cita; o que está na ficha do outro processo (e
    até a existência dele) só aparece se ele também o enxerga (D-64). O que a equipe ligou não está
    escrito em ficha nenhuma, e segue a segunda regra."""
    t, d = ligacoes.c, ligacoes_decididas.c
    ordem = (t.certeza, t.entidade, t.ligado)
    ditas = select(ligacoes).where(t.entidade.in_(nomes)).order_by(*ordem)
    delas = select(ligacoes).where(t.ligado.in_(nomes)).order_by(*ordem).limit(MAX_CITAM)
    fechado = cliente is not None and not ve_tudo(cliente)
    if cliente is not None and fechado:
        delas = delas.where(t.entidade.in_(entidades_da_visao(cliente)))
    pares = [(x.entidade, x.ligado, True, x) for x in (await conn.execute(ditas)).all()]
    pares += [(x.ligado, x.entidade, False, x) for x in (await conn.execute(delas)).all()]
    decididas: dict[tuple[str, str], str] = {}
    for x in await conn.execute(
        select(ligacoes_decididas).where(or_(d.entidade.in_(nomes), d.ligado.in_(nomes)))
    ):
        decididas[x.entidade, x.ligado] = x.relacao
        decididas[x.ligado, x.entidade] = INVERSA.get(x.relacao, x.relacao)
    outros = {outro for _, outro, _, _ in pares} | {outro for _, outro in decididas}
    na_base = await existem(conn, sorted(outros), cliente if fechado else None)

    saida: dict[str, dict[str, dict[str, Any]]] = {n: {} for n in nomes}
    # O que a própria ficha diz vem antes do que a outra diz dela.
    for nome, outro, meu, x in sorted(pares, key=lambda p: (not p[2], p[3].certeza != FONTE)):
        if outro in saida[nome] or not (meu or outro in na_base):
            continue
        dita = decididas.get((nome, outro))
        if dita == SEPARADO:
            continue
        relacao = x.relacao if meu else INVERSA.get(x.relacao, x.relacao)
        saida[nome][outro] = _item(
            outro, dita or relacao, EQUIPE if dita else x.certeza, outro in na_base
        ) | {
            "tipo": x.tipo if meu and dita in (None, relacao) else None,
            "fonte": x.fonte,
            "trecho": x.trecho,
        }
    for (nome, outro), relacao in decididas.items():
        if nome not in saida or outro in saida[nome] or relacao == SEPARADO:
            continue
        if outro in na_base or not fechado:
            saida[nome][outro] = _item(outro, relacao, EQUIPE, outro in na_base)
    return {nome: list(itens.values()) for nome, itens in saida.items()}


def _item(numero: str, relacao: str, certeza: str, na_base: bool) -> dict[str, Any]:
    return {
        "numero": numero,
        "relacao": relacao,
        "descricao": RELACOES.get(relacao, relacao),
        "tipo": None,
        "certeza": certeza,
        "fonte": None,
        "trecho": None,
        "na_base": na_base,
    }


async def existem(conn: AsyncConnection, nomes: list[str], cliente: str | None = None) -> set[str]:
    """Dos ``nomes``, os que têm ficha (e que o ``cliente`` enxerga)."""
    achados: set[str] = set()
    for i in range(0, len(nomes), 500):
        q = select(entidades.c.entidade).where(entidades.c.entidade.in_(nomes[i : i + 500]))
        if cliente is not None:
            q = q.where(entidades.c.entidade.in_(entidades_da_visao(cliente)))
        achados |= set(await conn.scalars(q))
    return achados


async def _completar(conn: AsyncConnection, itens: list[dict[str, Any]]) -> None:
    """O essencial de cada um que está na base: o que é e em que pé está."""
    nomes = [x["numero"] for x in itens if x["na_base"]]
    resumos: dict[str, dict[str, Any]] = {}
    for i in range(0, len(nomes), 500):
        q = select(entidades.c.entidade, entidades.c.resumo)
        for x in await conn.execute(q.where(entidades.c.entidade.in_(nomes[i : i + 500]))):
            resumos[x.entidade] = x.resumo or {}
    for item in itens:
        if (res := resumos.get(item["numero"])) is None:
            continue
        campos = res.get("campos", {})
        datas = [u for u in res.get("ultimos", {}).values() if u.get("data")]
        ultimo = max(datas, key=lambda u: str(u["data"]), default=None)
        item |= {
            "classe": campos.get("classe"),
            "orgao": campos.get("orgao_julgador"),
            "fase": trajeto.valor(inds := res.get("indicadores", {}), "fase"),
            "situacao": trajeto.valor(inds, "situacao"),
            "ultimo": ultimo and {"data": ultimo["data"], "texto": str(ultimo["texto"])[:300]},
        }


async def do_processo(
    conn: AsyncConnection, entidade: str, cliente: str | None
) -> list[dict[str, Any]]:
    """Ligados nos dois sentidos, com o essencial dos que estão na base."""
    itens = (await _das_fichas(conn, [entidade], cliente))[entidade]
    await _completar(conn, itens)
    return itens


def _leva_adiante(x: dict[str, Any]) -> bool:
    """Prevenção e conexão citadas num texto, e o "relacionado" sem dizer como, juntariam casos
    diferentes: aparecem, mas a procura não continua por eles."""
    if not x["na_base"] or x["relacao"] == "relacionado":
        return False
    return not (x["relacao"] == "apenso" and x["certeza"] == TEXTO)


async def caso(
    conn: AsyncConnection,
    entidade: str,
    cliente: str | None,
    niveis: int = NIVEIS,
    teto: int = MAX_CASO,
) -> dict[str, Any]:
    """O processo e os que se ligam a ele, direto ou por outro, em até ``niveis`` (D-227). Vem na
    ordem de leitura: cada um logo abaixo daquele a que se liga (``de``)."""
    raiz: dict[str, Any] = {"numero": entidade, "nivel": 0, "de": None, "na_base": True}
    achados = {entidade: raiz}
    cortado = False
    fronteira = [entidade]
    for nivel in range(1, niveis + 1):
        if not fronteira or cortado:
            break
        ligados = await _das_fichas(conn, fronteira, cliente)
        proxima = []
        for x in (x | {"de": de} for de in fronteira for x in ligados[de]):
            if x["numero"] in achados:
                continue
            if cortado := len(achados) >= teto:
                break
            if nivel > 1:  # "deste processo" seria lido como o do topo
                x["descricao"] = (
                    f"recurso de {x['de']}"
                    if x["relacao"] == "recurso"
                    else f"{x['descricao']}, em relação a {x['de']}"
                )
            achados[x["numero"]] = x | {"nivel": nivel}
            if _leva_adiante(x):
                proxima.append(x["numero"])
        fronteira = proxima
    filhos: dict[str | None, list[dict[str, Any]]] = {}
    for x in achados.values():
        filhos.setdefault(x["de"], []).append(x)
    itens: list[dict[str, Any]] = []
    pilha = [raiz]
    while pilha:
        itens.append(x := pilha.pop())
        pilha += reversed(filhos.get(x["numero"], []))
    await _completar(conn, itens)
    return {
        "entidade": entidade,
        "total": len(itens),
        "fora_da_base": sum(not x["na_base"] for x in itens),
        "cortado": cortado,
        "itens": itens,
    }


# --- O que a equipe corrige (D-226) -----------------------------------------------------------


async def corrigir(
    conn: AsyncConnection, itens: list[dict[str, Any]], autor: str
) -> dict[str, int]:
    """Liga, separa ou volta ao automático. Fica fora de ``ligacoes``, que é refeita a cada
    captura: por isso a correção continua valendo. Um item errado, e nada é gravado."""
    pares: dict[tuple[str, str], dict[str, Any]] = {}
    for item in itens:
        a, b = (normalizar_entidade(item[k]) for k in ("numero", "ligado"))
        for n in (a, b):
            if not CNJ_FORMATADO.match(n) or problema_cnj(n):
                raise ValueError(f"{n[:60]} não é um CNJ válido")
        if a == b:
            raise ValueError(f"{a} não se liga a ele mesmo")
        a, b, relacao = _par(a, b, item["relacao"])
        motivo = item.get("motivo")
        pares[a, b] = {"entidade": a, "ligado": b, "relacao": relacao, "motivo": motivo}
    na_base = await existem(conn, sorted({n for par in pares for n in par}))
    for a, b in pares:
        if a not in na_base and b not in na_base:
            raise ValueError(f"nem {a} nem {b} têm ficha na base: um dos dois precisa ter")
    conta = {"ligados": 0, "separados": 0, "automaticos": 0, "sem_mudanca": 0}
    t = ligacoes_decididas.c
    for (a, b), dados in pares.items():
        onde = (t.entidade == a, t.ligado == b)
        antes = await conn.scalar(select(t.relacao).where(*onde))
        nova = None if dados["relacao"] == AUTOMATICO else dados["relacao"]
        if antes == nova:
            conta["sem_mudanca"] += 1
            continue
        await conn.execute(delete(ligacoes_decididas).where(*onde))
        if nova is None:
            conta["automaticos"] += 1
            continue
        await conn.execute(
            insert(ligacoes_decididas).values(**dados, autor=autor, decidido_em=time.time())
        )
        conta["separados" if nova == SEPARADO else "ligados"] += 1
    return conta


async def separados(conn: AsyncConnection, entidade: str) -> list[dict[str, Any]]:
    """Os que a equipe disse que não são ligados a este. Só para a equipe, que pode voltar atrás."""
    t = ligacoes_decididas.c
    linhas = await conn.execute(
        select(t.entidade, t.ligado, t.motivo)
        .where(or_(t.entidade == entidade, t.ligado == entidade), t.relacao == SEPARADO)
        .order_by(t.decidido_em.desc())
    )
    return [
        {"numero": x.ligado if x.entidade == entidade else x.entidade, "motivo": x.motivo}
        for x in linhas
    ]


__all__ = ["RELACOES", "achar", "caso", "corrigir", "do_processo", "existem", "gravar", "separados"]
