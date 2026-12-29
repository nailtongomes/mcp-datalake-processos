"""Remessa: o que alguém mandou de uma vez, com um código para acompanhar e desfazer (D-187).

Quem envia abre uma remessa e a informa em cada lote. A captura guarda o código. Desfazer apaga
as capturas, o que saiu delas e as etiquetas que a remessa pôs, e refaz a ficha com o que veio de
outro lugar. O que já estava na base, ou que outro entregou igual depois, não é da remessa.
"""

from __future__ import annotations

import asyncio
import secrets
import sqlite3
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import and_, delete, exists, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import backup, estados, faltas, guardados, pedidos
from .agentes_ia import PREFIXO
from .biblioteca import Biblioteca
from .config import DIA
from .conhecimento import atualizar_entidade
from .db import Database
from .erros import Conflito, NaoEncontrado
from .executor import Executor
from .ingestao import CONTRIBUICAO, de_contribuicao
from .pipeline import _fechar_grupo_se_vazio
from .reanalise import reanalisar
from .schema import (
    anotacoes,
    auditoria,
    brutos,
    conteudos,
    entidades,
    envios,
    etiquetas,
    limpos,
    referencias,
)
from .schema import pedidos as fila

POR_CHAMADA = 200  # processos refeitos por chamada: quem desfaz repete até acabar
COPIA_ANTES = 500  # processos: a partir daqui, desfazer guarda antes uma cópia do banco
PASSO = 25  # processos por transação
_LENDO = (estados.RECEBIDO, estados.CLASSIFICANDO)
_ALFABETO = "abcdefghjkmnpqrstuvwxyz23456789"  # sem o que se confunde ao ditar


async def criar(
    conn: AsyncConnection,
    nome: str,
    quem: str,
    autor: str,
    prefixo: str = "",
    rotulos: list[str] | None = None,
) -> str:
    codigo = prefixo + "".join(secrets.choice(_ALFABETO) for _ in range(8))
    agora = time.time()
    await conn.execute(
        insert(envios).values(
            codigo=codigo,
            nome=nome,
            quem=quem,
            autor=autor,
            etiquetas=rotulos or [],
            criado_em=agora,
            ultimo_em=agora,
        )
    )
    return codigo


async def _ler(conn: AsyncConnection, codigo: str, quem: str | None) -> Any:
    """``quem``: só a remessa desse token. A dos outros responde como se não existisse."""
    r = (await conn.execute(select(envios).where(envios.c.codigo == codigo))).first()
    if r is None or (quem is not None and r.quem != quem):
        raise NaoEncontrado(f"não há remessa {codigo} deste acesso")
    return r


async def usar(conn: AsyncConnection, codigo: str, quem: str, rotulos: list[str]) -> None:
    """Confere que a remessa é de quem entrega e segue aberta; anota as etiquetas do lote."""
    r = await _ler(conn, codigo, quem)
    if r.desfeito_em is not None:
        raise Conflito(f"a remessa {codigo} foi desfeita: abra outra")
    juntas = sorted({*r.etiquetas, *rotulos})
    await conn.execute(
        update(envios)
        .where(envios.c.codigo == codigo)
        .values(etiquetas=juntas, ultimo_em=time.time())
    )


def _contagens() -> list[Any]:
    e = brutos.c.estado
    return [
        func.count().label("capturas"),
        func.count(brutos.c.entidade.distinct()).label("processos"),
        func.count().filter(e.in_(estados.TRATADOS)).label("na_ficha"),
        func.count().filter(e.in_(estados.PENDENTES)).label("pendentes"),
        func.count().filter(e.in_(_LENDO)).label("lendo"),
        func.count().filter(e == estados.DESCARTADO).label("descartadas"),
    ]


def _retrato(r: Any, contagem: dict[str, int]) -> dict[str, Any]:
    return {
        "codigo": r.codigo,
        "nome": r.nome,
        "autor": r.autor,
        "etiquetas": r.etiquetas,
        "criado_em": r.criado_em,
        "desfeito_em": r.desfeito_em,
        "desfeito_por": r.desfeito_por,
        "contagem": contagem,
    }


