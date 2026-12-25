"""Nota das fontes, reanálise e fichas em espera (D-39, D-149, D-162)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncConnection

from ... import conhecimento, consultas, controles, reanalise, releitura
from ...chaves import normalizar_entidade
from ...pipeline import NaoEncontrado
from ..auth import Identidade
from ..compartilhar import cnj_invalido
from ..entradas import TEXTO_CURTO, ControleIn, ReanaliseIn, ReanaliseLoteIn, ReleituraIn
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    ia = c.ia
    curador = c.curador
    operacao = c.operacao

    @app.get("/v1/qualidade/fontes", tags=["qualidade"])
    async def notas_das_fontes(
        dias: int = Query(30, ge=1, le=180),
        fonte: str | None = Query(None, max_length=120),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        """Nota de 0 a 10 por fonte: quanto das capturas foi entendido e quanto da ficha elas
        preencheram, comparado com os ``dias`` anteriores. ``piorou`` vem primeiro, com o porquê
        em palavras. Campo que a fonte nunca informou fica em ``nunca_traz`` e não tira ponto."""
        return await c.notas(dias, fonte)

    @app.get("/v1/qualidade/conferencia", tags=["qualidade"])
    async def conferencia_das_fontes(
        fonte: str | None = Query(None, max_length=120, description="só esta fonte"),
        etiqueta: str | None = Query(None, max_length=800),
        limite: int = Query(50, ge=1, le=1000),
        inicio: int = Query(0, ge=0, le=1_000_000, description="o ``proximo`` recebido"),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        """Processos em que uma fonte mostra um trecho de andamentos e a outra não: a captura veio
        cortada (D-171). Para pedir de novo: ``POST /v1/pedidos:lote`` com ``incompletas``."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await consultas.fontes_incompletas(conn, fonte, etiqueta, limite, inicio=inicio)

        return await servicos.db.num_passo(ler)

    @app.get("/v1/controles", tags=["qualidade"])
    async def listar_controles(_: Identidade = operacao) -> dict[str, Any]:
        """O processo de controle de cada fonte e se ela ainda traz dele o que trazia (D-172)."""
        async with servicos.db.leitura() as conn:
            return {"itens": await controles.avaliar(conn)}

    @app.put("/v1/controles", tags=["qualidade"])
    async def definir_controle(corpo: ControleIn, ident: Identidade = ia) -> dict[str, Any]:
        """Escolhe o processo de controle da fonte e já pede a captura dele. A primeira que chegar
        vira o esperado: confira em ``GET /v1/controles``. Sem ``numero``, aceita como certo o que
        a última captura trouxe. Trocar e aceitar, só o curador."""
        async with servicos.db.escrita() as conn:
            atual = await controles.numero_de(conn, corpo.fonte)
            if atual and ident.papel != "curador":
                raise HTTPException(403, "esta fonte já tem controle: só o curador troca ou aceita")
            if corpo.numero is None:
                if atual is None:
                    raise ValueError("esta fonte ainda não tem controle: informe numero")
                if not await controles.aceitar(conn, corpo.fonte):
                    raise ValueError("o controle ainda não foi capturado: não há o que aceitar")
            else:
                numero = normalizar_entidade(corpo.numero)
                if motivo := cnj_invalido(numero):
                    raise ValueError(motivo)
                if outra := await controles.fonte_de(conn, numero, corpo.fonte):
                    raise ValueError(f"este processo já é o controle de {outra}: escolha outro")
                await controles.definir(conn, corpo.fonte, numero, ident.impressao)
        if await controles.varrer(servicos.db, servicos.biblioteca):
            servicos.sinal_pedidos.avisar()
        await auditar(servicos, ident, "definir_controle", corpo.fonte, {"numero": corpo.numero})
        async with servicos.db.leitura() as conn:
            return next(i for i in await controles.avaliar(conn) if i["fonte"] == corpo.fonte)

    @app.delete("/v1/controles/{fonte}", tags=["qualidade"])
    async def remover_controle(fonte: str, ident: Identidade = curador) -> dict[str, Any]:
        """Para de conferir a fonte por este processo. A ficha e o que está na fila ficam."""
        async with servicos.db.escrita() as conn:
            numero = await controles.remover(conn, fonte)
        if numero is None:
            raise NaoEncontrado("esta fonte não tem controle")
        await auditar(servicos, ident, "remover_controle", fonte, {"numero": numero})
        return {"removido": fonte, "numero": numero}

    @app.post("/v1/entidades/{entidade:path}/reanalisar", tags=["qualidade"])
    async def reanalisar(
        request: Request, entidade: str, corpo: ReanaliseIn | None = None, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Refaz a ficha com os scripts e regras atuais sobre as capturas guardadas (D-39).

        Sem ``aplicar``: simulação, devolve a diferença por chave e não grava nada."""
        if "aplicar" in request.query_params:
            raise ValueError("envie aplicar no corpo JSON")
        aplicar = bool(corpo and corpo.aplicar)
        if aplicar and ident.papel != "curador":
            raise HTTPException(403, "somente o curador pode aplicar reanálise")
        return await reanalise.reanalisar(
            servicos.db,
            servicos.biblioteca,
            servicos.executor,
            entidade,
            aplicar=aplicar,
            quem=ident.impressao,
        )

    @app.post("/v1/reanalises:lote", tags=["qualidade"])
    async def reanalisar_lote(
        request: Request, corpo: ReanaliseLoteIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Várias entidades de uma vez: uma lista, ou as defasadas (de um script, de uma fonte
        ou de todos). Sem ``aplicar`` só simula. Há mais? ``proximo`` volta em ``depois_de``."""
        if "aplicar" in request.query_params:
            raise ValueError("envie aplicar no corpo JSON")
        if corpo.aplicar and ident.papel != "curador":
            raise HTTPException(403, "somente o curador pode aplicar reanálise")
        alvos = list(corpo.entidades)
        d: dict[str, Any] = {}
        if corpo.defasadas or corpo.script or corpo.fonte:
            if (vagas := corpo.limite - len(alvos)) > 0:
                d = await reanalise.defasadas(
                    servicos.db,
                    servicos.biblioteca,
                    corpo.script,
                    vagas,
                    fonte=corpo.fonte,
                    depois_de=corpo.depois_de,
                )
                alvos += [e for e in d["entidades"] if e not in alvos]
        elif not alvos:
            raise ValueError("informe entidades, script, fonte ou defasadas")
        r = await reanalise.reanalisar_lote(
            servicos.db,
            servicos.biblioteca,
            servicos.executor,
            alvos[: corpo.limite],
            aplicar=corpo.aplicar,
            quem=ident.impressao,
        )
        return r | {k: d[k] for k in ("total", "proximo") if k in d}

    @app.get("/v1/reanalises/em-espera", tags=["qualidade"])
    async def fichas_em_espera(
        limite: Annotated[int, Query(ge=1, le=500)] = 50,
        inicio: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Fichas que a releitura com parser novo não atualizou sozinha, porque sairia algum dado
        delas, e as que não têm mais a captura original (D-149)."""
        async with servicos.db.leitura() as conn:
            return await releitura.pendentes(conn, limite, inicio)

    @app.post("/v1/reanalises/em-espera", tags=["qualidade"])
    async def decidir_fichas_em_espera(
        corpo: ReleituraIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Decide de uma vez: ``aceitar`` grava a leitura nova, com o que ela tira; ``manter``
        deixa as fichas como estão. Sem ``entidades``, todas as que esperam."""
        return await releitura.decidir(
            servicos.db,
            servicos.biblioteca,
            servicos.executor,
            aceitar=corpo.acao == "aceitar",
            motivo=corpo.motivo.strip(),
            entidades=[normalizar_entidade(e) for e in corpo.entidades],
            quem=ident.impressao,
        )

    @app.get("/v1/qualidade/defasadas", tags=["qualidade"])
    async def defasadas(
        script: str | None = None,
        limite: Annotated[int, Query(ge=1, le=1000)] = 200,
        fonte: str | None = Query(None, pattern=TEXTO_CURTO),
        depois_de: str | None = Query(None, max_length=200),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Entidades cuja ficha ainda usa saída de uma versão velha de script (D-39)."""
        return await reanalise.defasadas(
            servicos.db, servicos.biblioteca, script, limite, fonte=fonte, depois_de=depois_de
        )

    @app.post("/v1/entidades:reconsolidar", tags=["organização"])
    async def reconsolidar(ident: Identidade = curador) -> dict[str, int]:
        n = await conhecimento.reconsolidar(servicos.db, servicos.biblioteca)
        await auditar(servicos, ident, "reconsolidar", None, {"entidades": n})
        return {"reconsolidadas": n}
