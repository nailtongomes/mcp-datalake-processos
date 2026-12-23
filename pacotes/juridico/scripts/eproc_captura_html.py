"""Consulta do processo e eventos do eproc.

(v3) Volta a ler o que a versão feita na produção lia: tribunal, comarca, assuntos, valor da
causa, sigilo, gratuidade, tutela e o papel de cada parte. Gratuidade e tutela são a marca da
capa, que vale desde o pedido (``Requerida``): o que o juiz decidiu está nos andamentos. O
andamento de petição e procuração sai inteiro: ali está de quem é e a que evento responde."""

import hashlib
import re

from selectolax.lexbor import LexborHTMLParser

TIPO = "captura"
VERSAO = 3
FORMATOS = ("html",)
MOTORES = ("eproc",)
_ESTADOS = "AC AL AP AM BA CE DFT ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SE SP TO"
_UFS = _ESTADOS.split()  # na ordem do código do CNJ: 01 a 27
_CNPJ_CPF = r"\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}"
_ATIVO = re.compile("autor|requerente|exequente|impetrante|reclamante|embargante|(agrav|apel)ante")
_PASSIVO = re.compile("réu|requerid|executad|impetrad|reclamad|embargad|agravad|apelad")


def reconhece(item):
    return "txtNumProcesso" in item and "infraEventoDescricao" in item


def _texto(n):
    return " ".join(n.text(separator=" ", strip=True).split()) if n else ""


def _tribunal(numero):
    """O tribunal que o próprio número CNJ traz: segmento e região (``8.19`` -> ``TJRJ``)."""
    segmento, regiao = numero[16], int(numero[18:20])
    if segmento == "8" and 1 <= regiao <= len(_UFS):
        return "TJ" + _UFS[regiao - 1]
    return {"4": "TRF", "5": "TRT"}[segmento] + str(regiao) if segmento in "45" and regiao else None


def _informacoes(dom):
    """O quadro "Informações Adicionais": rótulo e valor em ``span`` vizinhos."""
    saida = {}
    for rotulo in dom.css("#fldInformacoesAdicionais span"):
        nome, valor = _texto(rotulo), rotulo.next
        while valor is not None and valor.tag != "span":
            valor = valor.next
        if nome.endswith(":") and valor is not None:
            saida.setdefault(nome[:-1].strip(), _texto(valor))
    return saida


def _marca(valor):
    """``Requerida``, ``Deferida`` ou ``Sim``: marcado. ``Não Requerida``, ``Indeferida``: não."""
    v = (valor or "").casefold()
    if re.match(r"n[ãa]o\b|indeferid|revogad", v):
        return False
    return True if re.match(r"sim\b|requerid|deferid|concedid", v) else None


def _adicionais(dom):
    info = _informacoes(dom)
    capa = {
        "justica_gratuita": _marca(info.get("Justiça Gratuita")),
        "tutela_liminar": _marca(info.get("Antecipação de Tutela")),
    }
    if m := re.search(r"[\d.]*\d,\d{2}", info.get("Valor da Causa", "")):
        capa["valor_causa"] = float(m[0].replace(".", "").replace(",", "."))
    if m := re.search(r"n[íi]vel (\d)", info.get("Nível de Sigilo do Processo", ""), re.I):
        capa["segredo_justica"] = m[1] != "0"
    return {k: v for k, v in capa.items() if v is not None}


def _assuntos(dom):
    """A descrição vem do específico para o geral (``Superendividamento, DIREITO DO...``)."""
    linhas = [tr.css("td") for tr in dom.css("#fldAssuntos tr")]
    nomes = [_texto(tds[1]).split(",")[0].strip() for tds in linhas if len(tds) >= 2]
    return [x for x in dict.fromkeys(nomes) if len(x) >= 2]


def _coluna(no):
    """O título da coluna da tabela de partes (REQUERENTE, REQUERIDO...)."""
    celula = no.parent
    while celula is not None and celula.tag != "td":
        celula = celula.parent
    tabela = celula
    while tabela is not None and tabela.tag != "table":
        tabela = tabela.parent
    if tabela is None:
        return ""
    posicao = sum(1 for x in _antes(celula) if x.tag == "td")
    titulos = [_texto(th) for th in tabela.css("tr")[0].css("th")]
    return titulos[posicao] if posicao < len(titulos) else ""


def _antes(no):
    while (no := no.prev) is not None:
        yield no


def _polo(marca, papel):
    if marca in ("AUTOR", "REU"):
        return "ativo" if marca == "AUTOR" else "passivo"
    p = papel.casefold()
    if _ATIVO.search(p):
        return "ativo"
    return "passivo" if _PASSIVO.search(p) else "outros"


def extrai(item):
    dom = LexborHTMLParser(item)
    numero = re.search(
        r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", _texto(dom.css_first("#txtNumProcesso"))
    ).group()
    capa = {"numero": numero}
    if tribunal := _tribunal(numero):
        capa["tribunal"] = tribunal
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
    if m := re.search(r"Comarca d[aeo]s? [^,/-]+", capa.get("orgao_julgador", ""), re.I):
        capa["comarca"] = m[0].strip()
    if assuntos := _assuntos(dom):
        capa["assuntos"] = assuntos
    capa |= _adicionais(dom)
    partes = []
    for n in dom.css(".infraNomeParte"):
        papel = _coluna(n)
        if nome := _texto(n):
            parte = {"nome": nome, "polo": _polo(n.attributes.get("data-parte"), papel)}
            if papel:
                parte["papel"] = papel.capitalize()
            if len(n.parent.css(".infraNomeParte")) == 1:
                campos = [
                    x.strip()
                    for x in n.parent.text(separator="|", strip=True).split("|")
                    if x.strip()
                ]
                for i, x in enumerate(campos):
                    if re.fullmatch(_CNPJ_CPF, x):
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
                    "ids": {"origem": attrs["data-doc"]},
                    "nome": attrs.get("data-nome") or _texto(a),
                    "mime": {"html": "text/html", "pdf": "application/pdf"}.get(mime, mime),
                    "data_juntada": instante,
                    **({"sequencia": int(seq)} if (seq := _texto(cols[0])).isdigit() else {}),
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