async def listar(
    conn: AsyncConnection, quem: str | None, limite: int, contribuicoes: bool = False
) -> list[dict[str, Any]]:
    """As de um software cliente têm lista própria: são muitas e esconderiam as outras."""
    delas = envios.c.codigo.startswith(CONTRIBUICAO, autoescape=True)
    q = select(envios).where(delas if contribuicoes else ~delas)
    q = q.order_by(envios.c.criado_em.desc()).limit(limite)
    linhas = (await conn.execute(q.where(envios.c.quem == quem) if quem else q)).all()
    contagens = await conn.execute(
        select(brutos.c.envio, *_contagens())
        .where(brutos.c.envio.in_([r.codigo for r in linhas]))
        .group_by(brutos.c.envio)
    )
    por_codigo = {c.pop("envio"): c for c in (dict(r._mapping) for r in contagens)}
    vazia = {c.name: 0 for c in _contagens()}
    return [_retrato(r, por_codigo.get(r.codigo, vazia)) for r in linhas]


async def situacao(
    conn: AsyncConnection, codigo: str, quem: str | None, depois_de: int, limite: int
) -> dict[str, Any]:
    """O destino de cada captura: na ficha (e o que ainda falta nela), pendente e por quê."""
    r = await _ler(conn, codigo, quem)
    b = brutos.c
    contagem = (await conn.execute(select(*_contagens()).where(b.envio == codigo))).one()
    linhas = (
        await conn.execute(
            select(b.id, b.chave, b.entidade, b.estado, b.erro, b.grupo_id, b.script)
            .where(b.envio == codigo, b.id > depois_de)
            .order_by(b.id)
            .limit(limite)
        )
    ).all()
    nomes = sorted({x.entidade for x in linhas})
    falta: dict[str, list[str]] = {}
    for i in range(0, len(nomes), 500):
        e = entidades.c
        q = select(e.entidade, e.consolidado, e.tipos).where(e.entidade.in_(nomes[i : i + 500]))
        for n in await conn.execute(q):
            nota = {"entidade": n.entidade, "consolidado": n.consolidado, "tipos": n.tipos}
            falta[n.entidade] = [f["o_que"] for f in faltas.da_ficha(nota)]
    itens = []
    for x in linhas:
        item: dict[str, Any] = {"id": x.id, "chave": x.chave, "entidade": x.entidade}
        if x.estado in estados.TRATADOS:
            item |= {"destino": "ficha", "falta": falta.get(x.entidade, []), "parser": x.script}
        elif x.estado in estados.PENDENTES:
            item |= {"destino": "pendente", "motivo": x.erro, "grupo_id": x.grupo_id}
        else:
            item["destino"] = "lendo" if x.estado in _LENDO else "descartado"
        itens.append(item)
    return {
        **_retrato(r, dict(contagem._mapping)),
        "itens": itens,
        "proximo": linhas[-1].id if len(linhas) == limite else None,
    }


async def _so_dela(conn: AsyncConnection, codigo: str) -> int:
    """Processos que só existem por causa da remessa: somem com ela."""
    outro = brutos.alias()
    b = brutos.c
    q = select(func.count(b.entidade.distinct())).where(
        b.envio == codigo,
        ~exists().where(
            outro.c.entidade == b.entidade, or_(outro.c.envio.is_(None), outro.c.envio != codigo)
        ),
        ~exists().where(anotacoes.c.entidade == b.entidade, anotacoes.c.substituida_em.is_(None)),
    )
    return int(await conn.scalar(q) or 0)


async def _tirar(
    conn: AsyncConnection, bib: Biblioteca, r: Any, nome: str
) -> tuple[bool, list[int], list[str]]:
    """Apaga o que a remessa pôs neste processo. (precisa refazer?, grupos mexidos, corpos)."""
    b = brutos.c
    saiu = await apagar(conn, nome, b.envio == r.codigo, r.criado_em)
    e = etiquetas.c
    outra = de_contribuicao(r.codigo) and await conn.scalar(
        select(b.id)
        .where(b.entidade == nome, b.robo == r.quem, b.envio.startswith(CONTRIBUICAO))
        .limit(1)
    )
    if not outra:  # o software mandou mais deste processo: ele continua na carteira
        await conn.execute(delete(etiquetas).where(e.entidade == nome, _postas(r)))
    await atualizar_entidade(conn, nome, bib, silencioso=True)
    return saiu


