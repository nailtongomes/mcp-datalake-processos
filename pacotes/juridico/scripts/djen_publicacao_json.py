"""Publicações vindas de uma consulta por processo no DJEN (JSON).

Formato inspirado na resposta pública do Comunica/DJEN (``items`` com ``siglaTribunal``,
``numeroprocessocommascara``, ``destinatarioadvogados``...). Ajuste com amostras reais.

v2 (schema publicacao.v2): ``id`` vem do texto normalizado (a mesma publicação capturada por
caminhos diferentes vira um item só); o id do DJEN vai para ``id_origem``.
v3: aceita também um item avulso (o objeto de uma comunicação, fora de ``items``); advogados
em ordem de nome (a mesma publicação por outro caminho não vira versão nova).
v7 (schema publicacao.v3): ``id`` vem da data e do texto (o mesmo texto em dias diferentes são
duas publicações; no mesmo dia, uma só); sai o conteúdo de ``<style>`` e ``<script>``; texto
acima de 50 mil caracteres perde o miolo, com marca; ``partes`` traz o polo dos destinatários.
v9: item com menos de 10 caracteres de texto (o DJEN às vezes devolve só ``h``) sai, em vez de
derrubar o lote; advogado listado também em ``destinatarios`` não vira parte.
v10 (schema publicacao.v4): publicação cancelada pelo diário leva ``cancelada``; o
id do DJEN é opcional.
"""

import hashlib
import html
import json
import re
import unicodedata

TIPO = "publicacao"
VERSAO = 10
FORMATOS = ("json",)
MOTORES = ("djen",)


_BLOCOS = re.compile(r"<(style|script|head|title)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_TAGS = re.compile(r"<[^<>]+>")
_POLOS = {"A": "ativo", "P": "passivo"}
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
    sem_tags = _TAGS.sub(" ", _BLOCOS.sub(" ", valor or ""))
    return " ".join(html.unescape(sem_tags).split())


_LIMITE = 50_000  # caracteres do texto limpo; o bruto guarda a íntegra
_MARCA = " [... TRECHO TRUNCADO: {} caracteres no meio; íntegra na captura original ...] "


def _recortado(texto):
    """Começo e fim de um texto enorme: o dispositivo fica no fim, o cabeçalho no começo."""
    if len(texto) <= _LIMITE:
        return texto
    metade = (_LIMITE - len(_MARCA) - 12) // 2
    return texto[:metade] + _MARCA.format(len(texto) - 2 * metade) + texto[-metade:]


def _id(data, texto):
    base = f"{data}|{texto.casefold()}" if data else texto.casefold()
    return "t" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def _chave_nome(nome):
    """Nome sem acento, caixa e espaço repetido: o mesmo advogado sai escrito de dois jeitos."""
    solto = unicodedata.normalize("NFKD", str(nome or ""))
    return " ".join("".join(c for c in solto if not unicodedata.combining(c)).casefold().split())


def _nomes_de_advogado(itens):
    """Quem aparece como advogado em qualquer publicação do lote. O DJEN também os lista entre os
    destinatários, até com polo, e advogado não é parte."""
    return {
        _chave_nome(a["advogado"].get("nome"))
        for i in itens
        for a in i.get("destinatarioadvogados") or []
        if isinstance(a, dict) and isinstance(a.get("advogado"), dict)
    }


def _partes(destinatarios, advogados):
    vistas = {}
    for d in destinatarios:
        nome = " ".join(str(d.get("nome") or "").split())
        polo = _POLOS.get(str(d.get("polo") or "").strip().upper(), "outros")
        if len(nome) >= 2 and _chave_nome(nome) not in advogados:
            vistas.setdefault(nome.casefold(), {"nome": nome, "polo": polo})
    return list(vistas.values())


def _oab(adv):
    numero, uf = adv.get("numero_oab"), adv.get("uf_oab")
    if not numero or not uf:
        return None
    texto = str(uf).strip().upper() + re.sub(r"[.\s-]", "", str(numero).upper())
    return texto if _OAB.fullmatch(texto) else None


def _cancelada(i):
    """O diário tirou a publicação do ar. Só aparece quando é verdade: o que a leu antes do
    cancelamento não o desfaz ao chegar de novo."""
    dia = str(i.get("data_cancelamento") or "")[:10]
    motivo = " ".join(str(i.get("motivo_cancelamento") or "").split())[:500]
    if i.get("ativo") is not False and not dia and not motivo:
        return {}
    em = dia if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dia) else None
    return {"cancelada": {"em": em, "motivo": motivo or None}}


def extrai(item):
    dados = json.loads(item)
    if _vazia(dados):
        return {"sem_efeito": True}
    itens = _itens(dados)
    numeros = {i["numeroprocessocommascara"] for i in itens}
    if len(numeros) != 1:
        raise ValueError(f"esperava um processo, vieram {len(numeros)}")
    publicacoes = []
    nomes_adv = _nomes_de_advogado(itens)
    for i in sorted(itens, key=lambda x: (x.get("data_disponibilizacao") or "", str(x.get("id")))):
        advogados = [
            {"nome": a["advogado"]["nome"], "oab": _oab(a["advogado"])}
            for a in i.get("destinatarioadvogados") or []
            if a.get("advogado")
        ]
        texto = _texto(i.get("texto"))
        if len(texto) < 10:
            continue
        publicacoes.append(
            {
                "id": _id(i["data_disponibilizacao"], texto),
                "id_origem": str(i["id"]) if i.get("id") is not None else None,
                "data_disponibilizacao": i["data_disponibilizacao"],
                "tribunal": i["siglaTribunal"],
                "orgao": i.get("nomeOrgao"),
                "tipo_comunicacao": i.get("tipoComunicacao"),
                "tipo_documento": i.get("tipoDocumento"),
                "classe": i.get("nomeClasse"),
                "texto": _recortado(texto),
                "destinatarios": [d["nome"] for d in i.get("destinatarios") or []],
                "partes": _partes(i.get("destinatarios") or [], nomes_adv),
                "advogados": sorted(advogados, key=lambda a: a["nome"]),
                "link": i.get("link"),
                **_cancelada(i),
            }
        )
    if not publicacoes:
        return {"sem_efeito": True}
    return {"numero_processo": numeros.pop(), "publicacoes": publicacoes}
