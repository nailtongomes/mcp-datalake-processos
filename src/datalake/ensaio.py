"""Ensaio de captura: algum parser entende isto? (D-132)

A amostra passa pelo mesmo caminho de uma captura de verdade (preparo, escolha do parser, schema,
número do processo) e nada é gravado: nem a captura, nem a ficha, nem a pendência. Com
``prever``, mostra também a ficha que sairia (D-185).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from . import conhecimento, faltas
from .biblioteca import Biblioteca
from .chaves import parse_chave
from .config import Settings
from .consolidacao import Registro, consolidar
from .executor import Executor
from .ingestao import Entrada, preparar
from .pipeline import Resultado, _mesclar, fonte_do_fragmento, validar
from .simples import ficha_simples

MAX_AMOSTRAS = 20
MAX_FICHAS = 5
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


Lido = tuple[Entrada, str, str, Resultado]  # com a fonte e o processo, já normalizados


async def _um(
    entrada: Entrada,
    dados: dict[str, Any] | None,
    bib: Biblioteca,
    executor: Executor,
    settings: Settings,
) -> tuple[dict[str, Any], Lido | None]:
    """``dados``: já no formato do schema, sem parser (o que vai por ``/v1/classificados``)."""
    saida: dict[str, Any] = {"chave": entrada.chave, "entendida": False}
    try:
        p = await asyncio.to_thread(preparar, entrada, settings)
    except ValueError as exc:
        return {**saida, "motivo": "invalido", "erro": str(exc), "dica": _DICAS["invalido"]}, None
    saida |= {"chave": p.chave.texto, "formato": p.formato, "assinatura": p.assinatura[:12]}
    texto = p.corpo.decode("utf-8")
    if dados is not None:
        lido = {"status": "ok", "script": None, "versao": None, "sha": None, "dados": dados}
    else:
        candidatos = bib.candidatos(p.chave.tipo, p.formato, entrada.motor)
        lido = await executor.executar(texto, candidatos)
        if lido["status"] == "interrompido":  # outro item derrubou o processo: não é culpa deste
            lido = await executor.executar(texto, candidatos)
    r = await asyncio.to_thread(
        validar,
        bib.schemas,
        p.chave.tipo,
        lido,
        p.chave.entidade,
        entrada=texto,
        minimo=dados is None or bib.oficial(p.chave.fonte),
    )
    if r.script:
        saida["parser"] = f"{r.script}@{r.script_versao}"
    if r.motivo is not None:
        saida |= {"motivo": r.motivo, "erro": r.erro}
        if dica := _DICAS.get(r.motivo):
            saida["dica"] = dica
        return saida, None
    return {
        **saida,
        "entendida": True,
        "traz": {f.tipo: _traz(f.dados) for f in r.fragmentos or []},
        "avisos": r.avisos[:10],
    }, (entrada, p.chave.fonte, p.chave.entidade, r)


def _ficha(nome: str, regs: dict[str, Registro], c: dict[str, Any]) -> dict[str, Any]:
    """A ficha que o cliente leria, sem o que está vazio nem endereço de arquivo não enviado."""
    nota: dict[str, Any] = {
        "entidade": nome,
        "consolidado": c,
        "tipos": sorted({r.tipo for r in regs.values()}),
    }
    nota["falta"] = faltas.da_ficha(nota)
    ficha = ficha_simples(nota)
    for a in ficha["arquivos"]:
        a.pop("baixar", None)
        a.pop("ler", None)
    return {k: v for k, v in ficha.items() if v not in (None, "", [], {})}


async def _prever(
    conn: AsyncConnection | None, bib: Biblioteca, nome: str, lidos: list[Lido]
) -> dict[str, Any]:
    """Junta o que a amostra traz ao que a base já tem deste processo, como a publicação faria.
    Sem ``conn``, só com a amostra: quem não lê a base não a vê por aqui."""
    regs: dict[str, Registro] = {}
    decisoes: dict[str, Any] = {}
    notas: list[dict[str, Any]] = []
    if conn is not None:
        regs = {r.chave: r for r in await conhecimento.registros_atuais(conn, nome)}
        decisoes = await conhecimento.resolucoes_de(conn, nome)
        notas = await conhecimento.anotacoes_atuais(conn, nome)
    antes = (
        _ficha(nome, regs, consolidar(list(regs.values()), bib, decisoes, notas)) if regs else {}
    )
    agora = time.time()
    for entrada, fonte_envio, _, r in lidos:
        quando = entrada.capturado_em.timestamp() if entrada.capturado_em else agora
        for f in r.fragmentos or []:
            fonte = fonte_do_fragmento(f, fonte_envio, bib)
            chave = parse_chave(f"{fonte}:{nome}:{f.tipo}").texto
            atual, dados, instante = regs.get(chave), f.dados, quando
            acumula = bool(f.schema.documento.get("x-acumular"))
            # As mesmas regras de ``pipeline._publicar_fragmento``.
            if atual and quando < atual.publicado_em:
                if not (f.schema.colecao or (entrada.historico and acumula)):
                    continue  # mais velha que a da base: não a substitui
                dados, instante = _mesclar(dados, atual.dados, f.schema), atual.publicado_em
            elif f.schema.colecao or (atual and acumula):
                dados = _mesclar(atual.dados if atual else {}, dados, f.schema)
            regs[chave] = Registro(chave, fonte, f.tipo, dados, instante, externo=r.script is None)
    depois = _ficha(nome, regs, consolidar(list(regs.values()), bib, decisoes, notas))
    a, d = antes.get("dados", {}), depois.get("dados", {})
    return {
        "numero": nome,
        "ja_existia": bool(antes) if conn is not None else None,
        "ganha": sorted(k for k in d if k not in a),
        "muda": {k: {"antes": a[k], "depois": d[k]} for k in sorted(a) if k in d and a[k] != d[k]},
        "falta": [f["o_que"] for f in depois.pop("falta", [])],
        "ficha": depois,
    }


async def testar(
    bib: Biblioteca,
    executor: Executor,
    settings: Settings,
    entradas: list[Entrada],
    dados: list[dict[str, Any] | None] | None = None,
) -> tuple[dict[str, Any], dict[str, list[Lido]]]:
    """O resultado de cada amostra e, por processo, o que foi lido (para ``prever``)."""
    itens, por_processo = [], dict[str, list[Lido]]()
    for e, d in zip(entradas, dados or [None] * len(entradas), strict=True):
        item, lido = await _um(e, d, bib, executor, settings)
        itens.append(item)
        if lido:
            por_processo.setdefault(lido[2], []).append(lido)
    entendidas = sum(i["entendida"] for i in itens)
    return {"entendidas": entendidas, "total": len(itens), "itens": itens}, por_processo


async def prever(
    conn: AsyncConnection | None, bib: Biblioteca, por_processo: dict[str, list[Lido]]
) -> list[dict[str, Any]]:
    """Como ficaria a ficha dos primeiros processos (D-185). Nada é gravado."""
    nomes = list(por_processo)[:MAX_FICHAS]
    return [await _prever(conn, bib, n, por_processo[n]) for n in nomes]


def resumo(teste: dict[str, Any]) -> dict[str, Any]:
    """O que fica guardado com a versão do coletor: o resultado, nunca a amostra."""
    return {
        "quando": time.time(),
        "entendidas": teste["entendidas"],
        "total": teste["total"],
        "parsers": sorted({i["parser"] for i in teste["itens"] if i.get("parser")}),
        "motivos": sorted({i["motivo"] for i in teste["itens"] if i.get("motivo")}),
    }
