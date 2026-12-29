"""Quem entra, quanto pode e o que leva: a primeira e a última coisa de cada requisição.

Aqui ficam o limite de quem chega sem código (D-246), o ritmo e a vez de cada um (D-299), a conta do
que sai da base (D-247) e o prazo e o tamanho do corpo (D-196).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import time
from collections import Counter
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from .. import uso
from ..config import Settings
from ..ritmo import RECUSA, Ritmo, sem_acento
from ..telemetria import Medidor
from ..travas import NUMERO, Travado, Travas
from ..verificacao import interno
from .auth import (
    Autenticador,
    Identidade,
    PorMinuto,
    ate_virar,
    ip_de,
    pela_cloudflare,
    rede,
)
from .fila import CLIENTE, FUNDO, PAINEL, FilaDeTrabalho

Escopo = MutableMapping[str, Any]
Mensagem = MutableMapping[str, Any]
Receber = Callable[[], Awaitable[Mensagem]]
Enviar = Callable[[Mensagem], Awaitable[None]]
App = Callable[[Escopo, Receber, Enviar], Awaitable[None]]

SEM_CODIGO_BYTES = 64 * 1024  # o corpo do OAuth, a única porta que lê corpo de quem não entrou
MINIMO_POR_SEGUNDO = 1024  # depois da folga, abaixo disso a conexão está parada, não lenta
SEM_LIMITE = frozenset({"/health", "/ready"})  # monitor e smoke
# O que o cliente travado ainda alcança: saber quem é e por quê. No MCP, a ferramenta diz.
TRAVADO_ALCANCA = frozenset({"/mcp", "/v1/quem-sou", "/v1/capacidades"})
ESPERA_DA_VEZ = 30.0  # segundos na fila do próprio cliente
FILA_DO_CLIENTE = 100
ESCOAR = 2.0  # segundos jogando fora o corpo recusado
DE_DENTRO = 10  # quantas vezes o limite, quando o endereço é da rede interna: pode ser de todos


class Interrompida(Exception):
    def __init__(self, status: int, detalhe: str) -> None:
        super().__init__(detalhe)
        self.status, self.detalhe = status, detalhe


def _mesmo(a: str, b: str) -> bool:
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return a == b


async def _escoar(receive: Receber, teto: int) -> None:
    """Joga fora o corpo recusado, sem guardar. Fechar com ele a caminho apagaria a resposta, e
    quem chamou veria "conexão perdida" em vez do motivo."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(ESCOAR):
            while teto > 0:
                parte = await receive()
                teto -= len(parte.get("body") or b"")
                if parte["type"] != "http.request" or not parte.get("more_body"):
                    return


def _com_avisos(send: Enviar, avisos: list[str], espera: float) -> Enviar:
    """O motivo vai no cabeçalho: a resposta continua a mesma, e o programa não quebra."""
    novos = [(b"x-datalake-aviso", sem_acento(" | ".join(avisos)).encode())] if avisos else []
    if espera:
        novos.append((b"x-datalake-lento", f"{espera:.2f}".encode()))

    async def enviar(mensagem: Mensagem) -> None:
        if mensagem["type"] == "http.response.start":
            mensagem["headers"] = [*mensagem.get("headers", []), *novos]
        await send(mensagem)

    return enviar


