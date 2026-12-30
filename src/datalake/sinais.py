"""Sinais de melhoria (D-42).

Quem consome a ficha (agente via MCP/API, pessoa, robô) registra o que achou errado ou
faltando. O sinal vira item da lista de melhorias da telemetria (só a contagem é pública) e
fica para a curadoria ler, corrigir e resolver. É o canal de volta de quem usa o dado.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .consolidacao import normalizar
from .pipeline import Conflito, NaoEncontrado
from .schema import grupos, propostas, sinais, trilha_sinais

CATEGORIAS = (
    "dado_errado",  # a ficha diz algo que não bate com o tribunal
    "dado_faltando",  # campo, documento ou andamento que deveria estar e não está
    "desatualizado",  # a ficha está velha
    "erro",  # a API/MCP falhou ou respondeu algo estranho
    "lento",
    "sugestao",  # campo novo, indicador, formato de saída
    "situacao_incomum",  # nada quebrou, mas alguém precisa olhar (D-216)
)
REPETIDO = "repetido"
CORTE = 280  # caracteres de cada texto na lista; inteiro, só no detalhe
EQUIPE = ("ia", "curador")
SISTEMA = "sistema"  # o que o próprio serviço anota (D-229)
ABERTO = "aberto"
RESOLVIDO = "resolvido"
NAO_PROCEDE = "nao_procede"  # o relato estava errado: é como se mede o fiscal (D-327)


async def registrar(
    conn: AsyncConnection,
    categoria: str,
    texto: str,
    autor: str,
    papel: str,
    entidade: str | None = None,
    chave: str | None = None,
    contexto: dict[str, Any] | None = None,
) -> int:
    if categoria not in CATEGORIAS:
        raise ValueError(f"categoria inválida: use {', '.join(CATEGORIAS)}")
    resultado = await conn.execute(
        insert(sinais).values(
            categoria=categoria,
            texto=texto,
            entidade=entidade,
            chave=chave,
            contexto=contexto,
            autor=autor,
            papel=papel,
            estado=ABERTO,
            criado_em=time.time(),
        )
    )
    chave_primaria = resultado.inserted_primary_key
    assert chave_primaria is not None
    return int(chave_primaria[0])


async def igual_aberto(
    conn: AsyncConnection, categoria: str, texto: str, entidade: str | None
) -> int | None:
    """O problema aberto que a equipe já anotou com estas palavras, para o mesmo processo."""
    s = sinais.c
    mesmo = s.entidade.is_(None) if entidade is None else s.entidade == entidade
    linhas = await conn.execute(
        select(s.id, s.texto)
        .where(s.estado == ABERTO, s.categoria == categoria, s.papel.in_((*EQUIPE, SISTEMA)), mesmo)
        .order_by(s.id.desc())
        .limit(500)
    )
    alvo = " ".join(normalizar(texto).split())
    return next((i for i, t in linhas if " ".join(normalizar(t).split()) == alvo), None)


async def do_sistema(
    conn: AsyncConnection, categoria: str, texto: str, contexto: dict[str, Any]
) -> int:
    """Problema que o serviço percebeu sozinho. Já aberto: soma mais uma vez, com a medida nova."""
    sinal_id = await igual_aberto(conn, categoria, texto, None)
    fase = ABERTO if sinal_id is None else REPETIDO
    if sinal_id is None:
        sinal_id = await registrar(conn, categoria, texto, SISTEMA, SISTEMA, contexto=contexto)
    else:
        mudou = update(sinais).where(sinais.c.id == sinal_id, sinais.c.papel == SISTEMA)
        await conn.execute(mudou.values(contexto=contexto))
    await registrar_evento(conn, sinal_id, SISTEMA, fase, responsavel=SISTEMA)
    return sinal_id


async def abertos_de(conn: AsyncConnection, entidade: str, fora: int) -> list[dict[str, Any]]:
    s = sinais.c
    linhas = await conn.execute(
        select(s.id, s.categoria, s.texto)
        .where(s.estado == ABERTO, s.entidade == entidade, s.id != fora)
        .order_by(s.id.desc())
        .limit(5)
    )
    return [{**r, "texto": r["texto"][:CORTE]} for r in linhas.mappings()]


async def recentes(conn: AsyncConnection, autor: str, desde: float) -> int:
    q = select(func.count()).select_from(sinais)
    n = await conn.scalar(q.where(sinais.c.autor == autor, sinais.c.criado_em >= desde))
    return int(n or 0)


async def listar(
    conn: AsyncConnection,
    estado: str | None = ABERTO,
    limite: int = 100,
    *,
    categoria: str | None = None,
    entidade: str | None = None,
    antes_de: int = 0,
    curto: bool = False,
) -> dict[str, Any]:
    """Uma página, do mais novo para o mais antigo. ``vezes`` conta a primeira e as repetidas;
    ``fase`` é a última etapa anotada."""
    s, t = sinais.c, trilha_sinais.c
    filtro = [
        coluna == valor
        for coluna, valor in ((s.estado, estado), (s.categoria, categoria), (s.entidade, entidade))
        if valor is not None
    ]
    total = await conn.scalar(select(func.count()).select_from(sinais).where(*filtro))
    pagina = select(sinais).where(*filtro).order_by(s.id.desc()).limit(limite + 1)
    if antes_de:
        pagina = pagina.where(s.id < antes_de)
    linhas = [dict(r) for r in (await conn.execute(pagina)).mappings()]
    mais, linhas = len(linhas) > limite, linhas[:limite]
    trilha: dict[int, list[Any]] = {}
    for r in await conn.execute(
        select(t.sinal_id, t.fase, t.quando, t.responsavel)
        .where(t.sinal_id.in_([x["id"] for x in linhas]))
        .order_by(t.id)
    ):
        trilha.setdefault(r.sinal_id, []).append(r)
    itens = []
    for x in linhas:
        passos = trilha.get(x["id"], [])
        repetidas = [p.quando for p in passos if p.fase == REPETIDO]
        fases = [p.fase for p in passos if p.fase != REPETIDO]
        x |= {
            "vezes": 1 + len(repetidas),
            "visto_em": max([x["criado_em"], *repetidas]),
            "fase": fases[-1] if fases else x["estado"],
            "quem": passos[0].responsavel if passos else None,
        }
        if curto:
            texto = " ".join(x["texto"].split())
            x = {k: x[k] for k in ("id", "categoria", "texto", "entidade", "fase", "vezes", "quem")}
            x["texto"] = texto if len(texto) <= CORTE else texto[:CORTE] + " […]"
            x = {k: v for k, v in x.items() if v is not None}
        itens.append(x)
    return {
        "sinais": itens,
        "total": int(total or 0),
        "proximo": linhas[-1]["id"] if mais else None,
    }


async def detalhe(conn: AsyncConnection, sinal_id: int) -> dict[str, Any]:
    """O problema inteiro, com a trilha. Só para a equipe."""
    if await conn.scalar(select(sinais.c.id).where(sinais.c.id == sinal_id)) is None:
        raise NaoEncontrado("sinal não encontrado")
    [resumo] = (await listar(conn, None, 1, antes_de=sinal_id + 1))["sinais"]
    return {**resumo, **await acompanhar(conn, sinal_id)}


async def resolver(conn: AsyncConnection, sinal_id: int, resolucao: str) -> None:
    feito = await conn.execute(
        update(sinais)
        .where(sinais.c.id == sinal_id, sinais.c.estado == ABERTO)
        .values(estado=RESOLVIDO, resolvido_em=time.time(), resolucao=resolucao)
    )
    if not feito.rowcount:
        raise NaoEncontrado("sinal não encontrado ou já resolvido")


async def registrar_evento(
    conn: AsyncConnection,
    sinal_id: int,
    autor: str,
    fase: str,
    nota: str | None = None,
    resposta: str | None = None,
    grupo_id: int | None = None,
    proposta_id: int | None = None,
    responsavel: str | None = None,
    dono: str | None = None,
) -> None:
    for tabela, chave in ((grupos, grupo_id), (propostas, proposta_id)):
        if (
            chave is not None
            and await conn.scalar(select(tabela.c.id).where(tabela.c.id == chave)) is None
        ):
            raise NaoEncontrado("grupo ou proposta inexistente")
    await conn.execute(
        insert(trilha_sinais).values(
            sinal_id=sinal_id,
            autor=autor,
            fase=fase,
            nota=nota,
            resposta=resposta,
            grupo_id=grupo_id,
            proposta_id=proposta_id,
            responsavel=responsavel,
            dono=dono,
            quando=time.time(),
        )
    )


async def acompanhar(
    conn: AsyncConnection, sinal_id: int, dono: str | None = None
) -> dict[str, Any]:
    """A projeção do cliente nunca inclui a resolução interna ou a impressão do autor."""
    t = trilha_sinais.c
    q = select(sinais.c.estado).where(sinais.c.id == sinal_id)
    if dono is not None:
        q = q.where(select(t.id).where(t.sinal_id == sinal_id, t.dono == dono).exists())
    estado = await conn.scalar(q)
    if estado is None:
        raise NaoEncontrado("sinal não encontrado")
    campos = [t.fase, t.quando, t.resposta]
    if dono is None:
        campos.extend([t.autor, t.responsavel, t.nota, t.grupo_id, t.proposta_id])
    eventos = await conn.execute(
        select(*campos)
        .where(t.sinal_id == sinal_id, t.fase != REPETIDO)
        .order_by(t.id.desc())
        .limit(100)
    )
    historico = [dict(r) for r in eventos.mappings()]
    return {"id": sinal_id, "estado": estado, "historico": historico}


async def atualizar(
    conn: AsyncConnection,
    sinal_id: int,
    autor: str,
    fase: str,
    nota: str,
    grupo_id: int | None,
    proposta_id: int | None,
    responsavel: str | None,
) -> None:
    atual = await acompanhar(conn, sinal_id)
    anterior = atual["historico"][0]["fase"] if atual["historico"] else ABERTO
    if atual["estado"] == RESOLVIDO:
        if fase != "reaberto":
            raise Conflito("reabra o sinal antes de investigar")
        if not atual["historico"]:
            legado = (
                await conn.execute(
                    select(sinais.c.resolucao, sinais.c.resolvido_em).where(sinais.c.id == sinal_id)
                )
            ).one()
            await conn.execute(
                insert(trilha_sinais).values(
                    sinal_id=sinal_id,
                    autor="legado",
                    fase=RESOLVIDO,
                    nota=legado.resolucao,
                    quando=legado.resolvido_em or time.time(),
                )
            )
        await conn.execute(
            update(sinais)
            .where(sinais.c.id == sinal_id)
            .values(estado=ABERTO, resolucao=None, resolvido_em=None)
        )
    elif fase == "reaberto":
        raise Conflito("sinal já aberto")
    elif fase == "validacao" and anterior not in ("diagnosticado", "correcao_proposta"):
        raise Conflito("registre o diagnóstico antes da validação")
    elif fase == "correcao_proposta" and proposta_id is None:
        raise ValueError("informe proposta_id")
    await registrar_evento(
        conn,
        sinal_id,
        autor,
        fase,
        nota,
        grupo_id=grupo_id,
        proposta_id=proposta_id,
        responsavel=responsavel or autor,
    )
