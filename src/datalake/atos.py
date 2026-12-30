"""Que ato a publicação traz, com o mesmo nome para todos os tribunais (D-307).

Cada sistema escreve o seu ("DESPACHO/DECISÃO", "Ato Ordinatório Praticado", "Intimação", "Outros").
Vale o que o tribunal disse; quando ele não diz, vale o título do texto e, sem título, o que o texto
faz. ``de`` conta qual dos três, porque os dois últimos são leitura, e não informação do tribunal.
"""

from __future__ import annotations

import re
from typing import Any

from .acentos import sem_acento

ATOS = {
    "sentenca": "sentença",
    "acordao": "acórdão",
    "decisao": "decisão",
    "despacho": "despacho",
    "ato_ordinatorio": "ato ordinatório",
    "certidao": "certidão",
    "edital": "edital",
    "pauta": "pauta de julgamento",
    "distribuicao": "distribuição",
    "outro": "outro",
}
TRIBUNAL, TITULO, TEXTO, CURADOR = "tribunal", "titulo", "texto", "curador"
TRECHO = 200
_COMECO, _FIM = 6_000, 4_000  # o título está no começo e o dispositivo no fim

_DITO = (
    ("sentenca", r"^sentenca"),
    ("acordao", r"^(acordao|ementa)"),
    ("ato_ordinatorio", r"^atos? ?ordinatorio"),
    ("certidao", r"^certi(dao|fico)"),
    ("edital", r"^edital"),
    ("pauta", r"^(inclusao em )?pauta"),
    ("distribuicao", r"^(ata|lista) de distribuicao"),
    ("despacho", r"^despacho$"),
    ("decisao", r"^decis(ao|oes)( (monocratica|interlocutoria|terminativa|liminar))?$"),
)
_AMBOS = re.compile(r"^(despacho\s*/\s*decisao|decisao\s*/\s*despacho)$")

# O título vem em maiúsculas. "CUMPRIMENTO DE SENTENÇA" é a classe do processo, e não o ato.
_TITULO = re.compile(
    r"(?<!\w)(?<!\bDE )(?<!\bDA )(?<!\bO )(?<!\bA )(?<!\bNA )(?<!\bAO )(?<!\bÀ )"
    r"(?<!\bCONTRA )(?<!\bPRESENTE )(?<!\bPOR )(?<!\bCOM )"
    r"(?P<t>DESPACHO\s?/\s?DECIS[ÃA]O|DECIS[ÃA]O\s?/\s?DESPACHO|SENTEN[ÇC]A|AC[ÓO]RD[ÃA]O"
    r"|ATO ?ORDINAT[ÓO]RIO|CERTID[ÃA]O|DESPACHO|DECIS[ÃA]O|EDITAL|PAUTA DE JULGAMENTO)(?!\w)"
)
_ESPACADO = re.compile(r"\b(?:[A-ZÀ-Ú] ){4,}[A-ZÀ-Ú]\b")  # "A T O O R D I N A T Ó R I O"
_FAZ = tuple(
    (nome, re.compile(padrao))
    for nome, padrao in (
        ("distribuicao", r"^processo [\d.\-]{20,25} distribuid[oa] para "),
        ("acordao", r"\bacordam os\b|\bvistos,? relatados e discutidos\b"),
        (
            "sentenca",
            r"\bjulgo (?:\w+ ){0,3}?(?:im)?procedentes?\b|\bjulgo (?:\w+ ){0,3}?extint[oa]"
            r"|\bhomologo,? por sentenca\b|\bdeclaro extint[oa] (?:o processo|a execucao|o feito)",
        ),
        ("pauta", r"\bpauta de julgamentos?\b|\binclu(?:so|ido|sao) (?:o feito )?em pauta\b"),
        ("ato_ordinatorio", r"\bato ordinatorio\b|\bde ordem d[oae]\b|\bde ordem,"),
        ("certidao", r"^.{0,400}?\bcertifico\b"),
        ("edital", r"\bedital de (?:citacao|intimacao|leilao|praca)\b"),
        (
            "decisao",
            r"\b(?:in)?defiro\b|\bconcedo\b|\brejeito\b|\bacolho\b|\bnao conheco\b|\brevogo\b"
            r"|\bdeclino d[ae] competencia\b|\bhomologo\b|\bnego (?:provimento|seguimento)\b"
            r"|\bdou provimento\b|\bmantenho a decisao\b|\bdecreto\b",
        ),
        (
            "despacho",
            r"\b(?:intim|cit|manifest|cumpr|aguard|remet|expec|arquiv|especifi|providenci|emend|junt"
            r"|retifi|publiqu|de|da|abra|oficie)\w*-se\b"
            r"|\bdigam?\b|\bconclusos\b|\bvista (?:a|ao|as|aos)\b",
        ),
    )
)


