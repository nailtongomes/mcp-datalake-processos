"""Ensaio de captura: algum parser entende isto? (D-132)

A amostra passa pelo mesmo caminho de uma captura de verdade (preparo, escolha do parser, schema,
número do processo) e nada é gravado: nem a captura, nem a ficha, nem a pendência. Com
``prever``, mostra também a ficha que sairia (D-185). ``analisar`` faz o mesmo para quem só quer a
ficha do que mandou, e nem abre o banco (D-232).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from . import audiencias, conhecimento, faltas, ligacoes, prazos
from .biblioteca import Biblioteca, ler_caminho
from .chaves import normalizar_entidade, parse_chave, problema_cnj
from .config import Settings
from .consolidacao import Registro, consolidar
from .executor import Executor
from .ingestao import Entrada, ItemInvalido, Preparado, preparar
from .pipeline import Resultado, _mesclar, fonte_do_fragmento, validar
from .simples import ficha_simples

MAX_AMOSTRAS = 20
MAX_FICHAS = 5
# Sem o tipo, a análise tenta estes: o parser deles prova que é a página dele. Os outros aceitam
# quase qualquer texto ou JSON, e um formato novo pareceria reconhecido.
PAGINAS = ("captura", "capa", "publicacao")
SEM_NUMERO = "sem-numero"
_DICAS = {
    "invalido": "a captura seria recusada na entrada",
    "sem_script": "nenhum parser reconhece este formato: envie a captura, que vira pendência, e "
    "proponha um com preparar_reparo e propor_script",
    "ambiguo": "mais de um parser disputa este formato",
    "schema_invalido": "o parser leu, mas o resultado não passa no schema",
    "entidade_divergente": "o número dentro do conteúdo não é o da captura",
    "cnj_invalido": "o número do processo tem dígito errado",
}
COMPLETA, PARCIAL, NAO_LIDA = "completa", "parcial", "nao_lida"
NAO_RECONHECIDA = "nao_reconhecida"
_DICAS_ANALISE = {
    **_DICAS,
    "sem_script": "nenhum parser lê este formato ainda. Mande a quem cuida do datalake o sistema, "
    "o formato e a assinatura; confira também se veio a página do processo, e não a de login",
    "ambiguo": "mais de um parser disputa este formato: informe tipo ou motor",
    "entidade_divergente": "o número dentro do conteúdo não é o que você informou",
    "excecao": "o parser reconheceu o formato e falhou ao ler: a página pode ter mudado",
    "timeout": "a leitura passou do tempo: mande um trecho menor",
    "implausivel": "o parser leu, mas o resultado não parece um processo",
    "sem_dados": "o formato é conhecido, mas a resposta da fonte veio sem dado do processo",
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
        if lido["status"] == "interrompido":  # outro item derrubou o processo: não é culpa deste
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


def _ficha(nome: str, regs: dict[str, Registro], c: dict[str, Any]) -> dict[str, Any]:
    """A ficha que o cliente leria, sem endereço de arquivo que não está na base."""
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

    def ficha(r: dict[str, Registro]) -> dict[str, Any]:
        return _cheia(_ficha(nome, r, consolidar(list(r.values()), bib, decisoes, notas)))

    antes = await asyncio.to_thread(ficha, regs) if regs else {}
    depois = await asyncio.to_thread(ficha, _juntar(regs, bib, nome, lidos))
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


def _numero(r: Resultado) -> str | None:
    """O número do processo que está no próprio conteúdo."""
    for f in r.fragmentos or []:
        campo = f.schema.campos.get("numero")
        valor = ler_caminho(f.dados, campo.caminho) if campo and not campo.lista else None
        if isinstance(valor, str) and valor.strip():
            return normalizar_entidade(valor)
    return None


async def analisar(
    bib: Biblioteca,
    executor: Executor,
    settings: Settings,
    fonte: str,
    entrada: Entrada,
    numero: str | None = None,
    tipo: str | None = None,
) -> dict[str, Any]:
    """A ficha só do que veio nesta chamada, e o que não deu para ler (D-232). Não recebe conexão:
    não há como misturar, mostrar nem gravar o que está na base."""
    entrada.chave = f"{fonte}:{numero or SEM_NUMERO}:{tipo or PAGINAS[0]}"
    p = await asyncio.to_thread(preparar, entrada, settings)
    if tipo and tipo not in bib.schemas:
        raise ItemInvalido(f"tipo {tipo!r} não existe: omita, ou use um de GET /v1/biblioteca")
    pedido = p.chave.entidade if numero else None
    r, lido_como = Resultado(motivo="sem_script"), None
    for t in [p.chave.tipo] if tipo else PAGINAS:
        if not bib.candidatos(t, p.formato, entrada.motor):
            continue
        r = await _ler(p, t, pedido, None, bib, executor)
        if r.motivo != "sem_script":
            lido_como = t
            break
    diagnostico: dict[str, Any] = {
        "formato": p.formato,
        "assinatura": p.assinatura[:12],
        "tipo": lido_como,
        "parser": f"{r.script}@{r.script_versao}" if r.script else None,
        "motivo": r.motivo,
        "erro": r.erro,
        "dica": _DICAS_ANALISE.get(r.motivo or ""),
        "traz": {},
        "avisos": r.avisos[:10],
        "falta": [],
    }
    saida = {"situacao": NAO_LIDA, "diagnostico": diagnostico, "ficha": None}
    if p.truncado_de:
        diagnostico["avisos"].append(f"cortado: só os primeiros {len(p.corpo)} bytes foram lidos")
    if r.motivo == "sem_script":
        lidos = {
            s.nome
            for s in bib.scripts.values()
            if s.tipo in ([tipo] if tipo else PAGINAS)
            and (not s.formatos or p.formato in s.formatos)
        }
        diagnostico["conhecidos"] = sorted(lidos)
        if not tipo:
            diagnostico["dica"] += ". Se é uma petição inicial, mande tipo peticao-inicial"
        return {**saida, "situacao": NAO_RECONHECIDA}
    if r.motivo is None and not r.fragmentos:
        diagnostico |= {"motivo": "sem_dados", "dica": _DICAS_ANALISE["sem_dados"]}
    if diagnostico["motivo"]:
        return saida
    achado = pedido or _numero(r)
    nome = achado or SEM_NUMERO
    if not pedido and achado and (problema := problema_cnj(achado)):
        diagnostico["avisos"].append(f"número do processo: {problema}")

    def montar() -> dict[str, Any]:
        regs = _juntar({}, bib, nome, [(entrada, p.chave.fonte, nome, r)])
        return _ficha(nome, regs, consolidar(list(regs.values()), bib))

    ficha = await asyncio.to_thread(montar)
    if not achado:
        ficha["numero"] = None
        ficha["falta"].insert(
            0, {"codigo": "numero", "o_que": "o número do processo", "peca": None}
        )
    diagnostico["traz"] = {f.tipo: _traz(f.dados) for f in r.fragmentos or []}
    diagnostico["falta"] = [f["o_que"] for f in ficha["falta"]]
    return {**saida, "situacao": PARCIAL if ficha["falta"] else COMPLETA, "ficha": ficha}


def resumo(teste: dict[str, Any]) -> dict[str, Any]:
    """O que fica guardado com a versão do coletor: o resultado, nunca a amostra."""
    return {
        "quando": time.time(),
        "entendidas": teste["entendidas"],
        "total": teste["total"],
        "parsers": sorted({i["parser"] for i in teste["itens"] if i.get("parser")}),
        "motivos": sorted({i["motivo"] for i in teste["itens"] if i.get("motivo")}),
    }
