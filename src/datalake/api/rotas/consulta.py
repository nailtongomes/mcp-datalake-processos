"""O que mudou e a lista de processos."""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncConnection

from ... import chegadas, conhecimento, consultas, eventos
from ...chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ..auth import Identidade
from ..entradas import Continuar, FrescorIn
from .apoio import Contexto, chave_da_pessoa
from .filtros import FiltroQuery


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    consulta = c.consulta
    leitor = c.leitor
    todos = c.todos

    def tipos_de_evento(tipo: str | None, ident: Identidade) -> list[str]:
        tipos = [t.strip() for t in (tipo or "").split(",") if t.strip()]
        if ident.compartilhado:
            privados = {"contato_novo", "varredura"}
            if privados.intersection(tipos):
                raise HTTPException(403, "somente eventos de processo")
            tipos = tipos or [t for t in eventos.TIPOS if t not in privados]
        return tipos

    async def conferir_etiqueta(conn: Any, etiqueta: str | None, ident: Identidade) -> None:
        if etiqueta and ident.escopo is not None:  # D-78: só etiqueta da carteira
            proprias = await conhecimento.etiquetas_do_cliente(conn, ident.escopo)
            pedidas = {
                t.lstrip("!").strip().lower() for t in conhecimento.separar_etiquetas(etiqueta)
            }
            if not pedidas <= proprias:
                raise ValueError(
                    f"etiqueta: use uma da sua carteira ({', '.join(sorted(proprias))})"
                )

    @app.get("/v1/eventos/resumo", tags=["consumo"])
    async def resumo_do_dia(
        horas: int = Query(24, ge=1, le=24 * 31, description="período, a contar de agora"),
        desde_data: str | None = Query(
            None, max_length=25, description="AAAA-MM-DD; no lugar de horas"
        ),
        etiqueta: str | None = Query(None, max_length=80),
        limite: int = Query(20, ge=1, le=200, description="processos por grupo"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """O dia numa chamada (D-156): um processo por linha, com o que mudou nele em frases
        curtas, no grupo da novidade mais importante. A ordem dos grupos é a de leitura: decisões,
        pedidos que terminaram, publicações, conflitos, processos novos, andamentos, dados."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            await conferir_etiqueta(conn, etiqueta, ident)
            return await eventos.resumir(
                conn,
                cliente=ident.escopo,
                horas=horas,
                desde_data=desde_data,
                etiqueta=conhecimento.normalizar_etiqueta(etiqueta) if etiqueta else None,
                tipos=tipos_de_evento(None, ident) or None,
                limite=limite,
            )

        return await servicos.db.num_passo(ler)

    @app.get("/v1/chegadas", tags=["consumo"])
    async def o_que_chegou(
        horas: int = Query(24, ge=1, le=24 * 31, description="período, a contar de agora"),
        desde_data: str | None = Query(
            None, max_length=25, description="AAAA-MM-DD; no lugar de horas"
        ),
        etiqueta: str | None = Query(None, max_length=80, description="vazio: as das vigias"),
        limite: int = Query(200, ge=1, le=1000),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Os processos que entraram na etiqueta no período (D-349): quem se procurava, onde se
        achou, em que etapa estão os dados e a petição inicial, e o que conferir. Do mais novo para
        o mais antigo."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            await conferir_etiqueta(conn, etiqueta, ident)
            proprias = None
            if ident.escopo is not None:
                proprias = await conhecimento.etiquetas_do_cliente(conn, ident.escopo)
            return await chegadas.listar(
                conn,
                cliente=ident.escopo,
                proprias=proprias,
                etiqueta=conhecimento.normalizar_etiqueta(etiqueta) if etiqueta else None,
                desde=eventos.desde_data_ou(desde_data, horas),
                limite=limite,
            )

        return await servicos.db.num_passo(ler)

    @app.get("/v1/eventos", tags=["consumo"])
    async def ver_eventos(
        depois_de: Continuar = 0,
        desde: int = Query(0, ge=0, include_in_schema=False),  # o nome antigo (D-239)
        desde_data: str | None = Query(None, max_length=25, description="AAAA-MM-DD"),
        tipo: str | None = Query(
            None,
            max_length=200,
            description="um ou vários, com vírgula: " + ",".join(eventos.TIPOS),
        ),
        entidade: str | None = Query(None, max_length=200),
        pessoa: str | None = Query(None, max_length=140, description="cpf:, cnpj: ou oab:"),
        etiqueta: str | None = Query(None, max_length=80),
        limite: int = Query(200, ge=1, le=1000),
        recentes: bool = Query(False, description="mais novos primeiro; feed: deixe false"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """O que mudou (D-66): processo novo, ficha que enriqueceu, campo que mudou, marco,
        andamentos e publicações novos, conflito, pessoa que entrou ou saiu, contato novo e
        varredura; para o cliente, também o pedido dele que terminou (``pedido_concluido``, D-108).
        Guarde ``proximo`` e chame de novo com ``depois_de``: no feed, ele nunca vem nulo. Com
        ``recentes=true``, lê do mais novo para o mais antigo, até ``proximo`` vir nulo."""
        tipos = tipos_de_evento(tipo, ident)
        if desconhecidos := sorted(set(tipos) - set(eventos.TIPOS)):
            raise ValueError(f"tipo desconhecido: {', '.join(desconhecidos)}")

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            await conferir_etiqueta(conn, etiqueta, ident)
            return await eventos.listar(
                conn,
                cliente=ident.escopo,
                depois_de=depois_de or desde,
                desde_data=desde_data,
                tipos=tipos,
                entidade=normalizar_entidade(entidade) if entidade else None,
                pessoa=chave_da_pessoa(pessoa) if pessoa else None,
                etiqueta=conhecimento.normalizar_etiqueta(etiqueta) if etiqueta else None,
                limite=limite,
                recentes=recentes,
            )

        return await servicos.db.num_passo(ler)

    @app.post("/v1/entidades:frescor", tags=["consumo"])
    async def frescor(corpo: FrescorIn, ident: Identidade = todos) -> dict[str, Any]:
        """Antes de capturar ou pedir: para até 5 mil CNJs, quais a base não tem
        (``inexistente``), só tem a ficha mínima (``minima``), tem com captura velha
        (``velha``), só tem publicações ou a inicial (``incompleta``) ou tem em dia (``fresca``),
        e os que já têm pedido em aberto (D-70). Só existência e idade, nunca conteúdo. O cliente
        vê a própria carteira e os próprios pedidos: o que está fora dela vem como
        ``inexistente``, exista ou não (D-197). Número sem dígito certo vem como ``invalido``."""
        nomes, invalidos = [], []
        for bruto in corpo.entidades:
            nome = normalizar_entidade(bruto)
            if problema_cnj(nome) or not CNJ_FORMATADO.match(nome):
                invalidos.append({"entidade": bruto[:40], "estado": "invalido"})
            else:
                nomes.append(nome)

        async def ler(conn: AsyncConnection) -> Any:
            itens = await consultas.frescor(
                conn, list(dict.fromkeys(nomes)), corpo.dias, time.time(), ident.escopo
            )
            return itens

        itens = await servicos.db.num_passo(ler)
        itens += invalidos
        contagem: dict[str, int] = {}
        for i in itens:
            contagem[i["estado"]] = contagem.get(i["estado"], 0) + 1
        return {"contagem": contagem, "itens": itens}

    @app.get("/v1/entidades", tags=["consumo"])
    async def listar_entidades(
        filtro: FiltroQuery,
        depois_de: str | None = None,
        limite: int = Query(50, ge=1, le=500),
        ident: Identidade = consulta,
    ) -> dict[str, Any]:
        """Entidades consolidadas, para navegar, filtrar e etiquetar em bloco."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            # Filtrar por outra etiqueta revelaria rótulo interno nos processos da carteira.
            await conferir_etiqueta(conn, filtro.etiqueta, ident)
            if ident.escopo is not None and filtro.sem_etiqueta:
                raise ValueError("sem_etiqueta é da equipe: na sua carteira todos têm etiqueta")
            return await consultas.listar_entidades(
                conn, cliente=ident.escopo, filtro=filtro, depois_de=depois_de, limite=limite
            )

        return await servicos.db.num_passo(ler)
