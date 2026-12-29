"""Simulações de estresse no serviço de verdade (D-113): ``datalake serve`` com SQLite em disco,
várias conexões ao mesmo tempo, backup no meio e queda sem aviso.

Rodam pequenas na suíte. ``DATALAKE_ESTRESSE_ESCALA=8`` aumenta o volume (o CI tem um job só
para isso) e ``DATALAKE_ESTRESSE_RELATORIO=arquivo`` acrescenta as tabelas em Markdown. Os
limites de tempo são folgados de propósito: pegam uma rota que ficou dez vezes mais lenta, não a
variação da máquina.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake.api import consumir
from datalake.backup import aberto

from . import base_grande
from .conftest import PACOTE, TOKENS
from .test_descoberta import _capa
from .test_esteira import CNJ, HTML, _cnj
from .test_mcp import ACEITA

ESCALA = max(1, int(os.environ.get("DATALAKE_ESTRESSE_ESCALA", "1")))
P95_MS = 2_000
pytestmark = pytest.mark.timeout(120 + 60 * ESCALA)


def _numero(i: int) -> str:
    return _cnj(f"{810_000 + i:07d}", "2024.8.20.0001")


def _captura(i: int, versao: int = 0) -> dict[str, Any]:
    """Metade HTML do PJe, metade JSON; cliente A tem os pares, B os ímpares."""
    numero = _numero(i)
    if i % 4 < 2:
        chave, conteudo = f"tjrn-pje-1g:{numero}:capa", HTML.replace(CNJ, numero)
        conteudo = conteudo.replace("MARIA DE TESTE", f"MARIA DE TESTE {versao}")
    else:
        chave, conteudo = f"jusbr:{numero}:captura", _capa(numero)  # type: ignore[assignment]
        conteudo["movimentos"] = [  # type: ignore[index]
            {"dataHora": f"2024-03-{1 + k % 28:02d}T10:{k % 60:02d}:00", "descricao": f"Ato {k}"}
            for k in range(40 + versao)
        ]
    return {"chave": chave, "conteudo": conteudo, "etiquetas": f"cliente_{'ab'[i % 2]}"}


# O serviço de verdade, sem a telemetria guardada e olhando a fila mais vezes: a carga é curta.
SERVIR = """
from datalake import cli, pipeline
from datalake.api.rotas import apoio

apoio.CACHE_TELEMETRIA, pipeline.INTERVALO_SEGUNDOS = 0, 0.2
if __name__ == "__main__":
    raise SystemExit(cli.main(["serve"]))
