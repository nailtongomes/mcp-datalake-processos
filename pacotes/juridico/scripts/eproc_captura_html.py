"""Consulta do processo e eventos do eproc."""

import hashlib
import re

from selectolax.lexbor import LexborHTMLParser

TIPO = "captura"
VERSAO = 2
FORMATOS = ("html",)
MOTORES = ("eproc",)


def reconhece(item):
    return "txtNumProcesso" in item and "infraEventoDescricao" in item


def _texto(n):
    return " ".join(n.text(separator=" ", strip=True).split()) if n else ""


def extrai(item):
    dom = LexborHTMLParser(item)
    numero = re.search(
        r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", _texto(dom.css_first("#txtNumProcesso"))
    ).group()
    capa = {"numero": numero}
    for campo, id_ in [
        ("classe", "Classe"),
        ("competencia", "Competencia"),
        ("status", "Situacao"),
        ("orgao_julgador", "OrgaoJulgador"),
        ("magistrado", "Magistrado"),
    ]:
        if valor := _texto(dom.css_first("#txt" + id_)):
            capa[campo] = valor
    if data := _texto(dom.css_first("#txtAutuacao")):
        capa["data_autuacao"] = "-".join(reversed(data[:10].split("/")))
    partes = []
    for n in dom.css(".infraNomeParte"):
        polo = {"AUTOR": "ativo", "REU": "passivo"}.get(n.attributes.get("data-parte"), "outros")
        if nome := _texto(n):
            parte = {"nome": nome, "polo": polo}
            if len(n.parent.css(".infraNomeParte")) == 1:
                campos = [
                    x.strip()
                    for x in n.parent.text(separator="|", strip=True).split("|")
                    if x.strip()
                ]
                for i, x in enumerate(campos):
                    if re.fullmatch(
                        r"\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", x
                    ):
                        parte["documento"] = re.sub(r"\D", "", x)
                        parte["tipo_documento"] = "cpf" if len(parte["documento"]) == 11 else "cnpj"
                    if i and re.fullmatch(r"[A-Z]{2}\d+[A-Z]?", x):
                        parte.setdefault("advogados", []).append({"nome": campos[i - 1], "oab": x})
            partes.append(parte)
    if partes:
        capa["partes"] = partes
    relacionados = []
    for linha in dom.css("#tableRelacionado tr"):
        cols = [_texto(n) for n in linha.css("td")]
        if len(cols) >= 5 and re.match(r"\d{7}-", cols[0]):
            relacionados.append(
                {"numero": cols[0].split("/")[0], "tipo_relacao": cols[2], "classe": cols[4]}
            )
    if relacionados:
        capa["processos_relacionados"] = relacionados
    movimentos = []
    documentos = []
    for cel in dom.css("td.infraEventoDescricao"):
        cols = cel.parent.css("td")
        data = _texto(cols[1])
        if not re.match(r"\d\d/\d\d/\d{4} \d\d:\d\d", data):
            continue
        instante = "-".join(reversed(data[:10].split("/"))) + "T" + data[11:19]
        desc = _texto(cel)
        if _texto(cel.css_first("label")).upper() in ("CONTESTAÇÃO", "PETIÇÃO", "PROCURAÇÃO"):
            desc = _texto(cel.css_first("label"))
        if not desc:
            continue
        ident = hashlib.sha256((_texto(cols[0]) + instante + desc).encode()).hexdigest()
        movimentos.append({"id": ident, "data_hora": instante, "descricao": desc})
        for a in cel.parent.css("[data-doc]"):
            attrs = a.attributes
            mime = attrs.get("data-mimetype", "").lower()
            documentos.append(
                {
                    "tipo": _texto(a) or "Documento",
                    "id": attrs["data-doc"],
                    "nome": attrs.get("data-nome") or _texto(a),
                    "mime": {"html": "text/html", "pdf": "application/pdf"}.get(mime, mime),
                    "data_juntada": instante,
                }
            )
    frag = [{"tipo": "capa", "dados": capa}]
    for k, t, lista in [
        ("movimentos", "movimentacao", movimentos),
        ("documentos", "documentos", documentos),
    ]:
        if lista:
            frag.append({"tipo": t, "dados": {"numero_processo": numero, k: lista}})
    return {"fragmentos": frag}
