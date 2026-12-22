"""Autos do PJe. Cada página acrescenta apenas os eventos nela visíveis.

(v3) Página única declarada: ``aviso_captura`` sai nulo e apaga o aviso da captura parcial
anterior. Sem a contagem de páginas no HTML, o aviso anterior fica.
(v4) Lê também autuação, última distribuição, valor da causa, assuntos e prioridade."""

import hashlib
import re

from selectolax.lexbor import LexborHTMLParser

TIPO = "captura"
VERSAO = 4
FORMATOS = ("html",)
MOTORES = ("pje",)
_MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def reconhece(item):
    return "texto-movimento" in item and "media-body" in item


def _texto(n):
    return " ".join(n.text(strip=True, separator=" ").split()) if n else ""


def _data(valor):
    """``15 jan 2024`` ou ``15/01/2024`` -> ``2024-01-15``."""
    if m := re.match(r"(\d{2})/(\d{2})/(\d{4})", valor):
        return f"{m[3]}-{m[2]}-{m[1]}"
    m = re.match(r"(\d{1,2}) (?:de )?(\w{3})\w*\.? (?:de )?(\d{4})", valor.lower())
    if m and m[2] in _MESES:
        return f"{m[3]}-{_MESES.index(m[2]) + 1:02d}-{int(m[1]):02d}"
    return None


def _assuntos(dd):
    itens = [_texto(n) for n in dd.css("li")] or [_texto(dd)]
    limpos = [re.sub(r"\s*\(\d+\)$", "", x) for x in itens]
    return [x for x in dict.fromkeys(limpos) if len(x) >= 2]


def extrai(item):
    dom = LexborHTMLParser(item)
    numero = re.search(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", dom.body.text()).group()
    capa = {"numero": numero}
    for dl in dom.css("dl"):
        for dt, dd in zip(dl.css("dt"), dl.css("dd"), strict=False):
            nome, valor = _texto(dt), _texto(dd)
            if not valor:
                continue
            if nome == "Classe judicial":
                capa["classe"] = re.sub(r"\s*\(\d+\)$", "", valor)
                if cod := re.search(r"\((\d{1,8})\)$", valor):
                    capa["classe_codigo"] = cod[1]
            if campo := {
                "Jurisdição": "comarca",
                "Órgão julgador": "orgao_julgador",
                "Competência": "competencia",
                "Cargo judicial": "cargo_judicial",
            }.get(nome):
                capa[campo] = valor
            campo = {"Autuação": "data_autuacao", "Última distribuição": "data_distribuicao"}
            if nome in campo and (data := _data(valor)):
                capa[campo[nome]] = data
            if nome == "Valor da causa" and (m := re.search(r"[\d.]*\d,\d{2}", valor)):
                capa["valor_causa"] = float(m[0].replace(".", "").replace(",", "."))
            if nome in ("Assunto", "Assuntos") and (assuntos := _assuntos(dd)):
                capa["assuntos"] = assuntos
            if nome.rstrip("?") == "Prioridade" and valor.lower() not in ("sim", "não"):
                capa["prioridades"] = [valor]
            if (
                flag := {
                    "Segredo de justiça?": "segredo_justica",
                    "Justiça gratuita?": "justica_gratuita",
                    "Tutela/liminar?": "tutela_liminar",
                }.get(nome)
            ) and valor.lower() in ("sim", "não"):
                capa[flag] = valor.lower() == "sim"
    paginas = dom.css_first("#totalPaginas")
    atual = dom.css_first("#paginaAtual")
    if paginas:
        # Nulo quando veio tudo: apaga o aviso de uma captura parcial anterior.
        capa["aviso_captura"] = (
            f"PJe parcial, página {atual.attributes['value'] if atual else '?'} "
            f"de {paginas.attributes['value']}"
            if int(paginas.attributes["value"]) > 1
            else None
        )
    frag = [{"tipo": "capa", "dados": capa}] if capa.get("classe") else []
    movimentos = []
    documentos = []
    dia = None
    vistos = {}
    for n in dom.css(".media.data,.media-body.box"):
        if "data" in n.attributes["class"].split():
            dia = None
            if m := re.search(r"(\d{1,2}) (\w{3})\.? (\d{4})", _texto(n).lower()):
                dia = f"{m[3]}-{_MESES.index(m[2]) + 1:02d}-{int(m[1]):02d}"
            continue
        hora = _texto(n.css_first("small.pull-right"))
        if not dia or not re.fullmatch(r"\d\d:\d\d", hora):
            continue
        instante = dia + "T" + hora
        for node in n.css(".texto-movimento"):
            desc = _texto(node)
            base = instante + desc
            vistos[base] = vistos.get(base, 0) + 1
            ident = hashlib.sha256((base + str(vistos[base])).encode()).hexdigest()
            movimentos.append({"id": ident, "descricao": desc, "data_hora": instante})
        for icon in n.css(".abrir-documento-nova-aba"):
            if doc := re.match(r"(\d+)\s*-\s*(.+)", _texto(icon.parent.css_first("a"))):
                documentos.append(
                    {"id": doc[1], "nome": doc[2], "tipo": doc[2], "data_juntada": instante}
                )
    for k, t, lista in [
        ("movimentos", "movimentacao", movimentos),
        ("documentos", "documentos", documentos),
    ]:
        if lista:
            frag.append({"tipo": t, "dados": {"numero_processo": numero, k: lista}})
    if not movimentos:
        raise ValueError("Linha do tempo sem movimentos datados")
    return {"fragmentos": frag}