"""


class Servico:
    """O processo que roda em produção, numa porta e num banco só deste teste."""

    def __init__(self, pasta: Path) -> None:
        self.pasta = pasta
        self.banco = pasta / "datalake.db"
        self.registro = pasta / "servico.log"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.porta = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.porta}"
        papeis = {"leitor_a": "leitor@a", "leitor_b": "leitor@b"}
        self.env = {
            **os.environ,
            "DATALAKE_DATA_DIR": str(pasta),
            "DATALAKE_DATABASE_URL": f"sqlite+aiosqlite:///{self.banco}",
            "DATALAKE_TOKENS": ",".join(
                f"{papeis.get(p, p)}:{t}" for p, t in TOKENS.items() if p != "supervisor"
            ),
            "DATALAKE_PACOTES": str(PACOTE),
            "DATALAKE_HOST": "127.0.0.1",
            "DATALAKE_PORT": str(self.porta),
            "DATALAKE_LIMITE_POR_MINUTO": "0",
            "DATALAKE_SOLICITACOES_DIRETAS_POR_DIA": "100000",
        }
        self.processo: subprocess.Popen[bytes] | None = None

    def comando(self, *args: str) -> list[str]:
        return [str(Path(sys.executable).with_name("datalake")), *args]

    def subir(self) -> None:
        with self.registro.open("ab") as saida:
            self.processo = subprocess.Popen(
                [sys.executable, "-c", SERVIR], env=self.env, stdout=saida, stderr=saida
            )
        for _ in range(150):
            assert self.processo.poll() is None, self.registro.read_text()[-2000:]
            try:
                if httpx.get(self.url + "/ready", timeout=2).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.2)
        raise AssertionError("o serviço não ficou pronto: " + self.registro.read_text()[-2000:])

    def parar(self, sinal: signal.Signals = signal.SIGTERM) -> None:
        if self.processo and self.processo.poll() is None:
            self.processo.send_signal(sinal)
            self.processo.wait(30)

    def ler(self, sql: str) -> list[Any]:
        with closing(sqlite3.connect(f"file:{self.banco}?mode=ro", uri=True, timeout=30)) as conn:
            return conn.execute(sql).fetchall()

    def conferir(self) -> None:
        """O que nenhum teste de carga pode deixar para trás."""
        assert self.ler("PRAGMA integrity_check") == [("ok",)]
        registro = self.registro.read_text()
        assert "database is locked" not in registro
        assert "Traceback" not in registro, registro[registro.index("Traceback") :][:3000]


@pytest.fixture
def servico(tmp_path: Path) -> Iterator[Servico]:
    s = Servico(tmp_path)
    s.subir()
    try:
        yield s
    finally:
        s.parar()


class Medida:
    """Cada chamada com o tempo e o status; nada é ignorado em silêncio."""

    def __init__(self) -> None:
        self.tempos: dict[str, list[float]] = defaultdict(list)
        self.falhas: list[str] = []

    async def __call__(
        self, http: httpx.AsyncClient, papel: str, rotulo: str, metodo: str, rota: str, **kw: Any
    ) -> httpx.Response:
        cab = {"Authorization": f"Bearer {TOKENS[papel]}", **kw.pop("headers", {})}
        inicio = time.perf_counter()
        r = await http.request(metodo, rota, headers=cab, **kw)
        self.tempos[rotulo].append((time.perf_counter() - inicio) * 1000)
        if r.status_code >= 400:
            self.falhas.append(f"{rotulo}: {r.status_code} {r.text[:200]}")
        return r

    def p(self, rotulo: str, q: float) -> float:
        t = sorted(self.tempos[rotulo])
        return t[min(len(t) - 1, int(q * len(t)))]

    def tabela(self) -> str:
        linhas = ["| Chamada | Vezes | p50 | p95 | máx. |", "|---|---:|---:|---:|---:|"]
        linhas += [
            f"| {r} | {len(t)} | {self.p(r, 0.5):.0f} ms | {self.p(r, 0.95):.0f} ms "
            f"| {max(t):.0f} ms |"
            for r, t in sorted(self.tempos.items())
        ]
        return "\n".join(linhas)


def _relatar(titulo: str, texto: str) -> None:
    print(f"\n### {titulo}\n\n{texto}\n")
    if arquivo := os.environ.get("DATALAKE_ESTRESSE_RELATORIO"):
        with open(arquivo, "a", encoding="utf-8") as f:
            f.write(f"### {titulo}\n\n{texto}\n\n")


def _cadastrar_clientes(url: str) -> None:
    for nome in ("a", "b"):
        r = httpx.put(
            url + "/v1/visoes",
            json={"cliente": nome, "etiqueta": f"cliente_{nome}", "ativa": True},
            headers={"Authorization": f"Bearer {TOKENS['curador']}"},
        )
        assert r.status_code == 200, r.text


async def _esvaziar_fila(http: httpx.AsyncClient, limite: float) -> float:
    inicio = time.perf_counter()
    cab = {"Authorization": f"Bearer {TOKENS['curador']}"}
    while (await http.get("/v1/resumo", headers=cab)).json()["na_fila"]:
        assert time.perf_counter() - inicio < limite, "a fila não esvaziou"
        await asyncio.sleep(0.2)
    return time.perf_counter() - inicio


def _http(url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=url,
        timeout=60,
        limits=httpx.Limits(max_connections=64, max_keepalive_connections=64),
    )


def test_robos_clientes_ia_e_curador_ao_mesmo_tempo(servico: Servico, tmp_path: Path) -> None:
    """O dia cheio: robôs gravando, clientes lendo pela API e pelo MCP, curadoria e backup.

    Nenhum erro, nenhuma captura perdida, ninguém vê o que é do outro e o banco fica íntegro."""
    n = 100 * ESCALA
    _cadastrar_clientes(servico.url)
    medir = Medida()
    aceitas: set[int] = set()
    vazamentos: list[str] = []
    gravando = asyncio.Event()

    async def robo(http: httpx.AsyncClient, qual: int) -> None:
        for i in range(qual, n, 4):
            for versao in (0, 1):  # a segunda atualiza a ficha enquanto alguém lê
                r = await medir(
                    http,
                    "robo",
                    "robô: enviar captura",
                    "POST",
                    "/v1/brutos",
                    json=_captura(i, versao),
                )
                aceitas.add(r.json()["id"])

    def conferir(papel: str, texto: str) -> None:
        # Os números do outro cliente nunca podem aparecer, em rota nenhuma.
        alheios = range(1 if papel == "leitor_a" else 0, n, 2)
        vazamentos.extend(f"{papel}: {_numero(i)}" for i in alheios if _numero(i) in texto)

    async def cliente(http: httpx.AsyncClient, papel: str) -> None:
        cursor, etags = 0, {}
        while not gravando.is_set():
            r = await medir(http, papel, "cliente: listar", "GET", "/v1/entidades?limite=100")
            conferir(papel, r.text)
            numeros = [i["entidade"] for i in r.json()["itens"]]
            r = await medir(
                http, papel, "cliente: eventos", "GET", f"/v1/eventos?depois_de={cursor}"
            )
            conferir(papel, r.text)
            cursor = r.json()["proximo"]
            if not numeros:
                await asyncio.sleep(0.05)
                continue
            alvo = numeros[cursor % len(numeros)]
            r = await medir(
                http,
                papel,
                "cliente: ficha",
                "GET",
                f"/v1/entidades/{alvo}",
                headers={"If-None-Match": etags.get(alvo, "")},
            )
            etags[alvo] = r.headers["etag"]
            lista = ",".join(numeros[-20:])
            r = await medir(http, papel, "cliente: 20 fichas", "GET", f"/v1/fichas?numeros={lista}")
            conferir(papel, r.text)
            await medir(
                http, papel, "cliente: andamentos", "GET", f"/v1/entidades/{alvo}/andamentos?q=ato"
            )
            r = await medir(http, papel, "cliente: nos textos", "GET", "/v1/textos?q=ato 7")
            conferir(papel, r.text)
            corpo = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "buscar_processos", "arguments": {"q": "maria"}},
            }
            r = await medir(
                http, papel, "cliente: MCP buscar", "POST", "/mcp", json=corpo, headers=ACEITA
            )
            conferir(papel, r.text)
            await asyncio.sleep(0.2)  # um cliente de verdade respira entre as rodadas

    async def curadoria(http: httpx.AsyncClient) -> None:
        k = 0
        while not gravando.is_set():
            await medir(http, "ia", "IA: fila do dia", "GET", "/v1/curadoria/hoje")
            await medir(http, "ia", "IA: conflitos", "GET", "/v1/conflitos")
            numeros = [_numero(i) for i in range(k % n, min(n, k % n + 20))]
            corpo = {"entidades": numeros, "etiquetas": ["revisar"], "remover": bool(k % 2)}
            await medir(
                http, "curador", "curador: etiquetar 20", "POST", "/v1/etiquetas", json=corpo
            )
            pedido = {"numeros": numeros, "pecas": ["dados"], "simular": bool(k % 3)}
            await medir(http, "ia", "IA: pedir capturas", "POST", "/v1/pedidos:lote", json=pedido)
            k += 7
            await asyncio.sleep(0.2)

    async def backup() -> None:
        for _ in range(2):
            await asyncio.sleep(0.5)
            p = await asyncio.create_subprocess_exec(
                *servico.comando("backup"),
                env=servico.env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            saida, _ = await p.communicate()
            assert p.returncode == 0, saida.decode()

    async def tudo() -> tuple[float, float]:
        async with _http(servico.url) as http:
            inicio = time.perf_counter()
            leitores = [asyncio.create_task(cliente(http, p)) for p in ("leitor_a", "leitor_b") * 3]
            leitores.append(asyncio.create_task(curadoria(http)))
            try:
                await asyncio.gather(*(robo(http, q) for q in range(4)), backup())
                envio = time.perf_counter() - inicio
                await _esvaziar_fila(http, 60 + 30 * ESCALA)
                total = time.perf_counter() - inicio
            finally:
                gravando.set()
            await asyncio.gather(*leitores)
            return envio, total

    envio, total = asyncio.run(tudo())
    assert not medir.falhas, medir.falhas[:5]
    assert not vazamentos, vazamentos[:5]
    # Cada 202 tem um bruto tratado, e cada processo, a sua ficha.
    assert len(aceitas) == 2 * n
    estados = dict(servico.ler("SELECT estado, count(*) FROM brutos GROUP BY 1"))
    assert set(estados) <= {"limpo", "sem_mudanca", "superado"}, estados
    assert sum(estados.values()) == 2 * n
    assert servico.ler("SELECT count(*) FROM entidades") == [(n,)]
    servico.conferir()
    copias = sorted((tmp_path / "backups").glob("*.db*"))
    assert copias
    with aberto(copias[-1]) as copia, sqlite3.connect(copia) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    lentas = {r: round(medir.p(r, 0.95)) for r in medir.tempos if medir.p(r, 0.95) > P95_MS}
    assert not lentas, lentas

    e = httpx.get(servico.url + "/v1/eficiencia").json()
    sinais = {s["codigo"]: s for s in e["sinais"]}
    assert sinais["api"]["numeros"]["erros_pct"] == 0
    assert sinais["autonomia"]["situacao"] == "verde"
    chamadas = sum(map(len, medir.tempos.values()))
    _relatar(
        f"Dia cheio: {2 * n} capturas de {n} processos, 11 conexões, 2 backups no meio",
        f"{chamadas} chamadas em {total:.1f} s ({chamadas / total:.0f}/s), {2 * n / total:.0f} "
        f"capturas viram ficha por segundo; envio terminou em {envio:.1f} s. Nenhum erro.\n\n"
        f"{medir.tabela()}\n\n{e['frase']}",
    )


def test_queda_sem_aviso_nao_perde_captura_aceita(servico: Servico) -> None:
    """``kill -9`` com robôs enviando: tudo que recebeu 202 vira ficha quando o serviço volta."""
    n = 60 * ESCALA
    aceitas: dict[int, str] = {}
    cheio = asyncio.Event()

    async def ate_cair() -> None:
        async with _http(servico.url) as http:

            async def robo(qual: int) -> None:
                for i in range(qual, 10 * n, 4):
                    try:
                        r = await http.post(
                            "/v1/brutos",
                            json=_captura(i),
                            headers={"Authorization": f"Bearer {TOKENS['robo']}"},
                        )
                    except httpx.TransportError:
                        return
                    assert r.status_code == 202, r.text
                    aceitas[r.json()["id"]] = _numero(i)
                    if len(aceitas) >= n:
                        cheio.set()

            async def queda() -> None:
                await cheio.wait()
                assert servico.processo
                servico.processo.kill()

            await asyncio.gather(queda(), *(robo(q) for q in range(4)))

    asyncio.run(ate_cair())
    assert servico.processo and servico.processo.wait(30) == -signal.SIGKILL
    na_queda = servico.ler("SELECT count(*) FROM brutos WHERE estado = 'recebido'")[0][0]
    inicio = time.perf_counter()
    servico.subir()

    async def recuperar() -> None:
        async with _http(servico.url) as http:
            await _esvaziar_fila(http, 60 + 30 * ESCALA)

    asyncio.run(recuperar())
    volta = time.perf_counter() - inicio
    gravados = dict(servico.ler("SELECT id, estado FROM brutos"))
    assert {gravados.get(i) for i in aceitas} <= {"limpo", "sem_mudanca", "superado"}
    fichas = {r[0] for r in servico.ler("SELECT entidade FROM entidades")}
    assert set(aceitas.values()) <= fichas
    servico.conferir()
    _relatar(
        "Queda sem aviso (kill -9) no meio do envio",
        f"{len(aceitas)} capturas aceitas, {na_queda} ainda na fila na hora da queda, 0 perdidas; "
        f"no ar e com a fila vazia {volta:.1f} s depois de subir.",
    )


def test_muitos_pedindo_o_mesmo_processo_geram_uma_captura(servico: Servico) -> None:
    """Cinquenta pedidos simultâneos do mesmo processo não viram cinquenta idas ao tribunal."""
    _cadastrar_clientes(servico.url)
    corpo = {"itens": [{"entidade": _numero(1), "peca": "copia_integral"}]}

    async def pedir() -> list[httpx.Response]:
        async with _http(servico.url) as http:
            return await asyncio.gather(
                *(
                    http.post(
                        "/v1/pedidos:lote",
                        json=corpo,
                        headers={"Authorization": f"Bearer {TOKENS[p]}"},
                    )
                    for p in ("ia", "leitor_a", "leitor_b", "curador", "ia") * 10
                )
            )

    respostas = asyncio.run(pedir())
    assert {r.status_code for r in respostas} == {200}
    assert sum(r.json()["criados"] for r in respostas) == 1
    assert servico.ler("SELECT count(*) FROM pedidos") == [(1,)]
    servico.conferir()


def test_clientes_esperam_a_captura_enquanto_o_robo_entrega(servico: Servico) -> None:
    """Dois clientes repetem ``POST /v1/processos`` até a ficha chegar; dois robôs atendem a fila.

    Repetir a chamada não pode virar outra ida ao tribunal, e todos têm de receber."""
    n = 24 * ESCALA
    curador = {"Authorization": f"Bearer {TOKENS['curador']}"}
    segredos = [
        httpx.post(
            servico.url + "/v1/compartilhamentos",
            json={"cliente": f"espera{i}", "acesso": "geral", "pedidos": "direto"},
            headers=curador,
        ).json()["token"]
        for i in range(2)
    ]
    medir = Medida()
    acabou = asyncio.Event()

    async def robo(http: httpx.AsyncClient) -> None:
        reserva = {"sistema": "tjrn-1g-pje", "worker": "estresse", "n": 5}
        while not acabou.is_set():
            r = await medir(
                http, "robo", "robô: reservar", "POST", "/v1/pedidos:reservar", json=reserva
            )
            for p in r.json()["pedidos"]:
                corpo = {
                    "chave": f"tjrn-pje-1g:{p['entidade']}:capa",
                    "conteudo": HTML.replace(CNJ, p["entidade"]),
                }
                await medir(http, "robo", "robô: entregar", "POST", "/v1/brutos", json=corpo)
            await asyncio.sleep(0.1)

    async def cliente(http: httpx.AsyncClient, segredo: str) -> None:
        faltam = [_numero(i) for i in range(n)]
        limite = time.perf_counter() + 60 + 20 * ESCALA
        while faltam:
            assert time.perf_counter() < limite, f"{len(faltam)} processos não chegaram"
            for bloco in [faltam[k : k + 20] for k in range(0, len(faltam), 20)]:
                r = await medir(
                    http,
                    "robo",
                    "cliente: pedir e receber",
                    "POST",
                    "/v1/processos",
                    json={"numeros": bloco, "pecas": ["capa"]},
                    headers={"Authorization": f"Bearer {segredo}"},
                )
                assert r.status_code == 200, r.text
                prontos = {i["numero"] for i in r.json()["itens"] if i["situacao"] == "pronto"}
                faltam = [x for x in faltam if x not in prontos]
            await asyncio.sleep(0.2)

    async def tudo() -> None:
        async with _http(servico.url) as http:
            robos = [asyncio.create_task(robo(http)) for _ in range(2)]
            try:
                await asyncio.gather(*(cliente(http, s) for s in segredos))
            finally:
                acabou.set()
                await asyncio.gather(*robos)

    asyncio.run(tudo())
    assert not medir.falhas, medir.falhas[:5]
    assert servico.ler("SELECT count(*) FROM pedidos") == [(n,)]
    # Uma chamada faz e traz muitos processos de uma vez: o limite dela é o dobro do das outras.
    assert medir.p("cliente: pedir e receber", 0.95) < 2 * P95_MS
    servico.conferir()
    _relatar(f"{n} processos pedidos por dois clientes até a ficha chegar", medir.tabela())


def test_leitura_com_volume_e_sincronizacao(servico: Servico, tmp_path: Path) -> None:
    """Base carregada: tempo de cada rota sem disputa, e o cliente que baixa a carteira toda."""
    n = 250 * ESCALA
    _cadastrar_clientes(servico.url)
    medir = Medida()

    async def carregar() -> float:
        async with _http(servico.url) as http:
            inicio = time.perf_counter()
            for i in range(0, n, 100):
                itens = [_captura(k) for k in range(i, min(n, i + 100))]
                cab = {"Authorization": f"Bearer {TOKENS['robo']}"}
                r = await http.post("/v1/brutos:lote", json={"itens": itens}, headers=cab)
                assert r.json()["contagem"] == {"novo": len(itens)}, r.text[:500]
            await _esvaziar_fila(http, 60 + 60 * ESCALA)
            return time.perf_counter() - inicio

    async def ler() -> None:
        numeros = [_numero(i) for i in range(0, n, 2)]
        rotas: dict[str, Callable[[int], tuple[str, str]]] = {
            "listar 50": lambda k: ("leitor_a", "/v1/entidades"),
            "buscar nome": lambda k: ("leitor_a", "/v1/entidades?q=maria"),
            "buscar nos textos": lambda k: ("leitor_a", f"/v1/textos?q=ato {k}"),
            "intimações": lambda k: ("leitor_a", "/v1/intimacoes?dias=365"),
            "ficha": lambda k: ("leitor_a", f"/v1/entidades/{numeros[k % len(numeros)]}"),
            "ficha em Markdown": lambda k: (
                "leitor_a",
                f"/v1/entidades/{numeros[k % len(numeros)]}?formato=md",
            ),
            "20 fichas, resumo": lambda k: (
                "leitor_a",
                f"/v1/fichas?numeros={','.join(numeros[k : k + 20])}",
            ),
            "andamentos": lambda k: (
                "leitor_a",
                f"/v1/entidades/{numeros[k % len(numeros)]}/andamentos",
            ),
            "eventos": lambda k: ("leitor_a", "/v1/eventos?limite=200"),
            "conflitos": lambda k: ("ia", "/v1/conflitos"),
            "fila do dia": lambda k: ("ia", "/v1/curadoria/hoje"),
            "telemetria": lambda k: ("ia", "/v1/telemetria"),
        }
        async with _http(servico.url) as http:
            for rotulo, rota in rotas.items():
                for k in range(30):
                    papel, caminho = rota(k)
                    await medir(http, papel, rotulo, "GET", caminho)

    carga = asyncio.run(carregar())
    asyncio.run(ler())
    assert not medir.falhas, medir.falhas[:5]
    lentas = {r: round(medir.p(r, 0.95)) for r in medir.tempos if medir.p(r, 0.95) > P95_MS}
    assert not lentas, lentas

    pasta = tmp_path / "carteira"
    minhas = (n + 1) // 2
    with consumir.Datalake(servico.url, TOKENS["leitor_a"]) as d:
        inicio = time.perf_counter()
        primeira = d.sincronizar(pasta)
        tempo = time.perf_counter() - inicio
        assert primeira["baixadas"] == primeira["processos"] == minhas
        assert d.sincronizar(pasta)["baixadas"] == 0
    assert len(list(pasta.glob("0*.json"))) == minhas
    servico.conferir()
    mb = servico.banco.stat().st_size / 1e6
    _relatar(
        f"Base com {n} processos",
        f"Carga em {carga:.1f} s ({n / carga:.0f} capturas/s), banco com {mb:.0f} MB. O cliente "
        f"baixou a carteira de {minhas} fichas em {tempo:.1f} s; a segunda vez não baixou nada."
        f"\n\n{medir.tabela()}",
    )


def test_relacao_grande_nao_para_os_outros(servico: Servico) -> None:
    """Uma planilha inteira numa chamada (D-114), com robô enviando captura e cliente lendo; no
    dia seguinte, a mesma planilha não pode entrar na fila de novo."""
    n = min(800 * ESCALA, 5000)
    _cadastrar_clientes(servico.url)
    planilha = "Processo;CNPJ;Fonte\n" + "\n".join(
        f"{_cnj(f'{900_000 + i:07d}', '2024.8.20.0001')};11.222.333/0001-81;Certidão"
        for i in range(n)
    )
    medir = Medida()
    pronta = asyncio.Event()

    async def relacao(http: httpx.AsyncClient) -> tuple[float, float, dict[str, Any]]:
        cab = {"Authorization": f"Bearer {TOKENS['robo']}"}
        corpo = {"dados": planilha, "etiquetas": "planilha_grande"}
        tempos = []
        for _ in range(2):
            inicio = time.perf_counter()
            r = await http.post("/v1/relacoes", json=corpo, headers=cab, timeout=120)
            tempos.append(time.perf_counter() - inicio)
            assert r.status_code == 200, r.text[:500]
            contagem: dict[str, Any] = r.json()["contagem"]
            if len(tempos) == 1:
                assert contagem["novo"] == n
                pronta.set()
                await _esvaziar_fila(http, 60 + 60 * ESCALA)
        return tempos[0], tempos[1], contagem

    async def outros(http: httpx.AsyncClient) -> None:
        k = 0
        while not pronta.is_set():
            await medir(http, "robo", "robô: captura", "POST", "/v1/brutos", json=_captura(k))
            await medir(http, "leitor_a", "cliente: listar", "GET", "/v1/entidades")
            k += 1

    async def tudo() -> tuple[float, float, dict[str, Any]]:
        async with _http(servico.url) as http:
            resultado, _ = await asyncio.gather(relacao(http), outros(http))
            return resultado

    primeira, segunda, contagem = asyncio.run(tudo())
    assert not medir.falhas, medir.falhas[:5]
    assert contagem["repetido"] == n and contagem["novo"] == contagem["nova_busca"] == 0
    recebidas = "SELECT count(*) FROM brutos WHERE tipo = 'descoberta'"
    assert servico.ler(recebidas) == [(n,)]  # o reenvio não virou captura
    fichas = "SELECT count(*) FROM etiquetas WHERE etiqueta = 'planilha_grande'"
    assert servico.ler(fichas) == [(n,)]
    lentas = {r: round(medir.p(r, 0.95)) for r in medir.tempos if medir.p(r, 0.95) > P95_MS}
    assert not lentas, lentas
    servico.conferir()
    _relatar(
        f"Relação de {n} processos numa chamada",
        f"Cadastrada em {primeira:.1f} s com robô e cliente trabalhando ao mesmo tempo; reenviar "
        f"a mesma relação levou {segunda:.1f} s e não criou captura.\n\n{medir.tabela()}",
    )


def test_base_grande_com_robo_e_equipe(tmp_path: Path) -> None:
    """O dia a dia em cima de uma base grande (D-189): robô enviando, cliente lendo, e a equipe
    abrindo as telas que contam a base inteira."""
    n = 4_000 * ESCALA
    inicio = time.perf_counter()
    with base_grande.montar(tmp_path, n) as servico:
        carga = time.perf_counter() - inicio
        minhas = [
            r[0]
            for r in servico.ler(
                "SELECT entidade FROM etiquetas WHERE etiqueta = 'cliente_a' LIMIT 400"
            )
        ]
        equipe = {
            "o que fazer hoje": "/v1/curadoria/hoje",
            "telemetria": "/v1/telemetria",
            "resumo": "/v1/resumo",
            "o que falta": "/v1/faltas",
            "conflitos": "/v1/conflitos",
            "contagem": "/v1/analises/contagem?por=classe",
            "nota das fontes": "/v1/qualidade/fontes",
        }
        cliente = {
            "cliente: listar": "/v1/entidades",
            "cliente: buscar nome": "/v1/entidades?q=carla gomes",
            "cliente: buscar nos textos": "/v1/textos?q=penhora",
            "cliente: ficha": "/v1/entidades/{}",
            "cliente: intimações": "/v1/intimacoes?dias=30",
        }
        medir = Medida()
        fim = asyncio.Event()

        async def ler(http: httpx.AsyncClient, papel: str, rotas: dict[str, str]) -> None:
            for k in range(12):
                for rotulo, rota in rotas.items():
                    await medir(http, papel, rotulo, "GET", rota.format(minhas[k]))

        async def robo(http: httpx.AsyncClient) -> None:
            k = 0
            while not fim.is_set():
                await medir(http, "robo", "robô: captura", "POST", "/v1/brutos", json=_captura(k))
                k += 1
                await asyncio.sleep(0.1)

        async def tudo() -> None:
            async with _http(servico.url) as http:
                fundo = asyncio.create_task(robo(http))
                await asyncio.gather(ler(http, "ia", equipe), ler(http, "leitor_a", cliente))
                fim.set()
                await fundo
                await _esvaziar_fila(http, 60)

        asyncio.run(tudo())
        assert not medir.falhas, medir.falhas[:5]
        lentas = {r: round(medir.p(r, 0.95)) for r in medir.tempos if medir.p(r, 0.95) > P95_MS}
        assert not lentas, lentas
        assert servico.ler("SELECT count(*) FROM entidades")[0][0] >= n
        servico.conferir()
        mb = servico.banco.stat().st_size / 1e6
        _relatar(
            f"Dia a dia numa base de {n} processos",
            f"Base sintética montada em {carga:.0f} s, com {mb:.0f} MB. Robô, cliente e equipe ao "
            f"mesmo tempo.\n\n{medir.tabela()}",
        )
