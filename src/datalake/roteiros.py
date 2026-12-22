"""Roteiros: como usar um ou mais coletores na prática (D-127).

O coletor é o código; o roteiro é o que se aprendeu usando: filtros que funcionam, limites da
fonte, exemplos para o terminal e para o Jupyter. É texto, fica no banco e segue as regras dos
coletores: o da IA espera aprovação e nada com cara de segredo entra.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import versionados
from .coletores import segredos
from .erros import NaoEncontrado
from .schema import roteiros
from .versionados import NOME

MAX_TEXTO = 60_000


class RoteiroInvalido(ValueError):
    pass


def _linha(r: Any, *, texto: bool = True) -> dict[str, Any]:
    campos = ["nome", "versao", "titulo", "coletores", "fonte", "criado_em"]
    if texto:
        campos.append("texto")
    return {k: r[k] for k in campos} | {"situacao": versionados.situacao(r)}


async def listar(
    conn: AsyncConnection,
    *,
    rascunhos: bool,
    coletor: str | None = None,
    fonte: str | None = None,
    texto: bool = False,
) -> list[dict[str, Any]]:
    """Um item por nome: a versão em uso e, se houver, o rascunho à espera."""
    t = roteiros.c
    linhas = (await conn.execute(select(roteiros).where(t.em_uso == 1))).mappings()
    itens = {r["nome"]: _linha(r, texto=texto) for r in linhas}
    if rascunhos:
        for r in await versionados.rascunhos(conn, roteiros):
            if r["nome"] not in itens:
                q = select(roteiros).where(t.nome == r["nome"], t.versao == r["versao"])
                itens[r["nome"]] = _linha((await conn.execute(q)).mappings().one(), texto=texto)
            itens[r["nome"]]["rascunho"] = r["versao"]
    return [
        d
        for _, d in sorted(itens.items())
        if (coletor is None or coletor in d["coletores"]) and (fonte is None or d["fonte"] == fonte)
    ]


async def obter(
    conn: AsyncConnection, nome: str, versao: int | None = None, *, rascunhos: bool
) -> dict[str, Any]:
    t = roteiros.c
    linhas = (
        (await conn.execute(select(roteiros).where(t.nome == nome).order_by(t.versao.desc())))
        .mappings()
        .all()
    )
    visiveis = [r for r in linhas if rascunhos or r["aprovado_em"]]
    usado = next((r for r in linhas if r["em_uso"]), None)
    if versao is not None:
        achado = next((r for r in visiveis if r["versao"] == versao), None)
    else:
        achado = usado
    if achado is None:
        espera = next((r for r in linhas if not r["arquivado"]), None)
        if versao is None and espera and rascunhos:
            raise NaoEncontrado(
                f"roteiro {nome!r} só tem rascunho: peça a versão {espera['versao']}, ou "
                "aprove-a antes"
            )
        raise NaoEncontrado(f"roteiro {nome!r} não existe: veja a lista")
    return _linha(achado) | {
        "versao_em_uso": usado["versao"] if usado else None,
        "versoes": [
            {
                "versao": r["versao"],
                "situacao": versionados.situacao(r),
                "criado_em": r["criado_em"],
                "em_uso": bool(r["em_uso"]),
                "recusado": bool(r["arquivado"]) and not r["aprovado_em"],
            }
            for r in visiveis
        ],
    }


async def comparar(
    conn: AsyncConnection, nome: str, versao: int, com: int | None, *, rascunhos: bool
) -> dict[str, Any]:
    depois = await obter(conn, nome, versao, rascunhos=rascunhos)
    com = depois["versao_em_uso"] if com is None else com
    if com is None:
        raise NaoEncontrado(f"{nome} ainda não tem versão em uso para comparar")
    antes = await obter(conn, nome, com, rascunhos=rascunhos)
    return {
        "nome": nome,
        "de": com,
        "para": versao,
        "ficha": [
            {"campo": k, "antes": antes[k], "depois": depois[k]}
            for k in ("titulo", "coletores", "fonte")
            if antes[k] != depois[k]
        ],
        "linhas": versionados.lado_a_lado(antes["texto"], depois["texto"]),
        "texto": versionados.unificado(
            antes["texto"], depois["texto"], f"{nome} v{com}", f"{nome} v{versao}"
        ),
    }


async def salvar(
    conn: AsyncConnection,
    *,
    nome: str,
    titulo: str,
    texto: str,
    coletores: list[str],
    quem: str,
    aprovado: bool,
    fonte: str | None = None,
    versao_base: int | None = None,
) -> dict[str, Any]:
    """Guarda uma versão nova. O mesmo conteúdo de novo não vira versão."""
    if not NOME.fullmatch(nome):
        raise RoteiroInvalido("nome: minúsculas, números, _ e -, começando por letra")
    if ruins := [c for c in coletores if not NOME.fullmatch(c)]:
        raise RoteiroInvalido(f"coletores: nome inválido {ruins[0][:40]!r}")
    texto = texto.replace("\r\n", "\n").strip() + "\n"
    if len(texto.encode()) > MAX_TEXTO:
        raise RoteiroInvalido(f"texto acima de {MAX_TEXTO // 1000} KB: divida em dois roteiros")
    for parte, onde in ((texto, "no texto"), (titulo, "no título")):
        if linhas := segredos(parte):
            raise RoteiroInvalido(
                f"parece haver uma senha, token ou chave {onde} (linha "
                f"{', '.join(map(str, linhas[:5]))}). Diga só o nome da variável do .env"
            )
    dados = {
        "titulo": titulo.strip(),
        "coletores": list(dict.fromkeys(coletores)),
        "fonte": fonte or None,
        "texto": texto,
    }
    base = {"nome": nome, "situacao": "aprovado" if aprovado else "rascunho"}
    ultimo = await versionados.ultima(conn, roteiros, nome)
    if ultimo and not ultimo["arquivado"] and all(ultimo[k] == v for k, v in dados.items()):
        if aprovado and not ultimo["em_uso"]:
            await versionados.usar(conn, roteiros, nome, ultimo["versao"], quem)
        elif ultimo["aprovado_em"]:
            base["situacao"] = "aprovado"
        return {**base, "versao": ultimo["versao"], "status": "sem_mudanca"}
    aviso = await versionados.conferir_base(conn, roteiros, nome, versao_base)
    versao = (ultimo["versao"] if ultimo else 0) + 1
    await conn.execute(
        insert(roteiros).values(
            nome=nome, versao=versao, **dados, autor=quem, criado_em=time.time()
        )
    )
    if aprovado:
        await versionados.usar(conn, roteiros, nome, versao, quem)
    return {
        **base,
        "versao": versao,
        "status": "nova_versao" if ultimo else "novo",
        **({"aviso": aviso} if aviso else {}),
    }
