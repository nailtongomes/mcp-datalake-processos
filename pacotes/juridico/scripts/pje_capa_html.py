"""Capa do processo na consulta pública do PJe (HTML).

Estrutura simplificada do PJe 1º grau: blocos ``propertyView`` com rótulo e valor, e tabelas
de polo ativo e passivo. Ajuste com amostras reais.
"""

import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

TIPO = "capa"
VERSAO = 1
FORMATOS = ("html",)
MOTORES = ("tjrn-pje-1g", "pje-1g")

_PARTE = re.compile(
    r"^(?P<nome>.+?)(?: - (?:CPF|CNPJ): (?P<doc>[\d./-]+))?\s*\((?P<papel>[^)]+)\)$"
)
_ADV = re.compile(r"^(?P<nome>.+?) - OAB (?P<oab>[A-Z]{2}\s?\d+[A-Z]?)")
_CONSULTA = re.compile(r"Consulta realizada em (\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})")


def reconhece(item):
    return "propertyView" in item and "Número Processo" in item


def _campos(arvore):
    campos = {}
    for bloco in arvore.css("div.propertyView"):
        rotulo, valor = bloco.css_first("div.name"), bloco.css_first("div.value")
        if rotulo and valor:
            campos[" ".join(rotulo.text().split())] = " ".join(valor.text().split())
    return campos


def _data(texto):
    if not texto:
        return None
    dia, mes, ano = texto.split()[0].split("/")
    return f"{ano}-{mes}-{dia}"


def _valor(texto):
    if not texto:
        return None
    limpo = texto.replace("R$", "").replace(".", "").replace(",", ".").strip()
    return float(limpo)


def _partes(arvore, polo, seletor):
    partes = []
    for linha in arvore.css(f"{seletor} tbody tr"):
        principal = linha.css_first("span.parte")
        if principal is None:
            continue
        m = _PARTE.match(" ".join(principal.text().split()))
        if not m:
            raise ValueError(f"parte em formato desconhecido: {principal.text()!r}")
        advogados = []
        for adv in linha.css("li.advogado"):
            a = _ADV.match(" ".join(adv.text().split()))
            if a:
                advogados.append({"nome": a["nome"], "oab": a["oab"].replace(" ", "")})
        partes.append(
            {
                "polo": polo,
                "nome": m["nome"],
                "papel": m["papel"].lower(),
                "documento": m["doc"],
                "advogados": advogados,
            }
        )
    return partes


def extrai(item):
    arvore = HTMLParser(item)
    campos = _campos(arvore)
    assunto = campos.get("Assunto")
    consulta = _CONSULTA.search(item)
    return {
        "numero": campos["Número Processo"],
        "classe": campos["Classe Judicial"],
        "assuntos": [a.strip() for a in assunto.split(";")] if assunto else [],
        "orgao_julgador": campos["Órgão Julgador"],
        "data_distribuicao": _data(campos.get("Data da Distribuição")),
        "valor_causa": _valor(campos.get("Valor da Causa")),
        "partes": _partes(arvore, "ativo", "table.polo-ativo")
        + _partes(arvore, "passivo", "table.polo-passivo"),
        "consultado_em": ("{2}-{1}-{0}T{3}".format(*consulta.groups()) if consulta else None),
    }