async def soltar(conn: AsyncConnection, grupos: Iterable[int], corpos: Iterable[str]) -> None:
    """Fecha as pendências que esvaziaram e apaga o conteúdo que ninguém mais usa."""
    for g in grupos:
        await _fechar_grupo_se_vazio(conn, g, time.time())
    lista, c = sorted(set(corpos)), conteudos.c
    for i in range(0, len(lista), 500):
        sem_uso = ~exists().where(brutos.c.hash_bruto == c.hash)
        await conn.execute(delete(conteudos).where(c.hash.in_(lista[i : i + 500]), sem_uso))


async def apagar(
    conn: AsyncConnection, nome: str, quais: Any, desde: float
) -> tuple[bool, list[int], list[str]]:
    """Tira deste processo as capturas ``quais`` e o que saiu delas, sem refazer a ficha. Devolve o
    mesmo que :func:`_tirar`. ``desde``: quando elas começaram a chegar."""
    b, v = brutos.c, limpos.c
    dela = (
        await conn.execute(
            select(b.id, b.chave, b.grupo_id, b.hash_bruto).where(b.entidade == nome, quais)
        )
    ).all()
    ids = [x.id for x in dela]
    versoes = (
        await conn.execute(
            select(v.id, v.chave, v.versao, v.bruto_id).where(
                v.entidade == nome,
                v.chave.in_(select(v.chave).where(v.bruto_id.in_(ids))),
            )
        )
    ).all()
    por_chave: dict[str, list[Any]] = defaultdict(list)
    for x in versoes:
        por_chave[x.chave].append(x)
    refazer = False
    apagar: list[int] = []
    for linhas in por_chave.values():
        saem = [x for x in linhas if x.bruto_id in ids]
        ficam = [x for x in linhas if x.bruto_id not in ids]
        apagar += [x.id for x in saem]
        # Versão posterior pode carregar item desta remessa; anterior podada não volta sozinha.
        refazer |= any(x.versao > min(s.versao for s in saem) for x in ficam) or (
            not ficam and min(x.versao for x in linhas) > 1
        )
    # Captura de outro que não mudou nada porque a remessa já tinha trazido o mesmo.
    refazer |= bool(
        ids
        and await conn.scalar(
            select(func.count()).where(
                b.entidade == nome,
                b.id > min(ids),
                b.id.not_in(ids),
                b.estado.in_(estados.TRATADOS),
            )
        )
    )
    await conn.execute(delete(limpos).where(v.id.in_(apagar)))
    await conn.execute(update(brutos).where(b.limpo_id.in_(apagar)).values(limpo_id=None))
    await conn.execute(delete(referencias).where(referencias.c.bruto_id.in_(ids)))
    await conn.execute(delete(brutos).where(b.id.in_(ids)))
    # O pedido que ela atendeu volta para a fila: o cliente continua sem a peça.
    f = fila.c
    await conn.execute(
        update(fila)
        .where(
            f.entidade == nome,
            f.estado == pedidos.ATENDIDO,
            f.atendido_em >= desde,
            f.atendido_por.in_({x.chave for x in dela}),
        )
        .values(estado=pedidos.ABERTO, atendido_em=None, atendido_por=None, tentativas=0)
    )
    return refazer, [x.grupo_id for x in dela if x.grupo_id], [x.hash_bruto for x in dela]


def _postas(r: Any) -> Any:
    """As etiquetas que a remessa pôs, e não as que o processo já tinha."""
    e = etiquetas.c
    nomes = (r.quem, r.quem.replace("token:", "token-"), r.autor.removeprefix(PREFIXO))
    return and_(e.etiqueta.in_(r.etiquetas), e.criado_em >= r.criado_em, e.autor.in_(nomes))


