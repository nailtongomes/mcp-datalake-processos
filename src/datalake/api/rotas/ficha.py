"""A ficha de um processo, com documentos e anotações."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncConnection

from ... import ab2l, carteira, conhecimento, consultas, entrega, faltas, leitura, ligacoes, modelos
from ...chaves import normalizar_entidade, numero_errado
from ...entender import Dia
from ...ficha import ficha_markdown
from ...objetiva import ficha_objetiva
from ...pipeline import NaoEncontrado
from ...simples import ficha_simples
from ...sintese import sintese
from .. import compartilhar, consumo, obter
from ..auth import Identidade, exigir
from ..entradas import TEXTO_CURTO, Continuar
from .apoio import Contexto
from .filtros import EM_NOME_DE


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    consulta = c.consulta
    navegador = c.navegador
    leitor = c.leitor
    ia = c.ia

    @app.get("/v1/entidades/{entidade:path}/ab2l")
    async def ficha_ab2l(entidade: str, ident: Identidade = leitor) -> dict[str, Any]:
        nome = normalizar_entidade(entidade)

        async def ler(conn: AsyncConnection) -> Any:
            nota = await consultas.nota_entidade(
                conn, nome, cliente=ident.escopo, bib=servicos.biblioteca
            )
            return nota

        nota = await servicos.db.num_passo(ler)
        if not nota.get("consolidado"):
            raise NaoEncontrado("ficha não encontrada")
        return {"dados": ab2l.exportar(nome, nota["consolidado"])}

    @app.get("/v1/entidades/{entidade:path}/documentos", tags=["navegação"])
    async def documentos(
        entidade: str,
        tipo: str | None = Query(None, max_length=100, description="parte do tipo: sentença"),
        q: str | None = Query(None, max_length=200, description="parte do nome ou do tipo"),
        id: str | None = Query(None, max_length=200, description="id em qualquer sistema"),
        desde: Dia | None = Query(None, max_length=25, description="juntada a partir de"),
        ate: Dia | None = Query(None, max_length=25, description="juntada até (inclusive)"),
        limite: int = Query(200, ge=1, le=5000),
        depois_de: Continuar = 0,
        ident: Identidade = Depends(exigir("robo", "ia", "leitor")),
    ) -> dict[str, Any]:
        """Índice de documentos enxuto para o robô: ids em cada sistema, links estáveis e onde o
        processo está em cada sistema. Mais recente primeiro."""
        nome = normalizar_entidade(entidade)

        async def ler(conn: AsyncConnection) -> Any:
            # Leitor: o processo inteiro, se ele o enxerga (D-64).
            if ident.escopo is None or await conhecimento.visivel(conn, nome, ident.escopo):
                c = await consultas.consolidado(conn, nome)
            else:
                c = None
            return c

        c = await servicos.db.num_passo(ler)
        if c is None:
            raise NaoEncontrado("nada consolidado para esta entidade")
        return consultas.filtrar_documentos(
            nome,
            c,
            tipo=tipo,
            q=q,
            ident=id,
            desde=desde,
            ate=ate,
            limite=limite,
            inicio=depois_de,
        )

    @app.get("/v1/entidades/{entidade:path}/caso", tags=["navegação"])
    async def ver_caso(
        entidade: str,
        niveis: int = Query(ligacoes.NIVEIS, ge=1, le=ligacoes.NIVEIS),
        ident: Identidade = consulta,
    ) -> dict[str, Any]:
        """O caso inteiro: o processo, os recursos, a origem e os incidentes, com o que cada um é e
        em que pé está. ``nivel`` e ``de`` dizem a quem cada um se liga. Até 50; ``cortado`` avisa
        que há mais. O cliente só passa pelos processos que ele vê (D-227)."""
        nome = normalizar_entidade(entidade)

        async def ler(conn: AsyncConnection) -> Any:
            if ident.escopo is not None and not await conhecimento.visivel(
                conn, nome, ident.escopo
            ):
                return None
            if not await ligacoes.existem(conn, [nome]):
                return None
            return await ligacoes.caso(conn, nome, ident.escopo, niveis)

        achado: dict[str, Any] | None = await servicos.db.num_passo(ler)
        if achado is None:
            raise NaoEncontrado("ficha não encontrada")
        return achado

    @app.get("/v1/localizar", tags=["navegação"])
    async def localizar(
        sistema: str = Query(..., max_length=60),
        id_interno: str = Query(..., max_length=200),
        _: Identidade = navegador,
    ) -> dict[str, Any]:
        """Do id interno de um sistema (a tela não mostra o CNJ) para a entidade."""

        async def ler(conn: AsyncConnection) -> Any:
            nome = await conhecimento.localizar(conn, sistema, id_interno)
            c = await consultas.consolidado(conn, nome) if nome else None
            return nome, c

        nome, c = await servicos.db.num_passo(ler)
        if nome is None:
            raise NaoEncontrado("nenhum processo com este id neste sistema")
        return {"entidade": nome, "acessos": (c or {}).get("listas", {}).get("acessos", [])}

    @app.get("/v1/entidades/{entidade:path}/anotacoes", tags=["anotações"])
    async def anotacoes_da_entidade(
        entidade: str,
        historico: bool = Query(False, description="inclui as substituídas"),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        nome = normalizar_entidade(entidade)
        async with servicos.db.leitura() as conn:
            itens = await conhecimento.historico_anotacoes(conn, nome, historico)
        return {"entidade": nome, "anotacoes": itens}

    @app.get("/v1/entidades/{entidade:path}", tags=["consumo"], response_model=None)
    async def entidade(
        entidade: str,
        formato: Literal[
            "json", "simples", "resumida", "objetiva", "md", "sintese", "modelo"
        ] = Query(
            "json",
            description="sintese: meia página em texto, situação, últimos fatos e o que falta, com "
            "a fonte de cada linha (D-137); simples: o valor direto em cada campo, com as fontes à "
            "parte; resumida: uma tela em JSON, com a situação, quem ganhou, o que vem a seguir, "
            "histórico sem repetição, valores, partes e advogados (D-335); objetiva: o nome antigo "
            "da resumida; md: ficha objetiva em Markdown, para pessoas e agentes de "
            "IA; modelo: no JSON Schema que o cliente cadastrou em /v1/modelo (D-105)",
        ),
        cliente: str | None = Query(
            None, pattern=TEXTO_CURTO, description="ia e curador, com formato=modelo"
        ),
        em_nome_de: str | None = Query(
            None, max_length=600, description=f"só na resumida; {EM_NOME_DE}"
        ),
        se_mudou: str | None = Header(None, alias="If-None-Match"),
        ident: Identidade = consulta,
    ) -> Response:
        """A "nota" da entidade: visão consolidada, conflitos, a última versão de cada fonte e se
        dá para confiar (``confianca``). Sem ficha publicada, 404 (com ``pendentes``, se houver
        captura esperando script).

        Acompanhar sem baixar de novo: guarde o ``ETag`` e mande em ``If-None-Match``; sem
        mudança, volta 304 sem corpo. ``X-Datalake-Ultima-Captura`` vem nos dois casos."""
        nome = normalizar_entidade(entidade)
        if not nome:
            raise ValueError("falta o número; a lista é GET /v1/entidades, sem barra no fim")

        quem = carteira.para_a_ficha(em_nome_de, formato)

        async def ler(conn: AsyncConnection) -> tuple[Any, dict[str, Any], Any]:
            pedido = None
            pronto = (
                await consumo.modelo_de(conn, servicos.biblioteca, ident, cliente)
                if formato == "modelo"
                else None
            )
            nota = await consultas.nota_entidade(
                conn, nome, cliente=ident.escopo, bib=servicos.biblioteca
            )
            if nota.get("consolidado"):
                nota["confianca"] = await leitura.confianca_da_nota(conn, nota, ident.escopo)
                nota["falta"] = faltas.da_ficha(nota)
                nota["em_nome_de"] = await carteira.da_nota(conn, quem, nota, ident.escopo)
            else:
                pedido = (await entrega.andamento(conn, [nome], ident.escopo)).get(nome)
            return pronto, nota, pedido

        pronto, nota, pedido = await servicos.db.num_passo(ler)
        if not nota.get("consolidado"):
            # Com captura esperando, a pendência já conta à equipe o que há de errado.
            if numero_errado(nota["entidade"]) and not nota.get("pendentes"):
                raise HTTPException(422, compartilhar.cnj_invalido(nota["entidade"]))
            # 200 só com ficha publicada (D-67): robô e software testam o status. O que espera
            # script (pendente) vai no corpo do 404, para a IA saber que há algo a tratar.
            corpo_404: dict[str, Any] = {"detail": "nada publicado para esta entidade"}
            if nota.get("pendentes"):
                corpo_404["pendentes"] = nota["pendentes"]
            # Mesmo texto exista ou não na base: não revela o que é de outro (D-107). O pedido
            # é o do próprio cliente (D-115).
            if pedido is not None:
                corpo_404 |= pedido
            if pedido is not None and pedido["situacao"] in obter.ESPERANDO:
                corpo_404["proximo_passo"] = "já foi pedido: aguarde, sem pedir de novo"
            elif ident.solicitar and (ident.escopo is not None or ident.papel in ("ia", "curador")):
                corpo_404["proximo_passo"] = "peça a captura em POST /v1/processos"
            return JSONResponse(corpo_404, status_code=404)
        cabecalhos = {}
        if (vista := nota["confianca"]["ultima_captura"]) is not None:
            instante = datetime.fromtimestamp(vista, UTC).isoformat(timespec="seconds")
            cabecalhos["X-Datalake-Ultima-Captura"] = instante
        do_lado = nota.pop("em_nome_de")
        if formato in ("resumida", "objetiva", "sintese"):
            nota["esperar"] = servicos.esperar.na_ficha(nota)
        dados: Any = nota
        if formato == "simples":
            dados = ficha_simples(nota)
        elif formato in ("resumida", "objetiva"):
            dados = ficha_objetiva(nota, em_nome_de=do_lado)
        if pronto is not None:
            dados, avisos = modelos.aplicar(pronto, nota["entidade"], nota["consolidado"])
            cabecalhos["X-Datalake-Avisos"] = str(len(avisos))
        cabecalhos["ETag"] = leitura.etag(dados, formato)
        if leitura.etag_confere(se_mudou, cabecalhos["ETag"]):
            return Response(status_code=304, headers=cabecalhos)
        if formato in ("md", "sintese"):
            texto = ficha_markdown(nota) if formato == "md" else sintese(nota)
            return PlainTextResponse(texto, media_type="text/markdown", headers=cabecalhos)
        return JSONResponse(dados, headers=cabecalhos)
