"""Processos ligados: o recurso, a origem, o apenso (D-159).

Duas pistas. A fonte que informa os relacionados é certeza. O texto que cita outro número é
indício, e o tribunal cita número o tempo todo como jurisprudência: só vale quando o número é do
mesmo tribunal, vem junto da palavra que explica a ligação e não está numa citação de julgado.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import delete, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from .conhecimento import entidades_da_visao, ve_tudo
from .consolidacao import normalizar, sem_acento
from .schema import entidades, ligacoes

MAX = 30
FONTE, TEXTO = "fonte", "texto"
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


async def gravar(conn: AsyncConnection, entidade: str, consolidado: dict[str, Any] | None) -> None:
    await conn.execute(delete(ligacoes).where(ligacoes.c.entidade == entidade))
    if consolidado and (achados := achar(entidade, consolidado)):
        await conn.execute(insert(ligacoes), [{"entidade": entidade, **x} for x in achados])


async def do_processo(
    conn: AsyncConnection, entidade: str, cliente: str | None
) -> list[dict[str, Any]]:
    """Ligados nos dois sentidos, com o essencial dos que estão na base.

    O leitor lê na própria ficha o número que ela cita; o que está na ficha do outro processo (e
    até a existência dele) só aparece se ele também o enxerga (D-64)."""
    t = ligacoes.c
    linhas = (
        await conn.execute(
            select(ligacoes)
            .where(or_(t.entidade == entidade, t.ligado == entidade))
            .order_by(t.certeza, t.entidade)
        )
    ).all()
    outros = {x.ligado if x.entidade == entidade else x.entidade for x in linhas}
    if not outros:
        return []
    q = select(entidades.c.entidade, entidades.c.resumo).where(entidades.c.entidade.in_(outros))
    if cliente is not None and not ve_tudo(cliente):
        q = q.where(entidades.c.entidade.in_(entidades_da_visao(cliente)))
    vistos = {x.entidade: x.resumo or {} for x in (await conn.execute(q)).all()}
    saida: dict[str, dict[str, Any]] = {}
    # O que a própria ficha diz vem antes do que a outra diz dela.
    for x in sorted(linhas, key=lambda x: (x.entidade != entidade, x.certeza != FONTE)):
        meu = x.entidade == entidade
        numero = x.ligado if meu else x.entidade
        if numero in saida or not (meu or numero in vistos):
            continue
        relacao = x.relacao if meu else INVERSA.get(x.relacao, x.relacao)
        item: dict[str, Any] = {
            "numero": numero,
            "relacao": relacao,
            "descricao": RELACOES.get(relacao, relacao),
            "tipo": x.tipo if meu else None,
            "certeza": x.certeza,
            "fonte": x.fonte,
            "trecho": x.trecho,
            "na_base": numero in vistos,
        }
        if numero in vistos:
            res = vistos[numero]
            campos = res.get("campos", {})
            datas = [u for u in res.get("ultimos", {}).values() if u.get("data")]
            ultimo = max(datas, key=lambda u: str(u["data"]), default=None)
            item |= {
                "classe": campos.get("classe"),
                "orgao": campos.get("orgao_julgador"),
                "fase": (res.get("indicadores", {}).get("fase") or {}).get("valor"),
                "ultimo": ultimo and {"data": ultimo["data"], "texto": str(ultimo["texto"])[:300]},
            }
        saida[numero] = item
    return list(saida.values())


__all__ = ["RELACOES", "achar", "do_processo", "gravar"]