async def desfazer(
    db: Database,
    bib: Biblioteca,
    executor: Executor,
    codigo: str,
    *,
    quem: str | None,
    autor: str,
    aplicar: bool,
    ate_dias: int | None = None,
) -> dict[str, Any]:
    """Sem ``aplicar``, só diz o que sairia. Com ele, faz até ``POR_CHAMADA`` processos e devolve
    ``restam``: repita até zero. Interrompido no meio, continua de onde parou.

    ``ate_dias``: remessa mais velha não sai (D-252). A que tira muito processo guarda antes uma
    cópia do banco (D-255). O processo dela que estava na base auxiliar volta antes (D-304)."""
    b = brutos.c
    await guardados.trazer(db, await asyncio.to_thread(db.auxiliar.da_remessa, codigo))
    async with db.leitura() as conn:
        r = await _ler(conn, codigo, quem)
        if ate_dias and r.desfeito_em is None and r.criado_em < time.time() - ate_dias * DIA:
            raise Conflito(
                f"{codigo} tem mais de {ate_dias} dias: só o curador desfaz. Peça a quem forneceu "
                "o acesso"
            )
        contagem = await conn.execute(select(*_contagens()).where(b.envio == codigo))
        antes = dict(contagem.one()._mapping)
        somem = await _so_dela(conn, codigo)
    saida: dict[str, Any] = {"codigo": codigo, "nome": r.nome, "aplicado": aplicar}
    if not aplicar:
        return saida | {"contagem": antes, "somem": somem, "ficam": antes["processos"] - somem}
    if antes["lendo"]:
        raise Conflito(f"{antes['lendo']} captura(s) ainda sendo lida(s): tente em instantes")
    if (
        r.desfeito_em is None
        and antes["processos"] >= COPIA_ANTES
        and db.settings.arquivo_banco is not None
    ):
        try:
            feito = await asyncio.to_thread(backup.fazer, db.settings, "antes")
        except (backup.BackupInvalido, sqlite3.Error, OSError) as exc:
            raise Conflito(f"não deu para guardar a cópia de antes ({exc}): nada mudou") from exc
        saida["copia"] = Path(feito["arquivo"]).name
    async with db.escrita() as conn:
        if r.desfeito_em is None:  # daqui em diante ninguém mais entrega nela
            await conn.execute(
                update(envios)
                .where(envios.c.codigo == codigo)
                .values(desfeito_em=time.time(), desfeito_por=autor)
            )
    async with db.leitura() as conn:
        q = select(b.entidade).where(b.envio == codigo).distinct().limit(POR_CHAMADA)
        nomes = sorted((await conn.execute(q)).scalars())
    refazer: list[str] = []
    for i in range(0, len(nomes), PASSO):
        async with db.escrita() as conn:
            grupos: set[int] = set()
            corpos: set[str] = set()
            for nome in nomes[i : i + PASSO]:
                precisa, mexidos, hashes = await _tirar(conn, bib, r, nome)
                grupos.update(mexidos)
                corpos.update(hashes)
                refazer += [nome] if precisa else []
            await soltar(conn, grupos, corpos)
    parciais = []
    for nome in refazer:
        feito = await reanalisar(db, bib, executor, nome, aplicar=True, quem=autor)
        if feito["resumo"]["incompleta"] or feito["resumo"]["sem_dados_validos"]:
            parciais.append(nome)  # sem o conteúdo guardado, a leitura misturada fica
    async with db.escrita() as conn:
        restam = int(
            await conn.scalar(select(func.count(b.entidade.distinct())).where(b.envio == codigo))
            or 0
        )
        if not restam and not de_contribuicao(codigo):
            # Processo que já estava na base e só ganhou a etiqueta não tem captura da remessa.
            await conn.execute(
                delete(etiquetas).where(_postas(r), etiquetas.c.criado_em <= r.ultimo_em + 1)
            )
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(),
                quem=autor,
                acao="desfazer_envio",
                alvo=codigo,
                detalhes={"nome": r.nome, "processos": len(nomes), "restam": restam},
            )
        )
    return saida | {"processos": len(nomes), "restam": restam, "parciais": parciais}
