"""Publicações vindas de uma consulta por processo no DJEN (JSON).

Formato inspirado na resposta pública do Comunica/DJEN (``items`` com ``siglaTribunal``,
``numeroprocessocommascara``, ``destinatarioadvogados``...). Ajuste com amostras reais.

v2 (schema publicacao.v2): ``id`` vem do texto normalizado (a mesma publicação capturada por
caminhos diferentes vira um item só); o id do DJEN vai para ``id_origem``.
v3: aceita também um item avulso (o objeto de uma comunicação, fora de ``items``); advogados
em ordem de nome (a mesma publicação por outro caminho não vira versão nova).
"""

import hashlib
import json
import re

TIPO = "publicacao"
VERSAO = 5
FORMATOS = ("json",)
MOTORES = ("djen",)


_TAGS = re.compile(r"<[^<>]+>")
_OAB = re.compile(r"[A-Z]{2}[0-9]{1,7}[A-Z]?")


def _itens(dados):
    if isinstance(dados, dict):
        dados = dados.get("items") if "items" in dados else [dados]
    return dados if isinstance(dados, list) else None


def _vazia(d):
    return (
        isinstance(d, dict)
        and d.get("status") == "success"
        and type(d.get("count")) is int
        and d["count"] == 0
        and d.get("items") == []
    )


def reconhece(item):
    try:
        dados = json.loads(item)
        if _vazia(dados):
            return True
        itens = _itens(dados)
    except ValueError:
        return False
    return bool(itens) and all(
        isinstance(i, dict) and "siglaTribunal" in i and "numeroprocessocommascara" in i
        for i in itens
    )


def _texto(valor):
    # O DJEN entrega o texto com HTML simples; para o registro limpo, só o texto.
    sem_tags = _TAGS.sub(" ", valor or "")
    return " ".join(sem_tags.split())


def _oab(adv):
    numero, uf = adv.get("numero_oab"), adv.get("uf_oab")
    if not numero or not uf:
        return None
    texto = str(uf).strip().upper() + re.sub(r"[.\s-]", "", str(numero).upper())
    return texto if _OAB.fullmatch(texto) else None


def extrai(item):
    dados = json.loads(item)
    if _vazia(dados):
        return {"sem_efeito": True}
    itens = _itens(dados)
    numeros = {i["numeroprocessocommascara"] for i in itens}
    if len(numeros) != 1:
        raise ValueError(f"esperava um processo, vieram {len(numeros)}")
    publicacoes = []
    for i in sorted(itens, key=lambda x: (x.get("data_disponibilizacao") or "", str(x["id"]))):
        advogados = [
            {"nome": a["advogado"]["nome"], "oab": _oab(a["advogado"])}
            for a in i.get("destinatarioadvogados") or []
            if a.get("advogado")
        ]
        texto = _texto(i.get("texto"))
        publicacoes.append(
            {
                "id": "t" + hashlib.sha256(texto.casefold().encode("utf-8")).hexdigest()[:16],
                "id_origem": str(i["id"]),
                "data_disponibilizacao": i["data_disponibilizacao"],
                "tribunal": i["siglaTribunal"],
                "orgao": i.get("nomeOrgao"),
                "tipo_comunicacao": i.get("tipoComunicacao"),
                "tipo_documento": i.get("tipoDocumento"),
                "classe": i.get("nomeClasse"),
                "texto": texto,
                "destinatarios": [d["nome"] for d in i.get("destinatarios") or []],
                "advogados": sorted(advogados, key=lambda a: a["nome"]),
                "link": i.get("link"),
            }
        )
    return {"numero_processo": numeros.pop(), "publicacoes": publicacoes}
