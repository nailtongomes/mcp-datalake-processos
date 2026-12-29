"""Resposta crua da consulta por processo no DJEN (comunicaapi /api/v1/comunicacao), em JSON.

Envelope `{"status", "message", "count", "items": [...]}`. Desmembra em dois pedaços, ambos
da fonte `djen`:

- `publicacao`: mesmo contrato e mesmo `id` (data e texto) de `djen_publicacao_json` v7, para a
  mesma publicação vinda pelos dois caminhos continuar sendo um item só;
- `capa` (parcial): número, tribunal, classe e código, órgão julgador, comarca (quando o nome
  do órgão traz "Comarca de X") e as partes tiradas de `destinatarios` com o polo
  (A -> ativo, P -> passivo, outro -> outros).

Os advogados de `destinatarioadvogados` ficam nas publicações, com OAB: o DJEN não diz qual
parte cada advogado representa, então eles não são pendurados numa parte da capa.

`items: []` (processo sem publicação no DJEN) é reconhecido e não produz nada.

v2 (schema publicacao.v3): `id` com a data, `partes` com o polo, texto sem `<style>`/`<script>` e
sem o miolo acima de 50 mil caracteres, OAB com letra no fim, resposta vazia reconhecida; lista
ou comunicação solta ficam com `captura_jusbr_json`.
v3: advogado listado também em `destinatarios` não vira parte.
v4 (schema publicacao.v4): publicação cancelada pelo diário leva `cancelada`, e a capa não
sai dela.
"""

import hashlib
import html
import json
import re
import unicodedata

TIPO = "captura"
VERSAO = 4
FORMATOS = ("json",)
MOTORES = ("djen",)
PRIORIDADE = 1

_BLOCOS = re.compile(r"<(style|script|head|title)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_TAGS = re.compile(r"<[^<>]+>")
_LIMITE = 50_000  # caracteres do texto limpo; o bruto guarda a íntegra
_MARCA = " [... TRECHO TRUNCADO: {} caracteres no meio; íntegra na captura original ...] "
_OAB = re.compile(r"[A-Z]{2}[0-9]{1,7}[A-Z]?")
_POLOS = {"A": "ativo", "P": "passivo"}
_CNJ = re.compile(r"^\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}$")
_COMARCA = re.compile(r"comarca\s+d[eoa]s?\s+(.+?)\s*(?:-|/|,|$)", re.I)


def _texto(valor):
    return " ".join(str(valor or "").split())


def _limpo(valor):
    # O DJEN entrega o texto com HTML simples; para o registro limpo, só o texto.
    sem_tags = _TAGS.sub(" ", _BLOCOS.sub(" ", str(valor or "")))
    return " ".join(html.unescape(sem_tags).split())


def _recortado(texto):
    """Começo e fim de um texto enorme: o dispositivo fica no fim, o cabeçalho no começo."""
    if len(texto) <= _LIMITE:
        return texto
    metade = (_LIMITE - len(_MARCA) - 12) // 2
    return texto[:metade] + _MARCA.format(len(texto) - 2 * metade) + texto[-metade:]


def _carga(item):
    try:
        return json.loads(item)
    except ValueError:
        return None


def _eh_comunicacao(x):
    return (
        isinstance(x, dict)
        and "siglaTribunal" in x
        and ("numeroprocessocommascara" in x or "numero_processo" in x)
    )


def _vazio(d):
    """O DJEN diz que não há nada. ``count: 1`` sem itens é resposta estranha: vira pendência."""
    return (
        isinstance(d, dict)
        and d.get("status") == "success"
        and type(d.get("count")) is int
        and d["count"] == 0
        and d.get("items") == []
    )


def _itens(d):
    """Só a resposta da consulta. Comunicação solta é de ``captura_jusbr_json``: dela não se tira
    capa, porque não se sabe se é a mais nova."""
    itens = d.get("items") if isinstance(d, dict) else None
    if isinstance(itens, list) and itens and all(_eh_comunicacao(x) for x in itens):
        return itens
    return None


def reconhece(item):
    d = _carga(item)
    return _vazio(d) or _itens(d) is not None


def _cnj(i):
    m = _texto(i.get("numeroprocessocommascara"))
    if _CNJ.match(m):
        return m
    n = re.sub(r"\D", "", _texto(i.get("numero_processo")))
    if len(n) == 20:
        return f"{n[:7]}-{n[7:9]}.{n[9:13]}.{n[13]}.{n[14:16]}.{n[16:]}"
    return m or None


def _data(valor):
    v = _texto(valor)
    if re.match(r"^\d{4}-\d{2}-\d{2}", v):
        return v[:10]
    if m := re.match(r"^(\d{2})/(\d{2})/(\d{4})", v):
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return None


def _oab(adv):
    numero = re.sub(r"[.\s-]", "", _texto(adv.get("numero_oab")).upper())
    texto = _texto(adv.get("uf_oab")).upper() + numero
    return texto if _OAB.fullmatch(texto) else None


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


def _polo(destinatario):
    return _POLOS.get(_texto(destinatario.get("polo")).upper(), "outros")


def _publicacoes(numero, itens):
    unicas = {}
    nomes_adv = _nomes_de_advogado(itens)
    for i in sorted(
        itens, key=lambda x: (_data(x.get("data_disponibilizacao")) or "", str(x.get("id")))
    ):
        texto = _limpo(i.get("texto"))
        if len(texto) < 10:
            continue
        advogados = {}
        for a in i.get("destinatarioadvogados") or []:
            adv = a.get("advogado") if isinstance(a, dict) else None
            if isinstance(adv, dict) and len(_texto(adv.get("nome"))) >= 2:
                nome = _texto(adv.get("nome"))
                advogados[(nome, _oab(adv))] = {"nome": nome, "oab": _oab(adv)}
        destinatarios, partes = [], {}
        for dst in i.get("destinatarios") or []:
            nome = _texto(dst.get("nome")) if isinstance(dst, dict) else ""
            if nome and nome not in destinatarios:
                destinatarios.append(nome)
            if len(nome) >= 2 and _chave_nome(nome) not in nomes_adv:
                partes.setdefault(nome.casefold(), {"nome": nome, "polo": _polo(dst)})
        dia = _data(i.get("data_disponibilizacao")) or _data(i.get("datadisponibilizacao"))
        base = f"{dia}|{texto.casefold()}" if dia else texto.casefold()
        pid = "t" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]
        link = i.get("link")
        unicas[pid] = {
            "id": pid,
            "id_origem": str(i["id"]) if i.get("id") is not None else None,
            "data_disponibilizacao": dia,
            "tribunal": _texto(i.get("siglaTribunal")).upper() or None,
            "orgao": _texto(i.get("nomeOrgao")) or None,
            "tipo_comunicacao": _texto(i.get("tipoComunicacao")) or None,
            "tipo_documento": _texto(i.get("tipoDocumento")) or None,
            "classe": _texto(i.get("nomeClasse")) or None,
            "texto": _recortado(texto),
            "destinatarios": destinatarios,
            "partes": list(partes.values()),
            "advogados": sorted(advogados.values(), key=lambda a: a["nome"]),
            "link": link
            if isinstance(link, str) and link.startswith(("http://", "https://"))
            else None,
            **_cancelada(i),
        }
    pubs = sorted(unicas.values(), key=lambda p: (p["data_disponibilizacao"] or "", p["id"]))
    return {"numero_processo": numero, "publicacoes": pubs} if pubs else None


