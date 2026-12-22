"""Autos do PJe. Cada página acrescenta apenas os eventos nela visíveis.

(v3) Página única declarada: ``aviso_captura`` sai nulo e apaga o aviso da captura parcial
anterior. Sem a contagem de páginas no HTML, o aviso anterior fica."""

import hashlib
import re

from selectolax.lexbor import LexborHTMLParser

TIPO = "captura"
VERSAO = 3
FORMATOS = ("html",)
MOTORES = ("pje",)
_MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def reconhece(item):
    return "texto-movimento" in item and "media-body" in item


def _texto(n):
    return " ".join(n.text(strip=True, separator=" ").split()) if n else ""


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
