"""Endereço do processo num sistema, enviado pelo robô depois do login (JSON).

Formas: ``{"sistema": "pje-tjrn-1g", "id_interno": "123", "url": "...", "grau": "G1",
"extras": {"id_orgao": "9"}}``, uma lista delas ou ``{"numero_processo", "acessos": [...]}``.

O ``id`` do item é ``sistema@grau`` (ou só ``sistema``): o mesmo sistema reenviado atualiza o
item em vez de duplicar. Parâmetro de sessão no link (``jsessionid``, ``token``, assinatura de
URL temporária...) é removido: expira e é credencial; o que fica é o caminho estável.
"""

import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TIPO = "acesso"
VERSAO = 1
FORMATOS = ("json",)

_SISTEMA = re.compile(r"^[a-z0-9._-]{1,60}$")
_CHAVE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_SESSAO = re.compile(
    r"^(jsessionid|sessionid|session|sid|token|access_token|auth|key|apikey|signature|sig"
    r"|expires|x-amz-.*|x-goog-.*|cid|conversationid)$",
    re.I,
)


def _itens(d):
    numero = None
    if isinstance(d, dict) and isinstance(d.get("acessos"), list):
        numero, d = d.get("numero_processo"), d["acessos"]
    itens = d if isinstance(d, list) else [d]
    ok = itens and all(
        isinstance(i, dict) and i.get("sistema") and (i.get("id_interno") or i.get("url"))
        for i in itens
    )
    return (numero, itens) if ok else (None, None)


def reconhece(item):
    try:
        return _itens(json.loads(item))[1] is not None
    except ValueError:
        return False


def _texto(valor):
    return " ".join(str(valor if valor is not None else "").split())


def _link(url):
    url = _texto(url)
    if not url:
        return None
    p = urlsplit(url)
    if p.scheme and p.scheme.lower() not in ("http", "https"):
        raise ValueError(f"link com esquema não aceito: {p.scheme}")
    caminho = re.sub(r";jsessionid=[^/?#]*", "", p.path, flags=re.I)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _SESSAO.match(k)]
    return urlunsplit((p.scheme, p.netloc, caminho, urlencode(query), ""))[:2000]


def extrai(item):
    numero, itens = _itens(json.loads(item))
    if itens is None:
        raise ValueError("esperava sistema e id_interno ou url")
    saida = {}
    for i in itens:
        sistema = _texto(i["sistema"]).lower()
        if not _SISTEMA.match(sistema):
            raise ValueError(f"sistema inválido: {sistema!r} (use [a-z0-9._-])")
        grau = _texto(i.get("grau")).upper() or None
        valido = grau and re.fullmatch(r"[A-Z0-9]{1,10}", grau)
        ident = f"{sistema}@{grau.lower()}" if grau and valido else sistema
        acesso = {"id": ident, "sistema": sistema, "grau": grau}
        if interno := _texto(i.get("id_interno"))[:200]:
            acesso["id_interno"] = interno
        if url := _link(i.get("url")):
            acesso["url"] = url
        extras = {
            str(k).lower(): _texto(v)[:500]
            for k, v in (i.get("extras") or {}).items()
            if _CHAVE.match(str(k).lower()) and _texto(v)
        }
        if extras:
            acesso["extras"] = dict(sorted(extras.items()))
        saida[ident] = acesso
    resultado = {"acessos": sorted(saida.values(), key=lambda a: a["id"])}
    if numero:
        resultado = {"numero_processo": _texto(numero), **resultado}
    return resultado
