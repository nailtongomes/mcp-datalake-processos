"""Onde está a petição inicial de cada processo, e o que fazer quando ela não está (D-285).

O tribunal erra o tipo: às vezes o que ele chama de “Petição Inicial” é outra peça, e a verdadeira
ficou como anexo. Por isso a ficha diz qual documento foi lido como inicial e mostra os outros que
entraram junto com a distribuição (D-344).
"""

from collections.abc import Callable, Iterable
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
PROXIMOS = 6  # os que entraram com a distribuição, além dos do tipo exato


def _resumido(d: dict[str, Any]) -> dict[str, Any]:
    return {k: d[k] for k in ("id", "nome", "data_juntada") if d.get(k)}


def _lido_como_inicial(
    docs: list[dict[str, Any]], listas: dict[str, Any], e_ela: Callable[[dict[str, Any]], bool]
) -> dict[str, Any] | None:
    """O documento que quem entregou a peça disse ser a inicial ou, sem isso, o único que o
    tribunal chama assim. Com dois ou mais, ninguém escolheu."""
    for a in listas.get("arquivos", []):
        if (dito := str(a.get("documento") or "")) and e_ela(a):
            for d in listas.get("documentos", []):
                if dito in {str(d.get("id")), *map(str, (d.get("ids") or {}).values())}:
                    return {**_resumido(d), "por": "quem entregou a peça"}
            return {"id": dito, "por": "quem entregou a peça"}
    return {**_resumido(docs[0]), "por": "o tipo que o tribunal deu"} if len(docs) == 1 else None


def _da_distribuicao(docs: list[dict[str, Any]], listas: dict[str, Any]) -> list[dict[str, Any]]:
    """Os documentos do primeiro dia do processo que não têm o tipo exato."""
    datados = [d for d in listas.get("documentos", []) if d.get("data_juntada")]
    if not datados:
        return []
    primeiro = min(str(d["data_juntada"])[:10] for d in datados)
    fora = {d.get("id") for d in docs}
    return [
        d for d in datados if str(d["data_juntada"])[:10] == primeiro and d.get("id") not in fora
    ]


def situacao(
    registros: Iterable[tuple[str, Any]], listas: dict[str, Any], *, proximos: bool = False
) -> dict[str, Any]:
    """``registros``: (tipo, dados) do que está em vigor, ainda com o texto. ``proximos``: também os
    que entraram com a distribuição, que só a ficha de um processo mostra.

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
        saida["documentos"] = [_resumido(d) for d in docs[:CANDIDATOS]]
    if lido := _lido_como_inicial(docs, listas, e_ela):
        saida["escolhido"] = lido
    if proximos and (perto := _da_distribuicao(docs, listas)):
        saida["proximos"] = [_resumido(d) for d in perto[:PROXIMOS]]
    return saida


def em_palavras(i: dict[str, Any]) -> str:
    texto = SITUACOES[i["situacao"]]
    if i["situacao"] == TEXTO:
        n = f"{i['caracteres']:,}".replace(",", ".")
        texto += f", cortado: {n} caracteres" if i["truncado"] else f", inteiro: {n} caracteres"
    if len(docs := i.get("documentos", [])) > 1:
        texto += f". {len(docs)} documentos têm esse tipo"
        if not i.get("escolhido"):
            texto += ": confira qual é"
    if lido := i.get("escolhido"):
        texto += f". Lido como inicial: {lido.get('nome') or lido['id']} ({lido['por']})"
    if perto := i.get("proximos"):
        nomes = "; ".join(f"{d.get('nome') or 'sem nome'} ({d['id']})" for d in perto)
        texto += f". Entraram no mesmo dia, se a inicial for outra: {nomes}"
    return texto
