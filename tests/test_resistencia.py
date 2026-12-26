"""O que o roteiro de ataque da 0.25.0 encontrou, para não voltar: data no futuro, disco cheio,
número gigante, filtro inválido na exportação, teto de memória, códigos errados em série, conexão
parada, existência de processo alheio e leituras em fila (D-193 a D-198)."""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import resource
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from datalake.api.app import create_app
from datalake.biblioteca import Candidato
from datalake.config import Settings
from datalake.consulta_sql import ConsultaInvalida, Escopo, _executar
from datalake.db import FilaDeLeitura, make_sync_engine, migrate
from datalake.isolamento import AvaliacaoInterrompida, Isolado
from datalake.servicos import Servicos
from datalake.telemetria import _disco

from .conftest import TOKENS, Cliente, cabecalho, desfazer_ate_0027
from .test_descoberta import _capa
from .test_esteira import CNJ, HTML, _cnj
from .test_estresse import Servico

A, B = _cnj("0800002", "2024.8.20.0001"), CNJ
GIGANTE = "9" * 23


def _html(vara: str) -> str:
    return HTML.replace("Vara", f"{vara} Vara")


# --- Data no futuro (D-193) -------------------------------------------------------------------


def test_data_no_futuro_e_recusada_em_toda_porta(cliente: Cliente) -> None:
    item = {"chave": f"jusbr:{A}:captura", "conteudo": _capa(A)}
    for quando in ("2099-01-01T00:00:00Z", "9999-12-31T23:59:59-03:00", "2099-01-01T00:00:00"):
        r = cliente.post("/v1/brutos", "robo", json={**item, "capturado_em": quando})
        assert r.status_code == 422 and "capturado_em" in r.text, r.text
    lote = [{**item, "capturado_em": "2099-01-01T00:00:00Z"}, {**item, "chave": f"x:{B}:capa"}]
    r = cliente.post("/v1/brutos:lote", "robo", json={"itens": lote})
    assert [i["status"] for i in r.json()["resultados"]] == ["invalido", "novo"], r.text
    # Relógio um pouco adiantado passa, e vale o instante em que chegou.
    logo = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    assert cliente.post("/v1/brutos", "robo", json={**item, "capturado_em": logo}).is_success
    with sqlite3.connect(cliente.servicos.settings.arquivo_banco) as conn:  # type: ignore[arg-type]
        assert conn.execute("SELECT max(capturado_em) <= max(recebido_em) FROM brutos").fetchone()


def test_a_data_que_ja_tinha_entrado_e_corrigida(settings: Settings, tmp_path: Path) -> None:
    """Uma captura de 2099 vencia as de hoje: ao atualizar, ela passa a valer pelo recebimento e
    a que perdeu para ela volta à fila e vence."""
    banco = tmp_path / "datalake.db"
    chave = f"tjrn-pje-1g:{CNJ}:capa"
    with TestClient(create_app(settings, servicos := Servicos(settings), tarefas=False)) as http:
        c = Cliente(http, servicos)
        c.enviar(chave, _html("ANTIGA"))
        c.processar()
        with sqlite3.connect(banco) as conn:
            conn.execute("UPDATE brutos SET capturado_em = 4070908800")
            conn.execute("UPDATE limpos SET referencia_em = 4070908800")
        c.enviar(chave, _html("NOVA"))
        c.processar()
        antes = c.get(f"/v1/entidades/{CNJ}?formato=simples").json()
        assert "ANTIGA" in str(antes) and "NOVA" not in str(antes)
    with sqlite3.connect(banco) as conn:
        conn.execute("UPDATE alembic_version SET version_num = '0024'")
        desfazer_ate_0027(conn)
        conn.execute("DROP TABLE lacunas")  # criada pela 0026
        conn.execute("DROP TABLE webhooks")  # e o que a 0027 cria
        conn.execute("ALTER TABLE eventos DROP COLUMN silencioso")
    migrate(settings)
    with TestClient(create_app(settings, servicos := Servicos(settings), tarefas=False)) as http:
        c = Cliente(http, servicos)
        c.processar()
        depois = c.get(f"/v1/entidades/{CNJ}?formato=simples").json()
        assert "NOVA" in str(depois) and "ANTIGA" not in str(depois)
        assert depois["confianca"]["ultima_captura"] <= time.time() + 1


