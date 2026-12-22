"""Ensaio de captura: algum parser entende isto? (D-132)

A amostra passa pelo mesmo caminho de uma captura de verdade (preparo, escolha do parser, schema,
número do processo) e nada é gravado: nem a captura, nem a ficha, nem a pendência.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from .biblioteca import Biblioteca
from .config import Settings
from .executor import Executor
from .ingestao import Entrada, preparar
from .pipeline import validar

MAX_AMOSTRAS = 20
_DICAS = {
    "invalido": "a captura seria recusada na entrada",
    "sem_script": "nenhum parser reconhece este formato: envie a captura, que vira pendência, e "
    "proponha um com preparar_reparo e propor_script",
    "ambiguo": "mais de um parser disputa este formato",
    "schema_invalido": "o parser leu, mas o resultado não passa no schema",
    "entidade_divergente": "o número dentro do conteúdo não é o da captura",
    "cnj_invalido": "o número do processo tem dígito errado",
}


def _traz(dados: Any) -> dict[str, Any]:
    """O que o parser tirou, sem o conteúdo: campos preenchidos e quantos itens em cada lista."""
    if not isinstance(dados, dict):
        return {}
    cheios = {k: v for k, v in dados.items() if v not in (None, "", [], {})}
    return {
        "campos": sorted(k for k, v in cheios.items() if not isinstance(v, list)),
        "listas": {k: len(v) for k, v in sorted(cheios.items()) if isinstance(v, list)},
    }


async def _um(
    entrada: Entrada, bib: Biblioteca, executor: Executor, settings: Settings
) -> dict[str, Any]:
    saida: dict[str, Any] = {"chave": entrada.chave, "entendida": False}
    try:
        p = await asyncio.to_thread(preparar, entrada, settings)
    except ValueError as exc:
        return {**saida, "motivo": "invalido", "erro": str(exc), "dica": _DICAS["invalido"]}
    saida |= {"chave": p.chave.texto, "formato": p.formato}
    texto = p.corpo.decode("utf-8")
    candidatos = bib.candidatos(p.chave.tipo, p.formato, entrada.motor)
    lido = await executor.executar(texto, candidatos)
    if lido["status"] == "interrompido":  # outro item derrubou o processo: não é culpa deste
        lido = await executor.executar(texto, candidatos)
    r = await asyncio.to_thread(
        validar, bib.schemas, p.chave.tipo, lido, p.chave.entidade, entrada=texto
    )
    if r.script:
        saida["parser"] = f"{r.script}@{r.script_versao}"
    if r.motivo is not None:
        saida |= {"motivo": r.motivo, "erro": r.erro}
        if dica := _DICAS.get(r.motivo):
            saida["dica"] = dica
        return saida
    return {
        **saida,
        "entendida": True,
        "traz": {f.tipo: _traz(f.dados) for f in r.fragmentos or []},
        "avisos": r.avisos[:10],
    }


async def testar(
    bib: Biblioteca, executor: Executor, settings: Settings, entradas: list[Entrada]
) -> dict[str, Any]:
    itens = [await _um(e, bib, executor, settings) for e in entradas]
    return {"entendidas": sum(i["entendida"] for i in itens), "total": len(itens), "itens": itens}


def resumo(teste: dict[str, Any]) -> dict[str, Any]:
    """O que fica guardado com a versão do coletor: o resultado, nunca a amostra."""
    return {
        "quando": time.time(),
        "entendidas": teste["entendidas"],
        "total": teste["total"],
        "parsers": sorted({i["parser"] for i in teste["itens"] if i.get("parser")}),
        "motivos": sorted({i["motivo"] for i in teste["itens"] if i.get("motivo")}),
    }
