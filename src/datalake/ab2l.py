"""Projeção de saída processo-v2 da AB2L, sem executar código de cliente."""

import re
from typing import Any

_MIDIAS = {"PDF": "application/pdf", "HTML": "text/html", "TXT": "text/plain"}


def midia(valor: Any) -> str:
    """``APPLICATION_PDF`` (PDPJ) ou ``PDF`` -> ``application/pdf``."""
    texto = str(valor or "").strip()
    if not texto or "/" in texto:
        return texto.lower()
    familia, _, resto = texto.upper().partition("_")
    if familia in ("APPLICATION", "TEXT", "IMAGE", "AUDIO", "VIDEO") and resto:
        return f"{familia}/{resto}".lower().replace("_", "-")
    return _MIDIAS.get(texto.upper(), texto)


def oab_e_uf(advogado: dict[str, Any]) -> tuple[str, str]:
    """A UF é a da inscrição que vai em ``oab``: MA12345 é MA, mesmo que a fonte diga outra UF
    para o advogado (a da suplementar, por exemplo)."""
    oab = str(advogado.get("oab") or "").upper()
    if m := re.match(r"([A-Z]{2})(\d.*)", oab):
        return m[2], m[1]
    uf = advogado.get("uf") or advogado.get("uf_oab") or advogado.get("ufOab") or ""
    return oab, str(uf).upper()


def instancia(ficha: dict[str, Any]) -> str:
    """Grau da capa; se a fonte não o declara (eproc, autos do PJe), o do sistema que trouxe o
    órgão julgador (``tjrn-pje-1g`` é G1) e, por fim, o do andamento mais recente."""
    campos = ficha["campos"]
    if grau := (campos.get("grau") or {}).get("valor"):
        return str(grau)
    for nome in ("orgao_julgador", "classe"):
        for fonte in (campos.get(nome) or {}).get("fontes") or []:
            if m := re.search(r"(?:^|-)([12])g(?:-|$)", str(fonte)):
                return f"G{m[1]}"
    com_grau = [m for m in ficha["listas"].get("movimentos", []) if m.get("grau")]
    return str(max(com_grau, key=lambda m: str(m["data_hora"]))["grau"]) if com_grau else ""


