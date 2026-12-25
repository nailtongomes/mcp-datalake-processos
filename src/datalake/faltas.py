"""O que falta numa ficha e o que pedir para completá-la (D-116).

A regra é uma só, a da ficha. O resultado fica guardado em ``lacunas`` a cada consolidação, e a
carteira inteira é contada dali, sem abrir cada processo (D-201).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .chaves import CNJ_FORMATADO, FONTE_DESCOBERTA
from .schema import entidades, lacunas

if TYPE_CHECKING:
    from .analises import Filtro


@dataclass(frozen=True)
class Falta:
    codigo: str
    texto: str
    pecas: tuple[str, ...]  # quem pode trazer, na ordem de tentar
    onde: str  # campo, partes, documento ou lista


FALTAS = {
    f.codigo: f
    for f in (
        Falta("classe", "classe", ("capa",), "campo"),
        Falta("orgao_julgador", "órgão julgador", ("capa",), "campo"),
        Falta("data_distribuicao", "data de distribuição", ("capa",), "campo"),
        Falta("valor_causa", "valor da causa", ("capa", "peticao_inicial"), "campo"),
        Falta("partes", "partes", ("capa",), "partes"),
        Falta("documento_partes", "CPF ou CNPJ de parte", ("capa",), "documento"),
        Falta("movimentos", "andamentos", ("movimentos",), "lista"),
    )
}
# Peça -> o tipo publicado que prova que ela já veio.
TIPO_DA_PECA = {"capa": "capa", "movimentos": "movimentacao", "peticao_inicial": "peticao-inicial"}
POLOS = ("ativo", "passivo")


def _preenchido(valor: Any) -> bool:
    return valor is not None and valor != ""


def _a_pedir(f: Falta, tipos: list[str], parcial: bool) -> str | None:
    return next((p for p in f.pecas if parcial or TIPO_DA_PECA[p] not in tipos), None)


def da_ficha(nota: dict[str, Any]) -> list[dict[str, Any]]:
    """O que falta e a peça que pode trazer. ``peca`` nula: quem podia informar já foi consultado
    e não informou, então pedir de novo não resolve."""
    c = nota["consolidado"]
    campos, listas = c["campos"], c.get("listas", {})
    if not CNJ_FORMATADO.fullmatch(nota["entidade"]):
        return []  # pessoa, OAB ou outra coisa: a lista é de processo
    if (campos.get("segredo_justica") or {}).get("valor") is True:
        return []  # segredo de justiça: o que falta não se resolve pedindo (D-114)
    partes = listas.get("partes", [])
    # Captura incompleta não prova que a fonte não tem o dado.
    parcial = "aviso_captura" in campos
    tipos = [t for t in nota["tipos"] if t not in c.get("parciais", [])]
    saida = []
    for f in FALTAS.values():
        if f.onde == "campo":
            falta = not _preenchido((campos.get(f.codigo) or {}).get("valor"))
        elif f.onde == "partes":
            falta = not partes
        elif f.onde == "documento":
            falta = any(p.get("polo") in POLOS and not p.get("documento") for p in partes)
        else:
            falta = not listas.get(f.codigo)
        if falta:
            peca = _a_pedir(f, tipos, parcial)
            saida.append({"codigo": f.codigo, "o_que": f.texto, "peca": peca})
    return saida


# --- Guardado, para a carteira ----------------------------------------------------------------

MINIMA = "minima"


async def gravar(
    conn: AsyncConnection, entidade: str, consolidado: dict[str, Any] | None, tipos: list[str]
) -> None:
    """Refaz as linhas deste processo. Chamado na mesma transação da consolidação (D-201)."""
    linhas: list[dict[str, Any]] = []
    if consolidado is not None:
        nota = {"entidade": entidade, "consolidado": consolidado, "tipos": tipos}
        linhas = [{"codigo": f["codigo"], "peca": f["peca"]} for f in da_ficha(nota)]
        if consolidado["fontes"] == [FONTE_DESCOBERTA]:
            linhas.append({"codigo": MINIMA, "peca": None})
    guardadas = await conn.execute(
        select(lacunas.c.codigo, lacunas.c.peca).where(lacunas.c.entidade == entidade)
    )
    if {(x.codigo, x.peca) for x in guardadas} == {(x["codigo"], x["peca"]) for x in linhas}:
        return
    await conn.execute(delete(lacunas).where(lacunas.c.entidade == entidade))
    if linhas:
        await conn.execute(insert(lacunas), [{"entidade": entidade, **x} for x in linhas])


def _conferir(codigo: str) -> None:
    if codigo not in FALTAS:
        raise ValueError(f"falta: use {', '.join(FALTAS)}")


def condicao(codigo: str) -> ColumnElement[bool]:
    """Falta este dado na ficha."""
    _conferir(codigo)
    return entidades.c.entidade.in_(select(lacunas.c.entidade).where(lacunas.c.codigo == codigo))


async def pedidos_de(conn: AsyncConnection, codigo: str, filtro: Filtro) -> list[tuple[str, str]]:
    """(processo, peça) que ainda podem trazer o dado que falta."""
    _conferir(codigo)
    q = filtro.aplicar(
        select(entidades.c.entidade, lacunas.c.peca).join(
            lacunas, lacunas.c.entidade == entidades.c.entidade
        )
    )
    q = q.where(lacunas.c.codigo == codigo, lacunas.c.peca.is_not(None))
    return [(r.entidade, r.peca) for r in await conn.execute(q)]


MOSTRA = 10  # até quantos processos a conta diz quais são


async def da_carteira(conn: AsyncConnection, filtro: Filtro, cliente: str | None) -> dict[str, Any]:
    """Quantos processos do recorte estão sem cada dado, e em quantos dá para pedir."""
    recorte = filtro.aplicar(select(entidades.c.entidade), cliente)
    q = select(lacunas.c.codigo, func.count(), func.count(lacunas.c.peca))
    if recorte.whereclause is not None:  # a base inteira não precisa cruzar com as fichas
        q = q.where(lacunas.c.entidade.in_(recorte))
    contas = {c: (n, pedir) for c, n, pedir in await conn.execute(q.group_by(lacunas.c.codigo))}
    total = await conn.scalar(select(func.count()).select_from(recorte.subquery()))
    poucos = [c for c, (n, _) in contas.items() if n <= MOSTRA]
    numeros: dict[str, list[str]] = {}
    if poucos:  # com poucos, dizer quais poupa a segunda pergunta
        quais = select(lacunas.c.codigo, lacunas.c.entidade).where(lacunas.c.codigo.in_(poucos))
        if recorte.whereclause is not None:
            quais = quais.where(lacunas.c.entidade.in_(recorte))
        for codigo, nome in await conn.execute(quais.order_by(lacunas.c.entidade)):
            numeros.setdefault(codigo, []).append(nome)
    itens = [
        {
            "codigo": f.codigo,
            "o_que": f.texto,
            "processos": contas.get(f.codigo, (0, 0))[0],
            "da_para_pedir": contas.get(f.codigo, (0, 0))[1],
            "pecas": list(f.pecas),
            "numeros": numeros.get(f.codigo, []),
        }
        for f in FALTAS.values()
    ]
    itens.sort(key=lambda i: -int(str(i["processos"])))
    return {"processos": total or 0, "minimas": contas.get(MINIMA, (0, 0))[0], "itens": itens}
