"""O pacote de leitura para a IA de fora (D-168): a pergunta, os valores aceitos e os trechos.

A IA recebia a lista do que faltava e os endereços dos textos, e gastava chamadas e contexto para
achar uma frase. Aqui o serviço procura a frase: cada pergunta vai com os pedaços do processo que
falam dela, copiados como estão, e o que nenhum texto menciona é dito em ``sem_trecho``.

As palavras que levam a cada campo vêm do schema (``x-perguntas``). Funções puras.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from . import classificacao
from .consolidacao import _sem_acento, sem_acento

if TYPE_CHECKING:
    from .biblioteca import Biblioteca
    from .consolidacao import Registro

CHAVE = "x-perguntas"
ANTES, DEPOIS = 160, 260  # caracteres de contexto em volta do achado
MAX_TRECHOS = 2
MAX_PERGUNTAS = 12


class Texto:
    """Um texto do processo, e a forma sem acento em que se procura (feita só uma vez)."""

    def __init__(self, original: str, data: str, onde: str, documento: str | None) -> None:
        self.original, self.data, self.onde, self.documento = original, data, onde, documento
        self._forma: tuple[str, Sequence[int]] | None = None

    @property
    def forma(self) -> tuple[str, Sequence[int]]:
        if self._forma is None:
            self._forma = _sem_acento(self.original)
        return self._forma

    def trecho(self, ini: int, fim: int) -> dict[str, Any]:
        """O pedaço em volta do achado, sem cortar palavra e copiado como está no processo."""
        _, origem = self.forma
        t = self.original
        a = origem[max(0, ini - ANTES)] if ini > ANTES else 0
        b = origem[min(len(origem), fim + DEPOIS) - 1] + 1
        while a > 0 and not t[a - 1].isspace():
            a -= 1
        while b < len(t) and not t[b].isspace():
            b += 1
        saida = {"texto": " ".join(t[a:b].split()), "onde": self.onde, "data": self.data}
        if self.documento:
            saida["documento"] = self.documento
        return {k: v for k, v in saida.items() if v}


def textos(registros: list[Registro], bib: Biblioteca) -> list[Texto]:
    """Os textos em que o trecho citado é conferido depois, o mais novo primeiro, sem repetir."""
    meus = classificacao.tipos(bib)
    achados: dict[str, Texto] = {}
    for r in registros:
        if r.tipo in meus or not isinstance(r.dados, dict):
            continue
        itens = [r.dados]
        if (schema := bib.schemas.get(r.tipo)) and schema.colecao:
            itens += [i for i in r.dados.get(schema.colecao.campo) or [] if isinstance(i, dict)]
        for item in itens:
            for c in ("texto", "descricao"):
                if isinstance(item.get(c), str) and item[c].strip():
                    quando = item.get("data_disponibilizacao") or item.get("data_hora") or ""
                    achados.setdefault(
                        " ".join(item[c].split()),
                        Texto(item[c], str(quando)[:10], r.tipo, item.get("id")),
                    )
    return sorted(achados.values(), key=lambda t: t.data, reverse=True)


def _formas(valor: Any) -> list[str]:
    """Como o valor costuma estar escrito num texto."""
    if isinstance(valor, bool) or valor in (None, ""):
        return []
    if isinstance(valor, int | float):
        return [f"{valor:,.2f}".translate(str.maketrans(",.", ".,"))]
    texto = str(valor)
    if m := re.match(r"(\d{4})-(\d{2})-(\d{2})", texto):
        return ["/".join(reversed(m.groups()))]
    return [" ".join(sem_acento(texto).split())]


@lru_cache(maxsize=256)
def _pista(padrao: str) -> re.Pattern[str]:
    return re.compile(padrao)


def _trechos(
    lidos: list[Texto], valores: list[str], assunto: dict[str, str]
) -> list[dict[str, Any]]:
    """Primeiro onde um dos valores em disputa está escrito; depois, onde se fala do assunto."""
    pista = assunto.get("pista")
    if onde := assunto.get("onde"):
        lidos = sorted(lidos, key=lambda t: t.onde != onde)  # o texto que mais costuma dizer
    buscas = [_pista(r"\b" + r"\s+".join(map(re.escape, v.split()))) for v in valores]
    if pista:
        buscas.append(_pista(pista))
    saida: list[dict[str, Any]] = []
    usados: list[tuple[int, int]] = []
    for padrao in buscas:
        for n, t in enumerate(lidos):
            m = padrao.search(t.forma[0])
            if m is None:
                continue
            if any(k == n and abs(p - m.start()) < ANTES for k, p in usados):
                break  # este pedaço já vai
            usados.append((n, m.start()))
            saida.append(t.trecho(m.start(), m.end()))
            break
        if len(saida) >= max(MAX_TRECHOS, len(valores)):
            return saida
    # Sobrou lugar: a menção seguinte, em outro texto.
    if pista and len(saida) < MAX_TRECHOS:
        for n, t in enumerate(lidos):
            if any(k == n for k, _ in usados) or (m := _pista(pista).search(t.forma[0])) is None:
                continue
            saida.append(t.trecho(m.start(), m.end()))
            if len(saida) >= MAX_TRECHOS:
                break
    return saida


def _da_evidencia(lidos: list[Texto], evidencia: str) -> list[dict[str, Any]]:
    procurado = " ".join(sem_acento(evidencia).split())
    if not procurado:
        return []
    padrao = _pista(r"\s+".join(map(re.escape, procurado.split())))
    for t in lidos:
        if m := padrao.search(t.forma[0]):
            return [t.trecho(m.start(), m.end())]
    return []


def _formato(forma: dict[str, Any] | None) -> str | list[Any] | None:
    if not forma:
        return None
    if "enum" in forma:
        return [v for v in forma["enum"] if v is not None]
    tipo = forma.get("type")
    tipos = {tipo} if isinstance(tipo, str) else set(tipo or ())
    if tipos & {"number", "integer"}:
        return "número, como 1234.56"
    if "boolean" in tipos:
        return [True, False]
    if "date" in str(forma.get("format")):
        return "AAAA-MM-DD"
    return None


def montar(
    consolidado: dict[str, Any], registros: list[Registro], bib: Biblioteca, vazios: list[str]
) -> dict[str, Any]:
    """As perguntas em aberto de um processo, cada uma com os trechos que ajudam a responder."""
    lidos = textos(registros, bib)
    pistas: dict[str, dict[str, str]] = {}
    for tipo in sorted(classificacao.tipos(bib)):
        pistas |= bib.schemas[tipo].documento.get(CHAVE) or {}
    aceitos = classificacao.campos_aceitos(bib)
    valores = classificacao.valores_de_indicador(bib)
    perguntas: list[dict[str, Any]] = []
    sem_trecho: list[str] = []

    def perguntar(pergunta: dict[str, Any], nome: str, trechos: list[dict[str, Any]]) -> None:
        if trechos:
            perguntas.append(
                {k: v for k, v in pergunta.items() if v is not None} | {"trechos": trechos}
            )
        else:
            sem_trecho.append(nome)

    for k in consolidado["conflitos"]:
        nome = k["campo"]
        formas = [f for v in k["valores"] for f in _formas(v["valor"])]
        opcoes = [{"valor": v["valor"], "fontes": v["fontes"]} for v in k["valores"]]
        achados = _trechos(lidos, formas, pistas.get(nome, {}))
        perguntar({"campo": nome, "por_que": "conflito", "opcoes": opcoes}, nome, achados)
    for nome in vazios:
        forma = aceitos.get(nome, (None, []))[0]
        achados = _trechos(lidos, [], pistas.get(nome, {}))
        perguntar({"campo": nome, "por_que": "falta", "formato": _formato(forma)}, nome, achados)
    for nome, i in consolidado["indicadores"].items():
        # Achado em texto corrido: é onde a regra mais erra.
        if i.get("inferido") and i.get("origem") != "ia":
            perguntar(
                {
                    "indicador": nome,
                    "por_que": "lido por regra",
                    "valor": i["valor"],
                    "data": i.get("data"),
                    "aceitos": valores.get(nome),
                },
                nome,
                _da_evidencia(lidos, str(i.get("evidencia") or "")),
            )
    for nome, p in pistas.items():
        if nome not in aceitos and nome not in consolidado["anotacoes"]:
            achados = _trechos(lidos, [], p)
            perguntar({"resposta": nome, "dica": p.get("dica")}, nome, achados)
    return {"perguntas": perguntas[:MAX_PERGUNTAS], "sem_trecho": sem_trecho}
