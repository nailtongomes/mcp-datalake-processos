"""Intimações que pedem ação: o prazo escrito na publicação, para quem é e o trecho (D-157).

Só diz o que está escrito. Não calcula vencimento: feriado, suspensão, forma de intimação e prazo
em dobro mudam a conta, e um vencimento errado faz perder prazo.
"""

from __future__ import annotations

import re
from typing import Any

from .consolidacao import sem_acento

LIDAS = 40  # publicações por processo, das mais novas
GUARDADAS = 3  # no resumo materializado, para a lista da base inteira
TRECHO = 320

_NUMEROS = {
    "um": 1,
    "dois": 2,
    "duas": 2,
    "tres": 3,
    "quatro": 4,
    "cinco": 5,
    "seis": 6,
    "sete": 7,
    "oito": 8,
    "nove": 9,
    "dez": 10,
    "doze": 12,
    "quinze": 15,
    "vinte": 20,
    "vinte e quatro": 24,
    "vinte e cinco": 25,
    "trinta": 30,
    "quarenta": 40,
    "quarenta e cinco": 45,
    "quarenta e oito": 48,
    "sessenta": 60,
    "setenta e duas": 72,
    "noventa": 90,
    "cento e vinte": 120,
    "cento e oitenta": 180,
}
_EXTENSO = "|".join(sorted(_NUMEROS, key=len, reverse=True))
# "15 dias", "15 (quinze) dias", "quinze (15) dias uteis", "48 horas"
_QUANTO = (
    rf"(?P<n>\d{{1,3}}|{_EXTENSO})\s{{0,2}}(?:\([^()]{{1,30}}\)\s{{0,2}})?"
    r"(?P<un>dias?|horas?)\b(?:\s(?P<tipo>uteis|corridos))?"
)
_PRAZO = re.compile(rf"\bprazo\b(?P<meio>[^.;:]{{0,45}}?)\b{_QUANTO}")
_EM = re.compile(rf"\b(?:em|dentro de|por|conced\w{{1,6}}|defiro)(?P<meio>\s)(?:ate\s)?{_QUANTO}")
_ORDEM = re.compile(
    r"\b(intim|cit(e|em|ar)\b|manifest|apresent|comprov|recolh|cumpr|junt(e|ar|em|ada)\b|deposit"
    r"|requer(er|eir)|pag(ar|ue|uem|amento)\b|regulariz|especifi|emend|impugn|contrarraz|inform(ar|e)"
    r"|indi(car|que)|vista|alegac|respo(nder|sta)|conced|abr(o|indo|a)\b|oitiva|providenci|promov"
    r"|contest)"
)
# O prazo é de outra coisa, já passou, ou é comparação: não é ordem de agora.
_NAO = re.compile(
    r"\b(decorrid|decurso|transcorr|escoa|esgot|expirad|encerrament|fim do prazo|findo|(foi|fora|"
    r"havia sido) (concedid|deferid)|inferior a|superior a|(ha|a) mais de|maximo de|validade"
    r"|suspens|multa|atras|trabalhad|ferias|internad|prisao|reclusao|detencao)"
)
_QUEM = re.compile(
    r"\b(?:(?:a|as|o|os|da|das|do|dos|ao|aos|pela|pelo)\s)?(?P<quem>ambas as partes|partes"
    r"|partes? (?:autora|re|demandante|demandada|exequente|executada|requerente|requerida|adversa"
    r"|contraria|embargada|agravada|apelada|recorrida)|autor(?:a|es|as)?|re(?:u|us|s)?"
    r"|demanda(?:nte|d[ao])s?|promov(?:ente|id[ao])s?|exequentes?|executad[ao]s?|requerentes?"
    r"|requerid[ao]s?|embarga(?:nte|d[ao])s?|agrava(?:nte|d[ao])s?|apela(?:nte|d[ao])s?"
    r"|recorr(?:ente|id[ao])s?|perit[ao]|ministerio publico|inventariante|impetrante)\b"
)
_ABREVIADO = re.compile(r"\b(art|arts|fl|fls|n|no|id|ids|inc|par|dr|dra|sr|sra|exmo|des|proc|cf)$")
_FIM = re.compile(r"[.;!?](?=\s)")


