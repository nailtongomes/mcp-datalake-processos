"""Testes de script e saídas próprias por cliente."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from sqlalchemy import select

from ... import adaptadores, conhecimento, consultas, reparo
from ...chaves import normalizar_entidade
from ...pipeline import Conflito, NaoEncontrado
from ...schema import adaptadores as tabela_saida
from ..auth import Identidade
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    operacao = c.operacao
    consulta = c.consulta
    leitor = c.leitor
    ia = c.ia
    publicador = c.publicador

    vagas_saida = asyncio.Semaphore(2)

    versoes = tabela_saida.c

    @app.post("/v1/testes/script")
    async def testar_script(corpo: reparo.Parser, ident: Identidade = ia) -> dict[str, Any]:
        if corpo.referencia_id:
            await auditar(servicos, ident, "testar_referencia", str(corpo.referencia_id))
        if corpo.bruto_id:
            await auditar(servicos, ident, "testar_script", f"bruto:{corpo.bruto_id}")
        if c.vaga_avaliacao.locked():
            raise HTTPException(
                409,
                "Outro ensaio ou avaliação em andamento. Tente novamente.",
                headers={"Retry-After": "2"},
            )
        async with c.vaga_avaliacao, servicos.db.leitura() as conn:
            return await reparo.testar_parser(
                conn, servicos.biblioteca, corpo, settings.script_timeout_seconds
            )

    @app.post("/v1/testes/adaptador")
    async def testar_adaptador(corpo: reparo.Saida, ident: Identidade = ia) -> dict[str, Any]:
        if corpo.entidade:
            await auditar(servicos, ident, "testar_adaptador", corpo.cliente)
        async with vagas_saida, servicos.db.leitura() as conn:
            return await reparo.testar_saida(conn, corpo, settings.script_timeout_seconds)

    async def _por_nome(
        nome: str, cliente: str | None, ident: Identidade, alvos: list[str]
    ) -> dict[str, Any]:
        dono = ident.escopo or cliente
        if not dono:
            raise ValueError("informe cliente")
        if cliente and cliente != dono:
            raise NaoEncontrado("adaptador não encontrado")
        nomes = [normalizar_entidade(e) for e in alvos]
        async with servicos.db.leitura() as conn:
            ativo = (
                await conn.execute(
                    select(versoes.id, versoes.versao, versoes.codigo).where(
                        versoes.cliente == dono, versoes.nome == nome, versoes.estado == "ativa"
                    )
                )
            ).first()
            if not ativo:
                raise NaoEncontrado("adaptador não encontrado")
            fichas = await reparo.fichas(conn, dono, nomes)
        resultados = {}
        try:
            async with asyncio.timeout(90):
                for chave, ficha in fichas.items():
                    async with vagas_saida:
                        resultados[chave] = await adaptadores.transformar(
                            ativo.codigo, ficha, settings.script_timeout_seconds
                        )
        except TimeoutError as exc:
            raise Conflito("tempo do lote excedido, reduza o número de fichas") from exc
        return dict(
            id=ativo.id,
            versao=ativo.versao,
            itens=[dict(entidade=e, dados=resultados[e]) for e in nomes],
        )

    @app.post("/v1/adaptadores/{nome}:lote")
    async def lote_saida(
        nome: str, corpo: reparo.Lote, cliente: str | None = None, ident: Identidade = leitor
    ) -> dict[str, Any]:
        """Até 25 fichas autorizadas, na ordem pedida, com uma única versão ativa."""
        return await _por_nome(nome, cliente, ident, corpo.entidades)

    @app.post("/v1/adaptadores")
    async def propor_saida(corpo: adaptadores.Proposta, ident: Identidade = ia) -> dict[str, Any]:
        async with vagas_saida:
            return await adaptadores.propor(servicos.db, corpo, ident.impressao)

    @app.get("/v1/adaptadores")
    async def listar_saidas(ident: Identidade = consulta) -> dict[str, Any]:
        q = select(versoes.id, versoes.nome, versoes.versao, versoes.cliente, versoes.estado)
        if ident.escopo:
            q = q.where(versoes.cliente == ident.escopo, versoes.estado == "ativa")
        async with servicos.db.leitura() as conn:
            return {
                "adaptadores": [
                    dict(x)
                    for x in (
                        await conn.execute(q.order_by(versoes.id.desc()).limit(200))
                    ).mappings()
                ]
            }

    @app.get("/v1/adaptadores/{pid}")
    async def detalhe_saida(pid: int, _: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            linha = (
                (await conn.execute(select(*tabela_saida.c).where(versoes.id == pid)))
                .mappings()
                .first()
            )
        if not linha:
            raise NaoEncontrado("adaptador não encontrado")
        return dict(linha)

    @app.post("/v1/adaptadores/{pid}/decidir")
    async def decidir_saida(
        pid: int, corpo: adaptadores.Decisao, ident: Identidade = publicador
    ) -> dict[str, Any]:
        async with vagas_saida:
            return await adaptadores.decidir(servicos.db, pid, corpo, ident.impressao)

    @app.get("/v1/adaptadores/{pid}/ficha")
    async def exportar_saida(
        pid: str, entidade: str, cliente: str | None = None, ident: Identidade = consulta
    ) -> dict[str, Any]:
        if not pid.isdecimal():
            lote = await _por_nome(pid, cliente, ident, [entidade])
            return {"id": lote["id"], "versao": lote["versao"], "dados": lote["itens"][0]["dados"]}
        nome = normalizar_entidade(entidade)
        async with servicos.db.leitura() as conn:
            linha = (
                await conn.execute(
                    select(versoes.cliente, versoes.codigo).where(
                        versoes.id == int(pid), versoes.estado == "ativa"
                    )
                )
            ).first()
            if not linha or (ident.escopo is not None and linha.cliente != ident.escopo):
                raise NaoEncontrado("adaptador não encontrado")
            dono = await conhecimento.carteira_de(conn, linha.cliente)
            if not await conhecimento.na_visao(conn, nome, dono):
                raise NaoEncontrado("ficha não encontrada")
            nota = await consultas.nota_entidade(conn, nome, cliente=dono, bib=servicos.biblioteca)
        if not nota.get("consolidado"):
            raise NaoEncontrado("ficha não encontrada")
        async with vagas_saida:
            return {
                "dados": await adaptadores.transformar(
                    linha.codigo, nota["consolidado"], settings.script_timeout_seconds
                )
            }
