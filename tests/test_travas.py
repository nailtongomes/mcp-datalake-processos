"""Limites por cliente e por endereço (D-246) e a trava de quem copia a base (D-247)."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from datalake import analises
from datalake.api.app import create_app
from datalake.api.porteiro import Porteiro
from datalake.config import Settings
from datalake.schema import envios
from datalake.servicos import Servicos
from datalake.travas import INSISTIR, NUMERO

from .conftest import TOKENS, Cliente, cabecalho, fixture_texto
from .test_autonomia import _cnj
from .test_consumo_cliente import emitir, headers
from .test_contribuir import ROTA, contar, item
from .test_estresse import Servico

HTML = fixture_texto("pje_capa_html/caso_basico.html")
CNJ = "0800001-10.2026.8.20.0001"
TABELA = "/v1/analises/tabela"


def _servico(settings: Settings, **limites: Any) -> Iterator[Cliente]:
    settings = settings.model_copy(update=limites)
    servicos = Servicos(settings)
    with TestClient(create_app(settings, servicos, tarefas=False)) as http:
        yield Cliente(http, servicos)


@pytest.fixture
def curto(settings: Settings) -> Iterator[Cliente]:
    """Três processos por dia e cinco na base."""
    for c in _servico(settings, processos_por_dia=3):
        original = next(iter(NUMERO.findall(HTML.encode()))).decode()
        for i in range(1, 6):
            numero = _cnj(i)
            etiqueta = "cliente_a" if i <= 4 else "cliente_b"
            c.enviar(
                f"tjrn-pje-1g:{numero}:capa", HTML.replace(original, numero), etiquetas=etiqueta
            )
        c.processar()
        yield c


def _mcp(c: Cliente, h: dict[str, str], nome: str, **args: Any) -> str:
    corpo = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": nome, "arguments": args},
    }
    aceita = {"Accept": "application/json, text/event-stream"}
    r = c.http.post("/mcp", headers={**h, **aceita}, json=corpo)
    assert r.status_code == 200, r.text
    texto: str = r.json()["result"]["content"][0]["text"]
    return texto


# --- Quem copia a base ----------------------------------------------------------------------------


def test_visao_geral_trava_ao_copiar_a_base_e_o_curador_libera(curto: Cliente) -> None:
    acesso = headers(emitir(curto, "copiador", acesso="geral"))
    outro = headers(emitir(curto, "copiador", acesso="geral"))
    get = curto.http.get
    for _ in range(3):  # reler os mesmos não soma
        for i in (1, 2, 3):
            assert get(f"/v1/entidades/{_cnj(i)}", headers=acesso).status_code == 200
    r = get(f"/v1/entidades/{_cnj(4)}", headers=acesso)
    assert r.status_code == 403 and "mais de 3 processos" in r.json()["detail"]
    assert _cnj(4) not in r.text, "o que passou do limite não chega a sair"
    # Vale para todos os acessos do cliente, na API e no MCP, e explica.
    assert get("/v1/entidades", headers=outro).status_code == 403
    assert "travado" in _mcp(curto, outro, "obter_processos", numeros=[_cnj(1)])
    quem = get("/v1/quem-sou", headers=acesso)
    assert quem.status_code == 200 and "peça a liberação" in quem.json()["travado"]

    [t] = curto.get("/v1/travas").json()["travas"]
    assert (t["cliente"], t["motivo"], t["desligada"]) == ("copiador", "extracao", 0)
    [i] = [
        i
        for i in curto.get("/v1/curadoria/hoje").json()["itens"]
        if i["tipo"] == "clientes_travados"
    ]
    assert (i["para"], i["prioridade"], i["exemplos"][0]["cliente"]) == ("curador", 1, "copiador")
    da_ia = curto.get("/v1/curadoria/hoje", "ia").text
    assert "clientes_travados" in da_ia and "copiador" not in da_ia
    assert "no painel" in _mcp(curto, cabecalho("curador"), "o_que_fazer_hoje")

    # Só o curador decide.
    for papel in ("ia", "leitor_a"):
        assert curto.get("/v1/travas", papel).status_code == 403
    rota, h = "/v1/travas/copiador", cabecalho("curador")
    assert curto.http.put(rota, headers=h, json={"acao": "soltar"}).status_code == 422
    assert curto.http.put(rota, headers=h, json={"acao": "liberar"}).json() == {"travas": []}
    assert get("/v1/quem-sou", headers=acesso).json()["travado"] is None
    # A conta recomeçou: trava de novo no quarto. Desligada, não trava mais.
    assert get(TABELA + "?formato=json", headers=acesso).status_code == 403
    curto.http.put(rota, headers=h, json={"acao": "desligar"})
    r = get(TABELA + "?formato=json", headers=acesso)
    assert r.status_code == 200 and r.json()["total"] == 5
    curto.http.put(rota, headers=h, json={"acao": "ligar"})
    assert get(TABELA + "?formato=json", headers=acesso).status_code == 403
    acoes = [a["acao"] for a in curto.get("/v1/auditoria").json()["itens"]]
    assert {"travar_cliente", "liberar_trava", "desligar_trava", "ligar_trava"} <= set(acoes)


@pytest.mark.parametrize(
    "rota",
    [
        TABELA + "?formato=csv",
        TABELA + "?formato=jsonl",
        "/v1/analises/fichas?formato=jsonl",
        "/v1/analises/fichas?formato=jsonl&gzip=true",  # comprimido: conta igual
        "/v1/analises/fichas?formato=md",
        "/v1/entidades",
        "/v1/eventos",
    ],
)
def test_nenhuma_porta_de_leitura_em_lote_escapa(curto: Cliente, rota: str) -> None:
    acesso = headers(emitir(curto, "copiador", acesso="geral"))
    r = curto.http.get(rota, headers=acesso)
    # O download que já tinha começado para no meio; o resto nem começa.
    assert r.status_code == 403 or len(set(NUMERO.findall(r.content))) < 4
    depois = curto.http.get("/v1/entidades", headers=acesso)
    assert depois.status_code == 403 and "travado" in depois.json()["detail"]
    assert curto.get("/v1/sinais", "ia").json()["sinais"] == [], "não é erro do serviço"


def test_quem_le_a_propria_carteira_nao_trava(curto: Cliente) -> None:
    corpo = {"cliente": "a", "etiqueta": "cliente_a", "ativa": True}
    curto.http.put("/v1/visoes", headers=cabecalho("curador"), json=corpo)
    for _ in range(2):
        r = curto.http.get(TABELA + "?formato=jsonl", headers=cabecalho("leitor_a"))
        assert r.status_code == 200 and len(r.text.splitlines()) == 4
    for papel in ("ia", "curador"):  # nem a equipe
        assert curto.get(TABELA + "?formato=jsonl", papel).status_code == 200
    assert curto.get("/v1/travas").json() == {"travas": []}


def test_trava_vale_depois_de_reiniciar(settings: Settings) -> None:
    for c in _servico(settings):
        c.http.portal.call(c.servicos.travas._travar, "a", "extracao", "leu demais")  # type: ignore[union-attr]
    for c in _servico(settings):
        assert c.get("/v1/entidades", "leitor_a").status_code == 403
        assert c.get("/v1/entidades", "leitor_b").status_code == 200


def test_a_janela_de_um_dia_recomeca(curto: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    agora = time.time()
    leu = curto.servicos.travas.leu
    chamar = curto.http.portal.call  # type: ignore[union-attr]
    assert chamar(leu, "x", ["1", "2", "3"]) is False
    monkeypatch.setattr("datalake.travas.time.time", lambda: agora + 86_500)
    assert chamar(leu, "x", ["4", "5"]) is False
    assert chamar(leu, "x", ["6", "7"]) is True


def test_contribuir_so_para_abrir_a_ficha_dos_outros_conta(curto: Cliente) -> None:
    """Mandar qualquer página de um número devolve a ficha dele: seria um jeito de copiar a base."""
    acesso = headers(emitir(curto, "software", contribuir=True))

    def mandar(*numeros: str) -> httpx.Response:
        itens = [item(HTML, n) for n in numeros]
        corpo = {"usuario": "u-1", "itens": itens}
        r: httpx.Response = curto.http.post(ROTA, headers=acesso, json=corpo)
        return r

    novos = [_cnj(i) for i in range(20, 26)]
    assert mandar(*novos).status_code == 200, "processo que a base não tinha não conta"
    assert mandar(*novos).status_code == 200, "nem o que já é da carteira"
    assert mandar(*[_cnj(i) for i in (1, 2, 3)]).status_code == 200
    antes = contar(curto, envios)
    r = mandar(_cnj(4))
    assert r.status_code == 403 and "travado" in r.json()["detail"]
    assert contar(curto, envios) == antes, "nada foi gravado"


# --- Limites --------------------------------------------------------------------------------------


def test_limite_soma_os_acessos_do_cliente_e_o_que_foi_negado(settings: Settings) -> None:
    for c in _servico(settings, limite_por_minuto=4):
        um, dois = (headers(emitir(c, "dividido")) for _ in range(2))
        c.servicos.travas.por_dia = 0
        assert c.http.get("/v1/entidades", headers=um).status_code == 200
        assert c.http.get("/v1/auditoria", headers=um).status_code == 403
        assert "next_action" not in _mcp(c, dois, "buscar_processos")  # uma ferramenta, uma chamada
        assert c.http.get("/v1/entidades", headers=dois).status_code == 200
        r = c.http.get("/v1/entidades", headers=um)
        assert r.status_code == 429 and "somando todos os acessos" in r.json()["detail"]
        assert 1 <= int(r.headers["retry-after"]) <= 61
        assert c.get("/v1/entidades", "leitor_b").status_code == 200, "o vizinho não sente"


def test_so_conta_como_insistencia_quem_ignora_o_429(settings: Settings) -> None:
    for c in _servico(settings, limite_por_minuto=3):
        for _ in range(6):  # quem erra a conta por pouco
            c.get("/v1/entidades", "leitor_a")
        assert "a" not in c.servicos.travas._minutos
        c.get("/v1/entidades", "leitor_a")
        assert len(c.servicos.travas._minutos["a"]) == 1


def test_insistir_acima_do_limite_por_meia_hora_trava(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    for c in _servico(settings):
        agora = time.time()
        chamar = c.http.portal.call  # type: ignore[union-attr]
        for minuto in range(INSISTIR):
            assert c.servicos.travas.mensagem("a") is None
            monkeypatch.setattr("datalake.travas.time.time", lambda m=agora + minuto * 60: m)
            for _ in range(50):  # no mesmo minuto, conta uma vez
                chamar(c.servicos.travas.insistiu, "a")
            chamar(c.servicos.travas.insistiu, "b") if minuto < 5 else None
        assert "30 minutos" in (c.servicos.travas.mensagem("a") or "")
        assert c.servicos.travas.mensagem("b") is None, "um pico não é insistência"


def test_sem_codigo_o_limite_e_baixo_e_nao_atinge_quem_tem(settings: Settings) -> None:
    for c in _servico(settings, sem_codigo_por_minuto=1):  # rede interna: dez vezes isso
        for _ in range(10):
            assert c.http.get("/conectar").status_code == 200
        r = c.http.get("/conectar")
        assert r.status_code == 429 and "sem código" in r.json()["detail"]
        assert c.http.get("/v1/entidades").status_code == 429
        for rota in ("/health", "/ready"):
            assert c.http.get(rota).status_code == 200
        assert c.get("/v1/entidades", "leitor_a").status_code == 200


def test_endereco_de_fora_tem_o_limite_certo_e_a_rede_ipv6_conta_junta(settings: Settings) -> None:
    c = Servicos(settings)
    app = create_app(settings.model_copy(update={"sem_codigo_por_minuto": 2}), c, tarefas=False)
    p = Porteiro(app, app.state.settings, app.state.autenticador, app.state.medidor, c.travas)
    for ips in (["8.8.8.8"] * 3, [f"2a00:1450:1:2::{i}" for i in (1, 2, 3)]):
        p._sem_codigo({"path": "/"}, ips[0])
        p._sem_codigo({"path": "/"}, ips[1])
        with pytest.raises(HTTPException) as e:
            p._sem_codigo({"path": "/"}, ips[2])
        assert e.value.status_code == 429 and "mais de 2 chamadas" in str(e.value.detail)
    p._sem_codigo({"path": "/"}, "2a00:1450:9:9::1")


def test_rajada_de_um_cliente_espera_a_vez_sem_erro(tmp_path: Path) -> None:
    s = Servico(tmp_path)
    s.env["DATALAKE_CHAMADAS_JUNTAS"] = "2"
    s.subir()
    try:
        h = {"Authorization": f"Bearer {TOKENS['leitor_a']}"}
        # Duas conexões do cliente que não terminam de mandar o corpo ocupam a vez dele.
        presas = []
        for _ in range(2):
            c = socket.create_connection(("127.0.0.1", s.porta), timeout=20)
            c.sendall(
                f"POST /v1/solicitacoes HTTP/1.1\r\nHost: x\r\nAuthorization: {h['Authorization']}"
                "\r\nContent-Type: application/json\r\nContent-Length: 99\r\n\r\n".encode()
            )
            presas.append(c)
        time.sleep(0.5)
        status: list[int] = []
        ler = lambda: status.append(httpx.get(s.url + "/v1/entidades", headers=h).status_code)  # noqa: E731
        fila = [threading.Thread(target=ler) for _ in range(12)]
        for t in fila:
            t.start()
        time.sleep(0.5)
        assert status == [], "esperam a vez"
        vizinho = {"Authorization": f"Bearer {TOKENS['leitor_b']}"}
        assert httpx.get(s.url + "/v1/entidades", headers=vizinho).status_code == 200
        for c in presas:  # desistiram: a vez volta
            c.close()
        for t in fila:
            t.join(20)
        assert status == [200] * 12
    finally:
        s.parar()
    s.conferir()


def test_cota_de_megabytes_do_software(settings: Settings) -> None:
    for c in _servico(settings, contribuicao_mb_por_dia=1):
        h = headers(emitir(c, "software", contribuir=True))
        corpo = {"usuario": "u", "itens": [item("<p>" + "a" * 600_000 + "</p>", _cnj(1))]}
        assert c.http.post(ROTA, headers=h, json=corpo).status_code == 200
        r = c.http.post(ROTA, headers=h, json=corpo)
        assert r.status_code == 429 and "1 MB por dia" in r.json()["detail"]
        assert int(r.headers["retry-after"]) <= 86_401


# --- Endereço errado e planilha ---------------------------------------------------------------


def test_proxy_que_nao_entrega_o_endereco_vira_aviso_em_hoje(cliente: Cliente) -> None:
    def codigos() -> set[str]:
        return {a["codigo"] for a in cliente.get("/v1/configuracao").json()["avisos"]}

    certo = {**cabecalho("ia"), "Cf-Connecting-Ip": "testclient"}
    for _ in range(30):
        cliente.http.get("/v1/quem-sou", headers=certo)
    assert "endereco_do_visitante" not in codigos()
    errado = {**cabecalho("ia"), "Cf-Connecting-Ip": "203.0.113.9"}
    for _ in range(31):
        cliente.http.get("/v1/quem-sou", headers=errado)
    assert "endereco_do_visitante" in codigos()
    [a] = [
        a
        for a in cliente.get("/v1/configuracao").json()["avisos"]
        if a["codigo"] == "endereco_do_visitante"
    ]
    assert "testclient" in a["mensagem"] and "header_up X-Forwarded-For" in a["correcao"]
    assert "Caddyfile" in json.dumps(cliente.get("/v1/curadoria/hoje").json())


@pytest.mark.parametrize("texto", ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1"])
def test_planilha_nao_executa_o_que_veio_da_pagina(texto: str) -> None:
    assert analises._celula(texto, ",") == "'" + texto
    assert analises._celula("MARIA - ME", ",") == "MARIA - ME"
    assert analises._celula(-15.5, ",") == "-15,50"
