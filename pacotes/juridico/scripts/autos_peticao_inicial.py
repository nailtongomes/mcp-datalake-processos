"""Petição inicial enviada sozinha (``autos:<cnj>:peticao-inicial``).

Aceita o objeto da extração do PDF (``{"status", "paginas", "texto"}``) ou o texto puro.
Mesmas regras de valor da causa e OAB do ``captura_jusbr_json``: mantenha os dois iguais (as
fixtures dos dois conferem).
"""

import json
import re

TIPO = "peticao-inicial"
VERSAO = 1
FORMATOS = ("json", "texto")

_VALOR = re.compile(r"R\$\s*([\d.]{1,15},\d{2})")
_CAUSA = re.compile(r"valor\s+da\s+causa|d[aá]-se\s+[aà]\s+causa|atribui-se\s+[aà]\s+causa", re.I)
_OAB = re.compile(r"OAB\s*[/-]?\s*([A-Z]{2})\s*[-–]?\s*(\d[\d.]{2,9}\d)")
_TRUNCADO = "[TRUNCADO PELO PIPELINE"


def _ler(item):
    try:
        d = json.loads(item)
    except ValueError:
        return {"texto": item}
    return d if isinstance(d, dict) and isinstance(d.get("texto"), str) else None


def reconhece(item):
    d = _ler(item)
    return d is not None and len(d["texto"].strip()) >= 50


def _valor_causa(texto):
    corrido = " ".join(texto.split())
    achado = None
    for m in _CAUSA.finditer(corrido):
        if v := _VALOR.search(corrido, m.end(), m.end() + 200):
            achado = v.group(1)
    if achado is None:
        return None
    return float(achado.replace(".", "").replace(",", "."))


def _oabs(texto):
    corrido = " ".join(texto.upper().split())
    return sorted({uf + num.replace(".", "") for uf, num in _OAB.findall(corrido)})


def extrai(item):
    d = _ler(item)
    if d.get("status") not in (None, "ok"):
        raise ValueError(f"extração do PDF com status {d.get('status')!r}")
    texto = d["texto"].strip()
    paginas = d.get("paginas")
    return {
        "texto": texto,
        "paginas": paginas if isinstance(paginas, int) else None,
        "truncado": _TRUNCADO in texto,
        "caracteres_originais": None,
        "valor_causa": _valor_causa(texto),
        "oabs": _oabs(texto),
    }
