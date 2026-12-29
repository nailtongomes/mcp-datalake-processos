"""O software diz que a leitura de uma publicação está errada; o curador decide (D-311).

Vale para o tipo do ato e para os indicadores que as regras tiram do texto. A sugestão espera na
tabela ``correcoes`` e não muda nada. Aceita, vira uma resolução ``publicacao:<id>:<campo>``, que a
consolidação usa no lugar da regra, e um exemplo de treino (D-312).
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import atos
from .biblioteca import Biblioteca
from .classificacao import valores_de_indicador
from .consolidacao import (
    DA_PUBLICACAO,
    indicadores_da_publicacao,
    marca_da_publicacao,
    normalizar,
)
from .db import inserir
from .schema import correcoes, entidades

ABERTA, ACEITA, RECUSADA = "aberta", "aceita", "recusada"
JA_E_ASSIM = "ja_e_assim"
EXEMPLOS = 3
ATO = "ato"


def aceitos(bib: Biblioteca, campo: str) -> list[Any]:
    """Os valores que o campo pode ter. ``False`` num indicador: o texto não diz isso."""
    if campo == ATO:
        return list(atos.ATOS)
    regras = bib.indicadores.regras if bib.indicadores else ()
    if not any(r.indicador == campo and (not r.em or "publicacoes" in r.em) for r in regras):
        return []
    return [*valores_de_indicador(bib)[campo], False]


async def _publicacao(conn: AsyncConnection, entidade: str, pid: str) -> dict[str, Any]:
    q = select(entidades.c.consolidado).where(entidades.c.entidade == entidade)
    ficha = await conn.scalar(q) or {}
    for p in ficha.get("listas", {}).get("publicacoes", []):
        if p.get("id") == pid:
            return dict(p)
    raise ValueError("esta publicação não está na ficha do processo: confira o id")


def _conferir_valor(bib: Biblioteca, campo: str, valor: Any) -> None:
    servem = aceitos(bib, campo)
    if not servem:
        raise ValueError(f"{campo}: não se corrige por aqui. Use ato ou um dos indicadores")
    if not any(type(v) is type(valor) and v == valor for v in servem):
        ditos = ", ".join("false" if v is False else str(v) for v in servem)
        raise ValueError(f"{campo}: valores aceitos: {ditos}".replace("True", "true"))


async def conferir(
    conn: AsyncConnection, bib: Biblioteca, entidade: str, campo: str, valor: Any
) -> str:
    """A resolução faz sentido? Devolve a marca da publicação, que a acha se o id mudar."""
    try:
        _, pid, nome = campo.split(":")
    except ValueError:
        raise ValueError(f"campo: use {DA_PUBLICACAO}<id>:<ato ou indicador>") from None
    _conferir_valor(bib, nome, valor)
    colecao = bib.schemas["publicacao"].colecao
    assert colecao is not None
    return marca_da_publicacao(await _publicacao(conn, entidade, pid), colecao.unico)


async def sugerir(
    conn: AsyncConnection,
    bib: Biblioteca,
    *,
    entidade: str,
    publicacao: str,
    campo: str,
    certo: Any,
    trecho: str | None,
    cliente: str,
    usuario: str | None,
) -> dict[str, Any]:
    """Guarda a sugestão, ou diz que a ficha já está assim. Repetir troca a anterior."""
    _conferir_valor(bib, campo, certo)
    p = await _publicacao(conn, entidade, publicacao)
    if trecho and normalizar(trecho) not in normalizar(str(p.get("texto") or "")):
        raise ValueError("trecho: não está no texto desta publicação; copie sem mudar nada")
    if campo == ATO:
        dito = atos.classificar(p)["tipo"]
    else:
        lidos = indicadores_da_publicacao(p, bib, entidade)
        dito = (lidos.get(campo) or {}).get("valor", False)
    if dito == certo and type(dito) is type(certo):
        return {"id": None, "situacao": JA_E_ASSIM, "dito": dito}
    valores = {
        "dito": dito,
        "certo": certo,
        "trecho": trecho,
        "usuario": usuario,
        "criado_em": time.time(),
        "estado": ABERTA,
        "decidido_em": None,
        "decidido_por": None,
    }
    onde = {"entidade": entidade, "campo": f"{DA_PUBLICACAO}{publicacao}:{campo}"}
    q = inserir(conn, correcoes).values(**onde, cliente=cliente, **valores)
    q = q.on_conflict_do_update(index_elements=["entidade", "campo", "cliente"], set_=valores)
    codigo = (await conn.execute(q.returning(correcoes.c.id))).scalar_one()
    return {"id": codigo, "situacao": ABERTA, "dito": dito}


async def decididas(
    conn: AsyncConnection, entidade: str, campo: str, valor: Any, autor: str
) -> None:
    """O curador fixou o valor: quem sugeriu o mesmo foi aceito, e quem sugeriu outro, não."""
    c = correcoes.c
    q = select(c.id, c.certo).where(c.entidade == entidade, c.campo == campo, c.estado == ABERTA)
    for r in (await conn.execute(q)).all():
        estado = ACEITA if r.certo == valor and type(r.certo) is type(valor) else RECUSADA
        await conn.execute(
            update(correcoes)
            .where(c.id == r.id)
            .values(estado=estado, decidido_em=time.time(), decidido_por=autor)
        )


async def reabrir(conn: AsyncConnection, entidade: str, campo: str) -> None:
    """A resolução foi desfeita: a sugestão que ela aceitou volta a esperar decisão."""
    c = correcoes.c
    await conn.execute(
        update(correcoes)
        .where(c.entidade == entidade, c.campo == campo, c.estado == ACEITA)
        .values(estado=ABERTA, decidido_em=None, decidido_por=None)
    )


async def recusar(conn: AsyncConnection, ids: list[int], autor: str) -> list[int]:
    c = correcoes.c
    r = await conn.execute(
        update(correcoes)
        .where(c.id.in_(ids), c.estado == ABERTA)
        .values(estado=RECUSADA, decidido_em=time.time(), decidido_por=autor)
        .returning(c.id)
    )
    return sorted(r.scalars())


def _linha(r: Any) -> dict[str, Any]:
    _, pid, campo = r.campo.split(":")
    fora = ("entidade", "campo", "decidido_por")
    dados = {k: v for k, v in r._mapping.items() if k not in fora}
    return {"numero": r.entidade, "publicacao": pid, "campo": campo, **dados}


async def listar(
    conn: AsyncConnection,
    *,
    cliente: str | None = None,
    estado: str | None = None,
    ids: list[int] | None = None,
    depois_de: int | None = None,
    limite: int = 50,
) -> tuple[list[dict[str, Any]], int | None]:
    """Da mais nova para a mais antiga, e de onde continuar."""
    c = correcoes.c
    q = select(correcoes).order_by(c.id.desc()).limit(limite + 1)
    if cliente is not None:
        q = q.where(c.cliente == cliente)
    if estado is not None:
        q = q.where(c.estado == estado)
    if ids is not None:
        q = q.where(c.id.in_(ids))
    if depois_de is not None:
        q = q.where(c.id < depois_de)
    linhas = [_linha(r) for r in (await conn.execute(q)).all()]
    return linhas[:limite], linhas[limite - 1]["id"] if len(linhas) > limite else None


async def contexto(conn: AsyncConnection, itens: list[dict[str, Any]]) -> None:
    """Para quem decide: a data, o órgão e o começo do texto de cada publicação."""
    fichas: dict[str, Any] = {}
    for i in itens:
        try:
            chave = f"{i['numero']}:{i['publicacao']}"
            p = fichas.get(chave) or await _publicacao(conn, i["numero"], i["publicacao"])
        except ValueError:
            i["texto"] = None  # saiu da ficha depois da sugestão
            continue
        fichas[chave] = p
        texto = " ".join(str(p.get("texto") or "").split())
        i |= {"data": p.get("data_disponibilizacao"), "orgao": p.get("orgao")}
        i["texto"] = texto if len(texto) <= 600 else f"{texto[:400]} […] {texto[-180:]}"


async def abertas(conn: AsyncConnection) -> tuple[int, list[dict[str, Any]]]:
    c = correcoes.c
    total = await conn.scalar(select(func.count()).where(c.estado == ABERTA)) or 0
    return total, (await listar(conn, estado=ABERTA, limite=EXEMPLOS))[0] if total else []
