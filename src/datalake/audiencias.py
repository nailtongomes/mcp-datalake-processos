"""Agenda de audiências: o que os andamentos e as publicações dizem, em ordem (D-170).

Cada menção é uma frase com a data. Juntas, na ordem em que saíram, elas contam a história de cada
audiência: marcada, remarcada para outro dia, cancelada, realizada. Só entra o que está escrito.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .consolidacao import sem_acento
from .prazos import frase

GUARDADAS = 6  # por processo, as de data mais distante no futuro primeiro
TRECHO = 300
MAX_TEXTO = 60_000
_CURTO = 220  # andamento: sem data na frase, ainda vale para a audiência em aberto

_AUDIENCIA = re.compile(r"(audiencias?|\bsessao (?:virtual )?de (?:conciliacao|mediacao))\b")
_MESES = [
    *("janeiro", "fevereiro", "marco", "abril", "maio", "junho"),
    *("julho", "agosto", "setembro", "outubro", "novembro", "dezembro"),
]
_DATA = re.compile(
    r"(?<![\d/.-])(?P<d>\d{1,2})(?P<s>[/.-])(?P<m>\d{1,2})(?P=s)(?P<a>\d{4}|\d{2})\b"
    rf"|\b(?P<d2>\d{{1,2}})[ºo°]?\s(?:de\s)?(?P<mes>{'|'.join(_MESES)})\s(?:de\s)?(?P<a2>\d{{4}})\b"
)
_HORA = (
    r"(?P<h>[01]?\d|2[0-3])\s?(?::|h(?:oras?|rs?|s)?\b|h(?=\d))\s?"
    r"(?:e\s(?=\d\d\s?min))?(?P<min>[0-5]\d)?"
)
_HORA_DEPOIS = re.compile(rf"^[\s,()-]{{0,4}}(?:[^\d.;]{{0,28}}?\s)?{_HORA}")
_HORA_ANTES = re.compile(rf"\b{_HORA}(?:min)?[\s,]{{1,2}}(?:do|no|de) (?:dia )?$")

# A primeira que casar na frase vale: "cancelada a audiência designada para" é cancelamento.
_REMARCA = re.compile(
    r"\b(redesign|remarc|reagend"
    r"|(?<!julgamento )(?<!tutela )(?<!producao )antecip(?:o|ad[ao])\b"
    r"|adi(?:o|ad[ao])\b|nova data|novo dia)"
)
_CANCELA = re.compile(
    r"\b(cancel(?:o|ad[ao]s?|e-se|amento)|retir(?:o|ad[ao]|e-se) (?:de|da) pauta|desmarcad[ao]"
    r"|prejudicada|torno sem efeito)\b"
)
# "Infrutífera" não entra: a audiência aconteceu, o acordo é que não.
_NAO_HOUVE = re.compile(r"\bnao[ -](?:foi |se )?realiz(?:ad[ao]|ou)\b")
_HOUVE = re.compile(r"(?<!ser )(?<!sera )(?<!sido )\brealizad[ao]s?\b|\brealizou-se\b")
_MARCA = re.compile(
    r"\b(design|agend|marcad|aprazad|incluid[ao] em pauta|(?:a )?realizar-se|(?:ser|sera) realizad"
    r"|realizacao|ocorrera|dia|comparec|intim)"
)
_CONDICAO = re.compile(r"\b(caso|se|eventual|podera|sob pena de|em caso de)\b")

_TIPOS = (
    ("conciliacao", "Conciliação"),
    ("mediacao", "Mediação"),
    ("instrucao", "Instrução"),
    ("julgamento", "Julgamento"),
    ("una", "Una"),
    ("inicial", "Inicial"),
    ("preliminar", "Preliminar"),
    ("justificacao", "Justificação"),
    ("custodia", "Custódia"),
    ("saneamento", "Saneamento"),
    ("admonitoria", "Admonitória"),
    ("interrogatorio", "Interrogatório"),
)
_LOCAL = re.compile(
    r"\b(?:local:?|n[oa]|pel[oa]|perante [oa]|junto ao)\s(?P<onde>(?:cejusc|sala|centro judiciario"
    r"|forum|gabinete|\d{1,3}[ºªoa°.]{0,2} (?:vara|juizado|turma|camara))[^,;()]{0,90})"
)
_VIDEO = re.compile(
    r"https?://[^\s<>\"')\]]*(?:zoom\.us|teams\.|meet\.google|webex|whereby|lifesize|jitsi"
    r"|videoconf|audiencia)[^\s<>\"')\]]*",
    re.I,
)
_VIRTUAL = re.compile(r"\b(virtual|video ?conferencia|telepresencial|por video|on-?line|remota)\b")


def _dia(m: re.Match[str]) -> str | None:
    if m["mes"]:
        d, mes, a = int(m["d2"]), _MESES.index(m["mes"]) + 1, int(m["a2"])
    else:
        d, mes, a = int(m["d"]), int(m["m"]), int(m["a"])
        a += 2000 if a < 100 else 0
    try:
        return date(a, mes, d).isoformat() if 1990 <= a <= 2100 else None
    except ValueError:
        return None


def _quando(plano: str) -> list[tuple[str, str | None, int, int]]:
    """As datas da frase, com a hora ao lado: dia, hora, começo e fim."""
    saida = []
    for m in _DATA.finditer(plano):
        if (dia := _dia(m)) is None:
            continue
        depois = _HORA_DEPOIS.match(plano[m.end() : m.end() + 45])
        hora = depois or _HORA_ANTES.search(plano[max(0, m.start() - 22) : m.start()])
        texto = f"{int(hora['h']):02d}:{hora['min'] or '00'}" if hora else None
        saida.append((dia, texto, m.start(), m.end() + (depois.end() if depois else 0)))
    return saida


def _tipo(plano: str, inicio: int) -> str | None:
    """ "Conciliação, Instrução e Julgamento": o que vem logo depois de "audiência"."""
    corte = _DATA.search(plano, inicio)
    pedaco = plano[inicio : min(inicio + 70, corte.start() if corte else len(plano))]
    achados = [(m.start(), nome) for t, nome in _TIPOS if (m := re.search(rf"\b{t}\b", pedaco))]
    nomes = [n for _, n in sorted(achados)][:3]
    if len(nomes) > 1:
        return ", ".join(nomes[:-1]) + " e " + nomes[-1]
    return nomes[0] if nomes else None


def _local(original: str, plano: str, fim: int, andamento: bool) -> str | None:
    if andamento:
        # PJe: "designada para 06/10/2026 14:00 21º Juizado Especial Cível da Comarca da Capital."
        resto = re.match(r"\s*([^.;]{4,120}?)\s*(?:\.|;|$| - refer)", plano[fim:])
        if resto and re.match(r"[\d(]*\d?[ºªoa°]?\s?[a-z]", resto[1]):
            texto = original[fim + resto.start(1) : fim + resto.end(1)]
            return re.sub(r"^[\s,:-]+(?:local:?\s)?", "", texto).strip(" -") or None
    if m := _LOCAL.search(plano):
        texto = original[m.start("onde") : m.end("onde")]
        corte = re.search(r"\.\s|\s-\s|\s(?:no dia|em|na data|as|às)\s\d|\sdesignad", texto)
        return (texto[: corte.start()] if corte else texto).strip(" .-") or None
    return None


def _recorte(original: str, antes: int, depois: int, alvo: int) -> str:
    if depois - antes <= TRECHO:
        return original[antes:depois].strip()
    meio = max(antes, alvo - TRECHO // 2)
    fim = min(depois, meio + TRECHO)
    return (
        ("…" if meio > antes else "") + original[meio:fim].strip() + ("…" if fim < depois else "")
    )


def ler(texto: Any, dito_em: str, andamento: bool = False) -> list[dict[str, Any]]:
    """As menções de um texto: ``ato`` (marca, remarca, cancela, houve, nao_houve), dia e hora."""
    original = " ".join(str(texto or "")[:MAX_TEXTO].split())
    plano = sem_acento(original).lower()
    if len(plano) != len(original):
        original = plano
    saida: list[dict[str, Any]] = []
    lido_ate = -1
    for m in _AUDIENCIA.finditer(plano):
        if m.start() < lido_ate:
            continue
        antes, depois = frase(plano, m.start(), m.end())
        # Texto corrido sem ponto: a data de outro assunto fica de fora.
        antes, depois = max(antes, m.start() - 160), min(depois, m.end() + 320)
        lido_ate = depois
        trecho = plano[antes:depois]
        datas = _quando(trecho)
        dias = sorted({(d, h) for d, h, _, _ in datas})
        base: dict[str, Any] = {
            "dito_em": dito_em,
            "origem": "andamento" if andamento else "publicacao",
            "tipo": _tipo(plano, m.end()),
            "trecho": _recorte(original, antes, depois, m.start()),
        }

        def nota(ato: str, quando: tuple[str, str | None] | None, **mais: Any) -> None:
            dia, hora = quando or (None, None)
            saida.append({**base, "ato": ato, "data": dia, "hora": hora, **mais})  # noqa: B023

        remarca, cancela = _REMARCA.search(trecho), _CANCELA.search(trecho)
        if _CONDICAO.search(trecho[: cancela.start()] if cancela else "") and not andamento:
            cancela = None  # "caso não haja interesse, será cancelada"
        novo: tuple[str, str | None] | None = None
        velho: tuple[str, str | None] | None = None
        if (remarca or cancela) and len({d for d, _ in dias}) > 1:
            # Duas datas: a que valia e a que passa a valer. Só "antecipada" anda para trás.
            volta = bool(re.search(r"\bantecip", trecho))
            novo, velho = (dias[0], dias[-1]) if volta else (dias[-1], dias[0])
            remarca = remarca or cancela
        elif dias:
            novo = velho = dias[0]
        curto = andamento and len(plano) <= _CURTO
        if remarca:
            if novo and novo[0] >= dito_em:
                fim = next(f for d, h, _, f in datas if (d, h) == novo)
                nota(
                    "remarca",
                    novo,
                    era=velho if velho != novo else None,
                    **_onde(original, plano, antes, trecho, fim, andamento),
                )
            elif not novo:
                nota("cancela", None, sem_dia=True)  # adiada, sem dizer para quando
        elif cancela:
            if velho or curto or not andamento:
                nota("cancela", velho)
        elif _NAO_HOUVE.search(trecho):
            if velho or curto:
                nota("nao_houve", velho)
        elif _HOUVE.search(trecho):
            if (velho and velho[0] <= dito_em) or (curto and not velho):
                nota("houve", velho)
        elif _MARCA.search(trecho):
            for dia, hora, _, fim in datas:
                if dia >= dito_em:  # data que já passou é relato, não agenda
                    nota(
                        "marca",
                        (dia, hora),
                        **_onde(original, plano, antes, trecho, fim, andamento),
                    )
                    break
    # "Foi marcada nova data de audiência. (...) designada para 10/12": é uma remarcação só.
    novas = [d for d in saida if d["ato"] == "marca"]
    if novas and any(d.get("sem_dia") for d in saida):
        novas[0] |= {"ato": "remarca", "era": None}
        saida = [d for d in saida if not d.get("sem_dia")]
    for d in saida:
        d.pop("sem_dia", None)
    return saida


def _onde(
    original: str, plano: str, antes: int, trecho: str, fim: int, andamento: bool
) -> dict[str, Any]:
    pedaco = original[antes : antes + len(trecho)]
    link = _VIDEO.search(original, antes, min(len(original), antes + 2500))
    presencial = bool(re.search(r"\bpresencial(?:mente)?\b", trecho.replace("telepresencial", "")))
    virtual = bool(_VIRTUAL.search(trecho) or link)
    return {
        "local": _local(pedaco, trecho, fim, andamento),
        "modo": "híbrida"
        if virtual and presencial
        else "virtual"
        if virtual
        else "presencial"
        if presencial
        else None,
        "link": link[0].rstrip(".,;") if link else None,
    }


def _mesma(a: dict[str, Any], data: str, hora: str | None) -> bool:
    return bool(a["data"] == data and (a["hora"] is None or hora is None or a["hora"] == hora))


def _aberta(todas: list[dict[str, Any]], dito_em: str, tipo: str | None) -> dict[str, Any] | None:
    """A audiência que uma frase sem data está cancelando ou remarcando."""
    vivas = [a for a in todas if a["situacao"] == "marcada" and a["data"] >= dito_em]
    do_tipo = [a for a in vivas if tipo and a["tipo"] == tipo]
    achadas = do_tipo or vivas
    return achadas[-1] if achadas else None


def montar(
    movimentos: list[dict[str, Any]],
    publicacoes: list[dict[str, Any]],
    guardar: int = GUARDADAS,
) -> list[dict[str, Any]]:
    """As audiências do processo, da data mais distante para a mais antiga."""
    ditas: list[dict[str, Any]] = []
    for lista, texto, quando in (
        (movimentos, "descricao", "data_hora"),
        (publicacoes, "texto", "data_disponibilizacao"),
    ):
        for item in lista:
            if instante := str(item.get(quando) or ""):
                for d in ler(item.get(texto), instante[:10], lista is movimentos):
                    ditas.append({**d, "instante": instante})
    ditas.sort(key=lambda d: d["instante"])
    todas: list[dict[str, Any]] = []
    for d in ditas:
        dela = [a for a in todas if d["data"] and _mesma(a, d["data"], d["hora"])]
        alvo = dela[-1] if dela else None
        fonte = {k: d[k] for k in ("origem", "dito_em", "trecho")}
        if d["ato"] in ("cancela", "nao_houve", "houve"):
            # Publicação sem data não mexe na audiência que já passou: só está falando dela.
            desde = d["dito_em"] if d["origem"] == "publicacao" else ""
            alvo = alvo or (None if d["data"] else _aberta(todas, desde, d["tipo"]))
            if alvo is None and d["data"]:
                alvo = _nova(d)
                todas.append(alvo)
            if alvo is None or (d["ato"] == "cancela" and alvo["situacao"] == "remarcada"):
                continue
            alvo |= {
                "situacao": {"cancela": "cancelada", "houve": "realizada"}.get(
                    d["ato"], "nao_realizada"
                ),
                **fonte,
            }
            continue
        if alvo is None:
            alvo = _nova(d)
            todas.append(alvo)
        elif alvo["situacao"] == "marcada" or d["origem"] == "andamento":
            alvo["situacao"] = "marcada"
        else:
            continue  # o diário publica depois: não reabre o que o andamento já encerrou
        for k in ("hora", "tipo", "local", "modo", "link"):
            if d.get(k) and (not alvo.get(k) or (d["origem"] == "andamento" and k != "link")):
                alvo[k] = d[k]
        alvo |= fonte
        if d["ato"] == "remarca":
            velha = next(
                (a for a in todas if d["era"] and a is not alvo and _mesma(a, *d["era"])), None
            )
            if velha is None and d["era"] is None:
                outras = [a for a in todas if a is not alvo]
                velha = _aberta(outras, "", d["tipo"])
            if velha is not None:
                velha |= {"situacao": "remarcada", "para": _escrito(alvo), **fonte}
            if era := _escrito(velha) if velha else d["era"] and " ".join(filter(None, d["era"])):
                alvo["era"] = era
    todas.sort(key=lambda a: (a["data"], a["hora"] or ""), reverse=True)
    return [{k: v for k, v in a.items() if v is not None} for a in todas[:guardar]]


def _nova(d: dict[str, Any]) -> dict[str, Any]:
    return {
        "data": d["data"],
        "hora": d["hora"],
        "situacao": "marcada",
        **{k: d.get(k) for k in ("tipo", "local", "modo", "link")},
    }


def _escrito(a: dict[str, Any]) -> str:
    return " ".join(filter(None, (a["data"], a["hora"])))
