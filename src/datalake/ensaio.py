"""Ensaio de captura: algum parser entende isto? (D-132)

A amostra passa pelo mesmo caminho de uma captura de verdade (preparo, escolha do parser, schema,
número do processo) e nada é gravado: nem a captura, nem a ficha, nem a pendência. Com
``prever``, mostra também a ficha que sairia (D-185). ``ler_pagina`` e ``so_do_que_veio`` servem ao
software que contribui (D-232).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from . import audiencias, conhecimento, faltas, ligacoes, prazos
from .biblioteca import Biblioteca
from .chaves import parse_chave
from .config import Settings
from .consolidacao import Registro, consolidar
from .executor import Executor
from .ingestao import Entrada, Preparado, preparar
from .pipeline import E_LIXO, Resultado, _mesclar, fonte_do_fragmento, validar
from .simples import ficha_simples

MAX_AMOSTRAS = 20
MAX_FICHAS = 5
# Quando quem manda não diz o tipo, tenta estes: o parser deles prova que é a página dele. Os outros
# aceitam quase qualquer texto ou JSON, e um formato novo pareceria reconhecido.
# Publicação vem primeiro: é como os robôs mandam o DJEN, e o nome que ele dá a cada parte só entra
# na ficha quando nenhuma capa trouxe as partes (medido em capturas reais: evita parte repetida).
PAGINAS = ("publicacao", "captura", "capa")
_DICAS = {
    "invalido": "a captura seria recusada na entrada",
    "sem_script": "nenhum parser reconhece este formato: envie a captura, que vira pendência, e "
    "proponha um com preparar_reparo e propor_script",
    E_LIXO: "a captura seria descartada: não traz processo. Capture de novo",
    "ambiguo": "mais de um parser disputa este formato",
    "schema_invalido": "o parser leu, mas o resultado não passa no schema",
    "entidade_divergente": "o número dentro do conteúdo não é o da captura",
    "cnj_invalido": "o número do processo tem dígito errado",
}
DICAS_DO_SOFTWARE = {
    **_DICAS,
    "sem_script": "nenhum parser lê este formato ainda: ficou guardado, e a equipe recebeu a "
    "pendência. Confira se veio a página do processo, e não a de login. Dado já estruturado "
    "entra na hora no formato padrão (receita formato-padrao). Petição inicial precisa de tipo "
    "peticao-inicial",
    "ambiguo": "mais de um parser disputa este formato: informe tipo ou motor",
    "entidade_divergente": "o número dentro do conteúdo não é o que você informou",
    "excecao": "o parser reconheceu o formato e falhou ao ler: a equipe recebeu a pendência",
    "timeout": "a leitura passou do tempo: a equipe recebeu a pendência",
    "implausivel": "o parser leu, mas o resultado não parece um processo",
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


async def _ler(
    p: Preparado,
    tipo: str,
    entidade: str | None,
    dados: dict[str, Any] | None,
    bib: Biblioteca,
    executor: Executor,
) -> Resultado:
    """Escolhe o parser, roda e confere. ``entidade=None``: o número é o que estiver no conteúdo."""
    texto = p.corpo.decode("utf-8")
    if dados is not None:
        lido = {"status": "ok", "script": None, "versao": None, "sha": None, "dados": dados}
    else:
        candidatos = bib.candidatos(tipo, p.formato, p.entrada.motor)
        lido = await executor.executar(texto, candidatos)
    return await asyncio.to_thread(
        validar,
        bib.schemas,
        tipo,
        lido,
        entidade,
        entrada=texto,
        minimo=dados is None or bib.oficial(p.chave.fonte),
    )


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
    r = await _ler(p, p.chave.tipo, p.chave.entidade, dados, bib, executor)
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


def _nota(nome: str, regs: dict[str, Registro], c: dict[str, Any]) -> dict[str, Any]:
    """O mesmo que ``consultas.nota_entidade``, do que ainda não foi gravado."""
    listas = c.get("listas", {})
    movimentos, publicacoes = listas.get("movimentos", []), listas.get("publicacoes", [])
    nota: dict[str, Any] = {
        "entidade": nome,
        "consolidado": c,
        "tipos": sorted({r.tipo for r in regs.values()}),
        "intimacoes": prazos.intimacoes(publicacoes, guardar=10),
        "audiencias": audiencias.montar(movimentos, publicacoes, guardar=10),
        "ligados": ligacoes.lidos(nome, c),
    }
    nota["falta"] = faltas.da_ficha(nota)
    return nota


def _ficha(nota: dict[str, Any]) -> dict[str, Any]:
    """A ficha que o cliente leria, sem endereço de arquivo que não está na base."""
    ficha = ficha_simples(nota)
    for a in ficha["arquivos"]:
        a.pop("baixar", None)
        a.pop("ler", None)
    return ficha


def _cheia(ficha: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ficha.items() if v not in (None, "", [], {})}


def _juntar(
    regs: dict[str, Registro], bib: Biblioteca, nome: str, lidos: list[Lido]
) -> dict[str, Registro]:
    """O que a amostra traz por cima de ``regs``, como a publicação faria."""
    regs = dict(regs)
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
    return regs


async def notas_previstas(
    conn: AsyncConnection | None, bib: Biblioteca, nome: str, lidos: list[Lido]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """A nota do processo antes e depois do que chegou, sem gravar (D-310). Sem ``conn``, só com o
    que chegou: quem não lê a base não a vê por aqui."""
    regs: dict[str, Registro] = {}
    decisoes: dict[str, Any] = {}
    notas: list[dict[str, Any]] = []
    if conn is not None:
        regs = {r.chave: r for r in await conhecimento.registros_atuais(conn, nome)}
        decisoes = await conhecimento.resolucoes_de(conn, nome)
        notas = await conhecimento.anotacoes_atuais(conn, nome)

    def nota(r: dict[str, Registro]) -> dict[str, Any]:
        return _nota(nome, r, consolidar(list(r.values()), bib, decisoes, notas))

    antes = await asyncio.to_thread(nota, regs) if regs else None
    return antes, await asyncio.to_thread(nota, _juntar(regs, bib, nome, lidos))


async def _prever(
    conn: AsyncConnection | None, bib: Biblioteca, nome: str, lidos: list[Lido]
) -> dict[str, Any]:
    """Junta o que a amostra traz ao que a base já tem deste processo, como a publicação faria.
    Sem ``conn``, só com a amostra: quem não lê a base não a vê por aqui."""
    era, fica = await notas_previstas(conn, bib, nome, lidos)
    antes = _cheia(_ficha(era)) if era else {}
    depois = _cheia(_ficha(fica))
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


async def ler_pagina(
    bib: Biblioteca,
    executor: Executor,
    settings: Settings,
    entrada: Entrada,
    numero: str,
    tipo: str | None,
) -> tuple[Preparado, Resultado]:
    """Lê uma página sem gravar. A chave da entrada chega só com a fonte e sai completa."""
    fonte = entrada.chave
    entrada.chave = f"{fonte}:{numero}:{tipo or PAGINAS[0]}"
    p = await asyncio.to_thread(preparar, entrada, settings)
    r = Resultado(motivo="sem_script")
    for t in [tipo] if tipo else PAGINAS:
        if not bib.candidatos(t, p.formato, entrada.motor):
            continue
        r = await _ler(p, t, numero, None, bib, executor)
        if r.motivo not in ("sem_script", E_LIXO):  # lixo num tipo pode ser página de outro
            entrada.chave = f"{fonte}:{numero}:{t}"
            p.chave = parse_chave(entrada.chave)
            break
    return p, r


def nota_do_que_veio(bib: Biblioteca, nome: str, lidos: list[Lido]) -> dict[str, Any] | None:
    """O processo só pelo que chegou nesta chamada. Não recebe conexão: em segredo de justiça,
    não há como mostrar o que outro mandou (D-233)."""
    regs = _juntar({}, bib, nome, lidos)
    if not regs:
        return None
    # O que falta num processo em segredo não se resolve pedindo (D-114).
    return {**_nota(nome, regs, consolidar(list(regs.values()), bib)), "falta": []}


def so_do_que_veio(bib: Biblioteca, nome: str, lidos: list[Lido]) -> dict[str, Any] | None:
    nota = nota_do_que_veio(bib, nome, lidos)
    return None if nota is None else _ficha(nota)


def resumo(teste: dict[str, Any]) -> dict[str, Any]:
    """O que fica guardado com a versão do coletor: o resultado, nunca a amostra."""
    return {
        "quando": time.time(),
        "entendidas": teste["entendidas"],
        "total": teste["total"],
        "parsers": sorted({i["parser"] for i in teste["itens"] if i.get("parser")}),
        "motivos": sorted({i["motivo"] for i in teste["itens"] if i.get("motivo")}),
    }
