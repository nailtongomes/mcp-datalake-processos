"""Webhook por cliente (D-212): avisa o sistema dele que algo mudou, sem ele perguntar.

O Datalake só entrega ao **mensageiro**, serviço à parte que guarda, assina, entrega e repete. Aqui
não há fila nova: a trilha de eventos (D-66) já é uma, e cada cliente tem nela um ``cursor``, o
último evento avisado. O cursor só anda depois que o mensageiro confirma. Se algo cai no meio, o
aviso pode sair de novo, mas não se perde.

O aviso é leve: diz qual processo mudou, em que assunto e de que fontes. O conteúdo o cliente lê
na API, com o acesso dele: endereço errado ou aviso vazado não expõe parte, documento nem texto.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import conhecimento, eventos
from .agentes_ia import LimiteDoDia
from .config import Settings
from .db import Database, inserir
from .schema import compartilhamentos, entidades, webhooks
from .schema import eventos as trilha

log = logging.getLogger(__name__)

A_CADA = 20  # segundos entre uma volta e outra
# As fontes de um processo chegam uma depois da outra: espera um minuto sem novidade para juntar
# tudo num aviso só, mas nunca segura mais que cinco.
SEM_NOVIDADE, NO_MAXIMO = 60, 300
EVENTOS_POR_VEZ = 5_000
PROCESSOS_POR_CHAMADA = 500  # cabe nos 2 MB do mensageiro mesmo com um endereço comprido em cada
POR_AVISO, POR_AVISO_MAXIMO = 50, 200
UMA_HORA = 3_600
ENTRE_TESTES = 10  # o destino é de terceiro: ninguém usa o teste para bater nele
AVISAR_O_DONO = 900  # mensageiro fora por mais que isso vira item em Hoje
RECUSAS = (400, 401, 403, 404, 413, 422)  # repetir logo não resolve
_DE_PESSOA = {"contato_novo", "varredura"}  # não são de um processo
TIPOS = [t for t in eventos.TIPOS if t not in _DE_PESSOA]
# Chave no mensageiro: letra, número, ponto, traço e sublinhado; o resto vira sublinhado e resumo.
_FORA_DA_CHAVE = re.compile(r"[^A-Za-z0-9._-]")

w = webhooks.c


class Fora(Exception):
    """O mensageiro não aceitou a chamada. ``espera``: segundos até valer a pena repetir."""

    def __init__(self, motivo: str, espera: float | None = None) -> None:
        super().__init__(motivo)
        self.espera = espera


class TokenRecusado(Fora):
    """Insistir com token errado bane o nosso endereço no mensageiro."""


def problema_da_url(url: str) -> str | None:
    """Por que este endereço não serve. Rede interna quem confere é o mensageiro, no envio."""
    try:
        p = urlsplit(url)
        _ = p.port
    except ValueError:
        return "endereço inválido"
    if p.scheme != "https" or not p.hostname:
        return "use um endereço completo com https://"
    if re.search(r"[\s\x00-\x1f\x7f\\]", url) or p.fragment:
        return "tire espaços e o que vem depois de #"
    if p.username or p.password:
        return "não ponha usuário nem senha no endereço: use a assinatura para conferir a origem"
    return None


def problema_do_mensageiro(s: Settings) -> str | None:
    """O que impede a entrega, lendo só a configuração."""
    if not s.mensageiro_url and s.mensageiro_token is None:
        return None
    if not s.mensageiro_url:
        return "falta DATALAKE_MENSAGEIRO_URL"
    if s.mensageiro_token is None or not s.mensageiro_token.get_secret_value():
        return "falta DATALAKE_MENSAGEIRO_TOKEN"
    p = urlsplit(s.mensageiro_url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return "DATALAKE_MENSAGEIRO_URL precisa ser https://endereco"
    if p.scheme == "http" and not _interno(p.hostname):
        return "DATALAKE_MENSAGEIRO_URL precisa de https: em http o token viaja aberto"
    return None


def _interno(host: str) -> bool:
    """Nome de contêiner (``mensageiro``) ou endereço da rede de dentro."""
    if "." not in host and ":" not in host:
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def ligado(s: Settings) -> bool:
    return bool(s.mensageiro_url) and problema_do_mensageiro(s) is None


# --- Cadastro ---------------------------------------------------------------------------------


def novo_segredo() -> str:
    """No formato Standard Webhooks, que tem biblioteca pronta em quase toda linguagem."""
    return "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()


async def _ultimo_evento(conn: AsyncConnection) -> int:
    return await conn.scalar(select(func.max(trilha.c.id))) or 0


async def definir(
    conn: AsyncConnection,
    cliente: str,
    *,
    url: str | None,
    por_aviso: int | None,
    pausado: bool | None,
    trocar_segredo: bool,
    autor: str,
) -> tuple[Any, str | None]:
    """Cria ou muda. Devolve a linha e o segredo, este só quando acabou de nascer. O novo começa
    de agora, e o que sai da pausa também: nenhum dos dois recebe o que já passou."""
    agora = time.time()
    antes = await ler(conn, cliente)
    valores: dict[str, Any] = {"autor": autor, "erro": None, "tenta_em": None}
    if url is not None:
        valores["url"] = url
    if por_aviso is not None:
        valores["por_aviso"] = por_aviso
    segredo = novo_segredo() if antes is None or trocar_segredo else None
    if segredo:
        valores["segredo"] = segredo
    if pausado is not None:
        valores["pausado_em"] = agora if pausado else None
    if antes is None:
        if url is None:
            raise ValueError("informe a url que vai receber os avisos")
        valores = {"por_aviso": POR_AVISO, "criado_em": agora, **valores}
    if antes is None or (pausado is False and antes.pausado_em is not None):
        valores["cursor"] = await _ultimo_evento(conn)
    if antes is None:
        await conn.execute(inserir(conn, webhooks).values(cliente=cliente, **valores))
    else:
        await conn.execute(update(webhooks).where(w.cliente == cliente).values(**valores))
    return await ler(conn, cliente), segredo


async def ler(conn: AsyncConnection, cliente: str) -> Any:
    return (await conn.execute(select(webhooks).where(w.cliente == cliente))).first()


async def remover(conn: AsyncConnection, cliente: str) -> bool:
    return bool((await conn.execute(delete(webhooks).where(w.cliente == cliente))).rowcount)


async def com_acesso(conn: AsyncConnection, fixos: set[str]) -> set[str]:
    """Clientes com alguma credencial valendo. Acesso revogado ou vencido: os avisos param."""
    t = compartilhamentos.c
    q = select(t.cliente).where(t.revogado == 0, t.expira > time.time()).distinct()
    return fixos | set((await conn.execute(q)).scalars())


# --- O que dizer ------------------------------------------------------------------------------


def _hora(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


async def novidades(
    conn: AsyncConnection, cliente: str, cursor: int, agora: float
) -> dict[str, Any]:
    """O que o cliente ainda não sabe, um item por processo e um por pedido dele que terminou.
    ``cursor`` é até onde se leu; igual ao de entrada, ainda não é hora de avisar."""
    ev = trilha.c
    carteira = await conhecimento.carteira_de(conn, cliente)
    # O teto vem antes da leitura: o que entrar no meio fica para a próxima volta.
    teto = await _ultimo_evento(conn)
    # Base parada até a limpeza levar a trilha toda: os números recomeçam, e o cursor desce junto.
    vazio = {"cursor": teto, "processos": [], "pedidos": [], "primeiro": None}
    if teto <= cursor:
        return vazio
    q = eventos.recorte(
        select(ev.id, ev.quando, ev.tipo, ev.entidade, ev.detalhes),
        cliente=carteira,
        tipos=TIPOS,
    ).where(ev.id > cursor, ev.id <= teto, ev.silencioso.is_(None), ev.entidade.is_not(None))
    linhas = (await conn.execute(q.order_by(ev.id).limit(EVENTOS_POR_VEZ))).all()
    if not linhas:
        return vazio
    cheia = len(linhas) == EVENTOS_POR_VEZ
    if (
        not cheia
        and linhas[-1].quando > agora - SEM_NOVIDADE
        and linhas[0].quando > agora - NO_MAXIMO
    ):
        return {**vazio, "cursor": cursor}
    pedidos: list[dict[str, Any]] = []
    assuntos: dict[str, set[str]] = {}
    quando: dict[str, float] = {}
    for x in linhas:
        if x.tipo == "pedido_concluido":
            pedidos.append({"processo": x.entidade, **(x.detalhes or {})})
            continue
        grupo = eventos.assunto({"tipo": x.tipo, "detalhes": x.detalhes})
        assuntos.setdefault(x.entidade, set()).add(grupo)
        quando[x.entidade] = x.quando
    nomes = list(assuntos)
    fichas: dict[str, Any] = {}
    e = entidades.c
    for i in range(0, len(nomes), 500):
        for r in await conn.execute(
            select(e.entidade, e.consolidado_sha, e.fontes).where(
                e.entidade.in_(nomes[i : i + 500])
            )
        ):
            fichas[r.entidade] = r
    processos = [
        {
            "processo": n,
            # Sem versão: a ficha saiu da base.
            "versao": fichas[n].consolidado_sha if n in fichas else None,
            "mudou_em": _hora(quando[n]),
            # Processo novo já traz os dados: dizer os dois não ajuda ninguém.
            "assuntos": [
                g
                for g in eventos.GRUPOS
                if g in assuntos[n] and not (g == "dados" and "processos_novos" in assuntos[n])
            ],
            "fontes": sorted(fichas[n].fontes or []) if n in fichas else [],
        }
        for n in nomes
    ]
    return {
        "cursor": linhas[-1].id if cheia else teto,
        "processos": processos,
        "pedidos": pedidos,
        "primeiro": linhas[0].id,
    }


def _na_chave(texto: str) -> str:
    limpo = _FORA_DA_CHAVE.sub("_", texto)
    if limpo == texto and len(texto) <= 100:
        return texto
    return f"{limpo[:80]}_{hashlib.sha256(texto.encode()).hexdigest()[:10]}"


def montar(linha: Any, novo: dict[str, Any], agora: float) -> list[dict[str, Any]]:
    """Os itens para o mensageiro. Com um processo por aviso, a chave é o processo: se ele mudar de
    novo antes da entrega, só o estado mais novo chega. Lote e pedido têm chave própria, porque um
    não substitui o outro."""
    dono = _na_chave(linha.cliente)
    tudo = [("processos", p) for p in novo["processos"]] + [("pedidos", p) for p in novo["pedidos"]]
    itens = []
    for i in range(0, len(tudo), linha.por_aviso):
        parte = tudo[i : i + linha.por_aviso]
        if linha.por_aviso > 1:
            chave = f"lote:{novo['primeiro']}-{i}"
        elif parte[0][0] == "pedidos":
            chave = f"pedido:{parte[0][1].get('solicitacao')}"
        else:
            chave = _na_chave(parte[0][1]["processo"])
        itens.append(
            _item(
                linha,
                f"{dono}:{chave}",
                "processos.mudaram",
                {tipo: [x for t, x in parte if t == tipo] for tipo in ("processos", "pedidos")},
                agora,
            )
        )
    return itens


def _item(
    linha: Any, chave: str, evento: str, corpo: dict[str, Any], agora: float
) -> dict[str, Any]:
    return {
        "key": chave,
        "url": linha.url,
        "payload": {"evento": evento, **corpo},
        "user_id": linha.cliente,
        "event": evento,
        "secret": linha.segredo,
        # A hora do envio, e não o número do evento: continua crescendo se um backup voltar.
        "source_version": int(agora * 1000),
        "on_version_tie": "replace",
        "delivery": {"success_status_codes": [200, 201, 202, 204]},
    }


# --- Entrega ao mensageiro --------------------------------------------------------------------


class Despachante:
    """Uma volta por vez, num processo só (D-03). ``fixos``: os clientes do ``DATALAKE_TOKENS``."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        fixos: Callable[[], set[str]] = set,
        transporte: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db, self.settings, self.fixos = db, settings, fixos
        self._transporte = transporte
        self._http: httpx.AsyncClient | None = None
        self.falhas = 0
        self.fora_desde: float | None = None
        self.queda: Fora | None = None
        self._tenta_em = 0.0
        self._testes: dict[str, float] = {}

    @property
    def ligado(self) -> bool:
        return ligado(self.settings)

    def _cliente_http(self) -> httpx.AsyncClient:
        if self._http is None:
            s = self.settings
            assert s.mensageiro_token is not None
            self._http = httpx.AsyncClient(
                base_url=s.mensageiro_url.rstrip("/"),
                headers={
                    "Authorization": f"Bearer {s.mensageiro_token.get_secret_value()}",
                    "User-Agent": "datalake",
                },
                timeout=20,
                transport=self._transporte,
            )
        return self._http

    async def fechar(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _chamar(self, metodo: str, caminho: str, corpo: Any = None) -> Any:
        try:
            r = await self._cliente_http().request(metodo, caminho, json=corpo)
        except httpx.HTTPError as exc:
            raise Fora(f"o mensageiro não respondeu ({type(exc).__name__})") from exc
        if r.status_code == 200:
            with contextlib.suppress(json.JSONDecodeError):
                return r.json()
        if r.status_code in (401, 403):
            raise TokenRecusado(
                f"o mensageiro recusou o token ({r.status_code}): confira se ele é de publicador "
                "e está ativo",
                UMA_HORA,
            )
        espera = r.headers.get("retry-after", "")
        raise Fora(
            f"o mensageiro respondeu {r.status_code}",
            UMA_HORA
            if r.status_code in RECUSAS
            else min(int(espera), UMA_HORA)
            if espera.isdigit()
            else None,
        )

    async def _publicar(self, itens: list[dict[str, Any]], por_aviso: int) -> str | None:
        """O motivo, se algum aviso foi recusado. ``Fora`` quando o problema é do serviço todo."""
        passo = max(1, PROCESSOS_POR_CHAMADA // por_aviso)
        for i in range(0, len(itens), passo):
            r = await self._chamar("POST", "/v1/webhooks:batch", {"items": itens[i : i + passo]})
            for x in r.get("results", []):
                if x["status_code"] >= 500:
                    raise Fora(f"o mensageiro respondeu {x['status_code']}")
                if x["status_code"] >= 400:
                    return str(x.get("message") or x.get("error") or x["status_code"])[:300]
        return None

    def _caiu(self, exc: Fora, agora: float) -> None:
        self.falhas += 1
        self.fora_desde = self.fora_desde or agora
        self.queda = exc
        espera = exc.espera or min(60 * 2 ** min(self.falhas - 1, 6), UMA_HORA)
        self._tenta_em = agora + espera
        log.warning("webhook: %s; nova tentativa em %d s", exc, espera)

    async def volta(self, agora: float | None = None) -> int:
        """Avisa quem tem novidade. Devolve quantos avisos o mensageiro aceitou."""
        agora = time.time() if agora is None else agora
        if not self.ligado or agora < self._tenta_em:
            return 0
        async with self.db.leitura() as conn:
            linhas = (await conn.execute(select(webhooks).where(w.pausado_em.is_(None)))).all()
            valendo = await com_acesso(conn, self.fixos()) if linhas else set()
        aceitos = 0
        for linha in linhas:
            if linha.tenta_em is not None and linha.tenta_em > agora:
                continue
            try:
                aceitos += await self._avisar(linha, linha.cliente in valendo, agora)
            except Fora as exc:
                self._caiu(exc, agora)
                break
        else:
            self.falhas, self.fora_desde, self.queda = 0, None, None
        return aceitos

    async def _avisar(self, linha: Any, tem_acesso: bool, agora: float) -> int:
        cursor, aceitos = linha.cursor, 0
        while True:

            async def buscar(conn: AsyncConnection, ate: int = cursor) -> dict[str, Any]:
                if not tem_acesso:  # o que acontece sem acesso não é avisado nem depois
                    return {"cursor": await _ultimo_evento(conn), "processos": [], "pedidos": []}
                return await novidades(conn, linha.cliente, ate, agora)

            novo = await self.db.num_passo(buscar, fundo=True)
            if novo["cursor"] == cursor:
                return aceitos
            itens = montar(linha, novo, agora) if tem_acesso else []
            recusa = await self._publicar(itens, linha.por_aviso) if itens else None
            valores: dict[str, Any] = {"cursor": novo["cursor"]}
            if recusa:
                valores = {"erro": recusa, "tenta_em": agora + UMA_HORA}
                log.warning("webhook recusado pelo mensageiro: %s", recusa)
            elif itens:
                valores |= {"ultimo_em": agora, "erro": None, "tenta_em": None}
            async with self.db.escrita(fundo=True) as conn:
                # Se alguém mudou o cadastro no meio, vale o que ele gravou.
                mudou = await conn.execute(
                    update(webhooks)
                    .where(
                        w.cliente == linha.cliente,
                        w.cursor == cursor,
                        w.url == linha.url,
                        w.pausado_em.is_(None),
                    )
                    .values(**valores)
                )
            if recusa or not mudou.rowcount:
                return aceitos
            cursor, aceitos = novo["cursor"], aceitos + len(itens)

    async def avisar_dono(self, problema: dict[str, str], dia: int) -> None:
        """Um aviso por problema por dia (D-260). Quem não repete é o mensageiro, pela chave."""
        if isinstance(self.queda, TokenRecusado) and time.time() < self._tenta_em:
            raise self.queda
        fixo = problema["codigo"].startswith("ligado_")
        item = {
            "key": _na_chave(f"dono:{problema['codigo']}" + ("" if fixo else f":{dia}")),
            "url": self.settings.aviso_url,
            "payload": {"evento": "servico.aviso", **problema},
            "user_id": "datalake",
            "event": "servico.aviso",
            "source_version": 0 if fixo else dia,
            "on_version_tie": "reject",
            "delivery": {"success_status_codes": [200, 201, 202, 204]},
        }
        try:
            r = await self._chamar("POST", "/v1/webhooks:batch", {"items": [item]})
        except TokenRecusado as exc:
            self._caiu(exc, time.time())
            raise
        for x in r.get("results", []):
            if x["status_code"] >= 400 and x["status_code"] != 409:  # 409: o de hoje já saiu
                raise Fora(str(x.get("message") or x.get("error") or x["status_code"])[:300])

    async def testar(self, linha: Any, segundos: float = 10) -> dict[str, Any]:
        """Manda um aviso de teste e espera o desfecho no destino."""
        agora = time.time()
        if agora - self._testes.get(linha.cliente, 0) < ENTRE_TESTES:
            raise LimiteDoDia("um teste a cada 10 segundos: espere e tente de novo")
        if isinstance(self.queda, TokenRecusado) and agora < self._tenta_em:
            raise self.queda
        self._testes[linha.cliente] = agora
        try:
            return await self._testar(linha, agora, segundos)
        except TokenRecusado as exc:
            self._caiu(exc, agora)
            raise

    async def _testar(self, linha: Any, agora: float, segundos: float) -> dict[str, Any]:
        item = _item(
            linha,
            f"{_na_chave(linha.cliente)}:teste",
            "teste",
            {"enviado_em": _hora(agora), "processos": [], "pedidos": []},
            agora,
        )
        if recusa := await self._publicar([item], 1):
            return {"entregue": False, "motivo": f"o mensageiro recusou: {recusa}"}
        fim = time.monotonic() + segundos
        while True:
            await asyncio.sleep(0.5)
            r = await self._chamar("GET", f"/v1/webhooks/{quote(item['key'], safe='')}?attempts=1")
            if r.get("status") == "delivered":
                return {"entregue": True, "resposta": r.get("last_status_code")}
            if r.get("attempts") or r.get("status") != "pending":
                return {
                    "entregue": False,
                    "resposta": r.get("last_status_code"),
                    "motivo": r.get("last_error") or "o destino não confirmou",
                }
            if time.monotonic() > fim:
                return {
                    "entregue": False,
                    "motivo": "ainda na fila do mensageiro: veja o resultado no painel dele",
                }

    async def parados(self, conn: AsyncConnection) -> list[dict[str, Any]]:
        """O que o curador precisa olhar: o mensageiro fora ou um endereço recusado."""
        q = select(w.cliente, w.erro).where(w.erro.is_not(None), w.pausado_em.is_(None))
        itens = [{"cliente": r.cliente, "motivo": r.erro} for r in await conn.execute(q)]
        if self.fora_desde is not None and time.time() - self.fora_desde > AVISAR_O_DONO:
            itens.insert(0, {"cliente": "todos", "motivo": str(self.queda)})
        return itens

    async def laco(self, parar: asyncio.Event) -> None:
        while not parar.is_set():
            try:
                if n := await self.volta():
                    log.info("webhooks entregues ao mensageiro: %d", n)
            except Exception:
                log.exception("falha ao avisar os clientes")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(parar.wait(), A_CADA)
        await self.fechar()
