"""Contatos de pessoas: telefone, e-mail e endereço, com a origem (D-58).

Contato não vem da capa: vem da petição inicial lida por fora, da planilha do cliente, de uma
consulta cadastral ou de quem atendeu a pessoa. Por isso entra por rota própria, como as
anotações (D-32), presa à chave forte da pessoa (``cpf:``, ``cnpj:``, ``oab:``), nunca a um nome.

O mesmo contato da mesma fonte não se repete: atualiza a data e a evidência. Fontes diferentes
ficam lado a lado (quem confirma o quê). Só ia e curador leem, e cada leitura fica na auditoria
(finalidade: acordo, cobrança, análise de litigância). ``DELETE`` apaga de verdade: é o pedido
de eliminação do titular (LGPD, art. 18).
"""

from __future__ import annotations

import re
import time
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import eventos
from .chaves import chave_pessoa, normalizar_entidade
from .db import inserir
from .schema import contatos

TIPOS = ("telefone", "email", "endereco", "outro")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[a-z]{2,}$")


def normalizar_contato(tipo: str, valor: Any) -> tuple[str, str]:
    """``(valor para mostrar, valor para comparar)``; ``ValueError`` se não for contato."""
    texto = " ".join(str(valor or "").split())[:500]
    if tipo == "telefone":
        digitos = re.sub(r"\D", "", texto)
        if digitos.startswith("55") and len(digitos) in (12, 13):
            digitos = digitos[2:]
        if len(digitos) not in (10, 11):
            raise ValueError(f"telefone {texto!r}: use DDD + número (10 ou 11 dígitos)")
        return texto, digitos
    if tipo == "email":
        email = texto.lower()
        if not _EMAIL.match(email):
            raise ValueError(f"e-mail {texto!r} inválido")
        return email, email
    if tipo not in TIPOS:
        raise ValueError(f"tipo {tipo!r}: use {', '.join(TIPOS)}")
    if len(texto) < 5:
        raise ValueError(f"{tipo} {texto!r} curto demais")
    comparar = re.sub(r"[^a-z0-9]", "", texto.lower())
    return texto, comparar


def preparar(item: dict[str, Any], autor: str, agora: float) -> dict[str, Any]:
    """Linha de ``contatos`` a partir de um item do lote (valida chave, tipo e valor)."""
    chave = chave_pessoa(str(item.get("pessoa") or ""))
    if chave is None:
        raise ValueError(f"pessoa {item.get('pessoa')!r}: CPF/CNPJ com dígito válido ou OAB com UF")
    tipo = str(item.get("tipo") or "")
    valor, comparar = normalizar_contato(tipo, item.get("valor"))
    entidade = item.get("entidade")
    return {
        "chave": chave,
        "tipo": tipo,
        "valor": valor,
        "valor_norm": comparar,
        "fonte": item["fonte"],
        "entidade": normalizar_entidade(entidade) if entidade else None,
        "evidencia": item.get("evidencia"),
        "confianca": item.get("confianca"),
        "coletado_em": item.get("coletado_em"),
        "autor": autor,
        "criado_em": agora,
        "atualizado_em": agora,
    }


