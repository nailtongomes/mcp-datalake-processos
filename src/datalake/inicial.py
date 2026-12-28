"""Onde está a petição inicial de cada processo, e o que fazer quando ela não está (D-285)."""

from collections.abc import Iterable
from typing import Any

from .pedidos import INICIAL, peca_do_arquivo, solto

TEXTO, LINK, LISTADA, NAO_LOCALIZADA = "texto", "link", "listada", "nao_localizada"
SITUACOES = {
    TEXTO: "o texto está na base",
    LINK: "só o endereço do arquivo: leia o PDF e mande o texto",
    LISTADA: "está nos documentos do processo, sem o texto: peça a peça",
    NAO_LOCALIZADA: "nenhuma fonte mostrou: procure no próprio tribunal",
}
CANDIDATOS = 10


def situacao(registros: Iterable[tuple[str, Any]], listas: dict[str, Any]) -> dict[str, Any]:
    """``registros``: (tipo, dados) do que está em vigor, ainda com o texto.

    Só vale o documento do tipo exato: emenda e anexo não são a inicial. Já houve carta precatória
    cadastrada assim antes da verdadeira; por isso vão todos os candidatos."""
    docs = [d for d in listas.get("documentos", []) if solto(d.get("tipo")) == solto(INICIAL)]
    ids = {a.get("id") for d in docs for a in d.get("arquivos", [])}

    def e_ela(a: dict[str, Any]) -> bool:
        return peca_do_arquivo(a) == "peticao_inicial" or a.get("id") in ids

    textos: list[tuple[bool, int, int]] = []  # inteiro?, quanto há, quanto havia
    for tipo, dados in registros:
        if tipo == "peticao-inicial" and dados.get("texto"):
            n = len(dados["texto"])
            havia = dados.get("caracteres_originais") or n
            textos.append((not dados.get("truncado"), n, max(n, havia)))
        elif tipo == "arquivo":
            for a in dados.get("arquivos") or []:
                if a.get("texto") and e_ela(a):
                    n = len(a["texto"])
                    textos.append((True, n, n))
    saida: dict[str, Any] = {"situacao": NAO_LOCALIZADA}
    if textos:
        inteiro, n, havia = max(textos)
        saida = {"situacao": TEXTO, "truncado": not inteiro, "caracteres": n}
        if havia > n:
            saida["caracteres_originais"] = havia
    elif any(a.get("local") and e_ela(a) for a in listas.get("arquivos", [])):
        saida["situacao"] = LINK
    elif docs:
        saida["situacao"] = LISTADA
    if docs:
        saida["documentos"] = [
            {k: d[k] for k in ("id", "nome", "data_juntada") if d.get(k)} for d in docs[:CANDIDATOS]
        ]
    return saida


def em_palavras(i: dict[str, Any]) -> str:
    texto = SITUACOES[i["situacao"]]
    if i["situacao"] == TEXTO:
        n = f"{i['caracteres']:,}".replace(",", ".")
        texto += f", cortado: {n} caracteres" if i["truncado"] else f", inteiro: {n} caracteres"
    if len(docs := i.get("documentos", [])) > 1:
        texto += f". {len(docs)} documentos têm esse tipo: confira qual é"
    return texto