def frase(plano: str, inicio: int, fim: int) -> tuple[int, int]:
    """Os limites da frase em volta: "art. 357" e "Id. 11" não terminam uma."""
    cortes = [
        m.end()
        for m in _FIM.finditer(plano, max(0, inicio - 600), min(len(plano), fim + 600))
        if not _ABREVIADO.search(plano, max(0, m.start() - 6), m.start())
    ]
    antes = max((c for c in cortes if c <= inicio), default=max(0, inicio - 600))
    depois = min((c for c in cortes if c >= fim), default=min(len(plano), fim + 600))
    return antes, depois


def _recorte(texto: str, antes: int, depois: int, alvo: tuple[int, int]) -> str:
    """A frase inteira; se for longa demais, o pedaço em volta do prazo."""
    if depois - antes > TRECHO:
        meio = max(antes, alvo[0] - TRECHO * 2 // 3)
        fim = min(depois, meio + TRECHO)
        esquerda, direita = "…" if meio > antes else "", "…" if fim < depois else ""
        return esquerda + texto[meio:fim].strip() + direita
    return texto[antes:depois].strip()


def achar(texto: Any) -> list[dict[str, Any]]:
    """Os prazos escritos num texto, na ordem, sem repetir o mesmo prazo para a mesma pessoa."""
    original = " ".join(str(texto or "").split())
    plano = sem_acento(original).lower()
    if len(plano) != len(original):  # raro: o acento solto muda o tamanho; o trecho sai sem acento
        original = plano
    achados: dict[tuple[str, str | None], dict[str, Any]] = {}
    casos = sorted(
        [*_PRAZO.finditer(plano), *_EM.finditer(plano)], key=lambda m: (m.start("n"), m.start())
    )
    visto = -1
    for m in casos:
        if m.start("n") == visto:  # "no prazo de 15 dias" casou pelas duas regras
            continue
        antes, depois = frase(plano, m.start(), m.end())
        escrita = plano[antes:depois]
        if not _ORDEM.search(escrita) or _NAO.search(plano, max(antes, m.start() - 45), m.end("n")):
            continue
        visto = m.start("n")
        n = _NUMEROS.get(m["n"]) or int(m["n"] if m["n"].isdigit() else 0)
        if not n:
            continue
        unidade = "horas" if m["un"].startswith("hora") else "dias"
        tipo = {"uteis": " úteis", "corridos": " corridos"}.get(m["tipo"] or "", "")
        modo = re.search(r"\b(comum|sucessivo)\b", m["meio"])
        prazo = f"{n} {unidade if n > 1 else unidade[:-1]}{tipo}" + (
            f" ({modo[1]})" if modo else ""
        )
        quem = [q for q in _QUEM.finditer(plano, antes, depois)]
        # Depois do prazo, só vale quem recebe a ordem: em "a petição do réu", ele é o assunto.
        perto = next((q for q in reversed(quem) if q.end() <= m.start()), None) or next(
            (q for q in quem if not re.match(r"d[aeo]s?\s", q[0])), None
        )
        para = original[perto.start("quem") : perto.end("quem")].lower() if perto else None
        achados.setdefault(
            (prazo, para),
            {
                "prazo": prazo,
                "quantidade": n,
                "unidade": unidade,
                "para": para,
                "trecho": _recorte(original, antes, depois, m.span()),
            },
        )
    return list(achados.values())


def intimacoes(publicacoes: list[dict[str, Any]], guardar: int = GUARDADAS) -> list[dict[str, Any]]:
    """As publicações mais novas que têm prazo escrito, da mais nova para a mais antiga."""
    saida: list[dict[str, Any]] = []
    recentes = sorted(publicacoes, key=lambda p: str(p.get("data_disponibilizacao") or ""))
    for p in reversed(recentes[-LIDAS:]):
        if not (prazos := achar(p.get("texto"))):
            continue
        advogados = [a for a in p.get("advogados") or [] if isinstance(a, dict)]
        saida.append(
            {
                "data": str(p.get("data_disponibilizacao") or "")[:10] or None,
                "id": p.get("id"),
                "orgao": p.get("orgao"),
                "tipo": p.get("tipo_comunicacao"),
                "prazos": prazos[:4],
                "intimados": [str(d) for d in p.get("destinatarios") or []][:8],
                "advogados": [
                    {k: a[k] for k in ("nome", "oab") if a.get(k)} for a in advogados[:10]
                ],
                "link": p.get("link"),
            }
        )
        if len(saida) == guardar:
            break
    return saida
