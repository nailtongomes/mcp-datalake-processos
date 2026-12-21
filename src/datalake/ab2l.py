"""Projeção de saída processo-v2 da AB2L, sem executar código de cliente."""

import re
from typing import Any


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
            uf = (
                a.get("uf")
                or a.get("uf_oab")
                or a.get("ufOab")
                or (oab[:2] if oab[:2].isalpha() else "")
            )
            advogados.append(
                dict(
                    nome=a["nome"],
                    parte=p["nome"],
                    documento=documento(a),
                    oab=re.sub("^[A-Z]{2}", "", oab),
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
                advogados.append(
                    dict(
                        nome=a["nome"],
                        parte="",
                        documento=documento(a),
                        oab=re.sub("^[A-Z]{2}", "", oab),
                        ufOab=oab[:2] if oab[:2].isalpha() else "",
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
            if uuid := (doc.get("ids") or {}).get("pdpj"):
                meta.append(dado("id_pdpj", uuid))
        docs.append(
            dict(
                url=arq.get("local") or (doc.get("links") or {}).get("binario", ""),
                nome=doc.get("nome")
                or doc.get("descricao")
                or arq.get("nome")
                or arq.get("id", ""),
                tamanho=str(arq.get("tamanho", doc.get("tamanho_bytes") or "")),
                mimeType=arq.get("mime") or doc.get("mime") or "",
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
            instancia=valor("grau"),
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
