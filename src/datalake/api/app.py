"""API HTTP (FastAPI, rotas assíncronas): monta o serviço. As rotas ficam em ``rotas/``."""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import logging
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import insert
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import RequestResponseEndpoint

from .. import (
    __version__,
    alerta,
    backup,
    crescimento,
    esteira,
    pedidos,
    profundidade,
    remoto,
    sinais,
    telemetria,
    troca,
    trocas,
    uso,
)
from ..agentes_ia import ForaDoAcesso, LimiteDoDia
from ..auxiliar import AuxiliarFora
from ..biblioteca import BibliotecaInvalida
from ..chaves import normalizar_entidade
from ..config import DIA, Settings
from ..db import com_defeito, disco_cheio
from ..manutencao import descartar_corpos
from ..pipeline import Conflito, NaoEncontrado
from ..schema import auditoria
from ..servicos import Servicos
from . import (
    agentes,
    ajustes,
    capacidades,
    classificador,
    compartilhar,
    conectar,
    consumo,
    contrato,
    mensagens,
    oauth,
    obter,
    oficina,
    rotas,
    vigiar,
    webhook,
)
from . import tarefas as tarefas_dos_agentes
from . import textos as rotas_de_texto
from .auth import Autenticador
from .portal import router as portal_router
from .porteiro import Porteiro
from .rotas.apoio import Contexto, auditar, rota_de
from .servidor_mcp import RotaMcp, criar_servidor_mcp

log = logging.getLogger(__name__)
UMA_HORA = 3_600
TRAVADO = 120  # segundos sem o laço principal andar
RECOMECO = 60

_CABECALHOS_SEGURANCA = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


async def _auditar_sistema(servicos: Servicos, acao: str, detalhes: Any) -> None:
    async with servicos.db.escrita() as conn:
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(), quem="sistema", acao=acao, detalhes=detalhes
            )
        )


async def _anotar_lenta(servicos: Servicos, lenta: dict[str, Any]) -> None:
    try:
        async with servicos.db.escrita() as conn:
            texto = f"{lenta['rota']} passou de 1 segundo várias vezes"
            await sinais.do_sistema(conn, "lento", texto, {**lenta, "versao": __version__})
    except Exception:
        log.exception("falha ao anotar a consulta lenta")


async def _bater(parar: asyncio.Event) -> None:
    """Se o serviço travar, ele sai, e o Docker o sobe de novo (D-259). O relógio é do sistema, e
    não uma thread do Python: conta mesmo com uma expressão regular presa segurando o resto. Antes
    de sair, escreve no log onde cada thread estava."""
    try:
        while not parar.is_set():
            faulthandler.dump_traceback_later(TRAVADO, exit=True, file=sys.__stderr__ or sys.stderr)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(parar.wait(), TRAVADO / 12)
    finally:
        faulthandler.cancel_dump_traceback_later()


async def _manter(laco: Callable[[], Awaitable[None]], parar: asyncio.Event) -> None:
    """Laço de fundo que cai volta em um minuto: sem isto, ele parava até o próximo reinício."""
    while not parar.is_set():
        try:
            return await laco()
        except Exception:
            log.exception("um laço de fundo caiu e recomeça em %d s", RECOMECO)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), RECOMECO)


