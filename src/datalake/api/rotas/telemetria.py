"""Telemetria, eficiência e sinais (D-41, D-42)."""

from __future__ import annotations

import json
import time
from datetime import date
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute

from ... import sinais, telemetria, uso
from ...agentes_ia import FISCALIZAR
from ...chaves import normalizar_entidade
from ...pausas import hoje
from .. import agentes
from ..auth import Autenticador, Identidade, bearer, exigir
from ..declaracao import CURADORIA, FERRAMENTAS, NA_TELA, faz, nao_sai
from ..entradas import (
    SINAIS_CLIENTE_POR_DIA,
    SINAL_CONTEXTO_MAX,
    AndamentoSinalIn,
    Categoria,
    Continuar,
    FerramentasIn,
    ResolucaoSinalIn,
    SinalIn,
)
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    medidor = c.medidor
    cache_telemetria = c.cache_telemetria
    leitura_operacional = c.leitura_operacional
    operacao = c.operacao
    ia = c.ia
    curador = c.curador

    async def _publico_ou_ia(request: Request, _credencial: object = bearer) -> None:
        if not settings.telemetria_publica:
            await exigir("ia", "supervisor")(request)

    def _cabecalhos_telemetria() -> dict[str, str]:
        if settings.telemetria_publica:
            return {"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=30"}
        return {"Cache-Control": "private, no-store", "Vary": "Authorization"}

    @app.get("/v1/telemetria", tags=["telemetria"], dependencies=[Depends(_publico_ou_ia)])
    async def ver_telemetria(
        falhar: bool = Query(False, description="503 quando o estado for crítico (monitor)"),
    ) -> JSONResponse:
        """Retrato agregado e público do serviço com a lista de melhorias sugeridas.

        Sem conteúdo de processo: contagens, tempos, nomes de fonte/tipo/script e motivos.
        Para alertas, aponte um monitor (Uptime Kuma, n8n) para ``?falhar=true``.
        """
        retrato = await c.retrato()
        status = 503 if falhar and retrato["estado"] == "critico" else 200
        return JSONResponse(retrato, status_code=status, headers=_cabecalhos_telemetria())

    @app.get("/v1/telemetria/consumo", tags=["telemetria"])
    async def ver_consumo(
        dias: int = Query(uso.JANELA_DIAS, ge=1, le=365), _: Identidade = ia
    ) -> dict[str, Any]:
        """Uso por token (impressão, nunca o token), IPs e tokens inválidos (D-55).

        ``uso``: o que cada acesso chamou nos últimos ``dias``, na API e no MCP, e o que ninguém
        chamou (D-241). ``clientes``: o ritmo de cada um desde a subida do serviço, com o que foi
        atrasado e o que ele repete à toa (D-299). Fora da telemetria
        pública: identifica clientes e endereços.
        """
        autenticador: Autenticador = app.state.autenticador
        fora = servicos.fora_do_mcp.nomes
        ferramentas = {f.nome: f.rotas for f in FERRAMENTAS.values() if f.nome not in fora}
        rotas = {
            f"{m} {r.path}": r.name
            for r in app.routes
            # Rota pública atende sem token: não há como saber quem chamou.
            if isinstance(r, APIRoute) and r.name in c.indice_perfis
            for m in r.methods or ()
        }
        async with servicos.db.leitura() as conn:
            usado = await uso.resumo(conn, app.state.uso, dias, ferramentas, rotas)
        travados = {t["cliente"] for t in servicos.travas.travados()}
        clientes = [
            {**x, "situacao": "travado"} if x["conta"] in travados else x
            for x in servicos.ritmo.listar()
        ]
        return {
            "uso": usado,
            "clientes": clientes,
            **medidor.consumo_detalhado(),
            "limite_por_minuto": settings.limite_por_minuto,
            "arquivo_tokens": {
                "configurado": settings.tokens_arquivo is not None,
                "erro": autenticador.erro_arquivo,
            },
        }

    pesos: dict[str, int] = {}  # tokens que cada ferramenta ocupa em toda conversa

    async def _ferramentas(dias: int) -> dict[str, Any]:
        if not pesos:
            for f in await app.state.mcp.list_tools():
                corpo = f.model_dump(mode="json", by_alias=True, exclude_none=True)
                pesos[f.name] = len(json.dumps(corpo, ensure_ascii=False)) // 4
        async with servicos.db.leitura() as conn:
            desde, usadas = await uso.das_ferramentas(conn, app.state.uso, dias)
        fora = servicos.fora_do_mcp.linhas
        itens = [
            {
                "nome": f.nome,
                "faz": faz(f.nome),
                "na_tela": NA_TELA.get(f.nome),
                "peso": pesos[f.nome],
                "chamadas": usadas.get(f.nome, {}).get("n", 0),
                "acessos": usadas.get(f.nome, {}).get("acessos", 0),
                "ultimo_dia": usadas.get(f.nome, {}).get("ultimo_dia"),
                "fixa": nao_sai(f.nome),
                "fora": fora.get(f.nome),
            }
            for f in FERRAMENTAS.values()
        ]
        contados = (date.fromisoformat(hoje()) - date.fromisoformat(desde)).days + 1
        lista = [i for i in itens if i["nome"] not in fora]
        return {
            "dias": dias,
            "contando_desde": desde,
            "dias_contados": contados,
            "peso_da_lista": sum(
                i["peso"] for i in lista if CURADORIA in FERRAMENTAS[i["nome"]].perfis
            ),
            "itens": sorted(itens, key=lambda i: (i["chamadas"], -i["peso"], i["nome"])),
        }

    @app.get("/v1/ferramentas", tags=["telemetria"])
    async def listar_ferramentas(
        dias: int = Query(90, ge=1, le=365), _: Identidade = ia
    ) -> dict[str, Any]:
        """As ferramentas do MCP, da menos usada para a mais usada (D-351). ``peso``: quantos tokens
        ocupa em toda conversa de quem a recebe. ``fixa``: faz parte da rotina e não sai. ``fora``:
        quem a tirou, e quando. ``na_tela``: onde a pessoa faz o mesmo."""
        return await _ferramentas(dias)

    @app.put("/v1/ferramentas", tags=["telemetria"])
    async def decidir_ferramentas(
        corpo: FerramentasIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Tira ferramentas do MCP desta instalação, ou as devolve. A rota da API e a tela
        continuam. Vale na hora para a chamada, e em até cinco minutos para a lista de quem já está
        conectado."""
        if ruins := sorted(set(corpo.ferramentas) - FERRAMENTAS.keys()):
            raise HTTPException(422, f"ferramenta que não existe: {', '.join(ruins)[:300]}")
        if corpo.acao == "tirar" and (fixas := [n for n in corpo.ferramentas if nao_sai(n)]):
            raise HTTPException(409, f"faz parte da rotina e não sai do MCP: {', '.join(fixas)}")
        mudou = await servicos.fora_do_mcp.decidir(
            corpo.ferramentas, corpo.acao, ident.quem, ident.rotulo
        )
        return {"mudou": mudou, **await _ferramentas(90)}

    @app.get("/v1/eficiencia", tags=["telemetria"], dependencies=[Depends(_publico_ou_ia)])
    async def ver_eficiencia() -> JSONResponse:
        """O serviço está sendo eficiente? Um semáforo (``situacao``), uma ``frase`` e seis sinais
        com a meta de cada um: resposta da API, autonomia, prontidão, aproveitamento das capturas,
        pedidos atendidos e fichas em dia (D-113)."""
        retrato = await c.retrato()
        corpo = {"quando": retrato["servico"]["agora"], **retrato["eficiencia"]}
        return JSONResponse(corpo, headers=_cabecalhos_telemetria())

    @app.get("/v1/telemetria.md", tags=["telemetria"], dependencies=[Depends(_publico_ou_ia)])
    async def ver_telemetria_md(
        resumida: bool = Query(False, description="só a eficiência e o que é urgente"),
    ) -> PlainTextResponse:
        """O mesmo retrato em Markdown curto: o formato para um agente ler de uma vez."""
        retrato = await c.retrato()
        texto = agentes.resumo_eficiencia(retrato) if resumida else telemetria.markdown(retrato)
        return PlainTextResponse(
            texto, media_type="text/markdown; charset=utf-8", headers=_cabecalhos_telemetria()
        )

    @app.post("/v1/sinais", status_code=201, tags=["telemetria"])
    async def registrar_sinal(
        corpo: SinalIn, ident: Identidade = Depends(exigir("robo", "leitor", "ia"))
    ) -> dict[str, Any]:
        """Algo errado, faltando ou incomum: entra na lista de problemas. Da equipe, o mesmo
        problema de novo, com as mesmas palavras, soma no que já está aberto (D-216)."""
        entidade = normalizar_entidade(corpo.entidade) if corpo.entidade else None
        contado = ident.compartilhado or ident.agente is not None
        if contado and len(json.dumps(corpo.contexto)) > SINAL_CONTEXTO_MAX:
            raise HTTPException(413, "contexto grande demais: descreva em texto")
        parecidos: list[dict[str, Any]] = []
        async with servicos.db.escrita() as conn:
            da_equipe = ident.papel in sinais.EQUIPE
            ja = (
                await sinais.igual_aberto(conn, corpo.categoria, corpo.texto, entidade)
                if da_equipe
                else None
            )
            if ja is not None:
                await sinais.registrar_evento(
                    conn, ja, ident.impressao, sinais.REPETIDO, dono=ident.dono_sinais
                )
                return {"id": ja, "estado": sinais.ABERTO, "repetido": True}
            if contado and (
                await sinais.recentes(conn, ident.impressao, time.time() - 86_400)
                >= SINAIS_CLIENTE_POR_DIA
            ):
                raise HTTPException(429, "limite diário de avisos atingido: tente amanhã")
            contexto = corpo.contexto
            if ident.agente and ident.pode(FISCALIZAR):  # como se mede o que ele acha (D-327)
                contexto = {**(contexto or {}), "fiscal": ident.agente.nome}
            sinal_id = await sinais.registrar(
                conn,
                corpo.categoria,
                corpo.texto,
                ident.impressao,
                ident.papel,
                entidade=entidade,
                chave=corpo.chave,
                contexto=contexto,
            )
            await sinais.registrar_evento(
                conn,
                sinal_id,
                ident.impressao,
                sinais.ABERTO,
                responsavel=ident.agente.quem if ident.agente else None,
                dono=ident.dono_sinais,
            )
            if entidade and da_equipe and ident.ve_problemas:
                parecidos = await sinais.abertos_de(conn, entidade, sinal_id)
        cache_telemetria.clear()
        saida: dict[str, Any] = {"id": sinal_id, "estado": sinais.ABERTO}
        return saida | ({"mesmo_processo": parecidos} if parecidos else {})

    @app.get("/v1/sinais", tags=["telemetria"])
    async def listar_sinais(
        estado: Literal["aberto", "resolvido"] | None = "aberto",
        limite: int = Query(100, ge=1, le=1000),
        categoria: Categoria | None = None,
        entidade: str | None = Query(None, max_length=200, description="os de um processo"),
        depois_de: Continuar = 0,
        curto: bool = Query(False, description="só o começo de cada texto, sem o contexto"),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        """A lista de problemas, do mais novo para o mais antigo, em páginas. O texto inteiro e o
        que já foi feito em cada um: ``GET /v1/sinais/{id}``."""
        async with servicos.db.leitura() as conn:
            return await sinais.listar(
                conn,
                estado,
                limite,
                categoria=categoria,
                entidade=normalizar_entidade(entidade) if entidade else None,
                antes_de=depois_de,
                curto=curto,
            )

    @app.get("/v1/sinais/{sinal_id}")
    async def historico_sinal(
        sinal_id: int, ident: Identidade = leitura_operacional("ia", "leitor", "robo")
    ) -> dict[str, Any]:
        """Quem avisou vê o andamento do que é dele; a equipe, o problema inteiro."""
        de_agente = ident.agente is not None and not ident.ve_problemas
        so_o_seu = ident.papel in ("leitor", "robo") or de_agente
        async with servicos.db.leitura() as conn:
            if so_o_seu:
                return await sinais.acompanhar(conn, sinal_id, ident.dono_sinais)
            return await sinais.detalhe(conn, sinal_id)

    @app.post("/v1/sinais/{sinal_id}/andamentos")
    async def andamento_sinal(
        sinal_id: int, corpo: AndamentoSinalIn, ident: Identidade = ia
    ) -> dict[str, str]:
        async with servicos.db.escrita() as conn:
            await sinais.atualizar(conn, sinal_id, ident.impressao, **corpo.model_dump())
        cache_telemetria.clear()
        return {"estado": sinais.ABERTO, "fase": corpo.fase}

    @app.post("/v1/sinais/{sinal_id}/resolver", tags=["telemetria"])
    async def resolver_sinal(
        sinal_id: int, corpo: ResolucaoSinalIn, ident: Identidade = ia
    ) -> dict[str, str]:
        async with servicos.db.escrita() as conn:
            await sinais.resolver(conn, sinal_id, corpo.resolucao)
            await sinais.registrar_evento(
                conn,
                sinal_id,
                ident.impressao,
                sinais.RESOLVIDO if corpo.procede else sinais.NAO_PROCEDE,
                corpo.resolucao,
                corpo.resposta_cliente,
            )
        await auditar(servicos, ident, "resolver_sinal", f"sinal:{sinal_id}")
        cache_telemetria.clear()
        return {"estado": sinais.RESOLVIDO}
