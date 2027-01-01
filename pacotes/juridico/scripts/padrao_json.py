"""Formato padrão para quem já tem o dado estruturado e quer mandá-lo sem um parser próprio (D-361).

Forma: ``{"formato": "padrao/1", "numero": "<cnj>", ...}`` com a capa (``classe``, ``partes``...),
``andamentos``, ``publicacoes`` e ``documentos``, tudo opcional. A receita ``formato-padrao`` traz
os campos. Cada bloco vira o fragmento do seu tipo, na fonte de quem mandou.

O id do andamento e o da publicação são os mesmos das outras capturas: o que outra fonte já trouxe
não entra duas vezes. Endereço de documento perde o parâmetro de sessão, que expira e é credencial.
"""

import hashlib
import html
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TIPO = "captura"
VERSAO = 1
FORMATOS = ("json",)
MOTORES = ("padrao",)

FORMATO = "padrao/1"
_CNJ = re.compile(r"^(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})$")
_BLOCOS = re.compile(r"<(style|script|head|title)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_TAGS = re.compile(r"<[^<>]+>")
_SESSAO = re.compile(
    r"^(jsessionid|sessionid|session|sid|token|access_token|auth|key|apikey|signature|sig"
    r"|expires|x-amz-.*|x-goog-.*|cid|conversationid)$",
    re.I,
)
_LIMITE = 50_000  # caracteres do texto limpo; o bruto guarda a íntegra
_MARCA = " [... TRECHO TRUNCADO: {} caracteres no meio; íntegra na captura original ...] "
_DIRETOS = (
    "tribunal",
    "classe",
    "orgao_julgador",
    "comarca",
    "grau",
    "data_distribuicao",
    "valor_causa",
    "classe_codigo",
    "segredo_justica",
    "justica_gratuita",
    "magistrado",
    "assuntos",
)


def _carga(item):
    d = json.loads(item)
    return d if isinstance(d, dict) and d.get("formato") == FORMATO else None


def reconhece(item):
    try:
        return _carga(item) is not None
    except ValueError:
        return False


def _texto(valor):
    return " ".join(str(valor if valor is not None else "").split())


def _sem_html(valor):
    return _texto(html.unescape(_TAGS.sub(" ", _BLOCOS.sub(" ", str(valor or "")))))


def _hash(prefixo, *partes):
    return prefixo + hashlib.sha256("|".join(partes).encode("utf-8")).hexdigest()[:16]


def _recortado(texto):
    if len(texto) <= _LIMITE:
        return texto
    metade = (_LIMITE - len(_MARCA) - 12) // 2
    return texto[:metade] + _MARCA.format(len(texto) - 2 * metade) + texto[-metade:]


def _link(url):
    partes = urlsplit(_texto(url))
    if partes.scheme.lower() not in ("http", "https"):
        return None
    caminho = re.sub(r";jsessionid=[^/?#]*", "", partes.path, flags=re.I)
    query = [(k, v) for k, v in parse_qsl(partes.query, keep_blank_values=True)]
    query = [(k, v) for k, v in query if not _SESSAO.match(k)]
    return urlunsplit((partes.scheme, partes.netloc, caminho, urlencode(query), ""))[:2000]


def _preenchidos(d):
    return {k: v for k, v in d.items() if v is not None and v != "" and v != []}


def _parte(p):
    parte = {"polo": _texto(p.get("polo")).lower(), "nome": _texto(p.get("nome"))}
    if papel := _texto(p.get("papel")):
        parte["papel"] = papel
    documento = re.sub(r"\W", "", _texto(p.get("documento")))
    if documento:
        parte["documento"] = documento
        parte["tipo_documento"] = {11: "cpf", 14: "cnpj"}.get(len(documento))
    advogados = []
    for a in p.get("advogados") or []:
        oab = re.sub(r"\W", "", _texto(a.get("oab"))).upper()
        advogados.append(_preenchidos({"nome": _texto(a.get("nome")), "oab": oab}))
    if advogados:
        parte["advogados"] = advogados
    return parte


def _capa(numero, d):
    capa = _preenchidos({k: d.get(k) for k in _DIRETOS})
    if partes := [_parte(p) for p in d.get("partes") or []]:
        capa["partes"] = partes
    if not capa:
        return None
    if quando := _texto(d.get("consultado_em")):
        capa["consultado_em"] = quando
    return {"numero": numero, **capa}


def _movimentos(numero, andamentos):
    vistos, saida = {}, []
    for a in andamentos or []:
        data, descricao = _texto(a.get("data")), _texto(a.get("descricao"))
        base = (data, descricao.casefold())
        vistos[base] = vistos.get(base, 0) + 1
        mov = {"id": _hash("m", *base, str(vistos[base])), "data_hora": data}
        mov["descricao"] = descricao
        mov |= _preenchidos({"grau": a.get("grau"), "magistrado": a.get("magistrado")})
        saida.append(mov)
    saida.sort(key=lambda m: (m["data_hora"], m["id"]))
    return {"numero_processo": numero, "movimentos": saida} if saida else None


def _publicacoes(numero, publicacoes):
    unicas = {}
    for p in publicacoes or []:
        texto, data = _sem_html(p.get("texto")), _texto(p.get("data"))
        pid = _hash("t", data, texto.casefold())
        unicas[pid] = {
            "id": pid,
            "data_disponibilizacao": data,
            "texto": _recortado(texto),
            **_preenchidos(
                {
                    "id_origem": _texto(p.get("id")),
                    "orgao": _texto(p.get("orgao")),
                    "tipo_comunicacao": _texto(p.get("tipo")),
                    "link": _link(p.get("link")),
                }
            ),
        }
    lista = sorted(unicas.values(), key=lambda p: (p["data_disponibilizacao"], p["id"]))
    return {"numero_processo": numero, "publicacoes": lista} if lista else None


def _documentos(numero, documentos):
    unicos = {}
    for x in documentos or []:
        nome, tipo, data = (_texto(x.get(k)) for k in ("nome", "tipo", "data"))
        # Sem id da origem, o nome e a data dizem que é o mesmo documento.
        codigo = _texto(x.get("id")) or _hash("d", data, nome.casefold())
        unicos[codigo] = {"id": codigo, "nome": nome, "tipo": tipo or nome}
        if data:
            unicos[codigo]["data_juntada"] = data
        if link := _link(x.get("link")):
            unicos[codigo]["links"] = {"arquivo": link}
    lista = sorted(unicos.values(), key=lambda x: (x.get("data_juntada") or "", x["id"]))
    return {"numero_processo": numero, "documentos": lista} if lista else None


def extrai(item):
    d = _carga(item)
    if d is None:
        raise ValueError(f"esperava formato {FORMATO}")
    m = _CNJ.match(_texto(d.get("numero")))
    if not m:
        raise ValueError("numero: diga o CNJ do processo")
    numero = "{}-{}.{}.{}.{}.{}".format(*m.groups())
    fragmentos = [
        {"tipo": tipo, "dados": dados}
        for tipo, dados in (
            ("capa", _capa(numero, d)),
            ("movimentacao", _movimentos(numero, d.get("andamentos"))),
            ("publicacao", _publicacoes(numero, d.get("publicacoes"))),
            ("documentos", _documentos(numero, d.get("documentos"))),
        )
        if dados
    ]
    if not fragmentos:
        raise ValueError("só veio o número: mande capa, andamentos, publicacoes ou documentos")
    return {"fragmentos": fragmentos}
