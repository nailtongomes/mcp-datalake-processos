"""Quem decide no processo e quantas vezes aparece (D-316).

O nome vem de dois lugares: do andamento, quando a fonte diz quem praticou o ato, e da publicação,
só onde ele não se confunde com outra pessoa: a assinatura no fim do texto e o cabeçalho do eproc.
Julgado citado, lista de distribuição e juiz leigo ficam de fora, e ninguém é deduzido da vara.

O mesmo ato na fonte do tribunal e na publicação conta uma vez: mesmo dia e mesmo nome. Os graus não
se misturam. O cabeçalho diz de quem é o processo, e não quem assinou: soma em ``vezes``, mas não em
``atos``, e nunca responde quem deu a sentença.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from . import atos
from .tramitacao import NIVEL

MAGISTRADO, SENTENCA = "magistrado", "magistrado_sentenca"
_CONTAM = ("sentenca", "acordao", "decisao", "despacho")  # do mais forte ao mais fraco
_FIM, _COMECO = 700, 900
_ESPERA = timedelta(days=15)  # publicação sem a data da assinatura: até quanto depois do ato

# A palavra é maiúscula, ou uma inicial com ponto. Assim "INTIMEM-SE. FULANO" não vira um nome só.
_PALAVRA = r"(?:[A-ZÀ-Ý][A-ZÀ-Ý'’-]+|[A-ZÀ-Ý]\.|E)"
_CARGO = r"J(?:u[ií]z|U[IÍ]Z)(?:a|A|\([aA]\))?"
_ASSINA = re.compile(
    rf"(?:^|(?<=[.,;:)\d-] ))(?P<nome>{_PALAVRA}(?: {_PALAVRA}){{1,8}}),? "
    rf"{_CARGO} (?i:titular|de direito|substitut[oa]|federal|do trabalho)\b"
)
_MESES = (
    *("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto"),
    *("setembro", "outubro", "novembro", "dezembro"),
)
_DATA = re.compile(r"\b(\d{1,2})[ºo°]? de (\w{4,9}) de (\d{4})[^\w]{0,3}$")
_RECORRE = r"AGRAVANTE|APELANTE|RECORRENTE|EMBARGANTE"
_CABECALHO = re.compile(
    r"\bRELATORA? ?: ?(?:(?:DESEMBARGADORA?|JU[IÍ]ZA?|MINISTRA?)(?: FEDERAL| DE DIREITO)? )?"
    rf"(?P<nome>{_PALAVRA}(?: {_PALAVRA}){{1,8}}?) "
    rf"(?P<parte>(?:{_RECORRE}|AUTORA?|REQUERENTE|EXEQUENTE|IMPETRANTE|DEPRECANTE)"
    r"(?: ?\([^)]{1,20}\))?) ?:"
)
# No andamento o nome do juiz acompanha também o que ele não praticou.
_NAO_E_ATO = re.compile(
    r"^(?:publicad|disponibilizad|conclus|juntada|expedi|decorrid|remetid|recebid|certid|intima)"
    r"|\bprojeto de sentenca\b"
)
_ATO = (
    (
        "sentenca",
        r"^sentenca|^julgad[oa]s? |^(?:im)?procedencia|^extint[oa]|\bresolucao do merito\b"
        r"|^homologa(?:d[oa]|cao)",
    ),
    ("acordao", r"\bacordao\b|\bjulgamento colegiado\b"),
    (
        "decisao",
        r"\bdecis(?:ao|oes)\b|\bliminar\b|\btutela\b|^(?:nao )?conced|^(?:in)?deferi"
        r"|^(?:nao )?acolhid|^rejeitad",
    ),
    ("despacho", r"\bdespacho\b|^determinad|^ordenad"),
)
_ATOS = tuple((nome, re.compile(padrao)) for nome, padrao in _ATO)


def _do_andamento(texto: str) -> str | None:
    plano = atos.plano(texto)
    if _NAO_E_ATO.search(plano):
        return None
    return next((nome for nome, padrao in _ATOS if padrao.search(plano)), None)


def _dia(texto: Any) -> date | None:
    try:
        return date.fromisoformat(str(texto or "")[:10])
    except ValueError:
        return None


def _assinado_em(antes: str) -> date | None:
    """``Natal/RN, 14 de julho de 2022. NOME``: a data que vem logo antes do nome."""
    if not (m := _DATA.search(antes)) or (mes := atos.plano(m[2])) not in _MESES:
        return None
    try:
        return date(int(m[3]), _MESES.index(mes) + 1, int(m[1]))
    except ValueError:
        return None


def da_publicacao(pub: dict[str, Any]) -> dict[str, Any] | None:
    """Quem assinou a publicação, ou de quem é o processo, pelo cabeçalho do eproc."""
    tipo = atos.classificar(pub)["tipo"]
    if tipo in ("distribuicao", "pauta", "edital"):  # nomes de vários processos
        return None
    texto = " ".join(str(pub.get("texto") or "").split())
    inicio = max(0, len(texto) - _FIM)
    dia = _dia(pub.get("data_disponibilizacao"))
    for m in reversed(list(_ASSINA.finditer(texto, inicio))):
        assinado = _assinado_em(texto[: m.start()])
        return {
            "nome": m["nome"],
            "ato": tipo if tipo in _CONTAM else None,
            "dia": assinado or dia,
            "certo": assinado is not None,
            "nivel": 1,
        }
    if achado := _CABECALHO.search(texto, 0, _COMECO):
        recurso = re.match(_RECORRE, achado["parte"]) is not None or tipo == "acordao"
        return {
            "nome": achado["nome"],
            "ato": None,
            "dia": dia,
            "certo": False,
            "nivel": 2 if recurso else 1,
        }
    return None


def _atos_vistos(
    listas: dict[str, list[dict[str, Any]]], normalizar: Callable[[str], str]
) -> list[dict[str, Any]]:
    outros = set()
    for p in listas.get("partes", []):
        outros.add(normalizar(str(p.get("nome") or "")))
        outros |= {normalizar(str(a.get("nome") or "")) for a in (p.get("advogados") or [])}
    vistos: list[dict[str, Any]] = []
    for m in listas.get("movimentos", []):
        nome = m.get("magistrado")
        if nome and (ato := _do_andamento(str(m.get("descricao") or ""))):
            nivel = NIVEL.get(str(m.get("grau") or ""), 1)
            dia = _dia(m.get("data_hora"))
            vistos.append(
                {"nome": nome, "ato": ato, "dia": dia, "certo": True, "nivel": nivel}
                | {"fontes": m.get("fontes") or []}
            )
    for p in listas.get("publicacoes", []):
        if achado := da_publicacao(p):
            vistos.append({**achado, "fontes": p.get("fontes") or []})
    return [
        {**v, "chave": k}
        for v in vistos
        if v["dia"] and (k := normalizar(v["nome"])) and k not in outros
    ]


def _repetido(v: dict[str, Any], outro: dict[str, Any]) -> bool:
    if (v["chave"], v["nivel"]) != (outro["chave"], outro["nivel"]):
        return False
    if v["certo"]:
        return bool(v["dia"] == outro["dia"])
    return bool(timedelta(0) <= v["dia"] - outro["dia"] <= _ESPERA)


def montar(
    listas: dict[str, list[dict[str, Any]]], normalizar: Callable[[str], str]
) -> list[dict[str, Any]]:
    """Os magistrados do processo, do que mais aparece ao que menos aparece."""
    unicos: list[dict[str, Any]] = []
    # O que tem a data do ato entra antes: é com ele que a publicação sem data se compara.
    for v in sorted(_atos_vistos(listas, normalizar), key=lambda v: (not v["certo"], v["dia"])):
        igual = next((u for u in unicos if _repetido(v, u)), None)
        if igual is None:
            unicos.append({**v, "fontes": set(v["fontes"]), "nomes": [v["nome"]]})
            continue
        igual["fontes"] |= set(v["fontes"])
        igual["nomes"].append(v["nome"])
        lidos = [a for a in (igual["ato"], v["ato"]) if a]
        igual["ato"] = min(lidos, key=_CONTAM.index, default=None)
    pessoas: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for u in unicos:
        pessoas.setdefault((u["chave"], u["nivel"]), []).append(u)
    saida = []
    for (_, nivel), seus in pessoas.items():
        nomes = [n for u in seus for n in u["nomes"]]
        lidos = [u["ato"] for u in seus if u["ato"]]
        saida.append(
            {
                # A grafia com acento, e entre elas a mais usada.
                "nome": max(nomes, key=lambda n: (not n.isascii(), nomes.count(n), n)),
                "grau": f"G{nivel}",
                "vezes": len(seus),
                "atos": {a: lidos.count(a) for a in _CONTAM if a in lidos},
                "ultimo": max(u["dia"] for u in seus).isoformat(),
                "fontes": sorted({f for u in seus for f in u["fontes"]}),
                "_sentencas": sorted(u["dia"].isoformat() for u in seus if u["ato"] == "sentenca"),
            }
        )
    # A ordem inteira do que aparece mais e, no empate, do mais recente.
    saida.sort(key=lambda j: j["nome"])
    return sorted(saida, key=lambda j: (j["vezes"], j["ultimo"]), reverse=True)


def publica(juizes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in j.items() if not k.startswith("_")} for j in juizes]


def nos_campos(
    campos: dict[str, Any], juizes: list[dict[str, Any]], desfecho_em: str | None
) -> None:
    """``magistrado``: o que mais aparece no grau da ficha. ``magistrado_sentenca``: quem assinou a
    sentença do desfecho ou, sem ele, a última. O que o curador decidiu fica."""
    if not juizes:
        return
    nivel = NIVEL.get(str((campos.get("grau") or {}).get("valor") or ""), 1)
    daqui = [j for j in juizes if j["grau"] == f"G{nivel}"] or juizes
    _por(campos, MAGISTRADO, daqui[0], daqui[0]["ultimo"], "mais frequente")
    dadas = [(dia, j) for j in juizes for dia in j["_sentencas"]]
    if dadas:
        do_desfecho = [x for x in dadas if x[0] == (desfecho_em or "")[:10]]
        dia, quem = max(do_desfecho or dadas, key=lambda x: (x[0], x[1]["nome"]))
        _por(campos, SENTENCA, quem, dia, "assinou a sentença")


def _por(campos: dict[str, Any], nome: str, quem: dict[str, Any], dia: str, por: str) -> None:
    antes = campos.get(nome)
    if antes and antes.get("resolvido_por"):
        return
    outros = [{"valor": antes["valor"], "fontes": antes["fontes"]}] if antes else []
    campos[nome] = {
        "valor": quem["nome"],
        "fonte": quem["fontes"][0] if quem["fontes"] else "",
        "fontes": quem["fontes"],
        "conflito": False,
        "alternativas": [o for o in outros if atos.plano(o["valor"]) != atos.plano(quem["nome"])],
        "criterio": por,
        "data": dia,
    }