# --- Disco cheio (D-194) ----------------------------------------------------------------------


@pytest.fixture
def apertado(settings: Settings) -> Iterator[tuple[Cliente, Any]]:
    """Um serviço em que o banco pode parar de crescer, como num disco cheio."""
    servicos = Servicos(settings)
    limite = {"paginas": 0}

    def ao_usar(conn: Any, *_: Any) -> None:
        cur = conn.cursor()
        cur.execute(f"PRAGMA max_page_count = {limite['paginas'] or 1_073_741_823}")
        cur.close()

    for motor in (servicos.db.engine.sync_engine, servicos.db._motor()):
        event.listen(motor, "checkout", ao_usar)
    app = create_app(settings, servicos, tarefas=False)
    with TestClient(app, raise_server_exceptions=False) as http:

        def encher(cheio: bool) -> None:
            limite["paginas"] = 1 if cheio else 0  # 1: não cresce além do que já tem

        yield Cliente(http, servicos), encher


def _grande(i: int) -> dict[str, Any]:
    sorte = random.Random(i)
    movimentos = [
        {"dataHora": "2024-03-01T10:00:00", "descricao": f"{sorte.getrandbits(4000):x}"}
        for _ in range(300)
    ]
    return {**_capa(A), "movimentos": movimentos}


def test_disco_cheio_responde_claro_e_retoma_sozinho(apertado: tuple[Cliente, Any]) -> None:
    c, encher = apertado
    c.enviar(f"jusbr:{A}:captura", _grande(1))
    encher(True)
    corpo = {"chave": f"jusbr:{B}:captura", "conteudo": _grande(2)}
    r = c.post("/v1/brutos", "robo", json=corpo)
    assert r.status_code == 507 and "espaço em disco" in r.text and r.headers["retry-after"]
    assert c.get("/v1/entidades", "ia").status_code == 200  # ler continua
    with pytest.raises(DBAPIError):
        c.processar()
    pipeline = c.servicos.pipeline
    assert pipeline._devolver, "a captura reservada precisa voltar para a fila"
    encher(False)
    assert c.processar() == 1  # sem reiniciar
    assert not pipeline._devolver
    assert c.get(f"/v1/entidades/{A}", "ia").status_code == 200
    assert c.post("/v1/brutos", "robo", json=corpo).is_success