async def _laco_manutencao(servicos: Servicos, parar: asyncio.Event) -> None:
    while not parar.is_set():
        espera = DIA
        try:
            resultado = await descartar_corpos(servicos.db)
            log.info("retenção: %s", resultado)
            await crescimento.medir(servicos.db)
            await servicos.arquivar_parados()
            troca.apagar_vencidos(servicos.settings)
        except Exception:
            espera = UMA_HORA
            log.exception("falha na manutenção")
        recente = backup.ultimo(servicos.settings, pedidas=False)
        if (
            servicos.settings.backup_diario
            and servicos.settings.arquivo_banco is not None
            # Reinício não refaz o backup do dia (cópia de GBs a cada restart).
            and (recente is None or recente["idade_seconds"] > 20 * 3600)
        ):
            try:
                feito = await asyncio.to_thread(backup.fazer, servicos.settings)
                log.info("backup: %s", feito)
                servicos.db.auxiliar.erro_da_copia = feito["auxiliar"]["erro"]
                await _auditar_sistema(servicos, "backup", {"arquivo": feito["arquivo"]})
            except Exception as exc:
                espera = UMA_HORA
                servicos.db.estragada |= com_defeito(exc)
                log.exception("falha no backup: nova tentativa em uma hora")
        try:
            if fora := await asyncio.to_thread(remoto.rotina, servicos.settings):
                log.info("backup remoto: %s", fora)
                await _auditar_sistema(servicos, "backup_remoto", fora)
        except Exception as exc:
            espera = UMA_HORA  # rede ou chave: tenta de novo em uma hora
            log.error("falha no backup remoto: %s", exc)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), espera)


