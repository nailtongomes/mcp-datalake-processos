"""Processo achado por um serviço de descoberta (busca por CPF, CNPJ, OAB ou lista de CNJs).

Só o número é obrigatório: processo em segredo de justiça ou de consulta limitada vem só com
ele. O resto é opcional e entra quando a busca acha::

    {"numero": "0801234-12.2024.8.20.0001", "classe": "PROCEDIMENTO COMUM CÍVEL",
     "data_distribuicao": "02/01/2024", "tribunal": "TJRN", "segredo_justica": false,
     "polo_ativo": ["FULANA DE TAL", {"nome": "EMPRESA X", "documento": "11.222.333/0001-81",
                   "advogados": [{"nome": "BELTRANO", "oab": "12.345/RN"}]}],
     "polo_passivo": ["BANCO Y"],
     "busca": {"por": "oab", "valor": "RN 12345"}, "fonte": "certidão do TJRN"}

Também aceita ``partes`` no formato da capa (``polo``, ``nome``, ``documento``...), ``cnj`` ou
``numero_processo`` no lugar de ``numero``, e ``busca`` como texto (``"oab:RN12345"``) ou lista.
``fonte`` diz de onde a informação saiu e vale para as buscas do item; quando cada busca tem a
sua, ``origens``: ``[{"fonte": "...", "pesquisa": "cpf:..."}]``.
OAB vira ``UF`` + número (``12.345/RN`` -> ``RN12345``); documento fica só com os dígitos.
"""

import json
import re

TIPO = "descoberta"
VERSAO = 2
FORMATOS = ("json",)

_CNJ = re.compile(r"^(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})$")
_DATA_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_DATA_BR = re.compile(r"^(\d{2})/(\d{2})/(\d{4})")
_OAB_UF_NUM = re.compile(r"^(?:OAB)?([A-Z]{2})(\d{1,7}[A-Z]?)$")
_OAB_NUM_UF = re.compile(r"^(?:OAB)?(\d{1,7}[A-Z]?)([A-Z]{2})$")
_TRIBUNAL = re.compile(r"^[A-Z0-9]{2,10}$")
_POR = ("cpf", "cnpj", "oab", "nome", "lista")


def _texto(valor):
    return " ".join(str(valor if valor is not None else "").split())


def _numero(d):
    for campo in ("numero", "cnj", "numero_processo"):
        m = _CNJ.match(_texto(d.get(campo)))
        if m:
            return "{}-{}.{}.{}.{}.{}".format(*m.groups())
    return None


def reconhece(item):
    try:
        d = json.loads(item)
    except ValueError:
        return False
    return isinstance(d, dict) and _numero(d) is not None


def _data(valor):
    valor = _texto(valor)
    if m := _DATA_ISO.match(valor):
        return m.group(1)
    if m := _DATA_BR.match(valor):
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return None


def _oab(valor):
    texto = re.sub(r"[\s/.:-]", "", _texto(valor).upper())
    if m := _OAB_UF_NUM.match(texto):
        return f"{m.group(1)}{m.group(2)}"
    if m := _OAB_NUM_UF.match(texto):
        return f"{m.group(2)}{m.group(1)}"
    return None


def _documento(valor):
    digitos = re.sub(r"\D", "", str(valor or ""))
    if len(digitos) == 11:
        return digitos, "cpf"
    if len(digitos) == 14:
        return digitos, "cnpj"
    return None, None


def _advogados(lista):
    saida = []
    for a in lista if isinstance(lista, list) else []:
        a = a if isinstance(a, dict) else {"nome": a}
        nome = _texto(a.get("nome"))
        if len(nome) >= 2:
            saida.append({"nome": nome, "oab": _oab(a.get("oab"))})
    return saida


def _parte(p, polo):
    p = p if isinstance(p, dict) else {"nome": p}
    nome = _texto(p.get("nome"))
    if len(nome) < 2:
        return None
    documento, tipo = _documento(p.get("documento"))
    parte = {"polo": polo, "nome": nome, "documento": documento, "tipo_documento": tipo}
    if papel := _texto(p.get("papel")):
        parte["papel"] = papel
    if advogados := _advogados(p.get("advogados")):
        parte["advogados"] = advogados
    return parte


def _partes(d):
    partes = []
    for p in d.get("partes") if isinstance(d.get("partes"), list) else []:
        polo = _texto(p.get("polo") if isinstance(p, dict) else "").lower()
        if parte := _parte(p, polo if polo in ("ativo", "passivo") else "outros"):
            partes.append(parte)
    for polo in ("ativo", "passivo", "outros"):
        lista = d.get(f"polo_{polo}")
        for p in lista if isinstance(lista, list) else [lista] if lista else []:
            if parte := _parte(p, polo):
                partes.append(parte)
    return partes


def _buscas(valor):
    itens = valor if isinstance(valor, list) else [valor] if valor else []
    saida = {}
    for b in itens:
        if isinstance(b, str):
            por, _, alvo = b.partition(":")
            b = {"por": por, "valor": alvo}
        if not isinstance(b, dict):
            continue
        por = _texto(b.get("por")).lower()
        alvo = _texto(b.get("valor"))
        if por not in _POR or not alvo:
            continue
        if por == "oab":
            alvo = _oab(alvo) or alvo.upper()
        elif por in ("cpf", "cnpj"):
            alvo = re.sub(r"\D", "", alvo) or alvo
        alvo = alvo[:120]
        saida[f"{por}:{alvo}"] = {"id": f"{por}:{alvo}", "por": por, "valor": alvo}
    return sorted(saida.values(), key=lambda b: b["id"])


def _origens(d, buscas):
    itens = d.get("origens") if isinstance(d.get("origens"), list) else []
    if fonte := _texto(d.get("fonte")):
        itens = [*itens, *({"fonte": fonte, "pesquisa": b["id"]} for b in buscas or [{"id": None}])]
    saida = {}
    for o in itens:
        fonte = _texto(o.get("fonte") if isinstance(o, dict) else o)[:200]
        if len(fonte) < 2:
            continue
        pesquisa = _texto(o.get("pesquisa") if isinstance(o, dict) else "")[:130] or None
        chave = f"{fonte.casefold()}|{pesquisa or ''}"[:330]
        saida.setdefault(chave, {"id": chave, "fonte": fonte, "pesquisa": pesquisa})
    return [saida[k] for k in sorted(saida)]


def extrai(item):
    d = json.loads(item)
    numero = _numero(d) if isinstance(d, dict) else None
    if numero is None:
        raise ValueError("esperava o número CNJ em numero, cnj ou numero_processo")
    saida = {"numero": numero}
    tribunal = _texto(d.get("tribunal")).upper()
    if _TRIBUNAL.match(tribunal):
        saida["tribunal"] = tribunal
    if len(classe := _texto(d.get("classe"))) >= 2:
        saida["classe"] = classe
    if data := _data(d.get("data_distribuicao")):
        saida["data_distribuicao"] = data
    if isinstance(d.get("segredo_justica"), bool):
        saida["segredo_justica"] = d["segredo_justica"]
    if partes := _partes(d):
        saida["partes"] = partes
    if buscas := _buscas(d.get("busca") or d.get("buscas")):
        saida["buscas"] = buscas
    if origens := _origens(d, buscas):
        saida["origens"] = origens
    return saida
