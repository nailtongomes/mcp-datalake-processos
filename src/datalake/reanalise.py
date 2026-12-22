"""Reanálise de uma ficha e backtest de script (D-39).

Dado de tribunal não é confiável e script tem bug. Quando um script é corrigido (ou uma regra de
plausibilidade entra), o que já foi publicado com a versão antiga continua errado: o worker só
classifica o que chega. A reanálise refaz uma entidade a partir dos corpos guardados:

1. reexecuta os scripts **atuais** sobre cada captura já tratada do processo (em ordem);
2. refaz cada chave do zero: coleção pela união dos itens (D-19), o resto pela captura mais
   nova. Lixo que agora cai na quarentena simplesmente não entra;
3. compara com a versão publicada e devolve a diferença por chave. ``aplicar`` grava uma versão
   nova só onde mudou e reconsolida a entidade, com auditoria.

Uma chave só é refeita quando **todas** as capturas que a publicaram puderam ser reexecutadas.
Corpo já apagado pela retenção (D-05) ou classificação feita por fora (D-12) deixam a chave
``incompleta``: ela não é tocada, e a resposta sugere as peças a pedir de novo aos robôs (D-35).
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import conhecimento, estados
from .biblioteca import Biblioteca, Candidato, Schema, Script
from .chaves import normalizar_entidade, parse_chave
from .conhecimento import EXTERNO, atualizar_entidade
from .consolidacao import Registro, consolidar
from .db import Database
from .executor import Executor
from .hashing import hash_limpo
from .isolamento import Isolado
from .pipeline import (
    NaoEncontrado,
    Resultado,
    _herdar_acessos,
    _mesclar,
    carregar_corpo,
    fonte_do_fragmento,
    validar,
)
from .schema import auditoria, brutos, limpos

MAX_DIFERENCAS = 20  # campos e ids listados por chave; o total vem sempre


@dataclass
class _Acumulado:
    tipo: str
    fonte: str
    schema: Schema
    dados: Any = None
    bruto_id: int = 0
    instante: float = 0
    r: Resultado | None = None


@dataclass
class _Captura:
    id: int
    chave: str
    tipo: str
    formato: str
    motor: str | None
    texto: str | None
    externa: bool
    instante: float
    resultado: Resultado | None = None


@dataclass
class _Atual:
    versao: int
    hash: str
    dados: Any
    contribuintes: set[int] = field(default_factory=set)


def _diferenca(atual: Any, novo: Any, schema: Schema) -> dict[str, Any]:
    if not isinstance(atual, dict) or not isinstance(novo, dict):
        return {"campos": ["(raiz)"]}
    campos = sorted(k for k in set(atual) | set(novo) if atual.get(k) != novo.get(k))
    saida: dict[str, Any] = {"campos": campos[:MAX_DIFERENCAS]}
    c = schema.colecao
    if c is not None and c.campo in campos:
        ids_a = {str(x.get(c.id)) for x in atual.get(c.campo) or [] if isinstance(x, dict)}
        ids_n = {str(x.get(c.id)) for x in novo.get(c.campo) or [] if isinstance(x, dict)}
        saida["itens_novos"] = len(ids_n - ids_a)
        saida["itens_removidos"] = len(ids_a - ids_n)
        saida["ids_removidos"] = sorted(ids_a - ids_n)[:MAX_DIFERENCAS]
    return saida


async def _ler(conn: AsyncConnection, entidade: str) -> tuple[list[_Captura], dict[str, _Atual]]:
    linhas = (
        await conn.execute(
            select(
                brutos.c.id,
                brutos.c.chave,
                brutos.c.tipo,
                brutos.c.formato,
                brutos.c.motor,
                brutos.c.hash_bruto,
                brutos.c.script,
                func.coalesce(brutos.c.capturado_em, brutos.c.recebido_em).label("instante"),
            )
            .where(brutos.c.entidade == entidade, brutos.c.estado.in_(estados.TRATADOS))
            .order_by(func.coalesce(brutos.c.capturado_em, brutos.c.recebido_em), brutos.c.id)
        )
    ).all()
    capturas = []
    for b in linhas:
        externa = bool(b.script and b.script.startswith(EXTERNO))
        texto = None if externa else await carregar_corpo(conn, b.hash_bruto)
        capturas.append(
            _Captura(b.id, b.chave, b.tipo, b.formato, b.motor, texto, externa, b.instante)
        )
    atuais: dict[str, _Atual] = {}
    for v in (
        await conn.execute(
            select(
                limpos.c.chave,
                limpos.c.versao,
                limpos.c.hash_limpo,
                limpos.c.dados,
                limpos.c.bruto_id,
            )
            .where(limpos.c.entidade == entidade)
            .order_by(limpos.c.chave, limpos.c.versao)
        )
    ).all():
        a = atuais.setdefault(v.chave, _Atual(v.versao, v.hash_limpo, v.dados))
        a.versao, a.hash, a.dados = v.versao, v.hash_limpo, v.dados
        a.contribuintes.add(v.bruto_id)
    return capturas, atuais


async def reanalisar(
    db: Database,
    bib: Biblioteca,
    executor: Executor,
    entidade: str,
    aplicar: bool = False,
    quem: str = "sistema",
) -> dict[str, Any]:
    entidade = normalizar_entidade(entidade)
    async with db.leitura() as conn:
        capturas, atuais = await _ler(conn, entidade)
    if not capturas and not atuais:
        raise NaoEncontrado(f"nenhuma captura tratada de {entidade}")

    # 1. Reexecuta (fora de transação: o executor pode levar segundos).
    for c in capturas:
        if c.texto is None:
            continue
        execucao = await executor.executar(c.texto, bib.candidatos(c.tipo, c.formato, c.motor))
        c.resultado = validar(bib.schemas, c.tipo, execucao, entidade, entrada=c.texto)

    # 2. Refaz cada chave do zero, na ordem das capturas.
    novos: dict[str, _Acumulado] = {}
    for c in capturas:
        r = c.resultado
        if r is None or r.motivo is not None or r.fragmentos is None:
            continue
        fonte_bruto = c.chave.split(":", 1)[0]
        for f in r.fragmentos:
            fonte = fonte_do_fragmento(f, fonte_bruto, bib)
            chave = parse_chave(f"{fonte}:{entidade}:{f.tipo}").texto
            acc = novos.setdefault(chave, _Acumulado(f.tipo, fonte, f.schema))
            if f.schema.colecao is not None or f.schema.documento.get("x-acumular"):
                acc.dados = _mesclar(acc.dados or {}, f.dados, f.schema)
            else:
                acc.dados = f.dados
            acc.instante = c.instante
            acc.bruto_id, acc.r, acc.schema = c.id, r, f.schema

    reexecutadas = {c.id for c in capturas if c.resultado is not None}
    sem_corpo = [c.id for c in capturas if c.texto is None and not c.externa]
    externas = [c.id for c in capturas if c.externa]
    chaves: list[dict[str, Any]] = []
    a_gravar: list[tuple[str, _Acumulado, int | None]] = []
    for chave in sorted(set(atuais) | set(novos)):
        atual, novo = atuais.get(chave), novos.get(chave)
        item: dict[str, Any] = {"chave": chave, "versao_atual": atual.versao if atual else None}
        faltam = sorted(atual.contribuintes - reexecutadas) if atual else []
        if faltam:
            item |= {"situacao": "incompleta", "capturas_sem_reanalise": faltam[:MAX_DIFERENCAS]}
        elif novo is None:
            # Toda captura que a publicou agora falha: a chave fica como está, para decidir.
            item["situacao"] = "sem_dados_validos"
        elif atual is None:
            item["situacao"] = "nova"
            a_gravar.append((chave, novo, None))
        elif hash_limpo(novo.dados, novo.schema.volateis) == atual.hash:
            item["situacao"] = "igual"
        else:
            item |= {"situacao": "muda", **_diferenca(atual.dados, novo.dados, novo.schema)}
            a_gravar.append((chave, novo, atual.versao))
        chaves.append(item)

    falhas = [
        {"bruto_id": c.id, "motivo": c.resultado.motivo, "erro": c.resultado.erro}
        for c in capturas
        if c.resultado is not None and c.resultado.motivo is not None
    ]
    incompletos = {x["chave"].split(":")[-1] for x in chaves if x["situacao"] == "incompleta"}
    pecas = sorted(n for n, p in bib.pecas.items() if incompletos & set(p.tipos))
    saida: dict[str, Any] = {
        "entidade": entidade,
        "aplicado": False,
        "capturas": {
            "total": len(capturas),
            "reexecutadas": len(reexecutadas),
            "sem_corpo": len(sem_corpo),
            "externas": len(externas),
            "falharam": falhas[:MAX_DIFERENCAS],
        },
        "resumo": {
            s: sum(1 for x in chaves if x["situacao"] == s)
            for s in ("igual", "muda", "nova", "incompleta", "sem_dados_validos")
        },
        "chaves": chaves,
        "pecas_para_recapturar": pecas,
    }
    if a_gravar:
        async with db.leitura() as conn:
            regs = {r.chave: r for r in await conhecimento.registros_atuais(conn, entidade)}
            decisoes = await conhecimento._resolucoes(conn, entidade)
            notas = await conhecimento.anotacoes_atuais(conn, entidade)
            antes = consolidar(list(regs.values()), bib, decisoes, notas)
            for chave, acc, _ in a_gravar:
                regs[chave] = Registro(
                    chave,
                    acc.fonte,
                    acc.tipo,
                    acc.dados,
                    acc.instante,
                    historico=bool(regs.get(chave) and regs[chave].historico),
                )
            depois = consolidar(list(regs.values()), bib, decisoes, notas)
            saida["impacto"] = comparar_campos(antes, depois)
            saida["alteracoes"] = {}
            for secao in ("campos", "listas"):
                for k in sorted(antes[secao].keys() | depois[secao].keys()):
                    a, b = antes[secao].get(k), depois[secao].get(k)
                    if a != b:
                        saida["alteracoes"][f"{secao}.{k}"] = {"antes": a, "depois": b}
    if aplicar:
        saida["aplicado"] = True
        saida["gravadas"] = await _gravar(db, bib, entidade, a_gravar, capturas, quem, saida)
    return saida


async def _gravar(
    db: Database,
    bib: Biblioteca,
    entidade: str,
    a_gravar: list[tuple[str, _Acumulado, int | None]],
    capturas: list[_Captura],
    quem: str,
    saida: dict[str, Any],
) -> int:
    agora = time.time()
    gravadas = 0
    origem = {c.id: c.chave for c in capturas}
    async with db.escrita() as conn:
        for chave, acc, versao_lida in a_gravar:
            ultima = (
                await conn.execute(select(func.max(limpos.c.versao)).where(limpos.c.chave == chave))
            ).scalar_one()
            if ultima != versao_lida:
                # Chegou captura nova entre a leitura e a gravação: refazer depois.
                for item in saida["chaves"]:
                    if item["chave"] == chave:
                        item["situacao"] = "mudou_durante"
                continue
            assert acc.r is not None
            await conn.execute(
                insert(limpos).values(
                    chave=chave,
                    fonte=acc.fonte,
                    entidade=entidade,
                    tipo=acc.tipo,
                    versao=(ultima or 0) + 1,
                    schema_versao=acc.schema.versao,
                    dados=acc.dados,
                    hash_limpo=hash_limpo(acc.dados, acc.schema.volateis),
                    script=acc.r.script,
                    script_versao=acc.r.script_versao,
                    script_sha=acc.r.script_sha,
                    bruto_id=acc.bruto_id,
                    publicado_em=agora,
                    referencia_em=acc.instante,
                )
            )
            if origem[acc.bruto_id] != chave:
                await _herdar_acessos(conn, origem[acc.bruto_id], chave, agora)
            gravadas += 1
        if gravadas:
            await atualizar_entidade(conn, entidade, bib)
        await conn.execute(
            insert(auditoria).values(
                quando=agora,
                quem=quem,
                acao="reanalise",
                alvo=entidade,
                detalhes={"gravadas": gravadas, "resumo": saida["resumo"]},
            )
        )
    return gravadas


async def defasadas(
    db: Database,
    bib: Biblioteca,
    script: str | None = None,
    limite: int = 200,
    *,
    fonte: str | None = None,
    depois_de: str | None = None,
) -> dict[str, Any]:
    """Entidades cuja versão vigente de alguma chave veio de um script mais velho que o atual.

    Em ordem de número. Ficha que a reanálise deixa igual continua na conta (nada é regravado),
    por isso um lote grande avança por ``proximo`` e não repetindo a mesma chamada (D-109)."""
    vigentes = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .group_by(limpos.c.chave)
        .subquery()
    )
    nomes = [script] if script else sorted(bib.scripts)
    por_script: dict[str, int] = {}
    entidades: set[str] = set()
    async with db.leitura() as conn:
        for nome in nomes:
            s = bib.scripts.get(nome)
            if s is None:
                raise NaoEncontrado(f"script {nome} não está na biblioteca")
            filtro = select(limpos.c.entidade).join(
                vigentes,
                and_(limpos.c.chave == vigentes.c.chave, limpos.c.versao == vigentes.c.versao),
            )
            filtro = filtro.where(limpos.c.script == nome, limpos.c.script_versao < s.versao)
            if fonte:
                filtro = filtro.where(limpos.c.fonte == fonte)
            achadas = (await conn.execute(filtro.distinct().order_by(limpos.c.entidade))).scalars()
            lista = list(achadas)
            if lista:
                por_script[f"{nome}@{s.versao}"] = len(lista)
            entidades.update(lista)
    restantes = sorted(e for e in entidades if depois_de is None or e > depois_de)
    pagina = restantes[:limite]
    return {
        "por_script": por_script,
        "total": len(entidades),
        "entidades": pagina,
        "proximo": pagina[-1] if len(restantes) > limite else None,
    }


async def reanalisar_lote(
    db: Database,
    bib: Biblioteca,
    executor: Executor,
    entidades: Iterable[str],
    aplicar: bool,
    quem: str,
) -> dict[str, Any]:
    resumo: dict[str, int] = {}
    itens = []
    for e in entidades:
        try:
            r = await reanalisar(db, bib, executor, e, aplicar=aplicar, quem=quem)
        except NaoEncontrado:
            itens.append({"entidade": e, "erro": "sem capturas tratadas"})
            continue
        for k, v in r["resumo"].items():
            resumo[k] = resumo.get(k, 0) + v
        itens.append(
            {
                "entidade": r["entidade"],
                "resumo": r["resumo"],
                "gravadas": r.get("gravadas", 0),
                "pecas_para_recapturar": r["pecas_para_recapturar"],
            }
        )
    return {"aplicado": aplicar, "entidades": len(itens), "resumo": resumo, "itens": itens}


# --- Backtest ---------------------------------------------------------------------------------


def _candidato(s: Script | dict[str, Any]) -> Candidato:
    if isinstance(s, Script):
        return Candidato(s.nome, s.versao, s.sha, s.codigo, (1, 0))
    return Candidato(s["nome"], s["versao"], s["sha"], s["codigo"], (1, 0))


def _situacao(base: Resultado, cand: Resultado) -> str:
    if base.motivo == "sem_script" and cand.motivo == "sem_script":
        return "ignorado"  # não é entrada deste script
    if base.motivo is None and cand.motivo is None:
        return "igual" if base.dados == cand.dados else "mudou"
    if base.motivo is None:
        return "piorou"
    if cand.motivo is None:
        return "corrigiu" if base.motivo != "sem_script" else "novo"
    return "continua_falhando"


def comparar_campos(antes: Any, depois: Any) -> dict[str, Any]:
    """Conta todas as diferenças e limita os caminhos exibidos, sem copiar valores."""
    caminhos: list[dict[str, str]] = []
    totais = {"removido": 0, "adicionado": 0, "alterado": 0}

    def registrar(caminho: str, efeito: str) -> None:
        totais[efeito] += 1
        if len(caminhos) < MAX_DIFERENCAS:
            caminhos.append({"campo": caminho[:240], "efeito": efeito})

    def visitar(a: Any, b: Any, caminho: str) -> None:
        if isinstance(a, dict) and isinstance(b, dict):
            for chave in sorted(a.keys() | b.keys()):
                filho = f"{caminho}.{chave}"
                if chave not in b:
                    registrar(filho, "removido")
                elif chave not in a:
                    registrar(filho, "adicionado")
                else:
                    visitar(a[chave], b[chave], filho)
        elif isinstance(a, list) and isinstance(b, list):
            for i in range(max(len(a), len(b))):
                pos = f"{caminho}[{i}]"
                if i >= len(b):
                    registrar(pos, "removido")
                elif i >= len(a):
                    registrar(pos, "adicionado")
                else:
                    visitar(a[i], b[i], pos)
        elif a != b or type(a) is not type(b):
            perda = a is not None and (b is None or b == "" or isinstance(a, (dict, list)))
            registrar(caminho, "removido" if perda else "alterado")

    visitar(antes, depois, "$")
    return {"totais": totais, "caminhos": caminhos}


async def backtest(
    db: Database,
    bib: Biblioteca,
    executor: Executor | Isolado,
    candidato: Script,
    base: dict[str, Any] | None,
    amostra: int = 200,
    *,
    referencia: Isolado | None = None,
    proposta: Biblioteca | None = None,
) -> dict[str, Any]:
    """Compara o script candidato com a versão em produção, sobre capturas reais guardadas.

    ``base``: o retrato da versão em produção (tabela ``scripts``, D-08); sem ele, compara com o
    script da biblioteca carregada. Nada é gravado. A CLI compara scripts individuais.
    Na API usamos as duas bibliotecas com o formato e motor reais.
    """
    cand = _candidato(candidato)
    base_c = _candidato(base) if base else None
    if base_c is None and candidato.nome in bib.scripts:
        base_c = _candidato(bib.scripts[candidato.nome])
    condicoes = [
        brutos.c.tipo == candidato.tipo,
        brutos.c.estado.in_((*estados.TRATADOS, *estados.PENDENTES)),
        brutos.c.corpo_descartado_em.is_(None),
    ]
    if candidato.formatos and proposta is None:
        condicoes.append(brutos.c.formato.in_(candidato.formatos))
    async with db.leitura() as conn:
        linhas = (
            await conn.execute(
                select(
                    brutos.c.id,
                    brutos.c.entidade,
                    brutos.c.hash_bruto,
                    brutos.c.formato,
                    brutos.c.motor,
                )
                .where(*condicoes)
                .order_by(brutos.c.id.desc())
                .limit(amostra)
            )
        ).all()
    perdas = trocas = 0
    contagem: dict[str, int] = {}
    exemplos: dict[str, list[dict[str, Any]]] = {}
    for b in linhas:
        async with db.leitura() as conn:
            texto = await carregar_corpo(conn, b.hash_bruto)
        if texto is None:
            continue
        r_base = Resultado(motivo="sem_script")
        anteriores = [base_c] if base_c else []
        novos = [cand]
        if proposta is not None:
            anteriores = bib.candidatos(candidato.tipo, b.formato, b.motor)
            novos = proposta.candidatos(candidato.tipo, b.formato, b.motor)
        if anteriores:
            execucao = await (referencia or executor).executar(texto, anteriores)
            r_base = validar(bib.schemas, candidato.tipo, execucao, b.entidade, entrada=texto)
        r_cand = validar(
            bib.schemas,
            candidato.tipo,
            await executor.executar(texto, novos),
            b.entidade,
            entrada=texto,
        )
        situacao = _situacao(r_base, r_cand)
        diferencas = None
        if situacao in ("igual", "mudou"):
            if r_base.script != r_cand.script:
                trocas += 1
                situacao = "mudou"
            diferencas = comparar_campos(r_base.dados, r_cand.dados)
            if diferencas["totais"]["removido"]:
                perdas += 1
            if diferencas["caminhos"]:
                situacao = "mudou"
        contagem[situacao] = contagem.get(situacao, 0) + 1
        if situacao in ("igual", "ignorado") or len(exemplos.get(situacao, [])) >= 5:
            continue
        ex: dict[str, Any] = {"bruto_id": b.id, "entidade": b.entidade}
        if diferencas:
            ex["diferencas"] = diferencas
            ex["scripts"] = [r_base.script, r_cand.script]
        if situacao == "mudou" and isinstance(r_base.dados, dict):
            ex["campos"] = sorted(
                k
                for k in set(r_base.dados) | set(r_cand.dados or {})
                if r_base.dados.get(k) != (r_cand.dados or {}).get(k)
            )[:MAX_DIFERENCAS]
        if r_base.motivo:
            ex["antes"] = f"{r_base.motivo}: {r_base.erro}" if r_base.erro else r_base.motivo
        if r_cand.motivo:
            ex["depois"] = f"{r_cand.motivo}: {r_cand.erro}" if r_cand.erro else r_cand.motivo
        exemplos.setdefault(situacao, []).append(ex)
    return {
        "script": candidato.nome,
        "candidato": candidato.versao,
        "base": base_c.versao if base_c else None,
        "capturas": sum(contagem.values()),
        "contagem": contagem,
        "exemplos": exemplos,
        "trocas": trocas,
        "perdas": perdas,
        "piorou": contagem.get("piorou", 0),
    }
