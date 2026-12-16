"""Capturas em JSON do fluxo JusBR + DJEN + autos (n8n), inteiras ou em pedaços.

Formas reconhecidas (todas viram fragmentos, D-18):

- consolidado: ``{"numero_processo", "dados_processo"?, "publicacoes"?, "peticao_inicial"?}``
  -> capa e movimentação (fonte ``jusbr``), publicações (``djen``), petição inicial (``autos``);
- processo solto: o próprio ``dados_processo`` (tem ``partes`` e ``movimentos``) -> capa e
  movimentação (``jusbr``);
- publicações soltas: uma publicação ou uma lista delas (``texto`` + campos do DJEN) ->
  publicações (``djen``).

Sujeira conhecida e tratada: campos vazios (``""``), comarca ``JurisdicaoLocal#0001``,
documento ``"CPF 00000000191"``, publicações repetidas, andamentos repetidos no mesmo segundo,
petição truncada pelo pipeline (``[TRUNCADO PELO PIPELINE...]``).
"""

import hashlib
import json
import re

TIPO = "captura"
VERSAO = 1
FORMATOS = ("json",)
MOTORES = ("jusbr", "n8n")

_SECOES = ("dados_processo", "publicacoes", "peticao_inicial")
_CAMPOS_PUB = {
    "data_disponibilizacao",
    "tipo_comunicacao",
    "tipo_documento",
    "nome_classe",
    "nome_orgao",
    "texto",
    "numero_processo",
    "tribunal",
}
_POLOS = {"ATIVO": "ativo", "PASSIVO": "passivo"}
_DOC = re.compile(r"^\s*(CPF|CNPJ)?\s*([\d./-]+)\s*$", re.I)
_DATA = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_DATA_BR = re.compile(r"^(\d{2})/(\d{2})/(\d{4})")
_VALOR = re.compile(r"R\$\s*([\d.]{1,15},\d{2})")
_CAUSA = re.compile(r"valor\s+da\s+causa|d[aá]-se\s+[aà]\s+causa|atribui-se\s+[aà]\s+causa", re.I)
_OAB = re.compile(r"OAB\s*[/-]?\s*([A-Z]{2})\s*[-–]?\s*(\d[\d.]{2,9}\d)")
_TRUNCADO = "[TRUNCADO PELO PIPELINE"


def _eh_publicacao(x):
    return (
        isinstance(x, dict)
        and "texto" in x
        and "data_disponibilizacao" in x
        and set(x) <= _CAMPOS_PUB
    )


def _forma(d):
    if isinstance(d, dict) and "numero_processo" in d and any(k in d for k in _SECOES):
        return "consolidado"
    if isinstance(d, dict) and "partes" in d and "movimentos" in d and "numero_processo" in d:
        return "processo"
    if isinstance(d, list) and d and all(_eh_publicacao(x) for x in d):
        return "publicacoes"
    if _eh_publicacao(d):
        return "publicacoes"
    return None


def reconhece(item):
    try:
        return _forma(json.loads(item)) is not None
    except ValueError:
        return False


def _texto(valor):
    return " ".join(str(valor or "").split())


def _ou_nada(valor):
    valor = _texto(valor)
    return valor or None


def _hash(prefixo, *partes):
    base = "|".join(partes)
    return prefixo + hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def _data(valor):
    valor = _texto(valor)
    if m := _DATA.match(valor):
        return m.group(1)
    if m := _DATA_BR.match(valor):
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return None


def _parte(p):
    documento, tipo_doc = None, None
    if m := _DOC.match(str(p.get("documento") or "")):
        documento = re.sub(r"\D", "", m.group(2)) or None
        if documento:
            tipo_doc = (m.group(1) or ("CPF" if len(documento) == 11 else "CNPJ")).lower()
    return {
        "polo": _POLOS.get(str(p.get("polo") or "").upper(), "outros"),
        "nome": _texto(p.get("nome")),
        "papel": _ou_nada(p.get("papel")),
        "documento": documento,
        "tipo_documento": tipo_doc if tipo_doc in ("cpf", "cnpj") else None,
        "advogados": [],
    }


