"""Autos do PJe. Cada página acrescenta apenas os eventos nela visíveis.

(v3) Página única declarada: ``aviso_captura`` sai nulo e apaga o aviso da captura parcial
anterior. Sem a contagem de páginas no HTML, o aviso anterior fica.
(v4) Lê também autuação, última distribuição, valor da causa, assuntos e prioridade.
(v5) Volta a ler o que a versão feita na produção lia: tribunal, partes com advogados e papel, e
a ligação do andamento com o documento. Procuradoria não é parte nem advogado."""

import hashlib
import re

from selectolax.lexbor import LexborHTMLParser

TIPO = "captura"
VERSAO = 5
FORMATOS = ("html",)
MOTORES = ("pje",)
_ESTADOS = "AC AL AP AM BA CE DFT ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SE SP TO"
_UFS = _ESTADOS.split()  # na ordem do código do CNJ: 01 a 27
_PARTE = re.compile(
    r"^(?P<nome>.+?)(?:\s+-\s+(?:CPF|CNPJ):\s*(?P<doc>[\d./-]+))?\s*\((?P<papel>[^()]+)\)$"
)
_ADVOGADO = re.compile(r"^(?P<nome>.+?)\s+-\s+OAB\s*(?P<uf>[A-Z]{2})\s*(?P<numero>\d{1,7}[A-Z]?)\b")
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


def _tribunal(numero):
    """O tribunal que o próprio número CNJ traz: segmento e região (``8.19`` -> ``TJRJ``)."""
    segmento, regiao = numero[16], int(numero[18:20])
    if segmento == "8" and 1 <= regiao <= len(_UFS):
        return "TJ" + _UFS[regiao - 1]
    return {"4": "TRF", "5": "TRT"}[segmento] + str(regiao) if segmento in "45" and regiao else None


def _partes(dom):
    partes = []
    for polo, bloco in (("ativo", "poloAtivo"), ("passivo", "poloPassivo")):
        for td in dom.css(f'[id$="{bloco}"] tbody td'):
            advogados = []
            for li in td.css("li"):
                if m := _ADVOGADO.match(_texto(li)):
                    oab = m["uf"] + m["numero"]
                    advogados.append({"nome": m["nome"], "oab": oab, "uf": m["uf"]})
            for ul in td.css("ul"):
                ul.decompose()
            m = _PARTE.match(_texto(td))
            if not m:
                continue
            parte = {"nome": m["nome"], "polo": polo, "papel": m["papel"].strip().capitalize()}
            documento = re.sub(r"\D", "", m["doc"] or "")
            if len(documento) in (11, 14):
                parte["documento"] = documento
                parte["tipo_documento"] = "cpf" if len(documento) == 11 else "cnpj"
            if advogados:
                parte["advogados"] = advogados
            partes.append(parte)
    return partes


def extrai(item):
    dom = LexborHTMLParser(item)
    numero = re.search(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", dom.body.text()).group()
    capa = {"numero": numero}
    if tribunal := _tribunal(numero):
        capa["tribunal"] = tribunal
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
    if partes := _partes(dom):
        capa["partes"] = partes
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
        juntados = []
        for icon in n.css(".abrir-documento-nova-aba"):
            if doc := re.match(r"(\d+)\s*-\s*(.+)", _texto(icon.parent.css_first("a"))):
                juntados.append(
                    {
                        "id": doc[1],
                        "nome": doc[2],
                        "tipo": doc[2],
                        "data_juntada": instante,
                        "ids": {"origem": doc[1]},
                    }
                )
        documentos += juntados
        for node in n.css(".texto-movimento"):
            desc = _texto(node)
            base = instante + desc
            vistos[base] = vistos.get(base, 0) + 1
            ident = hashlib.sha256((base + str(vistos[base])).encode()).hexdigest()
            mov = {"id": ident, "descricao": desc, "data_hora": instante}
            if juntados:
                mov["documento"] = juntados[0]["id"]
            movimentos.append(mov)
    for k, t, lista in [
        ("movimentos", "movimentacao", movimentos),
        ("documentos", "documentos", documentos),
    ]:
        if lista:
            frag.append({"tipo": t, "dados": {"numero_processo": numero, k: lista}})
    if not movimentos:
        raise ValueError("Linha do tempo sem movimentos datados")
    return {"fragmentos": frag}
