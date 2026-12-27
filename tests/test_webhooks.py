"""Webhook por cliente, entregue pelo mensageiro (D-212 a D-215)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

from datalake import alerta, webhooks
from datalake.api.app import create_app
from datalake.config import Settings
from datalake.copia import _ambiente
from datalake.db import make_sync_engine
from datalake.servicos import Servicos
from datalake.verificacao import verificar_config

from .conftest import Cliente, cabecalho
from .test_consumo_cliente import emitir, visao
from .test_envios import _abrir, _desfazer, _mandar, _pagina
from .test_esteira import CNJ, HTML
from .test_mcp import OUTRO

ROTA = "/v1/webhook"
DESTINO = "https://erp.exemplo.com/datalake"
TOKEN = "app_publicador-de-teste-0123456789"


class Mensageiro:
    """O contrato do mensageiro 1.14 que o Datalake usa: lote, chave, versão e consulta."""

    def __init__(self) -> None:
        self.chaves: dict[str, dict[str, Any]] = {}
        self.chamadas: list[httpx.Request] = []
        self.responde: int | None = None  # o serviço todo fora
        self.recusa: dict[str, str] = {}  # url -> motivo
        self.entrega = {"status": "delivered", "attempts": 1, "last_status_code": 204}

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.chamadas.append(pedido)
        if self.responde == 0:
            raise httpx.ConnectError("sem rota", request=pedido)
        if self.responde:
            return httpx.Response(self.responde, json={"error": "x"})
        if pedido.headers["authorization"] != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized"})
        if pedido.method == "GET":
            return httpx.Response(200, json=self.entrega)
        assert pedido.url.path == "/v1/webhooks:batch"
        itens = json.loads(pedido.content)["items"]
        assert 1 <= len(itens) <= 1000 and len(pedido.content) < 2 * 1024 * 1024
        return httpx.Response(200, json={"results": [self._item(i) for i in itens]})

    def _item(self, i: dict[str, Any]) -> dict[str, Any]:
        assert re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", i["key"]), i["key"]
        assert i["event"].isascii() and isinstance(i["source_version"], int)
        if motivo := self.recusa.get(i["url"]):
            return {"status_code": 400, "error": "bad_request", "message": motivo}
        antes = self.chaves.get(i["key"])
        if antes and antes["source_version"] > i["source_version"]:
            return {"status_code": 409, "error": "conflict"}
        self.chaves[i["key"]] = i
        return {"status_code": 200 if antes else 201}

    def avisos(self, cliente: str = "a") -> list[dict[str, Any]]:
        return [i["payload"] for i in self.chaves.values() if i["user_id"] == cliente]

    def processos(self, cliente: str = "a") -> list[dict[str, Any]]:
        return [p for a in self.avisos(cliente) for p in a["processos"]]


@pytest.fixture
def mens() -> Mensageiro:
    return Mensageiro()


@pytest.fixture
def c(settings: Settings, mens: Mensageiro) -> Iterator[Cliente]:
    settings.mensageiro_url = "http://mensageiro:8080"
    settings.mensageiro_token = SecretStr(TOKEN)
    servicos = Servicos(settings)
    servicos.webhooks._transporte = httpx.MockTransport(mens)
    with TestClient(create_app(settings, servicos, tarefas=False)) as http:
        yield Cliente(http, servicos)


def _definir(c: Cliente, papel: str = "leitor_a", cliente: str = "", **corpo: Any) -> Any:
    r = c.http.put(
        ROTA + (f"?cliente={cliente}" if cliente else ""), json=corpo, headers=cabecalho(papel)
    )
    assert r.status_code == 200, r.text
    return r.json()


def _volta(c: Cliente, depois: float = 120) -> int:
    n: int = c.http.portal.call(c.servicos.webhooks.volta, time.time() + depois)  # type: ignore[union-attr]
    return n


def _capa(c: Cliente, numero: str, html: str = HTML, etiqueta: str = "cli-a") -> None:
    chave = f"tjrn-pje-1g:{numero}:capa"
    c.enviar(chave, html.replace(CNJ, numero), etiquetas=[etiqueta])
    c.processar()


def _mudar(c: Cliente, numero: str = CNJ) -> None:
    _capa(c, numero, HTML.replace("PROCEDIMENTO COMUM CÍVEL (7)", "MONITÓRIA (40)"))


# --- O aviso ------------------------------------------------------------------------------------


def test_avisa_o_que_mudou_so_a_quem_ve(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "cli-a")
    visao(c, "b", "cli-b")
    _capa(c, CNJ)
    feito = _definir(c, url=DESTINO)
    assert feito["ligado"] and feito["por_aviso"] == 50 and feito["erro"] is None
    _definir(c, "leitor_b", url="https://b.exemplo.com/x")
    assert _volta(c) == 0, "o que já estava na base não é novidade"
    _mudar(c)
    _capa(c, OUTRO, etiqueta="cli-b")
    assert _volta(c) == 2
    [p] = mens.processos()
    assert p["processo"] == CNJ and p["assuntos"] == ["dados"] and p["fontes"] == ["tjrn-pje-1g"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", p["mudou_em"]) and p["versao"]
    [q] = mens.processos("b")
    assert q["processo"] == OUTRO and q["assuntos"] == ["processos_novos"]
    [item] = [i for i in mens.chaves.values() if i["user_id"] == "a"]
    assert item["url"] == DESTINO and item["secret"] == feito["segredo"]
    assert len(base64.b64decode(feito["segredo"].removeprefix("whsec_"))) == 32
    assert _volta(c) == 0, "o que já foi avisado não volta"


def test_o_aviso_nao_leva_dado_do_processo(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "*")
    _definir(c, url=DESTINO)
    _capa(c, CNJ)
    _mudar(c)
    assert _volta(c) == 1
    [aviso] = mens.avisos()
    assert set(aviso) == {"evento", "processos", "pedidos"}
    assert set(aviso["processos"][0]) == {"processo", "versao", "mudou_em", "assuntos", "fontes"}
    ficha = c.get(f"/v1/entidades/{CNJ}").json()["consolidado"]
    corpo = json.dumps(aviso, ensure_ascii=False)
    for parte in ficha["listas"]["partes"]:
        assert parte["nome"] not in corpo
    assert ficha["campos"]["classe"]["valor"] not in corpo


def test_junta_o_que_chega_junto_sem_segurar_demais(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url=DESTINO)
    _capa(c, CNJ)
    assert _volta(c, 0) == 0, "acabou de chegar: pode vir mais"
    _mudar(c)
    assert _volta(c, 30) == 0
    assert _volta(c, 61) == 1
    [p] = mens.processos()
    assert p["assuntos"] == ["processos_novos"]
    # Captura chegando sem parar: depois de cinco minutos, sai o que há.
    _capa(c, CNJ)
    with make_sync_engine(c.servicos.settings).begin() as conn:
        conn.execute(text("UPDATE eventos SET quando = quando - 400"))
    _capa(c, OUTRO)
    assert _volta(c, 0) == 1


def test_um_processo_por_aviso_sobrescreve_e_o_lote_nao(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url=DESTINO, por_aviso=1)
    _capa(c, CNJ)
    _capa(c, OUTRO)
    assert _volta(c) == 2
    _mudar(c)
    assert _volta(c) == 1
    assert set(mens.chaves) == {f"a:{CNJ}", f"a:{OUTRO}"}, "a mesma chave, no estado mais novo"
    assert mens.chaves[f"a:{CNJ}"]["payload"]["processos"][0]["assuntos"] == ["dados"]
    _definir(c, por_aviso=50)
    _capa(c, CNJ)
    assert _volta(c) == 1
    _mudar(c)
    assert _volta(c) == 1
    assert len([k for k in mens.chaves if ":lote:" in k]) == 2


def test_pedido_que_terminou_vira_aviso(c: Cliente, mens: Mensageiro) -> None:
    acesso = emitir(c, "a", acesso="geral", pedidos="revisar")
    h = {"Authorization": f"Bearer {acesso['token']}"}
    feito = c.http.put(ROTA, json={"url": DESTINO, "por_aviso": 1}, headers=h)
    assert feito.status_code == 200, feito.text
    r = c.http.post("/v1/solicitacoes", headers=h, json={"numero": CNJ, "pecas": ["dados"]})
    codigo = r.json()["itens"][0]["id"] if "itens" in r.json() else r.json()["id"]
    r = c.post(f"/v1/solicitacoes/{codigo}/decidir", json={"acao": "recusar"})
    assert r.status_code == 200, r.text
    assert _volta(c) == 1
    [aviso] = mens.avisos()
    [p] = aviso["pedidos"]
    assert p["processo"] == CNJ and p["solicitacao"] == codigo
    assert p["resultado"] == "recusado pela equipe" and aviso["processos"] == []
    assert list(mens.chaves) == [f"a:pedido:{codigo}"]


def test_muita_novidade_sai_em_varias_chamadas(
    c: Cliente, mens: Mensageiro, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(webhooks, "EVENTOS_POR_VEZ", 700)
    monkeypatch.setattr(webhooks, "PROCESSOS_POR_CHAMADA", 200)
    visao(c, "a", "*")
    _definir(c, url=DESTINO)
    with make_sync_engine(c.servicos.settings).begin() as conn:
        conn.execute(
            text(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 2000) "
                "INSERT INTO eventos (quando, tipo, entidade, detalhes) "
                "SELECT :q, 'marco_novo', 'proc-' || i, '{}' FROM n"
            ),
            {"q": time.time()},
        )
    assert _volta(c) == 14 + 14 + 12
    assert len({p["processo"] for p in mens.processos()}) == 2000
    assert _volta(c) == 0


# --- Carga e releitura não são notícia ----------------------------------------------------------


def test_remessa_e_o_desfazer_dela_nao_avisam(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "*")
    _definir(c, url=DESTINO)
    robo = cabecalho("curador")
    envio = _abrir(c, robo)
    _mandar(c, robo, envio, _pagina(CNJ), _pagina(OUTRO))
    assert _volta(c) == 0
    tipos = {e["tipo"] for e in c.get("/v1/eventos").json()["itens"]}
    assert "processo_novo" in tipos, "a trilha continua contando"
    assert all("silencioso" not in e for e in c.get("/v1/eventos").json()["itens"])
    _desfazer(c, robo, envio)
    assert _volta(c) == 0
    _capa(c, CNJ)
    assert _volta(c) == 1, "captura do dia continua avisando"


def test_pausa_atravessa_a_carga_e_volta_de_agora(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url=DESTINO)
    assert _definir(c, pausado=True)["pausado"] is True
    _capa(c, CNJ)
    assert _volta(c) == 0
    assert _definir(c, pausado=False)["pausado"] is False
    assert _volta(c) == 0, "o que passou na pausa não é avisado"
    _mudar(c)
    assert _volta(c) == 1


def test_trilha_que_recomecou_do_zero_volta_a_avisar(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url=DESTINO)
    with make_sync_engine(c.servicos.settings).begin() as conn:
        conn.execute(text("UPDATE webhooks SET cursor = 5000"))
    assert _volta(c) == 0
    _capa(c, CNJ)
    assert _volta(c) == 1


# --- Quando algo falha --------------------------------------------------------------------------


@pytest.mark.parametrize("como", [0, 503, 429])
def test_mensageiro_fora_nao_perde_aviso(c: Cliente, mens: Mensageiro, como: int) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url=DESTINO)
    _capa(c, CNJ)
    mens.responde = como
    assert _volta(c) == 0
    feitas = len(mens.chamadas)
    assert _volta(c, 130) == 0 and len(mens.chamadas) == feitas, "espera antes de repetir"
    mens.responde = None
    assert _volta(c, 200) == 1
    assert [p["processo"] for p in mens.processos()] == [CNJ]
    assert c.servicos.webhooks.fora_desde is None


def test_token_recusado_tenta_uma_vez_por_hora_e_aparece_em_hoje(
    c: Cliente, mens: Mensageiro
) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url=DESTINO)
    _capa(c, CNJ)
    mens.responde = 401
    for depois in (120, 180, 3000):
        assert _volta(c, depois) == 0
    assert len(mens.chamadas) == 1, "token errado repetido bane o endereço no mensageiro"
    _volta(c, 3800)
    assert len(mens.chamadas) == 2
    c.servicos.webhooks.fora_desde = time.time() - 1000
    [i] = [i for i in c.get("/v1/curadoria/hoje").json()["itens"] if i["tipo"] == "webhooks"]
    assert "token" in i["exemplos"][0]["motivo"] and i["exemplos"][0]["cliente"] == "todos"
    assert TOKEN not in json.dumps(i)


def test_endereco_recusado_nao_atrapalha_os_outros(c: Cliente, mens: Mensageiro) -> None:
    for quem in "ab":
        visao(c, quem, "cli-a")
    _definir(c, url="https://10.0.0.5/x")
    _definir(c, "leitor_b", url=DESTINO)
    mens.recusa["https://10.0.0.5/x"] = "destino em rede interna não permitido"
    _capa(c, CNJ)
    assert _volta(c) == 1 and mens.processos("b")
    [w] = c.get(ROTA, "leitor_a").json()["itens"]
    assert w["erro"] == "destino em rede interna não permitido"
    [i] = [i for i in c.get("/v1/curadoria/hoje").json()["itens"] if i["tipo"] == "webhooks"]
    assert i["exemplos"] == [{"cliente": "a", "motivo": w["erro"]}]
    da_ia = c.get("/v1/curadoria/hoje", "ia").json()["itens"]
    [i] = [i for i in da_ia if i["tipo"] == "webhooks"]
    assert i["exemplos"] == [{"motivo": w["erro"]}]
    # Corrigido o endereço, o que estava esperando sai na hora.
    assert _definir(c, url=DESTINO)["erro"] is None
    assert _volta(c) == 1 and mens.processos("a")


def test_acesso_revogado_para_os_avisos(c: Cliente, mens: Mensageiro) -> None:
    acesso = emitir(c, "novo", acesso="geral")
    _definir(c, "curador", "novo", url=DESTINO)
    _capa(c, CNJ)
    c.post(f"/v1/compartilhamentos/{acesso['id']}/revogar").raise_for_status()
    assert _volta(c) == 0
    emitir(c, "novo", acesso="geral")
    assert _volta(c) == 0, "o que aconteceu sem acesso não é avisado depois"
    _mudar(c)
    assert _volta(c) == 1


# --- Cadastro -----------------------------------------------------------------------------------


def test_cada_um_mexe_so_no_seu(c: Cliente) -> None:
    primeiro = _definir(c, url=DESTINO)["segredo"]
    assert "segredo" not in _definir(c, por_aviso=5)
    assert _definir(c, trocar_segredo=True)["segredo"] != primeiro
    ver = c.get(ROTA, "leitor_a")
    assert primeiro not in ver.text and "whsec_" not in ver.text
    assert c.get(ROTA + "?cliente=a", "leitor_b").json()["itens"] == []
    r = c.http.put(ROTA + "?cliente=a", json={"url": DESTINO}, headers=cabecalho("leitor_b"))
    assert r.json()["cliente"] == "b"
    assert [i["cliente"] for i in c.get(ROTA).json()["itens"]] == ["a", "b"]
    assert c.http.put(ROTA, json={"url": DESTINO}, headers=cabecalho("curador")).status_code == 422
    r = c.http.put(ROTA + "?cliente=x", json={"url": DESTINO}, headers=cabecalho("curador"))
    assert r.status_code == 422 and "acesso ativo" in r.text
    assert c.http.put(ROTA, json={"url": DESTINO}, headers=cabecalho("robo")).status_code == 403
    assert c.http.delete(ROTA, headers=cabecalho("leitor_a")).json() == {"removido": "a"}
    assert c.http.delete(ROTA, headers=cabecalho("leitor_a")).status_code == 404
    assert "whsec_" not in c.get("/v1/auditoria?limite=50").text


@pytest.mark.parametrize(
    "url",
    [
        "http://erp.exemplo.com/x",
        "erp.exemplo.com",
        "https://",
        "https://usuario:senha@erp.exemplo.com/",
        "https://erp.exemplo.com/a b",
        "https://erp.exemplo.com/#x",
        "https://erp.exemplo.com:porta/",
        "file:///etc/passwd",
    ],
)
def test_endereco_que_nao_serve(c: Cliente, url: str) -> None:
    r = c.http.put(ROTA, json={"url": url}, headers=cabecalho("leitor_a"))
    assert r.status_code == 422, r.text


def test_testar_diz_se_chegou(c: Cliente, mens: Mensageiro) -> None:
    def testar() -> Any:
        c.servicos.webhooks._testes.clear()
        return c.post(ROTA + ":testar", "leitor_a")

    assert testar().status_code == 404
    _definir(c, url=DESTINO)
    assert testar().json() == {"entregue": True, "resposta": 204}
    assert c.post(ROTA + ":testar", "leitor_a").status_code == 429
    [aviso] = mens.avisos()
    assert aviso["evento"] == "teste" and aviso["processos"] == []
    mens.entrega = {"status": "pending", "attempts": 1, "last_status_code": 500, "last_error": "x"}
    assert testar().json() == {"entregue": False, "resposta": 500, "motivo": "x"}
    mens.recusa[DESTINO] = "destino em rede interna"
    assert "rede interna" in testar().json()["motivo"]
    mens.responde = 401
    r = testar()
    assert r.status_code == 502 and TOKEN not in r.text
    feitas = len(mens.chamadas)
    assert testar().status_code == 502 and len(mens.chamadas) == feitas, "não insiste"


def test_agente_da_equipe_nao_escolhe_para_onde_vai(c: Cliente) -> None:
    acesso = c.post(
        "/v1/compartilhamentos", json={"agente": "coletor", "permissoes": ["enviar", "ler"]}
    ).json()
    h = {"Authorization": f"Bearer {acesso['token']}"}
    r = c.http.put(ROTA + "?cliente=a", json={"url": DESTINO}, headers=h)
    assert r.status_code == 403, r.text


def test_endereco_corrigido_no_meio_do_envio_vale(c: Cliente, mens: Mensageiro) -> None:
    visao(c, "a", "cli-a")
    _definir(c, url="https://velho.exemplo.com/x")
    _capa(c, CNJ)
    normal = mens._item

    def recusar(i: dict[str, Any]) -> dict[str, Any]:
        if "velho" not in i["url"]:
            return normal(i)
        with make_sync_engine(c.servicos.settings).begin() as conn:
            conn.execute(text("UPDATE webhooks SET url = :u"), {"u": DESTINO})
        return {"status_code": 400, "message": "não serve"}

    mens._item = recusar  # type: ignore[method-assign]
    assert _volta(c) == 0
    assert c.get(ROTA, "leitor_a").json()["itens"][0]["erro"] is None
    assert _volta(c) == 1


def test_endereco_comprido_cabe_no_limite_do_mensageiro() -> None:
    linha = SimpleNamespace(
        cliente="c" * 80, url="https://x.com/" + "a" * 2034, segredo="s" * 60, por_aviso=1
    )
    p = {"processo": CNJ, "versao": "f" * 16, "mudou_em": "2026-12-24T19:40:44Z"}
    p |= {"assuntos": ["dados"] * 6, "fontes": ["tribunal-sistema-grau"] * 8}
    novo = {"primeiro": 1, "processos": [p] * webhooks.PROCESSOS_POR_CHAMADA, "pedidos": []}
    assert len(json.dumps({"items": webhooks.montar(linha, novo, 1.0)})) < 2 * 1024 * 1024


def test_sem_mensageiro_nada_sai(cliente: Cliente) -> None:
    assert _definir(cliente, url=DESTINO)["ligado"] is False
    visao(cliente, "a", "cli-a")
    _capa(cliente, CNJ)
    assert _volta(cliente) == 0
    assert cliente.post(ROTA + ":testar", "leitor_a").status_code == 409


@pytest.mark.parametrize(
    ("url", "token", "problema"),
    [
        ("", None, None),
        ("https://m.exemplo.com", TOKEN, None),
        ("http://mensageiro:8080", TOKEN, None),
        ("http://10.0.0.2:8080", TOKEN, None),
        ("http://m.exemplo.com", TOKEN, "https"),
        ("https://m.exemplo.com", None, "TOKEN"),
        ("", TOKEN, "URL"),
        ("m.exemplo.com", TOKEN, "https://"),
    ],
)
def test_configuracao(url: str, token: str | None, problema: str | None) -> None:
    s = Settings(
        tokens=[], mensageiro_url=url, mensageiro_token=SecretStr(token) if token else None
    )
    achados = [a.mensagem for a in verificar_config(s) if a.codigo == "mensageiro"]
    assert webhooks.ligado(s) is (problema is None and bool(url))
    if problema is None:
        assert achados == []
    else:
        assert problema in achados[0] and TOKEN not in achados[0]


def test_chave_com_nome_fora_do_padrao_nao_se_mistura() -> None:
    assert webhooks._na_chave("a.b-c_1") == "a.b-c_1"
    chaves = {webhooks._na_chave(x) for x in ("ana@x.com", "ana_x.com", "ana x.com", "a" * 150)}
    assert len(chaves) == 4 and all(re.fullmatch(r"[\w.-]{1,100}", x, re.A) for x in chaves)


def test_o_laco_sobe_so_com_mensageiro(settings: Settings, tmp_path: Path) -> None:
    voltas: list[int] = []

    async def volta(agora: float | None = None) -> int:
        voltas.append(1)
        return 0

    for url in ("", "http://mensageiro:8080"):
        settings.mensageiro_url = url
        settings.mensageiro_token = SecretStr(TOKEN) if url else None
        servicos = Servicos(settings)
        servicos.webhooks.volta = volta  # type: ignore[method-assign]
        with TestClient(create_app(settings, servicos)) as http:
            http.get("/health")
        assert bool(voltas) is bool(url)


def test_o_ensaio_sobre_a_copia_nao_avisa_ninguem(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATALAKE_MENSAGEIRO_URL", "https://m.exemplo.com")
    monkeypatch.setenv("DATALAKE_MENSAGEIRO_TOKEN", TOKEN)
    env = _ambiente(settings, tmp_path, 8099, "curador-do-ensaio-0123456789")
    assert not [k for k in env if "MENSAGEIRO" in k]


# --- O aviso ao dono (D-260) --------------------------------------------------------------------

AVISO = "https://dono.exemplo.com/avisos"


def avisar(c: Cliente, melhorias: list[str], voltas: int = 1) -> None:
    """``voltas`` olhadas do laço, com a telemetria achando ``melhorias``."""
    feitas = 0

    async def retrato() -> dict[str, Any]:
        return {"melhorias": [{"codigo": m, "titulo": m, "acao": "x"} for m in melhorias]}

    async def main() -> None:
        parar = asyncio.Event()

        async def esperar(coisa: Any, _: float) -> None:
            nonlocal feitas
            coisa.close()
            feitas += 1
            if feitas > voltas:
                parar.set()

        with pytest.MonkeyPatch.context() as m:
            m.setattr(alerta.asyncio, "wait_for", esperar)
            await alerta.laco(c.servicos, retrato, parar)

    c.http.portal.call(main)  # type: ignore[union-attr]


def test_avisa_o_dono_uma_vez_por_problema_por_dia(
    c: Cliente,
    mens: Mensageiro,
) -> None:
    c.servicos.settings.aviso_url = AVISO
    avisar(c, ["worker_atrasado", "conflitos", "disco"], voltas=3)
    avisos = mens.avisos("datalake")
    assert [a["codigo"].partition("_0")[0] for a in avisos] == [
        "ligado",
        "worker_atrasado",
        "disco",
    ]
    assert len(mens.chamadas) == 3, "o que já saiu hoje não volta"
    assert {i["url"] for i in mens.chaves.values()} == {AVISO}
    avisar(c, ["worker_atrasado", "disco"])  # reiniciou: a chave do dia é a mesma
    assert len(mens.chaves) == 3


def test_base_com_defeito_avisa_mesmo_sem_telemetria(
    c: Cliente,
    mens: Mensageiro,
) -> None:
    c.servicos.settings.aviso_url = AVISO
    c.servicos.db.estragada = True

    async def quebra() -> dict[str, Any]:
        raise RuntimeError("a telemetria também lê a base")

    achados = c.http.portal.call(alerta.problemas, c.servicos, quebra)  # type: ignore[union-attr]
    assert [p["codigo"] for p in achados] == ["base_com_defeito"]
    c.servicos.db.estragada = False
    with pytest.raises(RuntimeError):
        c.http.portal.call(alerta.problemas, c.servicos, quebra)  # type: ignore[union-attr]


def test_mensageiro_que_recusa_o_token_nao_e_insistido(
    c: Cliente,
    mens: Mensageiro,
) -> None:
    c.servicos.settings.aviso_url = AVISO
    mens.responde = 401
    avisar(c, ["disco"], voltas=4)
    assert len(mens.chamadas) == 1


@pytest.mark.parametrize(
    ("url", "mensageiro", "motivo"),
    [
        (AVISO, "", "falta o mensageiro"),
        ("http://aberto.exemplo.com", "http://mensageiro:8080", "https://"),
        (AVISO, "http://mensageiro:8080", None),
    ],
)
def test_configuracao_do_aviso(
    settings: Settings, url: str, mensageiro: str, motivo: str | None
) -> None:
    novo: dict[str, Any] = {"aviso_url": url, "mensageiro_url": mensageiro}
    if mensageiro:
        novo["mensageiro_token"] = SecretStr("t" * 24)
    achados = verificar_config(settings.model_copy(update=novo))
    ditos = [a.mensagem for a in achados if a.codigo == "aviso_ao_dono"]
    assert (motivo is None and not ditos) or (motivo and motivo in ditos[0])