def plano(texto: Any) -> str:
    return sem_acento(" ".join(str(texto or "").split())).lower()


def _pedaco(texto: str, inicio: int, fim: int) -> str:
    antes = max(0, inicio - TRECHO // 3)
    depois = min(len(texto), max(fim, antes + TRECHO))
    return (
        ("…" if antes else "") + texto[antes:depois].strip() + ("…" if depois < len(texto) else "")
    )


def _o_que_faz(texto: str, so: tuple[str, ...] | None = None) -> tuple[str, str] | None:
    simples = sem_acento(texto).lower()
    if len(simples) != len(texto):  # raro: o acento solto muda o tamanho; o trecho sai sem acento
        texto = simples
    for nome, padrao in _FAZ:
        if (so is None or nome in so) and (m := padrao.search(simples)):
            return nome, _pedaco(texto, m.start(), m.end())
    return None


def o_que_decide(publicacao: dict[str, Any]) -> str | None:
    """O pedaço do texto em que o juiz decide, para quem não vai ler o texto inteiro."""
    texto = " ".join(str(publicacao.get("texto") or "").split())
    achado = _o_que_faz(texto[-(_COMECO + _FIM) :], ("sentenca", "acordao", "decisao"))
    return achado[1] if achado else None


def de(publicacao: dict[str, Any]) -> dict[str, str]:
    """O ato sem o trecho, para as listas que já trazem o texto."""
    ato = classificar(publicacao)
    return {"tipo": ato["tipo"], "de": ato["de"]}


def classificar(publicacao: dict[str, Any]) -> dict[str, Any]:
    """``{"tipo", "de", "trecho"}``; ``trecho`` só quando a resposta saiu do texto. A correção que o
    curador aceitou vem na própria publicação e vale antes de tudo (D-311)."""
    if (certo := (publicacao.get("corrigido") or {}).get("ato")) and certo["valor"] in ATOS:
        return {"tipo": certo["valor"], "de": CURADOR, "trecho": certo["trecho"]}
    dito = plano(publicacao.get("tipo_documento"))
    for nome, padrao in _DITO:
        if re.search(padrao, dito):
            return {"tipo": nome, "de": TRIBUNAL, "trecho": None}
    meio = plano(publicacao.get("tipo_comunicacao"))
    for nome in ("edital", "distribuicao"):
        if re.search(dict(_DITO)[nome], meio):
            return {"tipo": nome, "de": TRIBUNAL, "trecho": None}
    inteiro = " ".join(str(publicacao.get("texto") or "").split())
    inteiro = _ESPACADO.sub(lambda m: m[0].replace(" ", ""), inteiro)
    corpo = inteiro if len(inteiro) <= _COMECO + _FIM else inteiro[:_COMECO] + " " + inteiro[-_FIM:]
    ambos = bool(_AMBOS.match(dito))
    if not ambos and (m := _TITULO.search(corpo[:_COMECO])):
        titulo = plano(m["t"])
        visto = next((n for n, p in _DITO if re.search(p, titulo)), None)
        if visto:
            return {"tipo": visto, "de": TITULO, "trecho": _pedaco(corpo, m.start(), m.end())}
        ambos = True
    if ambos:  # o eproc não separa os dois: é decisão quando o texto decide alguma coisa
        achado = _o_que_faz(corpo, ("sentenca", "decisao"))
        if achado:
            return {"tipo": "decisao", "de": TEXTO, "trecho": achado[1]}
        return {"tipo": "despacho", "de": TEXTO, "trecho": None}
    if achado := _o_que_faz(corpo):
        return {"tipo": achado[0], "de": TEXTO, "trecho": achado[1]}
    return {"tipo": "outro", "de": TEXTO, "trecho": None}
