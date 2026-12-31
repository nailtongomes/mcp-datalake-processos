"""Leituras: consumo do limpo, nota da entidade, pendências e resumo (D-11, D-13)."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import (
    audiencias,
    classificacao,
    conferencia,
    estados,
    inicial,
    ligacoes,
    prazos,
    trajeto,
    tramitacao,
)
from .analises import Filtro
from .biblioteca import Biblioteca
from .chaves import FONTE_DESCOBERTA
from .conhecimento import (
    consolidar_entidade,
    escopo_limpos,
    etiquetas_de,
    etiquetas_do_cliente,
    visiveis,
    visivel,
)
from .consolidacao import normalizar
from .numero import nasceu_em, uf
from .numero import tribunal as tribunal_do_numero
from .pedidos import EM_ABERTO
from .pipeline import carregar_corpo
from .schema import (
    ARQUIVADO,
    AUDIENCIA,
    CAPTURA_PARCIAL,
    COM_CONFLITO,
    FONTE_INCOMPLETA,
    brutos,
    entidades,
    grupos,
    indexado,
    limpos,
    pedidos,
    so_os,
)
from .tramitacao import em_palavras

_escopo = escopo_limpos


def _ref_bruto(linha: Any) -> dict[str, Any]:
    return {
        "id": linha.bruto_id,
        "hash": linha.hash_bruto,
        "origem": linha.origem,
        "trecho": linha.trecho,
        # Nulo: o robô não disse quando capturou. ``recebido_em`` é a estimativa (D-109).
        "capturado_em": linha.capturado_em,
        "recebido_em": linha.recebido_em,
        "historico": bool(linha.historico),
        "corpo_disponivel": linha.corpo_descartado_em is None,
    }


_COLS_LIMPO = (
    limpos.c.id,
    limpos.c.chave,
    limpos.c.fonte,
    limpos.c.entidade,
    limpos.c.tipo,
    limpos.c.versao,
    limpos.c.schema_versao,
    limpos.c.dados,
    limpos.c.hash_limpo,
    limpos.c.script,
    limpos.c.script_versao,
    limpos.c.publicado_em,
    limpos.c.bruto_id,
    brutos.c.hash_bruto,
    brutos.c.origem,
    brutos.c.trecho,
    brutos.c.capturado_em,
    brutos.c.recebido_em,
    brutos.c.historico,
    brutos.c.corpo_descartado_em,
)


def _sem_texto(dados: Any) -> Any:
    """O texto de uma peça inteira não vai junto da ficha: quem quer ler pede o arquivo (D-151)."""
    if not isinstance(dados, dict) or not isinstance(dados.get("arquivos"), list):
        return dados
    fora = {k: v for k, v in dados.items() if k != "texto"}
    fora["arquivos"] = [
        {k: v for k, v in a.items() if k != "texto"} if isinstance(a, dict) else a
        for a in dados["arquivos"]
    ]
    return fora


def _sem_cpf_de_advogado(dados: Any) -> Any:
    """O CPF do advogado só liga pessoas dentro da base (D-315)."""
    if not isinstance(dados, dict) or not isinstance(dados.get("partes"), list):
        return dados
    partes = [
        {**p, "advogados": [{k: v for k, v in a.items() if k != "cpf"} for a in p["advogados"]]}
        if isinstance(p, dict) and p.get("advogados") and all(map(_objeto, p["advogados"]))
        else p
        for p in dados["partes"]
    ]
    return {**dados, "partes": partes}


def _objeto(x: Any) -> bool:
    return isinstance(x, dict)


def _limpo(linha: Any) -> dict[str, Any]:
    return {
        "id": linha.id,
        "chave": linha.chave,
        "fonte": linha.fonte,
        "entidade": linha.entidade,
        "tipo": linha.tipo,
        "versao": linha.versao,
        "schema_versao": linha.schema_versao,
        "dados": _sem_cpf_de_advogado(linha.dados),
        "hash_limpo": linha.hash_limpo,
        "script": {"nome": linha.script, "versao": linha.script_versao},
        "publicado_em": linha.publicado_em,
        "bruto": _ref_bruto(linha),
    }


async def nota_entidade(
    conn: AsyncConnection, entidade: str, *, cliente: str | None, bib: Biblioteca
) -> dict[str, Any]:
    """Tudo o que se sabe de uma entidade: a visão consolidada (D-20) e, embaixo, a última versão
    limpa de cada chave, com a referência ao bruto de onde saiu.

    Leitor (D-64): se enxerga o processo, vê a ficha inteira (todas as fontes, anotações); das
    etiquetas, só as das visões dele. Se não enxerga, a nota volta vazia (404 na rota)."""
    leitor = cliente
    if leitor is not None:
        if not await visivel(conn, entidade, leitor):
            return {
                "entidade": entidade,
                "fontes": [],
                "tipos": [],
                "consolidado": None,
                "registros": [],
            }
        cliente = None
    ultimas = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .where(limpos.c.entidade == entidade)
        .group_by(limpos.c.chave)
        .subquery()
    )
    q = (
        select(*_COLS_LIMPO)
        .join(ultimas, and_(ultimas.c.chave == limpos.c.chave, ultimas.c.versao == limpos.c.versao))
        .join(brutos, brutos.c.id == limpos.c.bruto_id)
        .order_by(limpos.c.tipo, limpos.c.fonte)
    )
    if (escopo := _escopo(cliente)) is not None:
        q = q.where(escopo)
    registros = [_limpo(linha) for linha in (await conn.execute(q)).all()]
    com_texto = [(r["tipo"], r["dados"]) for r in registros]
    for r in registros:
        r["dados"] = _sem_texto(r["dados"])
    leituras = classificacao.tipos(bib)
    nota: dict[str, Any] = {
        "entidade": entidade,
        # Quem leu a ficha com IA não é fonte do processo: aparece em cada valor que deu (D-152).
        "fontes": sorted({r["fonte"] for r in registros if r["tipo"] not in leituras}),
        "tipos": sorted({r["tipo"] for r in registros}),
        "consolidado": None,
        "registros": registros,
    }
    if cliente is None:
        linha = (
            await conn.execute(
                select(entidades.c.consolidado, entidades.c.resumo).where(
                    entidades.c.entidade == entidade
                )
            )
        ).first()
        if linha is not None:
            if conferida := (linha.resumo or {}).get("conferencia"):
                nota["conferencia"] = conferida
            nota["consolidado"] = linha.consolidado  # inclui entidade só com anotações (D-32)
        elif registros:
            nota["consolidado"] = await consolidar_entidade(conn, entidade, bib)
    elif registros:
        # O leitor só vê o consolidado do que lhe foi liberado: calculado na hora.
        nota["consolidado"] = await consolidar_entidade(conn, entidade, bib, cliente)
    if cliente is None:
        nota["etiquetas"] = (await etiquetas_de(conn, [entidade]))[entidade]
        pendentes = (
            await conn.execute(
                select(brutos.c.chave, func.count())
                .where(brutos.c.entidade == entidade, brutos.c.estado.in_(estados.PENDENTES))
                .group_by(brutos.c.chave)
            )
        ).all()
        nota["pendentes"] = {chave: n for chave, n in pendentes}
    if nota["consolidado"]:
        onde = nota["consolidado"].get("tramitacao")
        nota["pelo_numero"] = tramitacao.pelo_numero(bib, entidade, onde)
        nota["resultado"] = trajeto.em_palavras(nota["consolidado"])
        nota["ganhou"] = trajeto.quem_ganhou(nota["consolidado"])
        publicacoes = nota["consolidado"].get("listas", {}).get("publicacoes", [])
        nota["intimacoes"] = prazos.intimacoes(publicacoes, guardar=10)
        nota["audiencias"] = audiencias.montar(
            nota["consolidado"].get("listas", {}).get("movimentos", []), publicacoes, guardar=10
        )
        nota["inicial"] = inicial.situacao(
            com_texto, nota["consolidado"].get("listas", {}), proximos=True
        )
        nota["ligados"] = await ligacoes.do_processo(conn, entidade, leitor)
        if leitor is None and (separados := await ligacoes.separados(conn, entidade)):
            nota["separados"] = separados
    if leitor is not None:
        proprias = await etiquetas_do_cliente(conn, leitor)
        nota["etiquetas"] = [e for e in nota.get("etiquetas", []) if e in proprias]
        nota.pop("pendentes", None)
    return nota


async def listar_entidades(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    filtro: Filtro | None = None,
    depois_de: str | None = None,
    limite: int = 50,
) -> dict[str, Any]:
    """Lista paginada (por nome da entidade) para a UI e para montar visões em bloco.

    Lê só o ``resumo`` materializado (D-28), não o consolidado inteiro."""
    consulta = (
        select(
            entidades.c.entidade,
            entidades.c.atualizado_em,
            entidades.c.fontes,
            entidades.c.tipos,
            entidades.c.registros,
            entidades.c.conflitos,
            entidades.c.resumo,
            entidades.c.ultimo_evento,
        )
        .order_by(entidades.c.entidade)
        .limit(limite + 1)
    )
    if depois_de:
        consulta = consulta.where(entidades.c.entidade > depois_de)
    consulta = (filtro or Filtro()).aplicar(consulta, cliente)
    linhas = (await conn.execute(consulta)).all()
    mais = len(linhas) > limite
    linhas = linhas[:limite]
    rotulos = await etiquetas_de(conn, [r.entidade for r in linhas])
    if cliente is not None:
        proprias = await etiquetas_do_cliente(conn, cliente)
        rotulos = {e: [x for x in v if x in proprias] for e, v in rotulos.items()}
    itens = []
    for r in linhas:
        item: dict[str, Any] = {"entidade": r.entidade, "atualizado_em": r.atualizado_em}
        # Leitor vê o mesmo resumo (D-64), com as etiquetas dele.
        res = r.resumo or {}
        campos = res.get("campos", {})
        tribunal = tribunal_do_numero(r.entidade)
        item |= {
            "fontes": r.fontes,
            "tipos": r.tipos,
            "registros": r.registros,
            "conflitos": r.conflitos,
            "etiquetas": rotulos.get(r.entidade, []),
            "ultimo_evento": r.ultimo_evento,
            "resumo": {
                c: valor
                for c in ("classe", "orgao_julgador", "tribunal", "valor_causa")
                if (valor := campos.get(c, tribunal if c == "tribunal" else None)) is not None
            },
            "uf": uf(r.entidade),
            "nasceu_em": nasceu_em(r.entidade),
            "partes": [p.get("nome") for p in res.get("partes", [])][:6],
            "polos": [p.get("polo") for p in res.get("partes", [])][:6],
            "indicadores": sorted(set(inds := res.get("indicadores", {})) - trajeto.ESTADOS),
            "fase": trajeto.valor(inds, "fase"),
            "situacao": trajeto.valor(inds, "situacao"),
            "resultado": trajeto.em_palavras(res),
            "vencedor": trajeto.valor(inds, trajeto.VENCEDOR),
            "tramitacao": em_palavras(t) if (t := res.get("tramitacao")) else None,
            "inicial": res.get("inicial"),
        }
        if campos.get("aviso_captura"):
            item["aviso_captura"] = campos["aviso_captura"]
        itens.append(item)
    return {"itens": itens, "proximo": itens[-1]["entidade"] if mais and itens else None}


async def versoes(
    conn: AsyncConnection, chave: str, *, cliente: str | None
) -> list[dict[str, Any]]:
    q = (
        select(*_COLS_LIMPO)
        .join(brutos, brutos.c.id == limpos.c.bruto_id)
        .where(limpos.c.chave == chave)
        .order_by(limpos.c.versao.desc())
    )
    if (escopo := _escopo(cliente)) is not None:
        q = q.where(escopo)
    return [_limpo(linha) for linha in (await conn.execute(q)).all()]


async def bruto(conn: AsyncConnection, bruto_id: int, com_conteudo: bool) -> dict[str, Any] | None:
    linha = (await conn.execute(select(brutos).where(brutos.c.id == bruto_id))).first()
    if linha is None:
        return None
    item = dict(linha._mapping)
    item.pop("rotulos_pendentes", None)
    if com_conteudo:
        # Descartado do banco ainda pode estar no arquivo frio (D-68).
        item["conteudo"] = await carregar_corpo(conn, linha.hash_bruto)
    return item


async def intimacoes_com_prazo(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    desde: str,
    etiqueta: str | None = None,
    oab: str | None = None,
    limite: int = 50,
    inicio: int = 0,
) -> dict[str, Any]:
    """Publicações da base que têm prazo escrito, da mais nova para a mais antiga (D-157). Lê o
    resumo materializado, que guarda as mais novas de cada processo."""
    guardadas = func.json_extract(entidades.c.resumo, "$.intimacoes")
    ultima = func.json_extract(entidades.c.resumo, "$.intimacoes[0].data")
    q = Filtro(etiqueta=etiqueta, novidades_desde=desde).aplicar(
        select(
            entidades.c.entidade,
            guardadas.label("intimacoes"),
            func.json_extract(entidades.c.resumo, "$.campos.classe").label("classe"),
        ).where(ultima >= desde),
        cliente,
    )
    if oab:
        q = q.where(func.instr(guardadas, f'"{oab}"') > 0)
    total = (await conn.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    pagina = q.order_by(ultima.desc(), entidades.c.entidade).offset(inicio).limit(limite)
    itens = []
    for r in (await conn.execute(pagina)).all():
        for i in json.loads(r.intimacoes):
            nomeados = {a.get("oab") for a in i["advogados"]}
            if str(i["data"] or "") >= desde and (oab is None or oab in nomeados):
                itens.append({"numero": r.entidade, "classe": r.classe, **i})
    itens.sort(key=lambda i: str(i["data"]), reverse=True)
    lidos = inicio + limite
    return {
        "desde": desde,
        "processos": total,
        "itens": itens,
        "proximo": lidos if lidos < total else None,
    }


async def agenda_de_audiencias(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    de: str,
    ate: str,
    etiqueta: str | None = None,
    limite: int = 50,
    inicio: int = 0,
) -> dict[str, Any]:
    """As audiências da base no período, da mais próxima para a mais distante, inclusive as que
    foram canceladas ou remarcadas: quem tinha a data anotada precisa saber (D-170)."""
    guardadas = func.json_extract(entidades.c.resumo, "$.audiencias")

    def campo(nome: str) -> Any:
        return func.json_extract(entidades.c.resumo, f"$.campos.{nome}").label(nome)

    q = Filtro(etiqueta=etiqueta).aplicar(
        select(
            entidades.c.entidade,
            guardadas.label("audiencias"),
            func.json_extract(entidades.c.resumo, "$.partes").label("partes"),
            campo("classe"),
            campo("orgao_julgador"),
        ).where(indexado(AUDIENCIA) >= de),
        cliente,
    )
    itens = []
    for r in (await conn.execute(q)).all():
        for a in json.loads(r.audiencias):
            if de <= a["data"] <= ate:
                nomes = [p.get("nome") for p in json.loads(r.partes or "[]")][:4]
                itens.append(
                    {
                        "numero": r.entidade,
                        "classe": r.classe,
                        "orgao": r.orgao_julgador,
                        "partes": nomes,
                        **a,
                    }
                )
    itens.sort(key=lambda a: (a["data"], a.get("hora") or "", a["numero"]))
    seguinte = inicio + limite
    return {
        "de": de,
        "ate": ate,
        "total": len(itens),
        "marcadas": sum(a["situacao"] == "marcada" for a in itens),
        "itens": itens[inicio:seguinte],
        "proximo": seguinte if seguinte < len(itens) else None,
    }


async def grupo_fechado(conn: AsyncConnection, grupo_id: int) -> bool:
    q = select(grupos.c.estado).where(grupos.c.id == grupo_id)
    return bool(await conn.scalar(q) != estados.GRUPO_ABERTO)


async def itens_do_grupo(
    conn: AsyncConnection, grupo_id: int, limite: int, inicio: int
) -> dict[str, Any]:
    b, agora = brutos.c, time.time()
    q = (
        select(b.id, b.chave, b.entidade, b.trecho, b.tamanho, b.recebido_em, b.reservado_ate)
        .where(b.grupo_id == grupo_id, b.estado.in_(estados.PENDENTES), b.id > inicio)
        .order_by(b.id)
        .limit(limite + 1)
    )
    linhas = [dict(r) for r in (await conn.execute(q)).mappings()]
    for x in linhas:
        x["reservado"] = (x.pop("reservado_ate") or 0) > agora
    proximo = linhas[limite - 1]["id"] if len(linhas) > limite else None
    return {"itens": linhas[:limite], "proximo": proximo}


async def listar_grupos(
    conn: AsyncConnection, estado: str | None, limite: int = 200, inicio: int = 0
) -> dict[str, Any]:
    """Os formatos parados, do que segura mais capturas para o que segura menos."""
    pendentes = (
        select(brutos.c.grupo_id, func.count().label("itens"))
        .where(brutos.c.estado.in_(estados.PENDENTES))
        .group_by(brutos.c.grupo_id)
        .subquery()
    )
    q = (
        select(grupos, func.coalesce(pendentes.c.itens, 0).label("itens"))
        .outerjoin(pendentes, pendentes.c.grupo_id == grupos.c.id)
        .order_by(func.coalesce(pendentes.c.itens, 0).desc(), grupos.c.id)
        .offset(inicio)
        .limit(limite + 1)
    )
    if estado:
        q = q.where(grupos.c.estado == estado)
    saida = []
    agora = time.time()
    # Uma consulta para a página e outra para os exemplos, sem uma ida ao banco por grupo.
    linhas = (await conn.execute(q)).all()
    proximo = inicio + limite if len(linhas) > limite else None
    linhas = linhas[:limite]
    ids = [x.id for x in linhas if x.itens]
    exemplos = {}
    b = brutos.c
    for i in range(0, len(ids), 500):
        exemplo = (
            select(b.id)
            .where(b.grupo_id == grupos.c.id, b.estado.in_(estados.PENDENTES))
            .order_by(b.processado_em.desc(), b.id.desc())
            .limit(1)
            .correlate(grupos)
            .scalar_subquery()
        )
        consulta = select(b.id, b.chave, b.trecho, b.erro, b.grupo_id).where(
            b.id.in_(select(exemplo).select_from(grupos).where(grupos.c.id.in_(ids[i : i + 500])))
        )
        exemplos.update({x.grupo_id: x for x in await conn.execute(consulta)})
    for linha in linhas:
        g = dict(linha._mapping)
        g["idade_seconds"] = round(agora - g["primeiro_visto"], 1)
        ex = exemplos.get(linha.id)
        g["exemplo"] = None
        if ex:
            g["exemplo"] = dict(id=ex.id, chave=ex.chave, trecho=ex.trecho, erro=ex.erro)
            if ex.erro:
                motivo, _, detalhe = ex.erro.partition(": ")
                g.update(motivo=motivo, ultimo_erro=detalhe or None)
        saida.append(g)
    return {"grupos": saida, "proximo": proximo}


def _percentil(valores: list[float], p: float) -> float | None:
    if not valores:
        return None
    ordenados = sorted(valores)
    indice = min(len(ordenados) - 1, max(0, round(p * (len(ordenados) - 1))))
    return round(ordenados[indice], 1)


def _plural(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


async def resumo(conn: AsyncConnection, janela_seconds: int) -> dict[str, Any]:
    agora = time.time()
    desde = agora - janela_seconds

    async def contar(*condicoes: Any) -> int:
        return int((await conn.execute(select(func.count()).where(*condicoes))).scalar_one())

    recebidos = await contar(brutos.c.recebido_em >= desde)
    na_janela = brutos.c.recebido_em >= desde
    processados = await contar(
        na_janela, brutos.c.estado.not_in((estados.RECEBIDO, estados.CLASSIFICANDO))
    )
    automaticos = await contar(na_janela, brutos.c.primeira_passagem == 1)
    tratados = await contar(brutos.c.processado_em >= desde, brutos.c.estado.in_(estados.TRATADOS))
    sem_mudanca = await contar(
        brutos.c.processado_em >= desde, brutos.c.estado == estados.SEM_MUDANCA
    )
    publicados = int(
        (
            await conn.execute(select(func.count()).where(limpos.c.publicado_em >= desde))
        ).scalar_one()
    )
    na_fila = await contar(brutos.c.estado.in_((estados.RECEBIDO, estados.CLASSIFICANDO)))
    parados = await contar(brutos.c.estado.in_(estados.PENDENTES))

    abertos = (
        await conn.execute(
            select(grupos.c.id, grupos.c.primeiro_visto).where(
                grupos.c.estado == estados.GRUPO_ABERTO
            )
        )
    ).all()
    novos_formatos = sum(1 for g in abertos if g.primeiro_visto >= desde)
    resolvidos = (
        await conn.execute(
            select(grupos.c.primeiro_visto, grupos.c.resolvido_em).where(
                grupos.c.resolvido_em >= desde
            )
        )
    ).all()
    duracoes = [g.resolvido_em - g.primeiro_visto for g in resolvidos]
    total_entidades = int(
        (await conn.execute(select(func.count()).select_from(entidades))).scalar_one()
    )
    com_conflito = int(
        (
            await conn.execute(
                select(func.count()).select_from(entidades).where(so_os(COM_CONFLITO))
            )
        ).scalar_one()
    )
    parciais = int(
        (
            await conn.execute(
                select(func.count()).select_from(entidades).where(so_os(CAPTURA_PARCIAL))
            )
        ).scalar_one()
    )
    pct = round(100 * automaticos / processados, 1) if processados else None

    texto = f"{_plural(tratados, 'tratado', 'tratados')}"
    if pct is not None:
        texto += f" ({pct:g}% sem intervenção)"
    if abertos:
        texto += (
            f", {_plural(len(abertos), 'formato pendente', 'formatos pendentes')}"
            f" com {_plural(parados, 'item parado', 'itens parados')}"
        )
        if novos_formatos:
            texto += f" ({_plural(novos_formatos, 'novo', 'novos')})"
    else:
        texto += ", nenhum item parado"
    if na_fila:
        texto += f"; {na_fila} na fila"

    return {
        "janela_seconds": janela_seconds,
        "texto": texto,
        "recebidos": recebidos,
        "tratados": tratados,
        "publicados": publicados,
        "sem_mudanca": sem_mudanca,
        "na_fila": na_fila,
        "itens_parados": parados,
        "grupos_abertos": len(abertos),
        "capturas_parciais": parciais,
        "formatos_novos": novos_formatos,
        "pendencia_mais_antiga_seconds": (
            round(agora - min(g.primeiro_visto for g in abertos), 1) if abertos else None
        ),
        "percentual_sem_intervencao": pct,
        "entidades": total_entidades,
        "entidades_com_conflito": com_conflito,
        "resolucao_formato_seconds": {
            "resolvidos": len(duracoes),
            "p50": _percentil(duracoes, 0.5),
            "p95": _percentil(duracoes, 0.95),
        },
    }


# --- Navegação do robô (D-31) ---------------------------------------------------------------


async def consolidado(conn: AsyncConnection, entidade: str) -> dict[str, Any] | None:
    linha = (
        await conn.execute(select(entidades.c.consolidado).where(entidades.c.entidade == entidade))
    ).first()
    return None if linha is None else dict(linha.consolidado)


_ROTULOS_DOCUMENTO = ("nome", "tipo", "nome_arquivo")


def filtrar_documentos(
    entidade: str,
    c: dict[str, Any],
    *,
    tipo: str | None = None,
    q: str | None = None,
    ident: str | None = None,
    desde: str | None = None,
    ate: str | None = None,
    limite: int = 200,
    inicio: int = 0,
) -> dict[str, Any]:
    listas = c.get("listas", {})
    docs = listas.get("documentos", [])
    # Arquivo que não é de um documento do índice (a petição inicial enviada à parte) também é
    # documento do processo: quem procura por ele aqui precisa achar.
    ligados = {a.get("id") for d in docs for a in d.get("arquivos", [])}
    docs = docs + [
        {
            **{k: a[k] for k in ("id", "nome", "paginas", "tem_texto") if a.get(k) is not None},
            "tipo": a.get("nome") or a.get("documento"),
            "fontes": a.get("fontes", []),
            "arquivos": [a],
        }
        for a in listas.get("arquivos", [])
        if a.get("escopo") == "documento" and a.get("id") not in ligados
    ]
    total = len(docs)
    if tipo:
        alvo = normalizar(tipo)
        docs = [d for d in docs if alvo in normalizar(d.get("tipo"))]
    if q:
        alvo = normalizar(q)
        docs = [
            d
            for d in docs
            if alvo in normalizar(" ".join(str(d.get(k) or "") for k in _ROTULOS_DOCUMENTO))
        ]
    if ident:
        docs = [
            d
            for d in docs
            if ident in (d.get("id"), *(d.get("ids") or {}).values())
            or ident == str(d.get("sequencia"))
        ]
    if desde:
        docs = [d for d in docs if str(d.get("data_juntada") or "") >= desde]
    if ate:
        docs = [d for d in docs if str(d.get("data_juntada") or "")[: len(ate)] <= ate]
    docs = sorted(docs, key=lambda d: str(d.get("data_juntada") or ""), reverse=True)
    return {
        "entidade": entidade,
        "acessos": c.get("listas", {}).get("acessos", []),
        "total": total,
        "encontrados": len(docs),
        "documentos": docs[inicio : inicio + limite],
        "proximo": inicio + limite if inicio + limite < len(docs) else None,
    }


async def frescor(
    conn: AsyncConnection,
    nomes: list[str],
    dias: float | None,
    agora: float,
    cliente: str | None = None,
) -> list[dict[str, Any]]:
    """Para cada CNJ: ``inexistente``, ``minima`` (só descoberta), ``incompleta`` (sem a capa ou
    sem os andamentos, D-155), ``velha`` (última captura há mais de ``dias``) ou ``fresca``; e se
    já há pedido em aberto (D-70). Só existência e idade. Com ``cliente``, só o que ele enxerga e
    só os pedidos dele (D-197). Sem ``dias``, vale o prazo da ficha (D-291)."""
    from .leitura import faltam, pedidos_abertos, prazo_dias, ultimas_capturas

    achadas: dict[str, Any] = {}
    capturas: dict[str, float] = {}
    abertos: dict[str, list[str]] = {}
    for i in range(0, len(nomes), 500):
        parte = nomes[i : i + 500]
        enxerga = set(parte) if cliente is None else await visiveis(conn, parte, cliente)
        for r in await conn.execute(
            select(
                entidades.c.entidade,
                entidades.c.fontes,
                entidades.c.tipos,
                entidades.c.ultimo_evento,
                indexado(ARQUIVADO).label("arquivado"),
            ).where(entidades.c.entidade.in_(enxerga))
        ):
            achadas[r.entidade] = r
        capturas.update(await ultimas_capturas(conn, parte))
        abertos.update(await pedidos_abertos(conn, parte, cliente))
    saida = []
    for nome in nomes:
        e: Any = achadas.get(nome)
        if e is None:
            estado = "inexistente"
        elif list(e.fontes or []) == [FONTE_DESCOBERTA]:
            estado = "minima"
        elif capturas.get(nome, 0) < agora - 86_400 * (
            prazo_dias(bool(e.arquivado)) if dias is None else dias
        ):
            # Idade da última captura recebida (reenvio idêntico também confirma), não da
            # consolidação: regra nova reconsolida tudo sem nada ter sido capturado.
            estado = "velha"
        elif faltam(nome, e.tipos or []):
            estado = "incompleta"
        else:
            estado = "fresca"
        item: dict[str, Any] = {"entidade": nome, "estado": estado}
        if e is not None:
            item["ultima_captura"] = capturas.get(nome)
            item["ultimo_andamento"] = e.ultimo_evento
        if nome in abertos:
            item["pedidos_abertos"] = abertos[nome]
        saida.append(item)
    return saida


async def falhas_operacionais(
    conn: AsyncConnection, horas: int, fonte: str | None, script: str | None, motivo: str | None
) -> list[dict[str, Any]]:
    """Pendências atuais por grupo e versão registrada na captura."""
    b = brutos.c
    causa = case(
        *[(b.erro.startswith(m, autoescape=True), m) for m in estados.MOTIVOS],
        else_=grupos.c.motivo,
    ).label("motivo")
    campos = (b.grupo_id, b.fonte, b.tipo, b.script, b.script_versao, causa)
    q = (
        select(*campos, func.count().label("itens"))
        .select_from(brutos.join(grupos, b.grupo_id == grupos.c.id))
        .where(b.estado.in_(estados.PENDENTES), b.recebido_em >= time.time() - horas * 3600)
        .group_by(*campos)
        .order_by(func.count().desc(), *campos)
        .limit(50)
    )
    for coluna, valor in ((b.fonte, fonte), (b.script, script), (causa, motivo)):
        if valor is not None:
            q = q.where(coluna == valor)
    return [dict(r) for r in (await conn.execute(q)).mappings()]


async def monitoramento(
    conn: AsyncConnection, horas: int, minimo: int, aumento_pp: int, agora: float
) -> dict[str, Any]:
    """Duas janelas completas de recebimento, com o estado atual dos brutos."""
    largura = horas * 3600
    fim = int(agora) // largura * largura
    meio = fim - largura
    inicio = meio - largura
    b = brutos.c
    atual = b.recebido_em >= meio
    dimensoes = (b.fonte, b.tipo, b.script, b.script_versao)
    q = (
        select(
            *dimensoes,
            atual.label("atual"),
            func.count().label("total"),
            func.sum(case((b.estado.in_(estados.PENDENTES), 1), else_=0)).label("falhas"),
        )
        .where(
            b.historico == 0,
            b.recebido_em >= inicio,
            b.recebido_em < fim,
            b.estado.in_((*estados.PENDENTES, *estados.TRATADOS)),
        )
        .group_by(*dimensoes, atual)
        .order_by(*dimensoes)
    )
    # Inclua o total da fonte para não perder falhas sem parser ou uma troca de versão.
    grupos: dict[tuple[Any, ...], list[list[int]]] = {}
    for fonte, tipo, script, versao, recente, total, falhas in await conn.execute(q):
        for chave in (
            ((fonte, tipo, None, None), (fonte, tipo, script, versao))
            if script
            else ((fonte, tipo, None, None),)
        ):
            contagens = grupos.setdefault(chave, [[0, 0], [0, 0]])[int(recente)]
            contagens[0] += total
            contagens[1] += falhas

    def medidas(total: int, falhas: int) -> dict[str, Any]:
        return {
            "total": total,
            "falhas": falhas,
            "percentual": round(100 * falhas / total, 2) if total else None,
        }

    linhas = []
    for (fonte, tipo, script, versao), ((n0, f0), (n1, f1)) in grupos.items():
        suficiente = min(n0, n1) >= minimo
        alerta = suficiente and 100 * (f1 * n0 - f0 * n1) >= aumento_pp * n0 * n1
        linhas.append(
            {
                "fonte": fonte,
                "tipo": tipo,
                "script": script,
                "versao": versao,
                "anterior": medidas(n0, f0),
                "atual": medidas(n1, f1),
                "situacao": "amostra_insuficiente"
                if not suficiente
                else "alerta"
                if alerta
                else "normal",
                "chave_alerta": [fim, horas, fonte, tipo, script, versao] if alerta else None,
            }
        )
    return {
        "inicio": inicio,
        "divisao": meio,
        "fim": fim,
        "minimo": minimo,
        "aumento_pp": aumento_pp,
        "grupos": linhas,
    }


async def acompanhar_lote(conn: AsyncConnection, ids: list[int]) -> dict[str, Any]:
    b = brutos.c
    linhas = await conn.execute(select(b.id, b.estado, b.grupo_id).where(b.id.in_(ids)))
    itens = {r.id: dict(r._mapping) for r in linhas}
    contagem = dict(processados=0, retidos=0, descartados=0, aguardando=0, ausentes=0)
    for id in ids:
        if id not in itens:
            contagem["ausentes"] += 1
        elif itens[id]["estado"] in estados.TRATADOS:
            contagem["processados"] += 1
        elif itens[id]["estado"] in estados.PENDENTES:
            contagem["retidos"] += 1
        elif itens[id]["estado"] == estados.DESCARTADO:
            contagem["descartados"] += 1
        else:
            contagem["aguardando"] += 1
    return dict(
        total=len(ids),
        contagem=contagem,
        itens=[itens.get(id, {"id": id, "estado": "ausente"}) for id in ids],
    )


async def falhas_similares(conn: AsyncConnection) -> dict[str, Any]:
    b = brutos.c
    campos = (b.tipo, b.formato, b.assinatura)
    # Agrega assinaturas estruturais sem ler os corpos nem juntar filas de clientes.
    familias = (
        select(*campos, func.count().label("volume"))
        .where(b.estado.in_(estados.PENDENTES))
        .group_by(*campos)
        .having(func.count(func.distinct(b.grupo_id)) > 1)
        .order_by(func.count().desc(), *campos)
        .limit(50)
        .subquery()
    )
    g = grupos.c
    q = (
        select(g.tipo, g.formato, g.assinatura, g.id, g.fonte, familias.c.volume)
        .select_from(
            grupos.join(
                familias,
                and_(
                    g.tipo == familias.c.tipo,
                    g.formato == familias.c.formato,
                    g.assinatura == familias.c.assinatura,
                ),
            )
        )
        .where(g.id.in_(select(b.grupo_id).where(b.estado.in_(estados.PENDENTES))))
        .order_by(familias.c.volume.desc(), g.id)
    )
    saida: dict[Any, Any] = {}
    for r in await conn.execute(q):
        familia = saida.setdefault(
            (r.tipo, r.formato, r.assinatura),
            dict(tipo=r.tipo, formato=r.formato, itens=r.volume, grupos=[]),
        )
        familia["grupos"].append(dict(id=r.id, fonte=r.fonte))
    return {"familias": list(saida.values())}


def _incompletas() -> Any:
    return func.json_extract(entidades.c.resumo, "$.conferencia.incompletas")


def com_fonte_incompleta(etiqueta: str | None = None, cliente: str | None = None) -> Any:
    q = select(entidades.c.entidade, _incompletas().label("incompletas")).where(
        so_os(FONTE_INCOMPLETA)
    )
    return Filtro(etiqueta=etiqueta).aplicar(q, cliente)


async def fontes_incompletas(
    conn: AsyncConnection,
    fonte: str | None = None,
    etiqueta: str | None = None,
    limite: int = 50,
    sem_pedido: bool = False,
    inicio: int = 0,
) -> dict[str, Any]:
    """Processos em que uma fonte veio cortada, com o total por fonte: o que recapturar.
    ``sem_pedido``: só os que ninguém pediu de novo ainda."""
    por_fonte: dict[str, int] = defaultdict(int)
    itens = []
    q = com_fonte_incompleta(etiqueta)
    if sem_pedido:
        abertos = select(pedidos.c.entidade).where(pedidos.c.estado.in_(EM_ABERTO))
        q = q.where(entidades.c.entidade.not_in(abertos))
    for r in (await conn.execute(q)).all():
        for i in json.loads(r.incompletas):
            por_fonte[i["fonte"]] += 1
            if fonte in (None, i["fonte"]):
                itens.append({"numero": r.entidade, **i, "resumo": conferencia.em_palavras(i)})
    ordem = {"no_fim": 0, "no_meio": 1, "no_comeco": 2}
    itens.sort(key=lambda i: (ordem[i["onde"]], -i["faltam"], i["numero"]))
    return {
        "total": len(itens),
        "fontes": dict(sorted(por_fonte.items(), key=lambda f: (-f[1], f[0]))),
        "itens": itens[inicio : inicio + limite],
        "proximo": inicio + limite if inicio + limite < len(itens) else None,
    }


# O motivo é o último registrado pelo grupo. Não reproduzir erros ou conteúdo externo.
_ORIENTACOES = {
    "sem_script": (
        "Nenhum parser reconheceu a captura",
        "Confira o formato e as regras de reconhecimento",
    ),
    "sem_schema": ("Tipo sem schema", "Confira o tipo enviado e a biblioteca"),
    "ambiguo": ("Mais de um parser reconheceu a captura", "Compare as regras de reconhecimento"),
    "excecao": ("Falha de execução", "Confira o erro e reproduza com a amostra mascarada"),
    "timeout": ("Tempo de execução excedido", "Investigue o custo do parser na amostra"),
    "schema_invalido": ("Saída incompatível com o schema", "Compare campos e tipos com o schema"),
    "entidade_divergente": (
        "Identidade divergente",
        "Verifique a chave e a origem antes de reprocessar",
    ),
    "implausivel": ("Dados em quarentena", "Confira se a página contém erro ou sessão expirada"),
    "cnj_invalido": ("Número CNJ inválido", "Confira o número na fonte de origem"),
}
_RISCO_IDENTIDADE = ("entidade_divergente", "cnj_invalido")


async def grupos_presos(conn: AsyncConnection, limite: int) -> dict[str, Any]:
    g, b = grupos.c, brutos.c
    risco = case((g.motivo.in_(_RISCO_IDENTIDADE), 1), else_=0)
    volume = func.count()
    q = (
        select(
            g.id,
            g.fonte,
            g.tipo,
            g.formato,
            g.motivo,
            volume.label("itens"),
            func.count().over().label("total"),
            func.sum(volume).over().label("retidos"),
        )
        .select_from(grupos.join(brutos, b.grupo_id == g.id))
        .where(b.estado.in_(estados.PENDENTES))
        .group_by(g.id, g.fonte, g.tipo, g.formato, g.motivo)
        .order_by(risco.desc(), volume.desc(), func.min(b.recebido_em), g.id)
        .limit(limite)
    )
    linhas = (await conn.execute(q)).all()
    pendencias = []
    for r in linhas:
        causa, acao = _ORIENTACOES.get(r.motivo, ("Motivo desconhecido", "Confira a amostra"))
        pendencias.append(
            dict(
                grupo_id=r.id,
                fonte=r.fonte,
                tipo=r.tipo,
                formato=r.formato,
                itens=r.itens,
                prioridade="alta" if r.motivo in _RISCO_IDENTIDADE else "normal",
                ultimo_motivo=r.motivo,
                causa_provavel=causa,
                acao=acao,
                proxima_chamada=dict(
                    ferramenta="pendencias",
                    argumentos=dict(grupo_id=r.id, n=2, sanitizar=True),
                ),
            )
        )
    return dict(
        total_grupos=linhas[0].total if linhas else 0,
        retidos=linhas[0].retidos if linhas else 0,
        grupos=pendencias,
    )
