"""Vigiar OAB, CPF, CNPJ ou nome (D-136): quem acompanhar, e o que a busca trouxe.

O serviço não busca nada: diz o que está na hora de buscar, com qual coletor e com o comando
pronto, junto do que falta capturar (D-131). Quem roda devolve os números achados; cada processo
ganha a etiqueta da vigia e, se ainda não existia, a ficha mínima (D-56).

O cliente também vigia, dentro da carteira dele (D-144): algumas sem pedir licença, e o que
passar do limite, em vigias ou em processos trazidos, espera a aprovação do curador.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import coletores
from .chaves import chave_pessoa
from .db import inserir
from .erros import Conflito
from .schema import etiquetas, vigias

DIA = 86_400
POR = ("oab", "cpf", "cnpj", "nome")
# O diário publica com atraso, e uma volta pode falhar no meio: a busca recua um pouco.
RECUO_DIAS = 3
DESDE_PADRAO_DIAS = 30
FOLGA = 2 * 3_600  # rodar às 8h01 num dia e às 8h00 no outro ainda é "todo dia"
# O nome vai para uma linha de comando, entre aspas: nada que o terminal interprete (D-131).
_NOME = re.compile(r"\w[\w .&/,'()+-]{4,119}")


REPRESENTANTE = "representante"
_PAPEL = re.compile(r"(?i)(?:(cpf|nome)[_ ])?(parte|representante|advogad[oa])")
_DITO = {
    "oab": "OAB",
    "cpf": "CPF",
    "cnpj": "CNPJ",
    "nome": "nome",
    "cpf_representante": "CPF do representante",
    "nome_representante": "nome do representante",
}
ATIVA, EM_ANALISE, RECUSADA, PARADA = "ativa", "em_analise", "recusada", "parada"
MAX_ESPERANDO = 20  # por cliente: a fila do curador não é lugar para uma lista inteira


class VigiaInvalida(ValueError):
    pass


class LimiteAtingido(Exception):
    """Pedidos demais esperando decisão (vira 429 na API)."""


def ler_alvo(texto: str) -> tuple[str, str, str | None]:
    """``RN1234``, ``cnpj:11.222.333/0001-81``, ``FULANO DE TAL`` ou ``representante:FULANA`` ->
    (por, valor, papel). Sem dizer, CPF e nome são da parte (D-345)."""
    texto = " ".join(texto.split())
    quem, dois_pontos, resto = texto.partition(":")
    if dois_pontos and (m := _PAPEL.fullmatch(quem.strip())):
        por, valor, _ = ler_alvo(f"{m[1]}:{resto.strip()}" if m[1] else resto)
        if m[2].lower() == "parte" or por == "oab":  # a OAB já é de quem representa
            return por, valor, None
        if por == "cnpj":
            raise VigiaInvalida("representante é pessoa: diga o CPF, o nome ou a OAB")
        return por, valor, REPRESENTANTE
    prefixo, dois_pontos, resto = texto.partition(":")
    prefixo = prefixo.lower() if dois_pontos else ""
    if prefixo != "nome":
        if chave := chave_pessoa(texto):
            por, _, valor = chave.partition(":")
            return por, valor, None
        if prefixo in POR or not re.search(r"[^\W\d_]{3}", texto):
            raise VigiaInvalida("CPF ou CNPJ com dígito errado, ou OAB sem a UF (ex.: RN1234)")
    nome = resto.strip() if prefixo == "nome" else texto
    if not _NOME.fullmatch(nome):
        raise VigiaInvalida(
            "nome: de 5 a 120 letras, números, espaço e . & / , ' ( ) + - (sem aspas nem $)"
        )
    return "nome", nome, None


async def definir(
    conn: AsyncConnection,
    *,
    por: str,
    valor: str,
    papel: str | None,
    etiqueta: str,
    dias: int,
    desde: date | None,
    autor: str,
) -> int:
    """Da equipe. Uma por alvo: enviar de novo muda etiqueta e prazo, sem esquecer as buscas."""
    agora = time.time()
    mudaveis: dict[str, Any] = {"etiqueta": etiqueta, "dias": dias, "autor": autor}
    if desde is not None:
        mudaveis["desde"] = desde.isoformat()
        mudaveis["buscas"] = {}  # voltar no tempo é buscar tudo de novo
    inicio = desde or datetime.now(UTC).date() - timedelta(days=DESDE_PADRAO_DIAS)
    codigo = await conn.scalar(
        inserir(conn, vigias)
        .values(
            alvo=_alvo(por, valor, papel),
            papel=papel,
            por=por,
            valor=valor,
            cliente="",
            criado_em=agora,
            estado=ATIVA,
            trazidos=0,
            mudou_em=agora,
            **{"desde": inicio.isoformat(), "buscas": {}, **mudaveis},
        )
        .on_conflict_do_update(index_elements=["cliente", "alvo"], set_=mudaveis)
        .returning(vigias.c.id)
    )
    assert codigo is not None
    return int(codigo)


async def do_cliente(
    conn: AsyncConnection,
    *,
    cliente: str,
    por: str,
    valor: str,
    papel: str | None,
    etiqueta: str,
    dias: int,
    desde: date | None,
    autor: str,
    livres: int,
    teto: int,
    revisar: bool,
) -> int:
    """A vigia que o cliente pede. Até ``livres`` começam na hora; o resto espera o curador."""
    v = vigias.c
    agora = time.time()
    alvo = _alvo(por, valor, papel)
    mudaveis: dict[str, Any] = {"etiqueta": etiqueta, "dias": dias, "autor": autor}
    if desde is not None:
        mudaveis |= {"desde": desde.isoformat(), "buscas": {}}
    meu = (
        (await conn.execute(select(vigias).where(v.cliente == cliente, v.alvo == alvo)))
        .mappings()
        .first()
    )
    if meu is not None and meu["estado"] == RECUSADA:
        raise Conflito("a equipe recusou esta vigia: fale com quem forneceu o acesso")
    if meu is not None and (meu["estado"] in (ATIVA, EM_ANALISE) or meu["teto"] is None):
        # Já decidida, ou aprovada antes e parada pelo cliente: volta como estava.
        estado = ATIVA if meu["estado"] == PARADA else meu["estado"]
        mudou = {"estado": estado, "mudou_em": agora} if estado != meu["estado"] else {}
        await conn.execute(update(vigias).where(v.id == meu["id"]).values(**mudaveis, **mudou))
        return int(meu["id"])
    # Parar e trocar o alvo não abre vaga na hora: senão o limite não limitaria nada.
    ocupadas = await conn.scalar(
        select(func.count()).where(
            v.cliente == cliente,
            v.alvo != alvo,
            v.teto.is_not(None),
            or_(v.estado == ATIVA, (v.estado == PARADA) & (v.mudou_em > agora - DIA)),
        )
    )
    motivo = None
    if revisar:
        motivo = "os pedidos deste acesso passam pela equipe"
    elif (ocupadas or 0) >= livres:
        motivo = f"acima das {livres} vigias sem aprovação"
    if motivo:
        esperando = await conn.scalar(
            select(func.count()).where(v.cliente == cliente, v.estado == EM_ANALISE)
        )
        if (esperando or 0) >= MAX_ESPERANDO:
            raise LimiteAtingido(f"já há {esperando} vigias suas esperando a aprovação da equipe")
    estados = {"estado": EM_ANALISE if motivo else ATIVA, "motivo": motivo, "mudou_em": agora}
    if meu is not None:
        await conn.execute(update(vigias).where(v.id == meu["id"]).values(**mudaveis, **estados))
        return int(meu["id"])
    inicio = desde or datetime.now(UTC).date() - timedelta(days=DESDE_PADRAO_DIAS)
    codigo = await conn.scalar(
        inserir(conn, vigias)
        .values(
            alvo=alvo,
            cliente=cliente,
            por=por,
            papel=papel,
            valor=valor,
            criado_em=agora,
            trazidos=0,
            teto=teto,
            **{"desde": inicio.isoformat(), "buscas": {}, **mudaveis, **estados},
        )
        .returning(v.id)
    )
    assert codigo is not None
    return int(codigo)


async def remover(conn: AsyncConnection, codigo: int, cliente: str | None = None) -> str | None:
    """``cliente``: só a dele, e a que já rodou fica parada, para o limite continuar valendo."""
    v = vigias.c
    if cliente is None:
        q = delete(vigias).where(v.id == codigo).returning(v.alvo)
        alvo: str | None = await conn.scalar(q)
        return alvo
    minha = (v.id == codigo) & (v.cliente == cliente)
    apagada: str | None = await conn.scalar(
        delete(vigias).where(minha, v.estado == EM_ANALISE, v.trazidos == 0).returning(v.alvo)
    )
    parada: str | None = await conn.scalar(
        update(vigias)
        .where(minha, v.estado.in_((ATIVA, EM_ANALISE)))
        .values(estado=PARADA, mudou_em=time.time())
        .returning(v.alvo)
    )
    return apagada or parada


async def decidir(
    conn: AsyncConnection, codigo: int, aprovar: bool, motivo: str | None
) -> dict[str, Any] | None:
    """Aprovar tira o teto e refaz a busca, porque o que ela trouxe a mais não foi gravado."""
    valores: dict[str, Any] = (
        {"estado": ATIVA, "motivo": None, "teto": None, "buscas": {}}
        if aprovar
        else {"estado": RECUSADA, "motivo": motivo}
    )
    r = (
        await conn.execute(
            update(vigias)
            .where(vigias.c.id == codigo, vigias.c.cliente != "", vigias.c.estado != PARADA)
            .values(**valores, mudou_em=time.time())
            .returning(vigias.c.id, vigias.c.cliente, vigias.c.estado)
        )
    ).first()
    return dict(r._mapping) if r else None


async def suspender(conn: AsyncConnection, codigo: int, motivo: str) -> None:
    await conn.execute(
        update(vigias)
        .where(vigias.c.id == codigo)
        .values(estado=EM_ANALISE, motivo=motivo, mudou_em=time.time())
    )


def _ultima(v: Any) -> float | None:
    return max((b["em"] for b in v["buscas"].values()), default=None)


def busca_de(v: Any) -> str:
    """O nome da busca que o coletor declara: ``cpf`` ou ``cpf_representante``."""
    return f"{v['por']}_{v['papel']}" if v["papel"] else str(v["por"])


def dito(v: Any) -> str:
    return _DITO[busca_de(v)]


def _alvo(por: str, valor: str, papel: str | None) -> str:
    return f"{busca_de({'por': por, 'papel': papel})}:{valor.casefold()}"


def _servem(v: Any, disponiveis: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in disponiveis if (c["buscas"] or {}).get(busca_de(v))]


def atrasada(v: Any, agora: float) -> bool:
    """Passou de dois prazos sem busca: alguém deixou de rodar."""
    referencia = _ultima(v) or v["criado_em"]
    return bool(agora - referencia > (2 * v["dias"]) * DIA + FOLGA)


async def listar(
    conn: AsyncConnection, agora: float | None = None, cliente: str | None = None
) -> list[dict[str, Any]]:
    """``cliente``: só as dele, sem falar de coletor, que é assunto da equipe."""
    agora = time.time() if agora is None else agora
    disponiveis = await coletores.listar(conn, rascunhos=False)
    saida = []
    q = select(vigias).where(vigias.c.estado != PARADA).order_by(vigias.c.id)
    if cliente is not None:
        q = q.where(vigias.c.cliente == cliente)
    for r in (await conn.execute(q)).mappings():
        fora = ("autor", "alvo", "mudou_em") + (("cliente", "buscas", "teto") if cliente else ())
        v = {k: x for k, x in r.items() if k not in fora}
        v["busca"] = dito(r)
        v["ultima_em"] = _ultima(r)
        v["atrasada"] = r["estado"] == ATIVA and atrasada(r, agora)
        servem = [c["nome"] for c in _servem(r, disponiveis)]
        if cliente is None:
            v["coletores"] = servem
        else:
            v["busca_automatica"] = bool(servem)
        saida.append(v)
    return saida


def _comando(modelo: str, v: Any, desde: str) -> str:
    valor = f'"{v["valor"]}"' if v["por"] == "nome" else v["valor"]
    return (
        modelo.replace("{desde}", desde)
        .replace("{vigia}", str(v["id"]))
        .replace("{etiqueta}", v["etiqueta"])
        .replace("{valor}", valor)
    )


async def a_buscar(conn: AsyncConnection, agora: float | None = None) -> dict[str, Any]:
    """As buscas que venceram, uma por coletor que sabe fazê-la, e as que ninguém sabe."""
    agora = time.time() if agora is None else agora
    ativas = select(vigias).where(vigias.c.estado == ATIVA).order_by(vigias.c.id)
    linhas = (await conn.execute(ativas)).mappings().all()
    if not linhas:
        return {"buscas": [], "buscas_sem_coletor": []}
    disponiveis = await coletores.listar(conn, rascunhos=False)
    buscas, sem = [], []
    for v in linhas:
        servem = _servem(v, disponiveis)
        if not servem:
            sem.append(
                {k: v[k] for k in ("id", "por", "valor", "etiqueta")}
                | {"busca": dito(v), "campo": busca_de(v)}
            )
        for c in servem:
            feita = (v["buscas"].get(c["nome"]) or {}).get("em")
            if feita is not None and agora - feita < v["dias"] * DIA - FOLGA:
                continue
            desde = v["desde"]
            if feita is not None:
                recuo = datetime.fromtimestamp(feita, UTC).date() - timedelta(days=RECUO_DIAS)
                desde = recuo.isoformat()
            buscas.append(
                {
                    **{k: v[k] for k in ("id", "por", "valor", "etiqueta")},
                    "busca": dito(v),
                    "desde": desde,
                    "coletor": coletores.para_rodar(c),
                    "comando": _comando(c["buscas"][busca_de(v)], v, desde),
                }
            )
    return {"buscas": buscas, "buscas_sem_coletor": sem}


async def obter(conn: AsyncConnection, codigo: int) -> dict[str, Any] | None:
    r = (await conn.execute(select(vigias).where(vigias.c.id == codigo))).mappings().first()
    return dict(r) if r else None


async def sem_a_etiqueta(conn: AsyncConnection, etiqueta: str, numeros: list[str]) -> list[str]:
    """Os que ainda não tinham a etiqueta: o que é novo para quem vigia."""
    tem: set[str] = set()
    for i in range(0, len(numeros), 500):
        tem.update(
            await conn.scalars(
                select(etiquetas.c.entidade).where(
                    etiquetas.c.etiqueta == etiqueta,
                    etiquetas.c.entidade.in_(numeros[i : i + 500]),
                )
            )
        )
    return [n for n in numeros if n not in tem]


async def registrar_busca(
    conn: AsyncConnection, codigo: int, coletor: str, achados: int, novos: int
) -> None:
    v = await obter(conn, codigo)
    if v is None:  # removida enquanto a busca rodava
        return
    buscas = {**v["buscas"], coletor: {"em": time.time(), "achados": achados, "novos": novos}}
    await conn.execute(
        update(vigias)
        .where(vigias.c.id == codigo)
        .values(buscas=buscas, trazidos=vigias.c.trazidos + novos)
    )