class Porteiro:
    def __init__(
        self,
        app: App,
        settings: Settings,
        autenticador: Autenticador,
        medidor: Medidor,
        travas: Travas,
        ritmo: Ritmo,
    ) -> None:
        self.app, self.settings, self.autenticador = app, settings, autenticador
        self.medidor, self.travas, self.ritmo = medidor, travas, ritmo
        self.anonimos, self.trabalho = PorMinuto(), FilaDeTrabalho()
        self._filas: dict[str, asyncio.Semaphore] = {}
        self._esperando: Counter[str] = Counter()

    def _sem_codigo(self, scope: Escopo, ip: str) -> None:
        teto = self.settings.sem_codigo_por_minuto * (DE_DENTRO if interno(ip) else 1)
        if teto and scope["path"] not in SEM_LIMITE and self.anonimos.somar(rede(ip)) > teto:
            self.medidor.recusa("(sem código)", "acima do limite por endereço (429)")
            raise HTTPException(
                429,
                f"mais de {teto} chamadas por minuto sem código de acesso deste endereço; tente "
                "no próximo minuto, ou use um código",
                headers=ate_virar(),
            )

    def _contar(self, ident: Identidade, ip: str) -> float:
        """Quantos segundos esta chamada espera por ter passado do limite (D-299)."""
        self.medidor.consumo(ident, ip)
        if ident.papel == "curador":
            return 0.0
        espera = self.ritmo.chamou(ident.conta, ident.rotulo)
        if espera is not None:
            return espera
        self.medidor.barrado(ident)
        teto = RECUSA * self.settings.limite_por_minuto
        do_cliente = ident.escopo is not None
        de_quem = "deste cliente, somando todos os acessos dele" if do_cliente else "com este token"
        raise HTTPException(
            429,
            f"mais de {teto} chamadas por minuto {de_quem}; tente no próximo minuto",
            headers=ate_virar(),
        )

    def _grupo(self, scope: Escopo, ident: Identidade | None) -> int:
        """O painel primeiro, depois os clientes, e por último a equipe pelos programas dela e quem
        está na faixa lenta."""
        if ident is None:
            return CLIENTE
        if ident.papel in ("curador", "supervisor"):
            return FUNDO if scope["path"] == "/mcp" else PAINEL
        return FUNDO if ident.escopo is None or self.ritmo.lento(ident.conta) else CLIENTE

    async def _esperar_vez(self, ident: Identidade | None) -> asyncio.Semaphore | None:
        """Uma rajada do cliente espera na fila dele, e não na frente dos outros."""
        if ident is None or ident.papel == "curador" or not self.settings.chamadas_juntas:
            return None
        cliente = ident.conta
        if ident.escopo is None and not self.ritmo.lento(cliente):
            return None  # o robô da equipe espera pedido novo em várias conexões, sem trabalhar
        fila = self._filas.setdefault(cliente, asyncio.Semaphore(self.settings.chamadas_juntas))
        if self._esperando[cliente] < FILA_DO_CLIENTE:
            self._esperando[cliente] += 1
            try:
                async with asyncio.timeout(ESPERA_DA_VEZ):
                    await fila.acquire()
                return fila
            except TimeoutError:
                pass
            finally:
                self._esperando[cliente] -= 1
        self.medidor.barrado(ident)
        self.ritmo.nao_coube(cliente)
        raise HTTPException(
            429,
            f"mais de {self.settings.chamadas_juntas} chamadas deste cliente ao mesmo tempo, e a "
            "fila de espera encheu; espere uma terminar antes de mandar outra",
            headers={"Retry-After": "5"},
        )

    async def __call__(self, scope: Escopo, receive: Receber, send: Enviar) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        com_corpo = scope["method"] not in ("GET", "HEAD", "OPTIONS")
        ident = vez = None
        espera, ip, de_dentro = 0.0, ip_de(scope), uso.NO_MCP.get() is not None
        try:
            ident = await self.autenticador.da_chamada(scope)
            # A ferramenta do MCP já foi contada na chamada de fora, e já tem a vez.
            if not de_dentro:
                if visitante := pela_cloudflare(scope):
                    veio = str((scope.get("client") or ("?",))[0])
                    self.medidor.endereco(_mesmo(visitante, veio), veio)
                if ident is None:
                    self._sem_codigo(scope, ip)
                else:
                    espera = self._contar(ident, ip)
                    vez = await self._esperar_vez(ident)
            if (
                ident is not None
                and ident.escopo is not None
                and scope["path"] not in TRAVADO_ALCANCA
                and (travado := self.travas.mensagem(ident.cliente))
            ):
                raise HTTPException(403, travado)
        except HTTPException as exc:
            if vez:
                vez.release()
            if com_corpo and ident is not None:
                await _escoar(receive, self.settings.max_requisicao_bytes)
            # O corpo que ninguém leu ficaria na conexão e viraria a próxima requisição.
            fechar = {"Connection": "close"} if com_corpo else {}
            return await JSONResponse(
                {"detail": exc.detail},
                status_code=exc.status_code,
                headers={**(exc.headers or {}), **fechar},
            )(scope, receive, send)
        try:
            if de_dentro or scope["path"] in SEM_LIMITE:
                return await self._atender(scope, receive, send, ident, com_corpo)
            if ident is not None:
                avisos = self.ritmo.avisos(ident.conta)
                scope["datalake.avisos"] = avisos
                send = _com_avisos(send, avisos, espera) if avisos or espera else send
            if espera:  # guarda o lugar na fila do cliente: é isso que o deixa lento
                await asyncio.sleep(espera)
            quem = ident.conta if ident else rede(ip)
            async with self.trabalho.vez(self._grupo(scope, ident), quem):
                await self._atender(scope, receive, send, ident, com_corpo)
        finally:
            if vez:
                vez.release()

    async def _atender(
        self,
        scope: Escopo,
        receive: Receber,
        send: Enviar,
        ident: Identidade | None,
        com_corpo: bool,
    ) -> None:
        inicio, folga = time.monotonic(), self.settings.corpo_parado_seconds
        teto = self.settings.max_requisicao_bytes
        # Sem código, o corpo não é guardado: a rota responde 401 como se ele viesse vazio.
        ignorar = False
        if ident is None:
            teto = SEM_CODIGO_BYTES
            ignorar = com_corpo and not scope["path"].startswith("/oauth/")
            if ignorar:
                await _escoar(receive, self.settings.max_requisicao_bytes)
        # A visão geral alcança a base inteira: conta o que sai (D-247).
        conta = ident is not None and ident.geral and scope["path"] not in TRAVADO_ALCANCA
        de_quem = str(ident.cliente) if ident and conta else None
        recebido = 0
        acabou = comecou = False
        parou: Interrompida | None = None
        guardada: Mensagem | None = None

        def parar(status: int, detalhe: str) -> Interrompida:
            nonlocal parou
            parou = Interrompida(status, detalhe)
            return parou

        async def receber() -> Mensagem:
            nonlocal recebido, acabou
            if acabou or not com_corpo:
                return await receive()
            if ignorar:
                acabou = True
                return {"type": "http.request", "body": b"", "more_body": False}
            resta = folga + recebido / MINIMO_POR_SEGUNDO - (time.monotonic() - inicio)
            try:
                async with asyncio.timeout(max(0.001, min(folga, resta))):
                    parte = await receive()
            except TimeoutError as exc:
                raise parar(408, "o corpo da requisição não chegou inteiro a tempo") from exc
            recebido += len(parte.get("body") or b"")
            acabou = parte["type"] != "http.request" or not parte.get("more_body")
            if recebido > teto:
                raise parar(413, f"requisição maior que {teto} bytes")
            return parte

        async def enviar(mensagem: Mensagem) -> None:
            nonlocal comecou, guardada
            if mensagem["type"] == "http.response.start":
                if ignorar:
                    mensagem["headers"] = [*mensagem.get("headers", []), (b"connection", b"close")]
                if de_quem:  # espera o corpo: a resposta que passa do limite não chega a sair
                    guardada = mensagem
                    return
            elif de_quem:
                numeros = NUMERO.findall(mensagem.get("body") or b"")
                if await self.travas.leu(de_quem, numeros):
                    raise parar(403, self.travas.mensagem(de_quem) or "")
                if guardada:
                    inicial, guardada = guardada, None
                    comecou = True
                    await send(inicial)
            comecou = True
            await send(mensagem)

        try:
            await self.app(scope, receber, enviar)
        except ClientDisconnect:
            return  # quem mandava o corpo desistiu: não é erro do serviço
        except Exception as exc:
            if isinstance(exc, Travado):
                parar(403, str(exc))
            if parou is None or (comecou and parou.status != 403):
                raise
            if comecou:
                return  # download cortado no meio: a conexão fecha, e quem baixa vê que faltou
            await JSONResponse(
                {"detail": parou.detalhe},
                status_code=parou.status,
                headers={"Connection": "close"},
            )(scope, receive, send)
