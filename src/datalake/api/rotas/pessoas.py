"""Pessoas, advogados e contatos (D-57)."""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import FastAPI, Query
from sqlalchemy.ext.asyncio import AsyncConnection

from ... import contatos, pessoas
from ...pipeline import NaoEncontrado
from ..auth import Identidade
from ..entradas import ContatosIn
from .apoio import Contexto, auditar, chave_da_pessoa


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    navegador = c.navegador
    leitor = c.leitor
    ia = c.ia
    curador = c.curador

    @app.get("/v1/pessoas", tags=["pessoas"])
    async def buscar_pessoas(
        nome: str = Query(..., min_length=3, max_length=200, description="nome completo"),
        limite: int = Query(50, ge=1, le=200),
        inicio: int = Query(0, ge=0, le=20_000, description="o ``proximo`` recebido"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Quem tem este nome: uma linha por chave forte e, à parte, quem só tem nome.

        Nome não junta pessoas (D-57): duas linhas com o mesmo nome podem ser homônimos.
        Advogado com mais de uma OAB é uma linha, com todas em ``oabs`` (D-109)."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await pessoas.buscar(conn, nome, ident.escopo, limite, inicio)

        return await servicos.db.num_passo(ler)

    @app.get("/v1/pessoas/homonimos", tags=["pessoas"])
    async def ver_homonimos(
        depois_de: str | None = Query(None, max_length=300),
        limite: int = Query(100, ge=1, le=500),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Nomes com mais de um documento, ou com e sem documento: a fila do curador."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await pessoas.homonimos(conn, limite, depois_de)

        return await servicos.db.num_passo(ler)

    @app.get("/v1/pessoas/{chave}", tags=["pessoas"])
    async def ver_pessoa(chave: str, ident: Identidade = leitor) -> dict[str, Any]:
        """CPF, CNPJ ou OAB: nomes como aparecem, papéis e quantos processos (leitor: só na
        carteira dele; fora dela, 404 como se não existisse)."""

        async def ler(conn: AsyncConnection) -> Any:
            achada = await pessoas.pessoa(conn, chave_da_pessoa(chave), ident.escopo)
            return achada

        achada: dict[str, Any] | None = await servicos.db.num_passo(ler)
        if achada is None:
            raise NaoEncontrado("nenhum processo com esta pessoa")
        return achada

    @app.get("/v1/pessoas/{chave}/processos", tags=["pessoas"])
    async def processos_da_pessoa(
        chave: str,
        polo: Literal["ativo", "passivo", "outros"] | None = None,
        papel: Literal["parte", "advogado", "busca"] | None = Query(
            None, description="busca: achado pela descoberta por esta chave"
        ),
        depois_de: str | None = Query(None, max_length=200),
        limite: int = Query(100, ge=1, le=1000),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Processos da pessoa, com o papel em cada um. Migração de carteira: com a OAB do
        advogado anterior, saem os processos onde habilitar — os da capa (``advogado``) e os
        que a descoberta achou antes de a capa chegar (``busca``)."""
        alvo = chave_da_pessoa(chave)

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            r = await pessoas.processos_da_pessoa(
                conn, alvo, ident.escopo, polo, papel, depois_de, limite
            )
            # Mesmo contrato de /pessoas/{chave} (D-67): pessoa fora da base (ou da carteira)
            # é 404; lista vazia só quando a pessoa existe e o filtro ou a página não trouxe.
            if not r["itens"] and await pessoas.pessoa(conn, alvo, ident.escopo) is None:
                raise NaoEncontrado("nenhum processo com esta pessoa")
            return r

        r = await servicos.db.num_passo(ler)
        return r

    @app.get("/v1/pessoas/{chave}/varreduras", tags=["pessoas"])
    async def varreduras_da_pessoa(
        chave: str, limite: int = Query(20, ge=1, le=200), ident: Identidade = leitor
    ) -> dict[str, Any]:
        """Histórico das varreduras por este CPF, CNPJ ou OAB (D-66), da mais nova para a mais
        velha: total informado pela fonte, achados, novos e variação desde a anterior."""
        alvo = chave_da_pessoa(chave)

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            if ident.escopo is not None and await pessoas.pessoa(conn, alvo, ident.escopo) is None:
                raise NaoEncontrado("nenhum processo com esta pessoa")
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, ident.escopo)
            return {"chave": alvo, "varreduras": await pessoas.varreduras(conn, chaves, limite)}

        return await servicos.db.num_passo(ler)

    @app.get("/v1/pessoas/{chave}/perfil", tags=["pessoas"])
    async def perfil_da_pessoa(
        chave: str,
        contatos_: bool = Query(
            True, alias="contatos", description="ia: inclui telefone, e-mail e endereço"
        ),
        finalidade: str | None = Query(
            None, max_length=120, description="para a auditoria: acordo, cobrança, litigância"
        ),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Tudo o que a base sabe de uma pessoa ou advogado, em números (D-59): polos,
        tribunais, classes, desfechos, distribuição por ano e nos últimos 12 meses,
        contrapartes e advogados (ou clientes, para OAB), sinais para análise de litigância e,
        os contatos com a origem (D-58). Leitor: só a carteira dele, e contatos de quem está
        nela (D-64)."""
        alvo = chave_da_pessoa(chave)
        async with servicos.db.leitura() as conn:
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, ident.escopo)
            achado = await pessoas.perfil(conn, alvo, ident.escopo, time.time())
            if achado is None:
                lista = await contatos.da_pessoa(conn, chaves) if ident.escopo is None else []
                if not lista:
                    raise NaoEncontrado("nenhum processo nem contato com esta pessoa")
                achado = {"chave": alvo, "processos": 0, "sinais": []}
            elif contatos_:
                lista = await contatos.da_pessoa(conn, chaves)
            else:
                lista = []
            achado["varreduras"] = await pessoas.varreduras(conn, chaves, 5)
        if contatos_:
            achado["contatos"] = lista
            await auditar(
                servicos,
                ident,
                "ler_contatos",
                alvo,
                {"contatos": len(lista), "finalidade": finalidade},
            )
        return achado

    @app.get("/v1/pessoas/{chave}/contatos", tags=["pessoas"])
    async def contatos_da_pessoa(
        chave: str,
        finalidade: str | None = Query(None, max_length=120),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Telefone, e-mail e endereço da pessoa, cada um com as fontes que o confirmam (D-58).
        Cada leitura fica na auditoria, com a finalidade informada. Leitor: só de quem aparece
        num processo da carteira dele (fora dela, 404, D-64)."""
        alvo = chave_da_pessoa(chave)

        async def ler(conn: AsyncConnection) -> Any:
            if ident.escopo is not None and await pessoas.pessoa(conn, alvo, ident.escopo) is None:
                raise NaoEncontrado("nenhum processo com esta pessoa")
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, ident.escopo)
            lista = await contatos.da_pessoa(conn, chaves)
            return lista

        lista = await servicos.db.num_passo(ler)
        await auditar(
            servicos,
            ident,
            "ler_contatos",
            alvo,
            {"contatos": len(lista), "finalidade": finalidade},
        )
        return {"chave": alvo, "contatos": lista}

    @app.post("/v1/contatos:lote", tags=["pessoas"])
    async def gravar_contatos(corpo: ContatosIn, ident: Identidade = navegador) -> dict[str, Any]:
        """Até 5 mil contatos ``{pessoa, tipo, valor, fonte, entidade?, evidencia?,
        confianca?, coletado_em?}``. Presos ao CPF, CNPJ ou OAB, nunca a um nome. O mesmo
        contato da mesma fonte atualiza; inválido volta em ``recusados`` (D-58)."""
        async with servicos.db.escrita() as conn:
            r = await contatos.gravar(conn, [c.model_dump() for c in corpo.itens], ident.impressao)
        await auditar(
            servicos,
            ident,
            "gravar_contatos",
            None,
            {k: r[k] for k in ("recebidos", "novos", "atualizados", "total_recusados")},
        )
        return r

    @app.delete("/v1/contatos/{contato_id}", tags=["pessoas"])
    async def apagar_contato(contato_id: int, ident: Identidade = ia) -> dict[str, Any]:
        """Apaga um contato errado (de verdade, não só esconde)."""
        async with servicos.db.escrita() as conn:
            n = await contatos.apagar(conn, contato_id)
        if not n:
            raise NaoEncontrado("contato não existe")
        await auditar(servicos, ident, "apagar_contato", str(contato_id))
        return {"apagados": n}

    @app.delete("/v1/pessoas/{chave}/contatos", tags=["pessoas"])
    async def eliminar_contatos(chave: str, ident: Identidade = curador) -> dict[str, Any]:
        """Pedido de eliminação do titular (LGPD, art. 18): apaga todos os contatos dele,
        em qualquer das OABs que a base sabe serem da mesma pessoa."""
        alvo = chave_da_pessoa(chave)
        async with servicos.db.escrita() as conn:
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, None)
            n = await contatos.apagar(conn, None, chaves)
        await auditar(servicos, ident, "eliminar_contatos", alvo, {"apagados": n, "chaves": chaves})
        return {"chave": alvo, "apagados": n}
