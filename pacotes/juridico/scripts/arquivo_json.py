"""Referência a um arquivo guardado fora da API: cópia integral, documento ou dados (JSON, D-36).

Formas: ``{"escopo": "integral", "local": "s3://autos/1000.pdf", "sha256": "...",
"paginas": 312, "texto": "..."}``, uma lista delas ou ``{"numero_processo", "arquivos": [...]}``.
Para um documento: ``{"escopo": "documento", "documento": "<id do documento>", ...}``.

O ``id`` do item é ``integral`` ou ``doc:<documento>``: a esteira preserva o histórico de
referências anteriores. ``local`` aceita ``s3://``, ``file://``, ``smb://`` e
``http(s)://``; em link http(s) os parâmetros de sessão e de assinatura temporária são
removidos (expiram e são credencial): prefira o caminho no armazenamento. O texto extraído é
opcional e cortado em 1 milhão de caracteres (umas 400 páginas; 200 mil até a v4).

(v2, D-61) ``sha256`` é opcional (link de quem baixou sem calcular o hash); ``url`` vale como
``local``. Documento baixado sem id conhecido vem com ``nome`` (``doc:<nome normalizado>``).
Escopo ``dados``: o pacote com os dados completos do processo (JSON, ZIP, pasta) que você
montou fora; id ``dados``, ou ``dados:<nome>`` quando houver mais de um.

(v4, D-151) ``local`` é opcional quando vem o ``texto``: documento lido que não tem endereço.

(v5, D-160) O texto da cópia integral cabe inteiro na maioria dos processos.
"""

import json
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TIPO = "arquivo"
VERSAO = 5
FORMATOS = ("json",)

TEXTO_MAX = 1_000_000
_ESQUEMAS = ("s3", "file", "smb", "http", "https")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_SESSAO = re.compile(
    r"^(jsessionid|sessionid|session|sid|token|access_token|auth|key|apikey|signature|sig"
    r"|expires|x-amz-.*|x-goog-.*|cid|conversationid)$",
    re.I,
)


def _endereco(i):
    return i.get("local") or i.get("uri") or i.get("url")


def _itens(d):
    numero = None
    if isinstance(d, dict) and isinstance(d.get("arquivos"), list):
        numero, d = d.get("numero_processo"), d["arquivos"]
    itens = d if isinstance(d, list) else [d]
    ok = itens and all(
        isinstance(i, dict)
        and i.get("escopo")
        and (_endereco(i) or str(i.get("texto") or "").strip())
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


def _local(valor):
    local = _texto(valor)
    p = urlsplit(local)
    if p.scheme.lower() not in _ESQUEMAS:
        raise ValueError(f"local com esquema não aceito: {p.scheme or local!r}")
    if p.scheme.lower() not in ("http", "https"):
        return local[:2000]
    caminho = re.sub(r";jsessionid=[^/?#]*", "", p.path, flags=re.I)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _SESSAO.match(k)]
    return urlunsplit((p.scheme.lower(), p.netloc, caminho, urlencode(query), ""))[:2000]


def _inteiro(valor):
    try:
        n = int(valor)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _slug(texto):
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9._:-]", "_", sem_acento)


def extrai(item):
    numero, itens = _itens(json.loads(item))
    if itens is None:
        raise ValueError("esperava escopo e local (ou url) ou texto")
    saida = []
    for i in itens:
        escopo = _texto(i["escopo"]).lower()
        if escopo not in ("integral", "documento", "dados"):
            raise ValueError(f"escopo inválido: {escopo!r} (integral, documento ou dados)")
        documento = _texto(i.get("documento"))[:120] or None
        nome = _texto(i.get("nome"))[:300] or None
        if escopo == "documento" and not (documento or nome):
            raise ValueError("escopo documento precisa do id do documento ou do nome")
        sha = _texto(i.get("sha256")).lower() or None
        if sha is not None and not _SHA.match(sha):
            raise ValueError("sha256 deve ter 64 caracteres hexadecimais")
        if escopo == "integral":
            ident = "integral"
        elif escopo == "dados":
            ident = "dados:" + _slug(nome.lower()) if nome else "dados"
        else:
            ident = "doc:" + _slug(documento or nome.lower())
        arquivo = {
            "id": ident[:160],
            "escopo": escopo,
        }
        if endereco := _endereco(i):
            arquivo["local"] = _local(endereco)
        if "indice" in i:
            arquivo["indice"] = i["indice"]
        if sha:
            arquivo["sha256"] = sha
        if documento:
            arquivo["documento"] = documento
        if nome:
            arquivo["nome"] = nome
        for campo in ("tamanho", "paginas", "documentos"):
            if (n := _inteiro(i.get(campo))) is not None:
                arquivo[campo] = n
        for campo, limite in (("mime", 100), ("gerado_em", 40), ("origem", 100)):
            if valor := _texto(i.get(campo))[:limite]:
                arquivo[campo] = valor
        if texto := str(i.get("texto") or "").strip():
            arquivo |= {"texto": texto[:TEXTO_MAX], "tem_texto": True, "caracteres": len(texto)}
        saida.append(arquivo)
    resultado = {"arquivos": sorted(saida, key=lambda a: a["id"])}
    if numero:
        resultado = {"numero_processo": _texto(numero), **resultado}
    return resultado