def create_app(
    settings: Settings, servicos: Servicos | None = None, tarefas: bool = True
) -> FastAPI:
    """``tarefas=False`` não sobe worker nem manutenção (testes chamam o pipeline direto)."""
    servicos = servicos or Servicos(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        info = await servicos.iniciar()
        log.info("biblioteca: %s", info)
        pilha = contextlib.AsyncExitStack()
        await pilha.enter_async_context(mcp.session_manager.run())
        parar = asyncio.Event()
        rodando: list[asyncio.Task[None]] = []
        if tarefas:
            lacos: list[Callable[[], Awaitable[None]]] = [
                lambda: _bater(parar),
                lambda: servicos.pipeline.rodar(parar),
                lambda: _laco_manutencao(servicos, parar),
                lambda: obter.laco(servicos, parar),
                lambda: trocas.laco(servicos, parar),
                lambda: esteira.laco(servicos, c.aprovar_segura, c.trava_publicacao, parar),
                lambda: contador.laco(servicos.db, parar),
                lambda: servicos.leituras.laco(servicos.db, parar),
                lambda: servicos.esperar.laco(servicos.db, parar, lambda: servicos.relendo),
            ]
            if servicos.webhooks.ligado:
                lacos.append(lambda: servicos.webhooks.laco(parar))
                if settings.aviso_url:
                    lacos.append(lambda: alerta.laco(servicos, c.retrato, parar))
            rodando += [asyncio.create_task(_manter(laco, parar)) for laco in lacos]
        try:
            yield
        finally:
            parar.set()
            for t in (*rodando, *anotando):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(t, 10)
            await pilha.aclose()
            await servicos.fechar()

    app = FastAPI(
        title="datalake",
        version=__version__,
        description="Entra bruto, sai limpo e confiável; cada falha vira um script melhor.",
        lifespan=lifespan,
    )
    app.include_router(portal_router)
    app.include_router(conectar.router)
    app.state.servicos = servicos
    app.state.settings = settings
    app.state.autenticador = Autenticador(settings, servicos.db)
    servicos.webhooks.fixos = app.state.autenticador.clientes_fixos
    medidor = telemetria.Medidor()
    app.state.medidor = medidor
    contador = uso.Contador()
    app.state.uso = contador
    c = Contexto(servicos, medidor)
    app.state.contexto = c
    anotando: set[asyncio.Task[None]] = set()

    # MCP (D-49): /mcp, com o token de leitor ou ia; cada ferramenta chama a rota da API.
    mcp = criar_servidor_mcp(app)
    app.state.mcp = mcp
    app.router.routes.append(
        RotaMcp(
            mcp.streamable_http_app(
                streamable_http_path="/mcp",
                json_response=True,
                stateless_http=True,
                # Proteção contra DNS rebinding é para servidor local sem senha; aqui toda
                # chamada exige Bearer (o navegador de um site hostil não tem o token).
                transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            ),
            app.state.autenticador,
            lambda ident: frozenset(
                capacidades.catalogo(ident, settings, c.indice_perfis, servicos.fora_do_mcp.nomes)[
                    "ferramentas"
                ]
            ),
            contador,
            lambda: servicos.fora_do_mcp.nomes,
        ),
    )

    @app.middleware("http")
    async def _medir(request: Request, call_next: RequestResponseEndpoint) -> Response:
        inicio = time.perf_counter()
        tamanho = request.headers.get("content-length", "")
        if tamanho.isdigit() and int(tamanho) > settings.max_requisicao_bytes:
            medidor.recusa(
                "(qualquer rota)", "requisição grande demais (413)"
            )  # sem o caminho: pode ter CNJ
            return JSONResponse(
                {"detail": f"requisição maior que {settings.max_requisicao_bytes} bytes"},
                status_code=413,
            )
        midia = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and (
            not midia or midia == "application/json" or midia.endswith("+json")
        ):
            corpo = await request.body()
            if len(corpo) > settings.max_requisicao_bytes:
                return JSONResponse({"detail": "requisição grande demais"}, status_code=413)
            profundo = (
                profundidade.excessiva(corpo)
                if len(corpo) <= 16384
                else await asyncio.to_thread(profundidade.excessiva, corpo)
            )
            if profundo:
                medidor.recusa("(json)", "profundidade excessiva")
                return JSONResponse({"detail": profundidade.MENSAGEM}, status_code=422)
        resposta = await call_next(request)
        # Cabeçalhos de segurança em tudo (D-77). O /ui usa CSP com nonce: o /docs
        # do FastAPI carrega o Swagger de CDN.
        for nome, valor in _CABECALHOS_SEGURANCA.items():
            resposta.headers.setdefault(nome, valor)
        if "authorization" in request.headers:
            resposta.headers.setdefault("Cache-Control", "private, no-store")
        if (dias := getattr(request.state, "token_dias", None)) is not None:
            resposta.headers["X-Datalake-Token-Dias"] = str(dias)  # vencendo (D-112)
        rota = request.scope.get("route")
        caminho = getattr(rota, "path", None) or "(sem rota)"
        ms = (time.perf_counter() - inicio) * 1000
        medidor.registrar(request.method, caminho, resposta.status_code, ms)
        ident = getattr(request.state, "ident", None)
        if ident is not None and uso.NO_MCP.get() is None:
            nome = f"{request.method} {caminho}"
            contador.contar(ident, uso.API, nome, resposta.status_code >= 400)
        leu = request.method == "GET" and resposta.status_code in (200, 304)
        if leu and caminho.startswith("/v1/entidades/{entidade"):
            servicos.leituras.abriu([normalizar_entidade(request.path_params["entidade"])])
        if ident is not None and ident.papel not in ("curador", "supervisor"):
            endereco = f"{request.url.path}?{request.url.query}"
            igual = resposta.headers.get("etag") or resposta.headers.get("content-length")
            servicos.ritmo.respondeu(
                ident.conta, f"{request.method} {caminho}", endereco, resposta.status_code, igual
            )
        if lenta := medidor.lenta(request.method, caminho, resposta.status_code, ms):
            # Depois da resposta: quem consultou não espera mais ainda por isto.
            tarefa = asyncio.create_task(_anotar_lenta(servicos, lenta))
            anotando.add(tarefa)
            tarefa.add_done_callback(anotando.discard)
        return resposta

    app.add_middleware(
        Porteiro,
        settings=settings,
        autenticador=app.state.autenticador,
        medidor=medidor,
        travas=servicos.travas,
        ritmo=servicos.ritmo,
    )

    @app.exception_handler(RequestValidationError)
    async def _validacao(request: Request, exc: RequestValidationError) -> Response:
        # Só local e tipo do erro: a mensagem do pydantic repete o valor recebido.
        erros = exc.errors()
        for erro in erros[:3]:
            local = ".".join(str(p) for p in erro.get("loc", ()) if p != "body")
            medidor.recusa(rota_de(request), f"{erro.get('type')} em {local or 'corpo'}")
        ditos = [{"type": e["type"], "loc": e["loc"], "msg": mensagens.frase(e)} for e in erros]
        return JSONResponse({"detail": ditos}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.detail not in ("Not Found", "Method Not Allowed"):  # estes são do roteador
            return await http_exception_handler(request, exc)
        rotas = ((r.path, r.methods or ()) for r in app.routes if isinstance(r, APIRoute))
        texto = mensagens.sem_rota(request.method, request.url.path, rotas)
        return JSONResponse({"detail": texto}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Conflito)
    async def _conflito(_: Request, exc: Conflito) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(NaoEncontrado)
    async def _nao_encontrado(_: Request, exc: NaoEncontrado) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(LimiteDoDia)
    async def _limite_do_dia(_: Request, exc: LimiteDoDia) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=429)

    @app.exception_handler(ForaDoAcesso)
    async def _fora_do_acesso(_: Request, exc: ForaDoAcesso) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(pedidos.EstadoInvalido)
    async def _estado(_: Request, exc: pedidos.EstadoInvalido) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(BibliotecaInvalida)
    async def _biblioteca(_: Request, exc: BibliotecaInvalida) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ValueError)
    async def _valor(request: Request, exc: ValueError) -> JSONResponse:
        medidor.recusa(rota_de(request), str(exc))
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(OverflowError)
    async def _fora_da_faixa(request: Request, exc: OverflowError) -> JSONResponse:
        # Número que não cabe no banco ou data fora do calendário (9999-12-31 mais um dia).
        medidor.recusa(rota_de(request), "número ou data fora da faixa")
        return JSONResponse(
            {"detail": "número ou data fora da faixa aceita: confira os valores enviados"},
            status_code=422,
        )

    @app.exception_handler(AuxiliarFora)
    async def _auxiliar(_: Request, exc: AuxiliarFora) -> JSONResponse:
        log.error("base auxiliar: %s", exc)
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(DBAPIError)
    async def _banco(request: Request, exc: DBAPIError) -> JSONResponse:
        if "user-defined function" in str(exc.orig) and (dito := servicos.db.auxiliar.defeito):
            return await _auxiliar(request, AuxiliarFora(dito))  # a ficha guardada, numa lista
        if com_defeito(exc):
            return JSONResponse(
                {
                    "detail": "a base do serviço está com defeito e precisa ser restaurada. Guarde "
                    "o que ia enviar e avise quem cuida do Datalake"
                },
                status_code=503,
            )
        if not disco_cheio(exc):
            raise exc
        medidor.recusa(rota_de(request), "sem espaço em disco (507)")
        log.error("sem espaço em disco: gravação recusada em %s", rota_de(request))
        return JSONResponse(
            {
                "detail": "o servidor está sem espaço em disco e não gravou nada deste pedido. As "
                "consultas continuam. Guarde o que ia enviar e tente de novo em alguns minutos"
            },
            status_code=507,
            headers={"Retry-After": "300"},
        )

    atender = compartilhar.registrar(app, servicos)
    c.obter = obter.registrar(app, servicos, atender, auditar)
    contrato.registrar(app)
    consumo.registrar(app, servicos)
    webhook.registrar(app, servicos, auditar)
    oficina.registrar(app, servicos, auditar)
    vigiar.registrar(app, servicos, auditar)
    oauth.registrar(app, servicos, auditar)
    agentes.registrar(app, servicos, c.retrato, c.fontes_piorando)
    c.pendentes = classificador.registrar(app, servicos, auditar)
    rotas_de_texto.registrar(app, servicos)
    ajustes.registrar(app, servicos, auditar, c.publicador)
    tarefas_dos_agentes.registrar(app, c)
    rotas.registrar(app, c)
    c.indice_perfis = capacidades.indexar(app)
    return app