def _cancelada(i):
    """O diário tirou a publicação do ar. Só aparece quando é verdade: o que a leu antes do
    cancelamento não o desfaz ao chegar de novo."""
    dia = str(i.get("data_cancelamento") or "")[:10]
    motivo = " ".join(str(i.get("motivo_cancelamento") or "").split())[:500]
    if i.get("ativo") is not False and not dia and not motivo:
        return {}
    em = dia if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dia) else None
    return {"cancelada": {"em": em, "motivo": motivo or None}}


def _capa(numero, itens):
    itens = [i for i in itens if not _cancelada(i)]
    ordenados = sorted(
        itens,
        key=lambda x: (_data(x.get("data_disponibilizacao")) or "", str(x.get("id"))),
        reverse=True,
    )
    capa = {"numero": numero}
    for campo, chave in (
        ("tribunal", "siglaTribunal"),
        ("classe", "nomeClasse"),
        ("orgao_julgador", "nomeOrgao"),
    ):
        for i in ordenados:
            if len(_texto(i.get(chave))) >= 2:
                capa[campo] = (
                    _texto(i.get(chave)).upper() if campo == "tribunal" else _texto(i.get(chave))
                )
                break
    for i in ordenados:
        cod = _texto(i.get("codigoClasse"))
        if cod.isdigit():
            capa["classe_codigo"] = cod
            break
    if m := _COMARCA.search(capa.get("orgao_julgador", "")):
        capa["comarca"] = _texto(m.group(1))
    partes = {}
    nomes_adv = _nomes_de_advogado(itens)
    for i in ordenados:
        for dst in i.get("destinatarios") or []:
            if not isinstance(dst, dict):
                continue
            nome = _texto(dst.get("nome"))
            if len(nome) < 2 or _chave_nome(nome) in nomes_adv:
                continue
            polo = _polo(dst)
            partes.setdefault((polo, nome.casefold()), {"polo": polo, "nome": nome})
    if partes:
        capa["partes"] = sorted(partes.values(), key=lambda p: (p["polo"], p["nome"]))
    return capa if ("classe" in capa or ("orgao_julgador" in capa and partes)) else None


def extrai(item):
    d = _carga(item)
    if _vazio(d):
        return {"sem_efeito": True}
    itens = _itens(d)
    if itens is None:
        raise ValueError("esperava a resposta do DJEN")
    numeros = {n for n in (_cnj(i) for i in itens) if n}
    if len(numeros) != 1:
        raise ValueError(f"esperava um processo, vieram {len(numeros)}")
    numero = numeros.pop()
    fragmentos = []
    if capa := _capa(numero, itens):
        fragmentos.append({"fonte": "djen", "tipo": "capa", "dados": capa})
    if pubs := _publicacoes(numero, itens):
        fragmentos.append({"fonte": "djen", "tipo": "publicacao", "dados": pubs})
    # Só texto de uma letra e nenhuma capa: não há o que guardar, e isso não é erro.
    return {"fragmentos": fragmentos} if fragmentos else {"sem_efeito": True}
