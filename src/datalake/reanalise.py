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

from . import estados
from .biblioteca import Biblioteca, Candidato, Schema, Script
from .chaves import normalizar_entidade, parse_chave
from .conhecimento import EXTERNO, atualizar_entidade
from .db import Database
from .executor import Executor
from .hashing import hash_limpo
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
            )
            .where(brutos.c.entidade == entidade, brutos.c.estado.in_(estados.TRATADOS))
            .order_by(brutos.c.id)
        )
    ).all()
    capturas = []
    for b in linhas:
        externa = bool(b.script and b.script.startswith(EXTERNO))
        texto = None if externa else await carregar_corpo(conn, b.hash_bruto)
        capturas.append(_Captura(b.id, b.chave, b.tipo, b.formato, b.motor, texto, externa))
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
        c.resultado = validar(bib.schemas, c.tipo, execucao, entidade)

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
            if f.schema.colecao is not None:
                acc.dados = _mesclar(acc.dados or {}, f.dados, f.schema)
            else:
                acc.dados = f.dados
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
    db: Database, bib: Biblioteca, script: str | None = None, limite: int = 200
) -> dict[str, Any]:
    """Entidades cuja versão vigente de alguma chave veio de um script mais velho que o atual."""
    vigentes = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .group_by(limpos.c.chave)
        .subquery()
    )
    nomes = [script] if script else sorted(bib.scripts)
    por_script: dict[str, int] = {}
    entidades: list[str] = []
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
            achadas = (await conn.execute(filtro.distinct().order_by(limpos.c.entidade))).scalars()
            lista = list(achadas)
            if lista:
                por_script[f"{nome}@{s.versao}"] = len(lista)
            entidades.extend(e for e in lista if e not in entidades)
    return {"por_script": por_script, "total": len(entidades), "entidades": entidades[:limite]}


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


async def backtest(
    db: Database,
    bib: Biblioteca,
    executor: Executor,
    candidato: Script,
    base: dict[str, Any] | None,
    amostra: int = 200,
) -> dict[str, Any]:
    """Compara o script candidato com a versão em produção, sobre capturas reais guardadas.

    ``base``: o retrato da versão em produção (tabela ``scripts``, D-08); sem ele, compara com o
    script da biblioteca carregada. Nada é gravado. Cada script roda sozinho: quem "rouba" a
    entrada de quem é conferido pelas fixtures (``datalake biblioteca``).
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
    if candidato.formatos:
        condicoes.append(brutos.c.formato.in_(candidato.formatos))
    async with db.leitura() as conn:
        linhas = (
            await conn.execute(
                select(brutos.c.id, brutos.c.entidade, brutos.c.hash_bruto)
                .where(*condicoes)
                .order_by(brutos.c.id.desc())
                .limit(amostra)
            )
        ).all()
        corpos = [(b, await carregar_corpo(conn, b.hash_bruto)) for b in linhas]
    contagem: dict[str, int] = {}
    exemplos: dict[str, list[dict[str, Any]]] = {}
    for b, texto in corpos:
        if texto is None:
            continue
        r_base = Resultado(motivo="sem_script")
        if base_c is not None:
            execucao = await executor.executar(texto, [base_c])
            r_base = validar(bib.schemas, candidato.tipo, execucao, b.entidade)
        r_cand = validar(
            bib.schemas, candidato.tipo, await executor.executar(texto, [cand]), b.entidade
        )
        situacao = _situacao(r_base, r_cand)
        contagem[situacao] = contagem.get(situacao, 0) + 1
        if situacao in ("igual", "ignorado") or len(exemplos.get(situacao, [])) >= 5:
            continue
        ex: dict[str, Any] = {"bruto_id": b.id, "entidade": b.entidade}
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
        "piorou": contagem.get("piorou", 0),
    }