def exportar(cnj: str, ficha: dict[str, Any]) -> list[dict[str, Any]]:
    campos = {k: v["valor"] for k, v in ficha["campos"].items()}
    listas = ficha["listas"]

    def valor(k: str) -> str:
        v = campos.get(k)
        return str(v) if v is not None else ""

    def documento(p: dict[str, Any]) -> dict[str, Any]:
        return dict(numero=p.get("documento") or "", tipo=p.get("tipo_documento") or "", uf="")

    def dado(tipo: str, v: Any) -> dict[str, str]:
        return dict(tipo=tipo, tipoDado="texto", valor=str(v))

    partes = []
    advogados = []
    for p in listas.get("partes", []):
        partes.append(
            dict(
                nome=p["nome"],
                documento=documento(p),
                envolvimento=p.get("polo", ""),
                qualificacao=p.get("tipo", ""),
                dadosComplementares=[],
            )
        )
        for a in p.get("advogados") or []:
            oab = a.get("oab") or ""
            numero_oab, uf = oab_e_uf(a)
            advogados.append(
                dict(
                    nome=a["nome"],
                    parte=p["nome"],
                    documento=documento(a),
                    oab=numero_oab,
                    ufOab=uf,
                    envolvimento=p.get("polo", ""),
                    dadosComplementares=[dado("oab", o) for o in a.get("oabs", []) if o != oab],
                )
            )
    conhecidos = {
        o
        for p in listas.get("partes", [])
        for a in p.get("advogados") or []
        for o in (a.get("oabs") or [a.get("oab")])
    }
    for pub in listas.get("publicacoes", []):
        for a in pub.get("advogados") or []:
            oab = a.get("oab") or ""
            if oab and oab not in conhecidos:
                conhecidos.add(oab)
                numero_oab, uf = oab_e_uf(a)
                advogados.append(
                    dict(
                        nome=a["nome"],
                        parte="",
                        documento=documento(a),
                        oab=numero_oab,
                        ufOab=uf,
                        envolvimento="",
                        dadosComplementares=[dado("origem", "publicacao")],
                    )
                )
    movs = [
        dict(
            data=m["data_hora"],
            texto=m["descricao"],
            documento=m.get("documento") or m.get("id_documento") or "",
            id=m["id"],
            prazo="",
            responsavel="",
            tipo=m.get("tipo") or "",
            dadosComplementares=[dado("grau", m["grau"])] if m.get("grau") else [],
        )
        for m in listas.get("movimentos", [])
    ]
    if not movs:
        movs = [
            dict(
                data=pub.get("data_disponibilizacao") or "",
                texto=pub["texto"],
                documento="",
                id=pub["id"],
                prazo="",
                responsavel="",
                tipo="Publicação",
                dadosComplementares=[],
            )
            for pub in listas.get("publicacoes", [])
        ]
    docs = []

    def incluir(doc: dict[str, Any], arq: dict[str, Any]) -> None:
        meta = [dado(k, arq[k]) for k in ("sha256", "paginas", "documento", "escopo") if k in arq]
        if doc:
            meta.append(dado("id", doc["id"]))
            if link := (doc.get("links") or {}).get("texto"):
                meta.append(dado("hrefTexto", link))
            if uuid := (doc.get("ids") or {}).get("pdpj") or doc.get("id_pdpj"):
                meta.append(dado("id_pdpj", uuid))
        docs.append(
            dict(
                url=arq.get("local") or (doc.get("links") or {}).get("binario", ""),
                nome=doc.get("nome")
                or doc.get("descricao")
                or arq.get("nome")
                or arq.get("id", ""),
                tamanho=str(arq.get("tamanho", doc.get("tamanho_bytes") or "")),
                mimeType=midia(arq.get("mime") or doc.get("mime")),
                tipo=doc.get("tipo") or arq.get("escopo", ""),
                md5="",
                dataValidade="",
                dadosComplementares=meta,
            )
        )

    vinculados = set()
    for doc in listas.get("documentos", []):
        for arq in doc.get("arquivos") or [{}]:
            incluir(doc, arq)
            if arq:
                vinculados.add(arq["id"])
    for arq in listas.get("arquivos", []):
        if arq["id"] not in vinculados:
            incluir({}, arq)
    data = valor("data_distribuicao") or valor("data_autuacao")
    capa = dict(
        assunto="; ".join(campos.get("assuntos") or []),
        tipoAcao="",
        classe=valor("classe"),
        dataAjuizamento=data,
        nivelSigilo={"True": "1", "False": "0"}.get(
            valor("segredo_justica"), valor("segredo_justica")
        ),
        magistrado=valor("magistrado"),
        status=valor("status"),
        numeros=dict(cliente="", cnj=cnj, interno="", adicional=""),
        orgao=dict(
            codigo="",
            instancia=instancia(ficha),
            localidade=valor("comarca"),
            nome=valor("tribunal"),
            vara=valor("orgao_julgador"),
            uf=valor("tribunal")[2:] if re.fullmatch("TJ[A-Z]{2}", valor("tribunal")) else "",
        ),
    )
    return [
        dict(
            versao="2",
            schema="processo-v2",
            tipo="Processo Judicial",
            origem=dict(nome=valor("tribunal"), url=""),
            capa=capa,
            envolvidos=partes,
            advogados=advogados,
            movimentacoes=movs,
            documentos=docs,
            classes=[dict(data=data, classe=valor("classe"), motivoAlteracao="")]
            if valor("classe")
            else [],
            processosVinculados=[
                dict(numero=r["numero"], tipo=r.get("tipo_relacao", ""), classe=r.get("classe", ""))
                for r in listas.get("processos_relacionados", [])
            ],
            dadosComplementares=[dict(**dado("cargo_judicial", valor("cargo_judicial")), data=data)]
            if valor("cargo_judicial")
            else [],
            valores=[
                dict(
                    data=data,
                    id="valor_causa",
                    moeda="BRL",
                    tipo="Valor da causa",
                    valor=valor("valor_causa"),
                )
            ]
            if valor("valor_causa")
            else [],
        )
    ]