def test_captura_que_derruba_a_publicacao_vira_pendencia(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def quebrar(*_: Any, **__: Any) -> None:
        raise KeyError("campo")

    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    monkeypatch.setattr("datalake.pipeline._publicar", quebrar)
    for _ in range(3):
        with pytest.raises(KeyError):
            cliente.processar()
    assert cliente.processar() == 0  # não volta para sempre
    assert "KeyError" in cliente.get("/v1/grupos", "ia").text


def test_disco_avisa_antes_de_faltar() -> None:
    gb = 1024**3
    assert _disco({"disco": {}}) is None
    assert _disco({"disco": {"livre_pct": 50.0, "livre_bytes": 50 * gb}, "banco_bytes": gb}) is None
    casos = {
        "alta": [(3.0, 50 * gb, gb), (40.0, gb // 2, gb)],
        "media": [(12.0, 50 * gb, gb), (30.0, 5 * gb, 9 * gb)],
    }
    for gravidade, exemplos in casos.items():
        for pct, livre, banco in exemplos:
            m = _disco({"disco": {"livre_pct": pct, "livre_bytes": livre}, "banco_bytes": banco})
            assert m and m["gravidade"] == gravidade and "GB" in m["titulo"]


# --- Entrada torta em toda rota ---------------------------------------------------------------

TORTOS = [GIGANTE, "-" + GIGANTE, "nan", "\x00", "9999-12-31", "0001-01-01", "%", "'\"[{", "é" * 60]


def _operacoes(c: Cliente) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for caminho, metodos in c.http.get("/openapi.json").json()["paths"].items():
        for metodo, op in metodos.items():
            yield metodo.upper(), caminho, op


def test_nenhuma_rota_cai_com_parametro_torto(settings: Settings) -> None:
    """Toda leitura, com cada parâmetro trocado por lixo: recusa (4xx) ou responde, nunca 500."""
    ruins: list[str] = []
    with TestClient(
        create_app(settings, servicos := Servicos(settings), tarefas=False),
        raise_server_exceptions=False,
    ) as http:
        c = Cliente(http, servicos)
        c.enviar(f"jusbr:{A}:captura", _capa(A))
        c.processar()
        for metodo, caminho, op in _operacoes(c):
            if metodo != "GET":
                continue
            params = op.get("parameters", [])
            certos = {p["name"]: "1" for p in params if p["in"] == "query" and p.get("required")}
            alvos = [p["name"] for p in params if p["in"] == "query"]
            for torto in TORTOS:
                if "{" in caminho:
                    url = re.sub(r"\{[^}]+\}", httpx.QueryParams(x=torto).__str__()[2:], caminho)
                    r = c.get(url, params=certos)
                    if r.status_code >= 500:
                        ruins.append(f"{url} -> {r.status_code}")
                for nome in alvos:
                    url = re.sub(r"\{[^}]+\}", "1", caminho)
                    r = c.get(url, params={**certos, nome: torto})
                    if r.status_code >= 500 and "falhar" not in nome:
                        ruins.append(f"{caminho}?{nome}={torto[:12]!r} -> {r.status_code}")
    assert not ruins, "\n".join(ruins)


def test_escrita_com_numero_gigante_no_caminho(settings: Settings) -> None:
    ruins = []
    with TestClient(
        create_app(settings, servicos := Servicos(settings), tarefas=False),
        raise_server_exceptions=False,
    ) as http:
        c = Cliente(http, servicos)
        for metodo, caminho, op in _operacoes(c):
            if metodo == "GET" or "{" not in caminho:
                continue
            url = re.sub(r"\{[^}]+\}", GIGANTE, caminho)
            corpo = {"json": {}} if "requestBody" in op else {}
            r = http.request(metodo, url, headers=cabecalho("curador"), **corpo)
            if r.status_code >= 500:
                ruins.append(f"{metodo} {caminho} -> {r.status_code}")
    assert not ruins, "\n".join(ruins)


def test_exportacao_recusa_o_que_a_busca_recusa(cliente: Cliente) -> None:
    """Arquivo vazio com 200 parecia "não há dado", quando o filtro é que estava errado."""
    ruins = ["falta=xyz", "fase=xyz", "tem=a%20b", "distribuido_desde=ontem", "documento=123"]
    exportar = ["tabela?", "tabela?formato=jsonl&", "fichas?", "itens?lista=movimentos&"]
    for ruim in ruins:
        assert cliente.get(f"/v1/entidades?{ruim}", "ia").status_code == 422
        for rota in exportar:
            r = cliente.get(f"/v1/analises/{rota}{ruim}", "ia")
            assert r.status_code == 422, (rota, ruim, r.text[:100])
    for rota in exportar:
        for etiqueta in ("%00", "ação%0d%0aX-Mal: 1", "cliente_a;!arquivado"):
            r = cliente.get(f"/v1/analises/{rota}etiqueta={etiqueta}", "ia")
            assert r.status_code == 200 and "x-mal" not in r.headers
            assert re.fullmatch(
                r'attachment; filename="[a-z0-9_.-]+"', r.headers["content-disposition"]
            )


# --- Tetos (D-195) ----------------------------------------------------------------------------


def test_consulta_sql_nao_come_a_memoria(settings: Settings, tmp_path: Path) -> None:
    migrate(settings)
    engine = make_sync_engine(settings)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO entidades (entidade, consolidado, fontes, tipos, registros, "
                "conflitos, busca, regras_sha, atualizado_em, resumo) "
                "VALUES (:e, '{}', '[]', '[]', 1, 0, '', 'r', 3.0, '{}')"
            ),
            [{"e": f"p{i}"} for i in range(400)],
        )
    engine.dispose()

    def rodar(sql: str, limite: int = 1000) -> dict[str, Any]:
        return _executar(tmp_path / "datalake.db", sql, Escopo(None, []), limite, 5)

    largo = "printf('%.*c',9000000,'x')||cnj"
    antes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with pytest.raises(ConsultaInvalida, match="memória"):
        rodar(f"SELECT group_concat({largo}) FROM processos")
    # Conforme a versão, o SQLite recusa estas ou as resolve com pouca memória. O teto vale igual.
    for sql in (
        "SELECT length(printf('%.*c',900000000,'x'))",
        f"SELECT count(DISTINCT {largo}) FROM processos",
    ):
        with contextlib.suppress(ConsultaInvalida):
            rodar(sql)
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - antes < 700 * 1024  # em KB
    r = rodar(f"SELECT {largo} FROM processos")
    assert r["truncado"] and r["total"] <= 2
    assert rodar("SELECT count(*) FROM processos")["linhas"] == [[400]]
    r = rodar("SELECT cnj FROM processos", 400)
    assert r["total"] == 400 and not r["truncado"]
    assert rodar("SELECT cnj FROM processos", 399)["truncado"]


def test_script_com_saida_enorme_para_na_primeira() -> None:
    async def tentar(tamanho: int) -> dict[str, Any]:
        codigo = f"def reconhece(i): return True\ndef extrai(i): return {{'c': 'x' * {tamanho}}}\n"
        filho = Isolado(10)
        try:
            return await filho.executar("<html>", [Candidato("x", 1, "a" * 64, codigo, (1,))])
        finally:
            await filho.fechar()

    assert asyncio.run(tentar(1_000))["status"] == "ok"
    for tamanho in (9_000_000, 400_000_000):
        with pytest.raises(AvaliacaoInterrompida, match="memória ou de saída"):
            asyncio.run(tentar(tamanho))


# --- Freio e conexão parada (D-196) -----------------------------------------------------------


def test_codigo_errado_em_serie_e_freado_sem_barrar_quem_ja_entrou(cliente: Cliente) -> None:
    rota = "/v1/entidades"
    assert cliente.get(rota, "leitor_a").status_code == 200
    respostas = [
        cliente.http.get(rota, headers={"Authorization": f"Bearer errado-{i:030d}"}).status_code
        for i in range(40)
    ]
    assert respostas == [401] * 30 + [429] * 10
    assert cliente.get(rota, "leitor_a").status_code == 200  # o mesmo endereço, código bom
    errado = {"Authorization": "Bearer errado-0"}
    r = cliente.http.post("/mcp", headers=errado, json={})
    assert r.status_code == 429 and 1 <= int(r.headers["retry-after"]) <= 61
    assert cliente.http.get("/v1/amostras/pacote", headers=errado).status_code in (404, 429)
    freio = cliente.http.app.state.autenticador.freio  # type: ignore[attr-defined]
    freio.erros._minuto -= 1  # no minuto seguinte, tenta de novo
    assert cliente.http.get(rota, headers=errado).status_code == 401


def test_corpo_parado_e_corpo_sem_dono_nao_prendem_o_servico(tmp_path: Path) -> None:
    s = Servico(tmp_path)
    s.env["DATALAKE_CORPO_PARADO_SECONDS"] = "1"
    s.subir()

    def abrir(cabecalhos: str, corpo: bytes = b"") -> socket.socket:
        c = socket.create_connection(("127.0.0.1", s.porta), timeout=20)
        c.sendall(f"POST /v1/brutos HTTP/1.1\r\nHost: x\r\n{cabecalhos}\r\n\r\n".encode() + corpo)
        return c

    def resposta(c: socket.socket) -> bytes:
        partes = []
        while parte := c.recv(65536):  # b"": o serviço fechou
            partes.append(parte)
        return b"".join(partes)

    dono = f"Authorization: Bearer {TOKENS['robo']}\r\n"
    try:
        inicio = time.monotonic()
        json_parado = dono + "Content-Type: application/json\r\nContent-Length: 999"
        paradas = [abrir(json_parado) for _ in range(20)]
        # Sem código, a resposta sai sem esperar o corpo (D-246).
        sem_dono = [abrir("Content-Length: 999", b"{") for _ in range(20)]
        assert httpx.get(s.url + "/ready").status_code == 200
        for esperado, conexoes in ((b" 401 ", sem_dono), (b" 408 ", paradas)):
            for c in conexoes:
                assert esperado in resposta(c)
        assert time.monotonic() - inicio < 8
        # Sem código que valha, nada do corpo é guardado; e o teto vale sem tamanho dito.
        pedaco = b"40000\r\n" + b"x" * 0x40000 + b"\r\n"
        c = abrir("Transfer-Encoding: chunked")
        with contextlib.suppress(OSError):  # o serviço pode fechar enquanto ainda se envia
            for _ in range(12):
                c.sendall(pedaco)
        with contextlib.suppress(ConnectionResetError):  # fechou com corpo ainda a caminho
            assert b" 401 " in resposta(c)
        grande = {"chave": "x:y:z", "conteudo": "a" * 3_000_000}
        cab = {"Authorization": f"Bearer {TOKENS['robo']}"}
        assert httpx.post(s.url + "/v1/brutos", json=grande, headers=cab).status_code == 202
    finally:
        s.parar()
    s.conferir()


# --- Frescor só da carteira (D-197) -----------------------------------------------------------


def test_frescor_do_cliente_nao_conta_o_que_e_dos_outros(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A), etiquetas="cliente_a")
    cliente.enviar(f"jusbr:{B}:captura", _capa(B), etiquetas="cliente_b")
    cliente.processar()
    for nome in ("a", "b"):
        visao = {"cliente": nome, "etiqueta": f"cliente_{nome}", "ativa": True}
        cliente.http.put("/v1/visoes", json=visao, headers=cabecalho("curador"))
    pedido = [{"entidade": e, "peca": "peticao_inicial"} for e in (A, B)]
    cliente.post("/v1/pedidos:lote", "ia", json={"itens": pedido})
    livre = "0800001-77.2024.8.20.0001"
    corpo = {"entidades": [A, B, livre]}

    def ver(papel: str) -> dict[str, Any]:
        r = cliente.post("/v1/entidades:frescor", papel, json=corpo)
        return {
            i["entidade"]: {k: v for k, v in i.items() if k != "entidade"}
            for i in r.json()["itens"]
        }

    do_a, da_ia = ver("leitor_a"), ver("ia")
    assert do_a[A]["estado"] == da_ia[A]["estado"] != "inexistente"
    assert do_a[B] == do_a[livre] == {"estado": "inexistente"}  # nem o pedido dos outros
    assert "pedidos_abertos" not in do_a[A] and da_ia[B]["pedidos_abertos"]


# --- Uma leitura curta por vez (D-198) --------------------------------------------------------


def test_leitura_demorada_sai_da_fila_e_nao_segura_as_curtas() -> None:
    async def cenario() -> tuple[int, float, float]:
        fila = FilaDeLeitura()
        juntas = maximo = 0
        trava = threading.Lock()

        def curta() -> None:
            nonlocal juntas, maximo
            with trava:
                juntas += 1
                maximo = max(maximo, juntas)
            time.sleep(0.002)
            with trava:
                juntas -= 1

        try:
            await asyncio.gather(*(fila.rodar(curta) for _ in range(20)))
            inicio = time.monotonic()
            longas = [asyncio.create_task(fila.rodar(lambda: time.sleep(1.5))) for _ in range(2)]
            await asyncio.sleep(0)
            longas[1].cancel()  # quem desiste não leva a vez junto
            await fila.rodar(curta)
            espera = time.monotonic() - inicio
            await longas[0]
            with pytest.raises(ZeroDivisionError):
                await fila.rodar(lambda: 1 // 0)
            await asyncio.wait_for(fila.rodar(curta), 1)
            return maximo, espera, time.monotonic() - inicio
        finally:
            fila.fechar()

    maximo, espera, total = asyncio.run(cenario())
    assert maximo == 1 and espera < 0.8 and total >= 1.5
