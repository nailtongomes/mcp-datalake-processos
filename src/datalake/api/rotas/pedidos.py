"""Pedidos aos robôs (D-35)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select

from ... import acompanhar, agentes_ia, analises, conhecimento, consultas, faltas, pausas, pedidos
from ...analises import Filtro
from ...chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ...pipeline import NaoEncontrado
from ...schema import entidades, etiquetas
from .. import compartilhar
from ..auth import Identidade, exigir
from ..entradas import (
    LEITOR_MAX_PEDIDOS,
    LEITOR_PRIORIDADE_MAX,
    CancelamentoIn,
    PedidoIn,
    PedidosIn,
    ReservaIn,
    RespostaIn,
)
from .apoio import Contexto, auditar

ESPERA_MAXIMA = 30  # segundos que o robô aguarda por pedido novo na mesma chamada


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    robo = c.robo
    navegador = c.navegador
    ia = c.ia

    async def _carteira_do_leitor(corpo: PedidosIn, ident: Identidade) -> str | None:
        """Leitor pede para a própria carteira (D-71): os processos ganham a etiqueta de uma
        visão dele e, quando capturados, aparecem para ele. Outro software que pedir o mesmo
        processo não gera captura nova: o pedido em aberto não duplica."""
        assert ident.escopo is not None
        if corpo.numeros or corpo.parciais or corpo.velhas:
            # São da base toda: pedir por elas poria processo alheio na carteira.
            raise HTTPException(403, "leitor: use itens ou etiqueta")
        if len(corpo.itens) > LEITOR_MAX_PEDIDOS:
            raise ValueError(f"leitor: até {LEITOR_MAX_PEDIDOS} pedidos por chamada")
        async with servicos.db.leitura() as conn:
            minhas = sorted(await conhecimento.etiquetas_do_cliente(conn, ident.escopo))
        if ident.geral and not (corpo.carteira or corpo.etiqueta):
            minhas = [conhecimento.GERAL]  # vê a base inteira: não precisa etiquetar (D-104)
        if not minhas:
            raise ValueError("este leitor não tem visão: peça ao curador uma etiqueta de carteira")
        rotulo = conhecimento.normalizar_etiqueta(corpo.carteira) if corpo.carteira else None
        if rotulo is None:
            if len(minhas) > 1:
                raise ValueError(f"diga a carteira: uma de {', '.join(minhas)}")
            rotulo = minhas[0]
        if rotulo not in minhas or (
            corpo.etiqueta and conhecimento.normalizar_etiqueta(corpo.etiqueta) not in minhas
        ):
            raise ValueError(f"carteira e etiqueta: só as suas ({', '.join(minhas)})")
        corpo.prioridade = min(corpo.prioridade, LEITOR_PRIORIDADE_MAX)
        for i in corpo.itens:
            if i.prioridade is not None:
                i.prioridade = min(i.prioridade, LEITOR_PRIORIDADE_MAX)
        return None if rotulo == conhecimento.GERAL else rotulo

    @app.post("/v1/pedidos:lote", tags=["pedidos"])
    async def pedir(
        corpo: PedidosIn, ident: Identidade = Depends(exigir("ia", "leitor"))
    ) -> dict[str, Any]:
        """Até 5 mil pedidos por chamada, ou a mesma peça para todos de uma etiqueta (a relação
        do cliente, D-29). Pedido igual em aberto não duplica; ``se_mais_velho_que_dias`` não
        pede o que a base já tem desde então (a maior economia na atualização mensal).
        Leitor (D-71): até 500, prioridade até 5, para uma carteira (etiqueta de visão) sua.

        Atalhos (D-111): ``numeros`` ou ``parciais`` com ``pecas``; ``falta`` (D-116); ``simular``
        só conta. ``velhas``: as fichas mais importantes com captura velha (D-292). ``filtro``: o
        mesmo de ``GET /v1/entidades``, como os que só têm o número de um tribunal (D-320)."""
        restam = 0
        carteira = await _carteira_do_leitor(corpo, ident) if ident.escopo is not None else None
        pecas = list(
            dict.fromkeys(
                p
                for nome in (corpo.pecas or ([corpo.peca] if corpo.peca else []))
                for p in compartilhar.ATALHOS.get(nome, (nome,))
            )
        )
        if corpo.parciais and not pecas:
            pecas = list(compartilhar.ATALHOS["dados"])
        if corpo.numeros and not pecas:
            raise ValueError("com numeros, diga as peças")
        por_numero = [PedidoIn(entidade=n, peca=p) for n in corpo.numeros for p in pecas]
        itens = []
        recusados = []
        for i in [*corpo.itens, *por_numero]:
            nome = normalizar_entidade(i.entidade)
            # Pedido de captura é de processo: CNJ com dígito certo (D-52). CPF, CNPJ e OAB
            # terão pedido de descoberta próprio, não se misturam com este.
            motivo = problema_cnj(nome) or (
                None if CNJ_FORMATADO.match(nome) else "não é um número CNJ"
            )
            if motivo:
                recusados.append({"entidade": i.entidade, "motivo": motivo})
                continue
            itens.append(
                pedidos.Novo(
                    nome,
                    i.peca,
                    i.alvo or "",
                    i.sistema,
                    corpo.prioridade if i.prioridade is None else i.prioridade,
                )
            )
        if corpo.falta:
            if pecas or corpo.parciais or itens or recusados or carteira is not None:
                raise ValueError("falta escolhe as peças sozinho: use só com etiqueta")
            async with servicos.db.leitura() as conn:
                achados = await faltas.pedidos_de(
                    conn, corpo.falta, Filtro(etiqueta=corpo.etiqueta)
                )
            itens = [
                pedidos.Novo(e, p, prioridade=corpo.prioridade)
                for e, p in achados
                if not problema_cnj(e)
            ]
        elif corpo.incompletas:
            if pecas or corpo.parciais or itens or recusados or carteira is not None:
                raise ValueError("incompletas já diz a peça e a fonte: use só com etiqueta")
            async with servicos.db.leitura() as conn:
                cortadas = await consultas.fontes_incompletas(
                    conn, corpo.incompletas, corpo.etiqueta, 5000
                )
            itens = [
                pedidos.Novo(i["numero"], p, "", corpo.incompletas, corpo.prioridade)
                for i in cortadas["itens"]
                for p in compartilhar.ATALHOS["dados"]
                if not problema_cnj(i["numero"])
            ]
        elif corpo.velhas:
            if pecas or corpo.parciais or corpo.inicial or itens or recusados or carteira:
                raise ValueError("velhas já diz as peças: use só com etiqueta")
            async with servicos.db.leitura() as conn:
                velhas, restam = await acompanhar.velhas(conn, corpo.velhas, corpo.etiqueta)
            itens = [
                pedidos.Novo(e, p, prioridade=corpo.prioridade)
                for e in velhas
                for p in compartilhar.ATALHOS["dados"]
            ]
        elif corpo.filtro:
            if corpo.etiqueta or corpo.parciais or corpo.inicial or itens or recusados or carteira:
                raise ValueError("filtro vai sozinho, com as peças: a etiqueta entra dentro dele")
            if not corpo.filtro.model_dump(exclude_defaults=True):
                raise ValueError("filtro vazio é a base inteira: diga ao menos um")
            pecas = pecas or list(compartilhar.ATALHOS["dados"])
            recorte = corpo.filtro.filtro()
            analises.conferir_tem(recorte.tem, servicos.biblioteca)
            async with servicos.db.leitura() as conn:
                alcancados, restam = await pedidos.sem_pedido(conn, recorte, pecas)
            itens = [
                pedidos.Novo(e, p, prioridade=corpo.prioridade)
                for e in alcancados
                for p in pecas
                if not problema_cnj(e)
            ]
        elif corpo.etiqueta or corpo.parciais or corpo.inicial:
            if corpo.inicial:
                if pecas or corpo.parciais or itens or recusados or carteira is not None:
                    raise ValueError("inicial já escolhe a peça: use só com etiqueta")
                pecas = ["peticao_inicial"]
            if not pecas:
                raise ValueError("com etiqueta, diga a peça")
            if corpo.parciais or corpo.inicial:
                recorte = Filtro(
                    apenas_parciais=corpo.parciais, inicial=corpo.inicial, etiqueta=corpo.etiqueta
                )
                alvos = recorte.aplicar(select(entidades.c.entidade))
            else:
                rotulo = conhecimento.normalizar_etiqueta(corpo.etiqueta or "")
                alvos = select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == rotulo)
            async with servicos.db.leitura() as conn:
                nomes = (await conn.execute(alvos)).scalars().all()
                itens += [
                    pedidos.Novo(e, peca, corpo.alvo or "", corpo.sistema, corpo.prioridade)
                    for e in nomes
                    if CNJ_FORMATADO.fullmatch(e) and not problema_cnj(e)
                    for peca in pecas
                ]
        if not itens:
            if recusados:
                raise ValueError(f"nenhum pedido válido: {recusados[0]['motivo']}")
            recorte_vazio = (corpo.parciais, corpo.falta, corpo.incompletas, corpo.inicial)
            if any(recorte_vazio) or corpo.velhas or corpo.filtro:
                nada = {"criados": 0, "ja_abertos": 0, "recentes": 0, "ids": [], "recusados": []}
                return nada | ({"restam": 0} if corpo.velhas or corpo.filtro else {})
            raise ValueError("nenhum pedido: informe itens ou uma etiqueta com processos")
        dia = 86_400
        async with servicos.db.escrita() as conn:
            if carteira is not None:
                await conhecimento.etiquetar(
                    conn, sorted({i.entidade for i in itens}), [carteira], ident.impressao
                )
            r = await pedidos.criar(
                conn,
                servicos.biblioteca,
                itens,
                ident.impressao,
                corpo.lote,
                corpo.validade_dias * dia if corpo.validade_dias else None,
                None
                if corpo.se_mais_velho_que_dias is None
                else corpo.se_mais_velho_que_dias * dia,
            )
            if ident.agente:
                await agentes_ia.gastar(conn, ident.agente, "solicitados", r["criados"])
            if corpo.simular:
                # Conta com a regra de verdade (repetidos, recentes, rota) e desfaz.
                await conn.rollback()
        r["recusados"] = recusados[:100]
        if corpo.velhas or corpo.filtro:
            r["restam"] = restam
        if corpo.simular:
            return {**{k: v for k, v in r.items() if k != "ids"}, "simulado": True}
        if r["criados"]:
            servicos.sinal_pedidos.avisar()
        await auditar(
            servicos, ident, "pedir", corpo.lote, {k: v for k, v in r.items() if k != "ids"}
        )
        return r

    @app.post("/v1/pedidos:reservar", tags=["pedidos"])
    async def reservar_pedidos(corpo: ReservaIn, ident: Identidade = robo) -> dict[str, Any]:
        """O worker logado num sistema pega um bloco. Atender = enviar a captura pelo
        ``POST /v1/brutos`` (o pedido fecha sozinho); não deu = ``/responder``. Com ``espera``,
        a chamada aguarda até esse tempo por pedido novo em vez de o robô consultar em laço."""
        prazo = time.monotonic() + min(corpo.espera, ESPERA_MAXIMA)
        while True:
            evento = servicos.sinal_pedidos.atual()
            itens = await c.reservar(
                ident, corpo.sistema, corpo.n, corpo.worker, corpo.pecas, corpo.tribunais
            )
            restante = prazo - time.monotonic()
            if itens or restante <= 0:
                async with servicos.db.leitura() as conn:
                    parou = await pausas.atuais(conn)
                pausa = next((p for p in parou if p["sistema"] == corpo.sistema), None)
                return {
                    "pedidos": itens,
                    "reserva_seconds": pedidos.RESERVA_SEGUNDOS,
                    **({"pausa": pausa} if pausa else {}),
                }
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(evento.wait(), restante)

    @app.post("/v1/pedidos/{pedido_id}/responder", tags=["pedidos"])
    async def responder_pedido(
        pedido_id: int, corpo: RespostaIn, ident: Identidade = robo
    ) -> dict[str, Any]:
        """Não deu para atender: ``nao_encontrado`` (passa ao próximo sistema), ``sem_acesso``
        (segredo, sigilo), ``inexistente`` (a peça não existe), ``erro`` (tenta de novo),
        ``fora_do_ar`` (a fonte para e volta mais tarde), ``login_vencido`` (a fonte para até alguém
        renovar) ou ``devolvido`` (volta para a fila sem gastar tentativa)."""
        async with servicos.db.escrita() as conn:
            try:
                r = await pedidos.responder(
                    conn,
                    servicos.biblioteca,
                    pedido_id,
                    corpo.resultado,
                    corpo.sistema,
                    corpo.motivo,
                    ident.quem,
                    so_de=ident.quem if ident.agente else None,
                )
            except LookupError as exc:
                raise NaoEncontrado(str(exc)) from exc
        if r["estado"] == pedidos.ABERTO:
            servicos.sinal_pedidos.avisar()
        return r

    @app.post("/v1/pedidos:cancelar", tags=["pedidos"])
    async def cancelar_pedidos(corpo: CancelamentoIn, ident: Identidade = ia) -> dict[str, int]:
        async with servicos.db.escrita() as conn:
            n = await pedidos.cancelar(conn, corpo.ids, corpo.lote)
        await auditar(servicos, ident, "cancelar_pedidos", corpo.lote, {"cancelados": n})
        return {"cancelados": n}

    @app.get("/v1/pedidos/resumo", tags=["pedidos"])
    async def resumo_pedidos(
        dias: float = Query(7, gt=0, le=90), _: Identidade = navegador
    ) -> dict[str, Any]:
        """Saúde da fila: por estado, filas por sistema e tempo até atender."""
        async with servicos.db.escrita() as conn:  # varre reservas vencidas antes de contar
            await pedidos.varrer(conn, time.time())
        async with servicos.db.leitura() as conn:
            return await pedidos.resumo(conn, dias * 86_400)

    @app.get("/v1/pedidos", tags=["pedidos"])
    async def listar_pedidos(
        estado: str | None = Query(None, description="um ou mais, separados por vírgula"),
        sistema: str | None = Query(None, description="'-' para os sem sistema (fila aberta)"),
        entidade: str | None = None,
        peca: str | None = None,
        lote: str | None = None,
        depois_de: int = Query(0, ge=0),
        limite: int = Query(100, ge=1, le=1000),
        _: Identidade = navegador,
    ) -> dict[str, Any]:
        if estado and (ruins := set(estado.split(",")) - set(pedidos.ESTADOS)):
            raise ValueError(f"estado desconhecido: {', '.join(sorted(ruins))}")
        async with servicos.db.leitura() as conn:
            return await pedidos.listar(
                conn,
                estado,
                sistema,
                normalizar_entidade(entidade) if entidade else None,
                peca,
                lote,
                depois_de,
                limite,
            )
