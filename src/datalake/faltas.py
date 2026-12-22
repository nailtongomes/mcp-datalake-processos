"""O que falta numa ficha e o que pedir para completá-la (D-116).

A regra existe em Python (a ficha) e em SQL (a carteira inteira, sem abrir cada processo); o teste
``test_faltas_da_ficha_e_da_carteira_concordam`` mantém as duas iguais.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, Select, and_, case, func, not_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from .chaves import CNJ_FORMATADO, FONTE_DESCOBERTA
from .schema import entidades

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


# --- Em SQL, para a carteira ------------------------------------------------------------------


def _json(caminho: str) -> Any:
    return func.json_extract(entidades.c.resumo, caminho)


def condicao(codigo: str) -> ColumnElement[bool]:
    f = FALTAS.get(codigo)
    if f is None:
        raise ValueError(f"falta: use {', '.join(FALTAS)}")
    aberta = func.coalesce(_json("$.campos.segredo_justica"), 0) != 1
    if f.onde == "campo":
        falta: Any = func.coalesce(_json(f"$.campos.{codigo}"), "") == ""
    elif f.onde == "partes":
        falta = func.coalesce(func.json_array_length(entidades.c.resumo, "$.partes"), 0) == 0
    elif f.onde == "documento":
        falta = text(
            "EXISTS (SELECT 1 FROM json_each(entidades.resumo, '$.partes') AS p WHERE "
            "json_extract(p.value, '$.polo') IN ('ativo', 'passivo') AND "
            "coalesce(json_extract(p.value, '$.documento'), '') = '')"
        )
    else:
        falta = func.coalesce(_json(f"$.contagens.{codigo}"), 0) == 0
    processo = entidades.c.entidade.like("_______-__.____._.__.____")
    return and_(processo, aberta, falta)


def pedivel(codigo: str) -> ColumnElement[bool]:
    """Ainda há uma peça não consultada que pode trazer o dado."""
    parciais = func.coalesce(_json("$.parciais"), "")
    tem = [
        and_(
            func.instr(func.json(entidades.c.tipos), f'"{TIPO_DA_PECA[p]}"') > 0,
            func.instr(parciais, f'"{TIPO_DA_PECA[p]}"') == 0,
        )
        for p in FALTAS[codigo].pecas
    ]
    return or_(_json("$.campos.aviso_captura").is_not(None), not_(and_(*tem)))


async def pedidos_de(conn: AsyncConnection, codigo: str, filtro: Filtro) -> list[tuple[str, str]]:
    """(processo, peça) que ainda podem trazer o dado que falta."""
    e = entidades.c
    aviso = _json("$.campos.aviso_captura").is_not(None)
    q = filtro.aplicar(
        select(e.entidade, e.tipos, _json("$.parciais").label("parciais"), aviso.label("parcial"))
    )
    linhas = await conn.execute(q.where(condicao(codigo), pedivel(codigo)))
    escolhas = [
        (
            r.entidade,
            _a_pedir(
                FALTAS[codigo],
                [t for t in r.tipos if t not in json.loads(r.parciais or "[]")],
                bool(r.parcial),
            ),
        )
        for r in linhas
    ]
    return [(nome, peca) for nome, peca in escolhas if peca]


async def da_carteira(conn: AsyncConnection, filtro: Filtro, cliente: str | None) -> dict[str, Any]:
    """Quantos processos do recorte estão sem cada dado, e em quantos dá para pedir."""
    colunas: list[Any] = [func.count().label("processos")]
    for codigo in FALTAS:
        falta = condicao(codigo)
        colunas.append(func.sum(case((falta, 1), else_=0)).label(codigo))
        colunas.append(
            func.sum(case((and_(falta, pedivel(codigo)), 1), else_=0)).label(f"{codigo}_pedir")
        )
    minima = func.json(entidades.c.fontes) == json.dumps([FONTE_DESCOBERTA])
    colunas.append(func.sum(case((minima, 1), else_=0)).label("minimas"))
    q: Select[Any] = filtro.aplicar(select(*colunas).select_from(entidades), cliente)
    r = (await conn.execute(q)).mappings().one()
    itens = [
        {
            "codigo": f.codigo,
            "o_que": f.texto,
            "processos": r[f.codigo] or 0,
            "da_para_pedir": r[f"{f.codigo}_pedir"] or 0,
            "pecas": list(f.pecas),
        }
        for f in FALTAS.values()
    ]
    itens.sort(key=lambda i: -int(str(i["processos"])))
    return {"processos": r["processos"], "minimas": r["minimas"] or 0, "itens": itens}
