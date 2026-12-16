"""Publicações vindas de uma consulta por processo no DJEN (JSON).

Formato inspirado na resposta pública do Comunica/DJEN (``items`` com ``siglaTribunal``,
``numeroprocessocommascara``, ``destinatarioadvogados``...). Ajuste com amostras reais.
"""

import json
import re

TIPO = "publicacao"
VERSAO = 1
FORMATOS = ("json",)
MOTORES = ("djen",)


def _itens(item):
    dados = json.loads(item)
    if isinstance(dados, dict):
        dados = dados.get("items")
    return dados if isinstance(dados, list) else None


def reconhece(item):
    try:
        itens = _itens(item)
    except ValueError:
        return False
    return bool(itens) and all(
        isinstance(i, dict) and "siglaTribunal" in i and "numeroprocessocommascara" in i
        for i in itens
    )


def _texto(valor):
    # O DJEN entrega o texto com HTML simples; para o registro limpo, só o texto.
    sem_tags = re.sub(r"<[^>]+>", " ", valor or "")
    return " ".join(sem_tags.split())


def _oab(adv):
    numero, uf = adv.get("numero_oab"), adv.get("uf_oab")
    return f"{uf}{numero}".upper() if numero and uf else None


def extrai(item):
    itens = _itens(item)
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
        publicacoes.append(
            {
                "id": str(i["id"]),
                "data_disponibilizacao": i["data_disponibilizacao"],
                "tribunal": i["siglaTribunal"],
                "orgao": i.get("nomeOrgao"),
                "tipo_comunicacao": i.get("tipoComunicacao"),
                "tipo_documento": i.get("tipoDocumento"),
                "classe": i.get("nomeClasse"),
                "texto": _texto(i.get("texto")),
                "destinatarios": [d["nome"] for d in i.get("destinatarios") or []],
                "advogados": advogados,
                "link": i.get("link"),
            }
        )
    return {"numero_processo": numeros.pop(), "publicacoes": publicacoes}
