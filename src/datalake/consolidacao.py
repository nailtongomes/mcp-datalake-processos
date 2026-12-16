"""Visão consolidada de uma entidade: várias fontes sujas, uma leitura organizada (D-20).

Função pura (sem banco): recebe a última versão limpa de cada chave da entidade e devolve

- ``campos``: um valor por campo (``x-entidade`` nos schemas), escolhido pela resolução do
  curador ou pela prioridade das fontes, com as fontes que concordam e as alternativas;
- ``conflitos``: campos em que as fontes discordam e ninguém resolveu;
- ``listas``: itens de listas (partes, publicações, movimentos) juntados entre fontes pela
  chave declarada, com ``fontes`` e as ``divergencias`` de cada item.

Comparação tolerante: sem acento, sem caixa, sem pontuação; números arredondados em centavos.
"BANCO FICTICIO S/A" e "Banco Ficticio S.A." concordam; 43442.95 e 43442.950 também.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from .biblioteca import Biblioteca, ler_caminho

_NAO_ALNUM = re.compile(r"[^0-9a-z]+")


@dataclass(frozen=True)
class Registro:
    chave: str
    fonte: str
    tipo: str
    dados: Any
    publicado_em: float


def normalizar(valor: Any) -> str:
    """Forma de comparação. Não é a forma exibida: essa continua a da fonte escolhida."""
    if isinstance(valor, bool):
        return str(valor).lower()
    if isinstance(valor, int | float):
        return f"{float(valor):.2f}"
    if isinstance(valor, str):
        sem_acento = unicodedata.normalize("NFKD", valor)
        sem_acento = "".join(c for c in sem_acento if not unicodedata.combining(c))
        return _NAO_ALNUM.sub(" ", sem_acento.casefold()).strip()
    return repr(valor)


def comparavel(valor: Any) -> str:
    """Forma usada para dizer se duas fontes concordam: ``normalizar`` sem espaços, para
    "00.000.000/0001-91" e "00000000000191", ou "S/A" e "SA", serem o mesmo valor."""
    return normalizar(valor).replace(" ", "")


def _chave_item(item: dict[str, Any], campos: tuple[str, ...]) -> str | None:
    """Primeiro subcampo preenchido; espaços somem para documento com e sem máscara casarem."""
    for campo in campos:
        valor = item.get(campo)
        if valor not in (None, "", []):
            return f"{campo}={comparavel(valor)}"
    return None


def _vazio(valor: Any) -> bool:
    return valor is None or valor == "" or valor == [] or valor == {}


class _Ordem:
    def __init__(self, prioridade: list[str]) -> None:
        self.posicao = {f: i for i, f in enumerate(prioridade)}

    def __call__(self, r: Registro) -> tuple[int, str, float]:
        # Fonte da lista primeiro; desconhecidas depois, por nome; empate: a mais recente.
        return (self.posicao.get(r.fonte, len(self.posicao)), r.fonte, -r.publicado_em)


def consolidar(
    registros: list[Registro],
    bib: Biblioteca,
    resolucoes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    resolucoes = resolucoes or {}
    ordenados = sorted(registros, key=_Ordem(bib.prioridade_fontes))

    # --- Campos simples -------------------------------------------------------------------
    candidatos: dict[str, list[tuple[Any, Registro]]] = {}
    for r in ordenados:
        schema = bib.schemas.get(r.tipo)
        if schema is None:
            continue
        for campo, caminho in schema.campos.items():
            valor = ler_caminho(r.dados, caminho)
            if not _vazio(valor):
                candidatos.setdefault(campo, []).append((valor, r))

    campos: dict[str, Any] = {}
    conflitos: list[dict[str, Any]] = []
    for campo, lista in sorted(candidatos.items()):
        grupos: dict[str, dict[str, Any]] = {}
        for valor, r in lista:  # já na ordem de prioridade
            g = grupos.setdefault(comparavel(valor), {"valor": valor, "fontes": []})
            if r.fonte not in g["fontes"]:
                g["fontes"].append(r.fonte)
        valores = list(grupos.values())
        escolhido = valores[0]
        saida: dict[str, Any] = {
            "valor": escolhido["valor"],
            "fonte": escolhido["fontes"][0],
            "fontes": escolhido["fontes"],
            "conflito": len(valores) > 1,
            "alternativas": valores[1:],
        }
        resolucao = resolucoes.get(campo)
        if resolucao is not None:
            vistos = set(resolucao.get("valores_vistos") or [])
            novos = [v for k, v in grupos.items() if k not in vistos]
            saida.update(
                valor=resolucao["valor"],
                fonte="curador",
                fontes=grupos.get(comparavel(resolucao["valor"]), {"fontes": []})["fontes"],
                alternativas=[
                    v for v in valores if comparavel(v["valor"]) != comparavel(resolucao["valor"])
                ],
                resolvido_por=resolucao.get("autor"),
                # Valor que nenhuma fonte trazia quando o curador decidiu: a dúvida volta.
                conflito=bool(novos),
            )
        campos[campo] = saida
        if saida["conflito"]:
            conflitos.append(
                {
                    "campo": campo,
                    "escolhido": saida["valor"],
                    "criterio": "resolução desatualizada" if resolucao else "prioridade da fonte",
                    "valores": valores,
                }
            )

    # --- Listas ---------------------------------------------------------------------------
    listas: dict[str, list[dict[str, Any]]] = {}
    ordem_lista: dict[str, str | None] = {}
    for r in ordenados:
        schema = bib.schemas.get(r.tipo)
        if schema is None:
            continue
        for nome, regra in schema.listas.items():
            itens = ler_caminho(r.dados, regra.caminho)
            if not isinstance(itens, list):
                continue
            if schema.colecao and schema.colecao.campo == regra.caminho:
                ordem_lista.setdefault(nome, schema.colecao.ordem)
            destino = listas.setdefault(nome, [])
            indice = {x["_k"]: x for x in destino}
            for item in itens:
                if not isinstance(item, dict):
                    continue
                k = _chave_item(item, regra.chave)
                atual = indice.get(k) if k else None
                if atual is None:
                    novo = {**item, "fontes": [r.fonte], "_k": k}
                    destino.append(novo)
                    if k:
                        indice[k] = novo
                    continue
                if r.fonte not in atual["fontes"]:
                    atual["fontes"].append(r.fonte)
                for sub, valor in item.items():
                    if _vazio(valor) or isinstance(valor, list | dict):
                        continue
                    if _vazio(atual.get(sub)):
                        atual[sub] = valor  # completa o que a fonte prioritária não trouxe
                    elif comparavel(atual[sub]) != comparavel(valor):
                        variantes = atual.setdefault("divergencias", {}).setdefault(sub, [])
                        if valor not in variantes:
                            variantes.append(valor)
    for nome, itens in listas.items():
        for item in itens:
            item.pop("_k", None)
        campo_ordem = ordem_lista.get(nome)
        if campo_ordem:
            itens.sort(key=lambda x, c=campo_ordem: str(x.get(c) or ""))  # type: ignore[misc]

    fontes = sorted({r.fonte for r in registros})
    return {
        "fontes": fontes,
        "campos": campos,
        "conflitos": conflitos,
        "listas": listas,
    }


def texto_busca(consolidado: dict[str, Any]) -> str:
    """Texto normalizado para a busca da lista de entidades (partes, classe, órgão...)."""
    pedacos: list[str] = []
    for info in consolidado["campos"].values():
        if isinstance(info["valor"], str):
            pedacos.append(info["valor"])
    for item in consolidado["listas"].get("partes", []):
        pedacos.append(str(item.get("nome") or ""))
        pedacos.append(str(item.get("documento") or ""))
    return " | ".join(normalizar(p) for p in pedacos if p)[:4000]