def _capa(dp):
    comarca = _ou_nada(dp.get("comarca"))
    if comarca and "#" in comarca:  # "JurisdicaoLocal#0001": código interno, não é comarca
        comarca = None
    valor = dp.get("valor_acao")
    assunto = _ou_nada(dp.get("assunto"))
    return {
        "numero": dp["numero_processo"],
        "tribunal": _ou_nada(dp.get("tribunal")),
        "classe": _texto(dp.get("classe") or dp.get("classe_cnj_bruta")),
        "assuntos": [assunto] if assunto else [],
        "orgao_julgador": _texto(dp.get("orgao_julgador")),
        "comarca": comarca,
        "grau": _ou_nada(dp.get("grau")),
        "data_distribuicao": _data(dp.get("data_ajuizamento")),
        "valor_causa": float(valor) if isinstance(valor, int | float) else None,
        "partes": sorted(
            (_parte(p) for p in dp.get("partes") or [] if _texto(p.get("nome"))),
            key=lambda p: (p["polo"], p["nome"]),
        ),
    }


def _movimentos(numero, movimentos):
    vistos = {}
    saida = []
    for m in movimentos or []:
        data_hora, descricao = _texto(m.get("dataHora")), _texto(m.get("descricao"))
        if not data_hora or not descricao:
            continue
        base = (data_hora, descricao.casefold())
        vistos[base] = vistos.get(base, 0) + 1
        saida.append(
            {
                "id": _hash("m", *base, str(vistos[base])),
                "data_hora": data_hora,
                "descricao": descricao,
            }
        )
    saida.sort(key=lambda x: (x["data_hora"], x["id"]))
    return {"numero_processo": numero, "movimentos": saida} if saida else None


def _publicacoes(numero, itens, tribunal=None):
    unicas = {}
    for p in itens or []:
        texto = _texto(p.get("texto"))
        if len(texto) < 10:
            continue
        pid = _hash("t", texto.casefold())
        unicas.setdefault(
            pid,
            {
                "id": pid,
                "id_origem": None,
                "data_disponibilizacao": _data(p.get("data_disponibilizacao")),
                "tribunal": _ou_nada(p.get("tribunal")) or tribunal,
                "orgao": _ou_nada(p.get("nome_orgao")),
                "tipo_comunicacao": _ou_nada(p.get("tipo_comunicacao")),
                "tipo_documento": _ou_nada(p.get("tipo_documento")),
                "classe": _ou_nada(p.get("nome_classe")),
                "texto": texto,
            },
        )
    if not unicas:
        return None
    lista = sorted(unicas.values(), key=lambda x: (x["data_disponibilizacao"] or "", x["id"]))
    return {"numero_processo": numero, "publicacoes": lista}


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


def _peticao(numero, pi, meta):
    texto = str(pi.get("texto") or "").strip()
    if pi.get("status") not in (None, "ok") or len(texto) < 50:
        return None
    paginas = pi.get("paginas")
    originais = meta.get("pdf_chars_originais")
    return {
        "numero_processo": numero,
        "texto": texto,
        "paginas": paginas if isinstance(paginas, int) else None,
        "truncado": bool(meta.get("pdf_truncado")) or _TRUNCADO in texto,
        "caracteres_originais": originais if isinstance(originais, int) else None,
        "valor_causa": _valor_causa(texto),
        "oabs": _oabs(texto),
    }


def _fragmento(fonte, tipo, dados):
    return [{"fonte": fonte, "tipo": tipo, "dados": dados}] if dados else []


def extrai(item):
    d = json.loads(item)
    forma = _forma(d)
    fragmentos = []
    if forma == "consolidado":
        numero = d["numero_processo"]
        tribunal = _ou_nada(d.get("tribunal"))
        dp = d.get("dados_processo")
        if isinstance(dp, dict) and dp:
            dp = {"numero_processo": numero, **dp}
            fragmentos += _fragmento("jusbr", "capa", _capa(dp))
            fragmentos += _fragmento(
                "jusbr", "movimentacao", _movimentos(numero, dp.get("movimentos"))
            )
        fragmentos += _fragmento(
            "djen", "publicacao", _publicacoes(numero, d.get("publicacoes"), tribunal)
        )
        if isinstance(d.get("peticao_inicial"), dict):
            fragmentos += _fragmento(
                "autos",
                "peticao-inicial",
                _peticao(numero, d["peticao_inicial"], d.get("_meta") or {}),
            )
    elif forma == "processo":
        fragmentos += _fragmento("jusbr", "capa", _capa(d))
        fragmentos += _fragmento(
            "jusbr", "movimentacao", _movimentos(d["numero_processo"], d.get("movimentos"))
        )
    else:
        itens = d if isinstance(d, list) else [d]
        numeros = {i.get("numero_processo") for i in itens} - {None, ""}
        numero = numeros.pop() if len(numeros) == 1 else None
        fragmentos += _fragmento("djen", "publicacao", _publicacoes(numero, itens))
    if not fragmentos:
        raise ValueError("captura reconhecida, mas sem nenhum pedaço aproveitável")
    return {"fragmentos": fragmentos}
