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

import re
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, delete, exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import conhecimento, estados
from .biblioteca import LIXO, Biblioteca, Candidato, Schema, Script
from .chaves import normalizar_entidade, parse_chave
from .conhecimento import EXTERNO, atualizar_entidade
from .consolidacao import Registro, comparavel, consolidar, identidade
from .db import Database
from .executor import Executor
from .faltas import FALTAS
from .hashing import hash_limpo, json_canonico, sem_volateis
from .isolamento import Isolado
from .pipeline import (
    E_LIXO,
    NaoEncontrado,
    Resultado,
    _herdar_acessos,
    _mesclar,
    carregar_corpo,
    fonte_do_fragmento,
    validar,
)
from .schema import auditoria, brutos, lacunas, limpos, releituras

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


_ROTULO = ("id", "documento", "nome", "oab")


def _nomes_do_item(x: Any, unico: tuple[str, ...]) -> list[str]:
    """Por onde achar o item na outra leitura: cada identificador que ele tem e, por último,
    ``unico`` (data e texto), para quando o parser só mudou o jeito de calcular o id."""
    if not isinstance(x, dict):
        return [comparavel(x)]
    if not any(x.get(c) for c in _ROTULO):
        return [json_canonico(x)]
    nomes = [f"{c}={comparavel(x[c])}" for c in _ROTULO if x.get(c)]
    ident = identidade(x, unico) if unico else None
    return [*nomes, f"unico={ident}"] if ident is not None else nomes


