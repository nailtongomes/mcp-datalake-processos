"""Trilha de eventos de negócio (D-66): o que mudou, em linhas pequenas e append-only.

A consolidação compara o resumo de antes com o de agora (e as pessoas do processo) e grava só
a diferença: processo novo, ficha mínima que virou completa, campo que mudou, marco novo, itens
novos numa lista (andamentos, publicações, documentos), conflito novo, pessoa que entrou ou
saiu. Contatos e varreduras por CPF/CNPJ/OAB também viram evento, presos à pessoa.

Por que assim, e não guardar cada versão da ficha: o evento custa poucas centenas de bytes,
sobrevive ao descarte do bruto (D-05) e à poda de versões (D-69), e responde à pergunta que
robô e agente fazem ("o que mudou desde ontem?") sem baixar 30 KB de ficha.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, desc, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .conhecimento import entidades_da_visao, entidades_do_cliente, ve_tudo
from .schema import etiquetas, eventos, vinculos

TIPOS = (
    "processo_novo",
    "processo_removido",
    "ficha_enriquecida",
    "campo_mudou",
    "marco_novo",
    "itens_novos",
    "conflito_novo",
    "pessoa_entrou",
    "pessoa_saiu",
    "contato_novo",
    "varredura",
    "pedido_concluido",
)
MAX_POR_CONSOLIDACAO = 60  # reconsolidar por regra nova não pode inundar a trilha
_TEXTO = 300


def _curto(valor: Any) -> Any:
    if isinstance(valor, str) and len(valor) > _TEXTO:
        return valor[:_TEXTO] + "…"
    return valor


def _ignorado(campo: str) -> bool:
    # Carimbo de coleta muda a cada captura e não é fato do processo.
    return campo.endswith("_em") or campo in ("versao", "numero")


def derivar(
    entidade: str,
    antes: dict[str, Any] | None,
    depois: dict[str, Any] | None,
    pessoas_antes: set[tuple[str, str]],
    pessoas_depois: set[tuple[str, str]],
    *,
    enriquecida: bool = False,
) -> list[dict[str, Any]]:
    """Eventos de uma consolidação. ``antes``/``depois`` são o resumo materializado (D-28);
    pessoas são pares (chave forte, papel)."""
    linhas: list[dict[str, Any]] = []

    def ev(tipo: str, pessoa: str | None = None, **detalhes: Any) -> None:
        linhas.append({"tipo": tipo, "entidade": entidade, "pessoa": pessoa, "detalhes": detalhes})

    if depois is None:
        if antes is not None:
            ev("processo_removido")
    elif antes is None:
        campos = depois.get("campos", {})
        ev(
            "processo_novo",
            fontes=depois.get("fontes", []),
            classe=_curto(campos.get("classe")),
            tribunal=campos.get("tribunal"),
            data_distribuicao=campos.get("data_distribuicao"),
        )
    else:
        if enriquecida:
            ev("ficha_enriquecida", fontes=depois.get("fontes", []))
        ca, cd = antes.get("campos", {}), depois.get("campos", {})
        for campo in sorted(set(ca) | set(cd)):
            if not _ignorado(campo) and ca.get(campo) != cd.get(campo):
                ev(
                    "campo_mudou",
                    campo=campo,
                    antes=_curto(ca.get(campo)),
                    depois=_curto(cd.get(campo)),
                )
        fa, fd = (
            (r.get("indicadores", {}).get("fase") or {}).get("valor") for r in (antes, depois)
        )
        if fa and fd and fa != fd:  # a fase calculada pela primeira vez não é mudança
            ev("campo_mudou", campo="fase", antes=fa, depois=fd)
        ma, md = antes.get("ultimo_marco"), depois.get("ultimo_marco")
        if md and md != ma:
            ev(
                "marco_novo",
                marco=md.get("marco"),
                data=md.get("data"),
                anterior=(ma or {}).get("marco"),
            )
        na, nd = antes.get("contagens", {}), depois.get("contagens", {})
        for lista in sorted(nd):
            if nd[lista] > na.get(lista, 0):
                ultimo = depois.get("ultimos", {}).get(lista) or {}
                ev(
                    "itens_novos",
                    lista=lista,
                    novos=nd[lista] - na.get(lista, 0),
                    total=nd[lista],
                    ultimo=_curto(ultimo.get("texto")),
                    data=ultimo.get("data"),
                )
        novos_conflitos = sorted(set(depois.get("conflitos", [])) - set(antes.get("conflitos", [])))
        if novos_conflitos:
            ev("conflito_novo", campos=novos_conflitos)
    for chave, papel in sorted(pessoas_depois - pessoas_antes):
        ev("pessoa_entrou", chave, papel=papel)
    for chave, papel in sorted(pessoas_antes - pessoas_depois):
        ev("pessoa_saiu", chave, papel=papel)
    if len(linhas) > MAX_POR_CONSOLIDACAO:
        resto = len(linhas) - MAX_POR_CONSOLIDACAO + 1
        linhas = linhas[: MAX_POR_CONSOLIDACAO - 1]
        ev("campo_mudou", campo="...", omitidos=resto)
    return linhas


async def pessoas_do_processo(conn: AsyncConnection, entidade: str) -> set[tuple[str, str]]:
    linhas = await conn.execute(
        select(vinculos.c.chave, vinculos.c.papel).where(
            vinculos.c.entidade == entidade,
            vinculos.c.chave.is_not(None),
            vinculos.c.papel != "busca",
        )
    )
    return {(r.chave, r.papel) for r in linhas}


async def gravar(
    conn: AsyncConnection, linhas: Iterable[dict[str, Any]], quando: float | None = None
) -> int:
    agora = time.time() if quando is None else quando
    valores = [{"quando": agora, **linha} for linha in linhas]
    for v in valores:
        v.setdefault("entidade", None)
        v.setdefault("pessoa", None)
        v.setdefault("cliente", None)
    if valores:
        await conn.execute(insert(eventos), valores)
    return len(valores)


def _desde_data(texto: str) -> float:
    try:
        data = datetime.fromisoformat(texto)
    except ValueError as exc:
        raise ValueError("desde_data: use AAAA-MM-DD ou AAAA-MM-DDTHH:MM") from exc
    if data.tzinfo is None:
        data = data.replace(tzinfo=UTC)
    return data.timestamp()


def _escopo(cliente: str) -> Any:
    """Leitor: eventos dos processos que enxerga; os de pessoa (contato, varredura) quando a
    pessoa aparece num processo da carteira dele; e os que são só dele (D-108)."""
    da_carteira = or_(
        eventos.c.entidade.in_(entidades_do_cliente(cliente)),
        eventos.c.entidade.in_(entidades_da_visao(cliente)),
    )
    pessoas_da_carteira = select(vinculos.c.chave).where(
        vinculos.c.entidade.in_(entidades_da_visao(cliente))
    )
    return or_(
        da_carteira,
        and_(eventos.c.entidade.is_(None), eventos.c.pessoa.in_(pessoas_da_carteira)),
        eventos.c.cliente == cliente,
    )


async def listar(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    desde: int = 0,
    desde_data: str | None = None,
    tipos: list[str] | None = None,
    entidade: str | None = None,
    pessoa: str | list[str] | None = None,
    etiqueta: str | None = None,
    limite: int = 200,
    recentes_primeiro: bool = False,
) -> dict[str, Any]:
    """Feed incremental: guarde ``proximo`` e peça ``desde=proximo`` na próxima vez."""
    q = select(eventos)
    if desde:
        q = q.where(eventos.c.id > desde)
    if desde_data:
        q = q.where(eventos.c.quando >= _desde_data(desde_data))
    if tipos:
        q = q.where(eventos.c.tipo.in_(tipos))
    if entidade:
        q = q.where(eventos.c.entidade == entidade)
    if pessoa:
        q = q.where(eventos.c.pessoa.in_([pessoa] if isinstance(pessoa, str) else pessoa))
    if etiqueta:
        q = q.where(
            eventos.c.entidade.in_(
                select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == etiqueta)
            )
        )
    if cliente is not None:
        # Pedido de outro cliente não aparece nem para quem vê o mesmo processo.
        q = q.where(or_(eventos.c.cliente.is_(None), eventos.c.cliente == cliente))
        if not ve_tudo(cliente):
            q = q.where(_escopo(cliente))
    q = q.order_by(desc(eventos.c.id) if recentes_primeiro else eventos.c.id).limit(limite)
    itens = [dict(r._mapping) for r in (await conn.execute(q)).all()]
    for i in itens:
        if (dono := i.pop("cliente")) and cliente is None:
            i["cliente"] = dono
    proximo = max((i["id"] for i in itens), default=desde)
    return {"itens": itens, "proximo": proximo}


async def podar(conn: AsyncConnection, antes_de: float) -> int:
    res = await conn.execute(delete(eventos).where(eventos.c.quando < antes_de))
    return res.rowcount or 0