async def gravar(conn: AsyncConnection, itens: list[dict[str, Any]], autor: str) -> dict[str, Any]:
    """Grava o que for válido; o inválido volta em ``recusados`` (até 100), sem derrubar o lote."""
    agora = time.time()
    linhas: dict[tuple[str, ...], dict[str, Any]] = {}
    recusados: list[dict[str, Any]] = []
    for i, item in enumerate(itens):
        try:
            linha = preparar(item, autor, agora)
        except ValueError as exc:
            recusados.append({"indice": i, "motivo": str(exc)})
            continue
        linhas[(linha["chave"], linha["tipo"], linha["valor_norm"], linha["fonte"])] = linha
    antes = (await conn.execute(select(func.count()).select_from(contatos))).scalar_one()
    ja_tinha = await _conhecidos(conn, {k[0] for k in linhas})
    if linhas:
        stmt = inserir(conn, contatos)
        await conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["chave", "tipo", "valor_norm", "fonte"],
                set_={
                    "valor": stmt.excluded.valor,
                    "entidade": func.coalesce(stmt.excluded.entidade, contatos.c.entidade),
                    "evidencia": func.coalesce(stmt.excluded.evidencia, contatos.c.evidencia),
                    "confianca": func.coalesce(stmt.excluded.confianca, contatos.c.confianca),
                    "coletado_em": func.coalesce(stmt.excluded.coletado_em, contatos.c.coletado_em),
                    "autor": stmt.excluded.autor,
                    "atualizado_em": stmt.excluded.atualizado_em,
                },
            ),
            list(linhas.values()),
        )
    depois = (await conn.execute(select(func.count()).select_from(contatos))).scalar_one()
    novos = depois - antes
    # Trilha (D-66): contato que a base não tinha (de nenhuma fonte). Sem o valor: lê-lo passa
    # pela rota auditada, com finalidade (D-58).
    por_pessoa: dict[str, dict[str, set[str]]] = {}
    for chave, tipo, valor_norm, fonte in linhas:
        if (chave, tipo, valor_norm) not in ja_tinha:
            p = por_pessoa.setdefault(chave, {"tipos": set(), "fontes": set()})
            p["tipos"].add(tipo)
            p["fontes"].add(fonte)
    await eventos.gravar(
        conn,
        [
            {
                "tipo": "contato_novo",
                "pessoa": chave,
                "detalhes": {"tipos": sorted(p["tipos"]), "fontes": sorted(p["fontes"])},
            }
            for chave, p in sorted(por_pessoa.items())
        ],
        agora,
    )
    return {
        "recebidos": len(itens),
        "novos": novos,
        "atualizados": len(linhas) - novos,
        "recusados": recusados[:100],
        "total_recusados": len(recusados),
    }


async def _conhecidos(conn: AsyncConnection, chaves: set[str]) -> set[tuple[str, str, str]]:
    achados: set[tuple[str, str, str]] = set()
    lista = sorted(chaves)
    for i in range(0, len(lista), 500):
        linhas = await conn.execute(
            select(contatos.c.chave, contatos.c.tipo, contatos.c.valor_norm).where(
                contatos.c.chave.in_(lista[i : i + 500])
            )
        )
        achados.update((r.chave, r.tipo, r.valor_norm) for r in linhas)
    return achados


async def da_pessoa(conn: AsyncConnection, chaves: list[str]) -> list[dict[str, Any]]:
    """Contatos da pessoa (todas as OABs dela, D-109), agrupados pelo valor: cada um com as
    fontes que o confirmam."""
    linhas = (
        await conn.execute(
            select(contatos)
            .where(contatos.c.chave.in_(chaves))
            .order_by(contatos.c.tipo, contatos.c.atualizado_em.desc())
        )
    ).all()
    grupos: dict[tuple[str, str], dict[str, Any]] = {}
    for r in linhas:
        g = grupos.setdefault(
            (r.tipo, r.valor_norm),
            {"tipo": r.tipo, "valor": r.valor, "fontes": [], "atualizado_em": r.atualizado_em},
        )
        g["fontes"].append(
            {
                k: v
                for k, v in {
                    "id": r.id,
                    "fonte": r.fonte,
                    "entidade": r.entidade,
                    "evidencia": r.evidencia,
                    "confianca": r.confianca,
                    "coletado_em": r.coletado_em,
                }.items()
                if v is not None
            }
        )
        g["atualizado_em"] = max(g["atualizado_em"], r.atualizado_em)
    # Mais fontes primeiro (mais confirmado), depois o mais recente.
    return sorted(
        grupos.values(), key=lambda g: (g["tipo"], -len(g["fontes"]), -g["atualizado_em"])
    )


async def apagar(
    conn: AsyncConnection, contato_id: int | None, chaves: list[str] | None = None
) -> int:
    """Um contato pelo id, ou todos de uma pessoa (pedido de eliminação do titular)."""
    if contato_id is None and not chaves:
        raise ValueError("informe o id do contato ou a pessoa")
    consulta = delete(contatos)
    if contato_id is not None:
        consulta = consulta.where(contatos.c.id == contato_id)
    if chaves:
        consulta = consulta.where(contatos.c.chave.in_(chaves))
    return (await conn.execute(consulta)).rowcount or 0


async def contagem(conn: AsyncConnection) -> dict[str, int]:
    """Telemetria: quantas pessoas têm contato e quantos contatos por tipo (só números)."""
    por_tipo = dict(
        (await conn.execute(select(contatos.c.tipo, func.count()).group_by(contatos.c.tipo))).all()
    )
    pessoas = (await conn.execute(select(func.count(func.distinct(contatos.c.chave))))).scalar_one()
    return {
        "pessoas_com_contato": int(pessoas or 0),
        **{f"contatos_{k}": int(v) for k, v in por_tipo.items()},
    }