def _mesmo(a: Any, b: Any, unico: tuple[str, ...]) -> bool:
    """Vale o identificador mais forte que os dois têm: mesmo nome com documentos diferentes são
    duas pessoas."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return type(a) is type(b)
    if not any(a.get(c) for c in _ROTULO):
        return a == b
    for campo in _ROTULO:
        if a.get(campo) and b.get(campo):
            if comparavel(a[campo]) == comparavel(b[campo]):
                return True
            break
    ident = identidade(a, unico) if unico else None
    return ident is not None and ident == identidade(b, unico)


def _como_se_le(x: Any) -> str:
    """Como o item aparece para quem decide: data e texto, ou nome. Id só na falta deles."""
    if not isinstance(x, dict):
        return str(x)[:80]
    texto = next((x[c] for c in ("nome", "descricao", "titulo", "texto", *_ROTULO) if x.get(c)), "")
    quando = next((str(v)[:10] for c, v in x.items() if c.startswith("data") and v), "")
    return " · ".join(p for p in (quando, " ".join(str(texto).split())[:80]) if p) or "item"


def _repete(x: Any, z: Any, unico: tuple[str, ...]) -> bool:
    """``x`` é o mesmo fato de ``z``: o mesmo segundo e o mesmo texto, com ou sem um prefixo que a
    outra tramitação põe ("Juntado(a) - Expedição de Certidão."). Sem a hora não dá para dizer: dois
    andamentos iguais no mesmo dia existem (D-166)."""
    if len(unico) < 2 or not isinstance(x, dict) or not isinstance(z, dict):
        return False
    hora = re.search(r"T(\d{2}:\d{2}:\d{2})", str(x.get(unico[0]) or ""))
    if hora is None or hora[1] == "00:00:00" or any(x.get(c) != z.get(c) for c in unico[:-1]):
        return False
    curto, longo = (
        " ".join(str(i.get(unico[-1]) or "").split()).casefold().rstrip(" .") for i in (x, z)
    )
    return bool(curto) and (longo == curto or longo.endswith(f" - {curto}"))


def perdas(antes: Any, depois: Any, unico: tuple[str, ...] = (), onde: str = "") -> list[str]:
    """O que havia e deixaria de haver (D-149): campo que fica vazio e item que some de uma lista.
    Valor que muda não é perda. Listas são comparadas pelo item, não pela posição."""
    saida: list[str] = []
    if isinstance(antes, dict) and isinstance(depois, dict):
        for k, v in antes.items():
            if v not in (None, "", [], {}):
                saida += perdas(v, depois.get(k), unico, f"{onde}.{k}" if onde else k)
        return saida
    if isinstance(antes, list) and isinstance(depois, list):
        indice: dict[str, list[int]] = {}
        for i, y in enumerate(depois):
            for nome in _nomes_do_item(y, unico):
                indice.setdefault(nome, []).append(i)
        usados: set[int] = set()
        pares: dict[int, int] = {}
        orfaos: list[int] = []

        def depois_do_texto(x: dict[str, Any]) -> list[int]:
            """Mesma data e o texto de antes no começo do de agora: a leitura ficou completa."""
            quando, texto = identidade(x, unico[:-1]), comparavel(x.get(unico[-1]))
            return [
                i
                for i, y in enumerate(depois)
                if quando is not None
                and texto
                and isinstance(y, dict)
                and identidade(y, unico[:-1]) == quando
                and comparavel(y.get(unico[-1])).startswith(texto)
            ]

        def ficou(pos: int, achado: int) -> None:
            usados.add(achado)
            pares[pos] = achado

        soltos: list[int] = []
        for pos, x in enumerate(antes):
            candidatos = {
                i: None
                for nome in _nomes_do_item(x, unico)
                for i in indice.get(nome, [])
                if i not in usados and _mesmo(x, depois[i], unico)
            }
            # Dois andamentos iguais no mesmo minuto: vale o que mais se parece com o de antes.
            achado = min(
                candidatos,
                key=lambda i: (len(perdas(x, depois[i])), len(perdas(depois[i], x))),
                default=None,
            )
            if achado is None:
                soltos.append(pos)
            else:
                ficou(pos, achado)
        # O palpite só vem depois de todos os certos, para não tomar o par de outro item.
        for pos in soltos:
            x, achado = antes[pos], None
            if len(unico) > 1 and isinstance(x, dict):
                achado = next((i for i in depois_do_texto(x) if i not in usados), None)
            if achado is None and isinstance(x, dict) and pos < len(depois) and pos not in usados:
                # Item sem identificador: na mesma posição, é o mesmo com outro conteúdo.
                y = depois[pos]
                if isinstance(y, dict) and not any(z.get(c) for z in (x, y) for c in _ROTULO):
                    achado = pos
            if achado is None:
                orfaos.append(pos)
            else:
                ficou(pos, achado)
        for pos, x in enumerate(antes):
            if isinstance(x, dict) and pos in pares:
                saida += perdas(x, depois[pares[pos]], (), f"{onde}[{_como_se_le(x)}]")
        for pos in orfaos:
            x, aqui = antes[pos], f"{onde}[{_como_se_le(antes[pos])}]"
            # O par precisa ter ficado: assim só sai a repetição, nunca o fato.
            par = next((d for p, d in pares.items() if _repete(x, antes[p], unico)), None)
            if par is None:
                saida.append(aqui)
                continue
            resto = {k: v for k, v in x.items() if k not in ("id", *unico)}
            saida += perdas(resto, depois[par], (), aqui)
        return saida
    if depois in (None, "", [], {}) or isinstance(antes, dict | list):
        return [onde or "tudo"]
    # O "sim" que vira "não" na releitura da mesma captura é quase sempre leitura pior.
    return [onde] if antes is True and depois is False else []


def perdas_da_saida(antes: Any, depois: Any, schemas: dict[str, Schema], tipo: str) -> list[str]:
    """As perdas entre duas saídas de script para a mesma captura, pedaço por pedaço (D-150)."""

    def pedacos(dados: Any) -> dict[tuple[str, str], Any]:
        if isinstance(dados, dict) and isinstance(dados.get("fragmentos"), list):
            return {
                (f["tipo"], str(f.get("fonte") or f.get("fonte_sugerida") or "")): f["dados"]
                for f in dados["fragmentos"]
            }
        return {} if dados == {"sem_efeito": True} else {(tipo, ""): dados}

    a, b = pedacos(antes), pedacos(depois)
    saida = []
    for (nome, fonte), dados in a.items():
        # A fonte sugerida pode mudar de nome entre versões: o tipo basta quando é um só.
        novo = b.get((nome, fonte))
        if novo is None:
            do_tipo = [d for (t, _), d in b.items() if t == nome]
            novo = do_tipo[0] if len(do_tipo) == 1 else None
        s = schemas.get(nome)
        volateis = s.volateis if s else ()
        achadas = perdas(
            sem_volateis(dados, volateis),
            sem_volateis(novo, volateis),
            s.colecao.unico if s and s.colecao else (),
        )
        saida += [f"{nome}: {p}" for p in achadas]
    return saida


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
    so_sem_perda: bool = False,
) -> dict[str, Any]:
    """``so_sem_perda``: a chave em que sairia algum dado não é gravada, fica ``espera`` (D-149)."""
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
    iguais: list[tuple[str, _Acumulado, int]] = []
    for chave in sorted(set(atuais) | set(novos)):
        atual, novo = atuais.get(chave), novos.get(chave)
        item: dict[str, Any] = {"chave": chave, "versao_atual": atual.versao if atual else None}
        item["tipo"] = chave.split(":")[-1]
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
            iguais.append((chave, novo, atual.versao))
        else:
            item |= {"situacao": "muda", **_diferenca(atual.dados, novo.dados, novo.schema)}
            volateis = novo.schema.volateis
            sai = perdas(
                sem_volateis(atual.dados, volateis),
                sem_volateis(novo.dados, volateis),
                novo.schema.colecao.unico if novo.schema.colecao else (),
            )
            if sai:
                item |= {"perdas": sai[:MAX_DIFERENCAS], "total_perdas": len(sai)}
            if sai and so_sem_perda:
                item["situacao"] = "espera"
            else:
                a_gravar.append((chave, novo, atual.versao))
        chaves.append(item)

    falhas = [
        {"bruto_id": c.id, "motivo": c.resultado.motivo, "erro": c.resultado.erro}
        for c in capturas
        if c.resultado is not None and c.resultado.motivo is not None
    ]
    incompletos = {x["tipo"] for x in chaves if x["situacao"] == "incompleta"}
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
            for s in ("igual", "muda", "nova", "espera", "incompleta", "sem_dados_validos")
        },
        "chaves": chaves,
        "pecas_para_recapturar": pecas,
    }
    if a_gravar:
        async with db.leitura() as conn:
            regs = {r.chave: r for r in await conhecimento.registros_atuais(conn, entidade)}
            decisoes = await conhecimento.resolucoes_de(conn, entidade)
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
        saida["gravadas"] = await _gravar(
            db, bib, entidade, a_gravar, iguais, capturas, quem, saida
        )
    return saida


async def _gravar(
    db: Database,
    bib: Biblioteca,
    entidade: str,
    a_gravar: list[tuple[str, _Acumulado, int | None]],
    iguais: list[tuple[str, _Acumulado, int]],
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
                await _herdar_acessos(conn, origem[acc.bruto_id], chave)
            gravadas += 1
        for chave, acc, versao in iguais:
            # Conferida com o parser de agora e igual: em dia, sem versão nova (D-149).
            assert acc.r is not None
            await conn.execute(
                update(limpos)
                .where(limpos.c.chave == chave, limpos.c.versao == versao)
                .values(
                    script=acc.r.script,
                    script_versao=acc.r.script_versao,
                    script_sha=acc.r.script_sha,
                )
            )
        if gravadas:
            await atualizar_entidade(conn, entidade, bib, silencioso=True)
        pendencias = ("espera", "incompleta", "sem_dados_validos")
        if not any(saida["resumo"][s] for s in pendencias):
            await conn.execute(delete(releituras).where(releituras.c.entidade == entidade))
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
    leitura: str | None = None,
) -> dict[str, Any]:
    """Entidades cuja versão vigente de alguma chave veio de outra versão do script: a mais velha
    ou a que foi desfeita (D-183).

    Em ordem de número; um lote grande avança por ``proximo`` (D-109). A que já foi relida e
    espera decisão, ou não tem mais a captura, sai da conta e vai em ``esperando`` (D-149).
    ``leitura``: só sai a que foi relida com estes scripts; a que esperava por outros volta."""
    nova = limpos.alias("nova")
    vigente = ~exists().where(nova.c.chave == limpos.c.chave, nova.c.versao > limpos.c.versao)
    nomes = [script] if script else sorted(bib.scripts)
    por_script: dict[str, int] = {}
    entidades: set[str] = set()
    async with db.leitura() as conn:
        ja = select(releituras.c.entidade)
        if leitura is not None:
            ja = ja.where(releituras.c.leitura == leitura)
        relidas = set((await conn.execute(ja)).scalars())
        for nome in nomes:
            s = bib.scripts.get(nome)
            if s is None:
                raise NaoEncontrado(f"script {nome} não está na biblioteca")
            filtro = select(limpos.c.entidade).where(
                limpos.c.script == nome, limpos.c.script_versao != s.versao, vigente
            )
            if fonte:
                filtro = filtro.where(limpos.c.fonte == fonte)
            achadas = (await conn.execute(filtro.distinct().order_by(limpos.c.entidade))).scalars()
            lista = list(achadas)
            if a_reler := len(set(lista) - relidas):
                por_script[f"{nome}@{s.versao}"] = a_reler
            entidades.update(lista)
    esperando = len(entidades & relidas)
    entidades -= relidas
    restantes = sorted(e for e in entidades if depois_de is None or e > depois_de)
    pagina = restantes[:limite]
    return {
        "por_script": por_script,
        "total": len(entidades),
        "esperando": esperando,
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
    if base.motivo in ("sem_script", E_LIXO) and cand.motivo in ("sem_script", E_LIXO):
        # Não é entrada deste script, a não ser que passe a ser descartada como lixo.
        return "novo" if cand.motivo == E_LIXO != base.motivo else "ignorado"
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


def trocou_valor(antes: Any, depois: Any) -> bool:
    """Algum valor que já existia ficou diferente? Preencher o vazio e acrescentar não contam."""
    if isinstance(antes, dict) and isinstance(depois, dict):
        return any(trocou_valor(v, depois.get(k)) for k, v in antes.items())
    if isinstance(antes, list) and isinstance(depois, list):
        # O item novo pode entrar no meio: cada um dos antigos continua, inteiro e na ordem.
        resto = iter(depois)
        return not all(any(not trocou_valor(a, b) for b in resto) for a in antes)
    return antes not in (None, "", [], {}) and (antes != depois or type(antes) is not type(depois))


POR_FALTA = 15  # capturas a mais para cada dado que falta em alguma ficha


async def _onde_falta(conn: AsyncConnection, nome: str, vistos: set[int]) -> list[Any]:
    """Capturas deste parser cujas fichas estão sem algum dado, algumas de cada: a falha rara não
    aparece entre as mais novas, e o ganho da correção passava em branco (D-290)."""
    b = brutos.c
    saida: dict[int, Any] = {}
    for codigo in FALTAS:
        q = (
            select(b.id, b.entidade, b.hash_bruto, b.tipo, b.formato, b.motor)
            .where(
                b.script == nome,
                b.estado == estados.LIMPO,
                b.corpo_descartado_em.is_(None),
                b.entidade.in_(select(lacunas.c.entidade).where(lacunas.c.codigo == codigo)),
            )
            .order_by(b.id.desc())
            .limit(POR_FALTA)
        )
        saida |= {r.id: r for r in await conn.execute(q) if r.id not in vistos}
    return list(saida.values())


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
    desde: float | None = None,
) -> dict[str, Any]:
    """Compara o script candidato com a versão em produção, sobre capturas reais guardadas.

    ``base``: o retrato da versão em produção (tabela ``scripts``, D-08); sem ele, compara com o
    script da biblioteca carregada. Nada é gravado. A CLI compara scripts individuais.
    Na API usamos as duas bibliotecas com o formato e motor reais. ``desde``: só as capturas que
    chegaram depois (o vigia da troca, D-183).
    """
    cand = _candidato(candidato)
    base_c = _candidato(base) if base else None
    if base_c is None and candidato.nome in bib.scripts:
        base_c = _candidato(bib.scripts[candidato.nome])
    condicoes: list[ColumnElement[bool]] = [
        brutos.c.estado.in_((*estados.TRATADOS, *estados.PENDENTES)),
        brutos.c.corpo_descartado_em.is_(None),
    ]
    if candidato.tipo != LIXO:  # o de lixo vale para qualquer captura
        condicoes.append(brutos.c.tipo == candidato.tipo)
    if candidato.formatos and proposta is None:
        condicoes.append(brutos.c.formato.in_(candidato.formatos))
    if desde is not None:
        condicoes.append(brutos.c.recebido_em >= desde)
    async with db.leitura() as conn:
        linhas = (
            await conn.execute(
                select(
                    brutos.c.id,
                    brutos.c.entidade,
                    brutos.c.hash_bruto,
                    brutos.c.tipo,
                    brutos.c.formato,
                    brutos.c.motor,
                )
                .where(*condicoes)
                .order_by(brutos.c.id.desc())
                .limit(amostra)
            )
        ).all()
        faltosas = (
            await _onde_falta(conn, candidato.nome, {b.id for b in linhas})
            if desde is None and candidato.tipo != LIXO
            else []
        )
    com_perda = com_ganho = trocas = valores = 0
    saindo: Counter[str] = Counter()  # o que sai -> em quantas capturas
    entrando: Counter[str] = Counter()  # o que passa a vir -> em quantas capturas
    contagem: dict[str, int] = {}
    exemplos: dict[str, list[dict[str, Any]]] = {}
    for b in [*linhas, *faltosas]:
        async with db.leitura() as conn:
            texto = await carregar_corpo(conn, b.hash_bruto)
        if texto is None:
            continue
        r_base = Resultado(motivo="sem_script")
        anteriores = [base_c] if base_c else []
        novos = [cand]
        if proposta is not None:
            anteriores = bib.candidatos(b.tipo, b.formato, b.motor)
            novos = proposta.candidatos(b.tipo, b.formato, b.motor)
        if anteriores:
            execucao = await (referencia or executor).executar(texto, anteriores)
            r_base = validar(bib.schemas, b.tipo, execucao, b.entidade, entrada=texto)
        r_cand = validar(
            bib.schemas,
            b.tipo,
            await executor.executar(texto, novos),
            b.entidade,
            entrada=texto,
        )
        situacao = _situacao(r_base, r_cand)
        diferencas = None
        saem: list[str] = []
        if situacao in ("igual", "mudou"):
            if r_base.script != r_cand.script:
                trocas += 1
                situacao = "mudou"
            diferencas = comparar_campos(r_base.dados, r_cand.dados)
            saem = perdas_da_saida(r_base.dados, r_cand.dados, bib.schemas, b.tipo)
            if saem:
                com_perda += 1
                saindo.update({p.split("[")[0] for p in saem})
            if entram := perdas_da_saida(r_cand.dados, r_base.dados, bib.schemas, b.tipo):
                com_ganho += 1
                entrando.update({p.split("[")[0] for p in entram})
            if diferencas["caminhos"]:
                situacao = "mudou"
                valores += trocou_valor(r_base.dados, r_cand.dados)
        contagem[situacao] = contagem.get(situacao, 0) + 1
        if situacao in ("igual", "ignorado") or len(exemplos.get(situacao, [])) >= 5:
            continue
        ex: dict[str, Any] = {"bruto_id": b.id, "entidade": b.entidade}
        if diferencas:
            ex["diferencas"] = diferencas
            ex["scripts"] = [r_base.script, r_cand.script]
        if saem:
            ex["perde"] = saem[:MAX_DIFERENCAS]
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
        "valores_trocados": valores,
        "perdas": com_perda,
        "perde": dict(saindo.most_common()),
        "onde_falta": len(faltosas),
        "ganhos": com_ganho,
        "ganha": dict(entrando.most_common()),
        "piorou": contagem.get("piorou", 0),
    }
