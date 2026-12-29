"""O trabalho para um cliente: perguntas, respostas e a planilha entregue (D-264)."""

from __future__ import annotations

import time
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Path, Query, Response

from ... import analises, conhecimento, guardados, trabalhos
from ...pipeline import NaoEncontrado
from ..auth import Identidade
from ..entradas import RespostasIn, TrabalhoIn
from .apoio import Contexto, auditar, conferir_abertura, conferir_etiquetas

Nome = Annotated[str, Path(pattern=trabalhos.NOME)]


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos, ia = c.servicos, c.ia

    async def abrir(nome: str) -> None:
        """Reaproveitar um trabalho antigo traz de volta os processos dele que estavam na base
        auxiliar (D-304)."""
        if servicos.db.auxiliar.tem:
            async with servicos.db.leitura() as conn:
                nomes = await analises.entidades_da_etiqueta(conn, trabalhos.etiqueta(nome))
            await guardados.trazer(servicos.db, nomes)

    async def achar(conn: Any, nome: str) -> dict[str, Any]:
        try:
            return await trabalhos.ler(conn, nome)
        except LookupError as exc:
            raise NaoEncontrado(str(exc)) from exc

    @app.get("/v1/trabalhos", tags=["trabalhos"])
    async def listar_trabalhos(_: Identidade = ia) -> dict[str, Any]:
        """Os trabalhos e as perguntas já guardadas, para usar no próximo."""
        async with servicos.db.leitura() as conn:
            return await trabalhos.listar(conn)

    @app.post("/v1/trabalhos", tags=["trabalhos"])
    async def salvar_trabalho(corpo: TrabalhoIn, ident: Identidade = ia) -> dict[str, Any]:
        """Abre um trabalho ou muda o que veio. Processo só se acrescenta; para tirar, tire a
        etiqueta ``projeto_<nome>``. Responde com o que já dá para aproveitar e o que falta."""
        novas = [p.model_dump() for p in corpo.perguntas or [] if not isinstance(p, str)]
        ordem = None
        if corpo.perguntas is not None:
            ordem = [p if isinstance(p, str) else p.nome for p in corpo.perguntas]
            if len(set(ordem)) < len(ordem):
                raise ValueError("a mesma pergunta aparece duas vezes na lista")
        muda = corpo.model_dump(
            include={"cliente", "colunas", "titulos", "dias", "encerrado"}, exclude_none=True
        )
        numeros, invalidos = analises.ler_lista(corpo.processos, corpo.texto)
        rotulo = trabalhos.etiqueta(corpo.nome)
        await conferir_etiquetas(servicos, ident, [rotulo])
        await guardados.trazer(servicos.db, numeros)
        async with servicos.db.escrita() as conn:
            if numeros and corpo.avisar_clientes:
                await conferir_abertura(conn, [rotulo], numeros)
            antes = await trabalhos.salvar(conn, corpo.nome, novas, ordem, muda, ident.impressao)
            fixas = trabalhos.da_ficha(await trabalhos.ler(conn, corpo.nome))
            analises.Colunas(servicos.biblioteca, fixas, None)  # recusa a que não existe
            for parte in analises._pedacos(numeros, 5000):
                await conhecimento.etiquetar(conn, parte, [rotulo], ident.impressao)
            r = await trabalhos.ver(conn, corpo.nome)
        feito = {"processos": len(numeros), "perguntas_antes": antes, **muda}
        await auditar(servicos, ident, "trabalho", corpo.nome, feito)
        return {**r, "invalidos": invalidos[:50]}

    @app.get("/v1/trabalhos/{nome}", tags=["trabalhos"])
    async def ver_trabalho(nome: Nome, _: Identidade = ia) -> dict[str, Any]:
        """Quanto está capturado, respondido e aproveitado, o próximo passo e as entregas."""
        await abrir(nome)
        async with servicos.db.leitura() as conn:
            await achar(conn, nome)
            return await trabalhos.ver(conn, nome)

    @app.get("/v1/trabalhos/{nome}/faltam", tags=["trabalhos"])
    async def o_que_falta_no_trabalho(
        nome: Nome,
        o_que: Literal["respostas", "capturas"] = "respostas",
        limite: int = Query(100, ge=1, le=5_000, description="processos por vez"),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """``respostas``: as perguntas que já dá para responder, com a ``marca`` que volta junto e
        as respostas anteriores. A pergunta que usa outra aparece depois que a outra é
        respondida: chame até ``itens`` vir vazio. ``capturas``: o que buscar no tribunal."""
        await abrir(nome)
        async with servicos.db.leitura() as conn:
            trabalho = await achar(conn, nome)
            linhas = await trabalhos.estado(conn, trabalho)
            if o_que == "respostas":
                return await trabalhos.a_responder(conn, trabalho, linhas, limite)
        itens = trabalhos.a_capturar(linhas)
        return {"itens": itens[:limite], "restam": max(len(itens) - limite, 0)}

    @app.post("/v1/trabalhos/{nome}/respostas", tags=["trabalhos"])
    async def responder_trabalho(
        nome: Nome, corpo: RespostasIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Grava o que a sua IA ou o seu script leu. A resposta fica para os próximos trabalhos e
        não aparece a cliente nenhum, salvo a da pergunta com ``na_ficha``."""
        await abrir(nome)
        async with servicos.db.escrita() as conn:
            trabalho = await achar(conn, nome)
            r = await trabalhos.responder(
                conn,
                servicos.biblioteca,
                trabalho,
                [i.item() for i in corpo.itens],
                corpo.fonte,
                ident.impressao,
            )
        await auditar(servicos, ident, "responder_trabalho", nome, {"gravadas": r["gravadas"]})
        return r

    @app.get("/v1/trabalhos/{nome}/planilha", tags=["trabalhos"], response_model=None)
    async def planilha_do_trabalho(
        nome: Nome,
        entrega: int | None = Query(None, ge=1, description="como foi entregue; sem isto, agora"),
        formato: Literal["csv", "json"] = "csv",
        _: Identidade = ia,
    ) -> Response | dict[str, Any]:
        """Uma linha por processo. Em ``json`` vêm também o que comprova cada resposta e o que
        mudou desde a última entrega."""
        await abrir(nome)
        async with servicos.db.leitura() as conn:
            trabalho = await achar(conn, nome)
            ultima = await trabalhos.entrega(conn, nome, entrega)
            if entrega is not None:
                if ultima is None:
                    raise NaoEncontrado(f"não há a entrega {entrega} neste trabalho")
                dados = ultima
            else:
                dados = await trabalhos.planilha(conn, servicos.biblioteca, trabalho)
                if ultima is not None:
                    dados |= {"desde": ultima["entrega"], **trabalhos.diferenca(ultima, dados)}
        if formato == "json":
            return dados
        titulos = [dados["titulos"].get(n, n) for n in dados["colunas"]]
        texto = analises.csv_cabecalho(titulos, ";") + analises.csv_linhas(
            dados["linhas"], dados["colunas"], ";"
        )
        qual = f"entrega-{entrega}" if entrega else time.strftime("%Y%m%d")
        return Response(
            texto,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nome}-{qual}.csv"'},
        )

    @app.post("/v1/trabalhos/{nome}/entregas", tags=["trabalhos"])
    async def entregar_trabalho(nome: Nome, ident: Identidade = ia) -> dict[str, Any]:
        """Guarda a planilha de agora como entregue e diz o que mudou desde a anterior. Repetir
        sem mudança devolve a mesma entrega."""
        await abrir(nome)
        async with servicos.db.escrita() as conn:
            trabalho = await achar(conn, nome)
            r = await trabalhos.entregar(conn, servicos.biblioteca, trabalho, ident.impressao)
        await auditar(servicos, ident, "entregar_trabalho", nome, {"entrega": r["entrega"]})
        return r
