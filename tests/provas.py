"""Provas críticas (D-199): tenta quebrar o serviço de verdade e o compara com a versão anterior.

    python -m tests.provas                     todas, contra a última versão publicada
    python -m tests.provas queda limites       só estas
    python -m tests.provas --contra v0.25.0    outra versão; ``--contra nenhuma`` pula a comparação
    python -m tests.provas --relatorio x.md    grava também em Markdown
    python -m tests.provas atualizacao_grande  100 mil processos, com medidas; só pelo nome

Cada prova sobe o próprio serviço, numa pasta própria, com dados inventados. Sai com erro se
alguma falhar. A que não pôde rodar nesta máquina aparece como ``pulada``, nunca como aprovada.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from datalake import troca
from datalake.backup import verificar as backup_verificar
from datalake.config import Settings
from datalake.copia import comparar

from . import base_grande
from .compatibilidade import avisadas, quebras
from .conftest import RAIZ, TOKENS, cabecalho
from .test_descoberta import _capa
from .test_esteira import CNJ, HTML
from .test_estresse import Servico, _cadastrar_clientes, _captura, _numero
from .test_mcp import ACEITA

PROCESSOS = 600  # da base que a versão anterior monta
MUITOS = 100_000  # e da base em que se mede quanto a atualização demora
PIOR_CASO = "0023"  # daqui até hoje, as maiores tabelas são refeitas
DEMORA = 300  # segundos com o serviço parado, na base grande
LENTO = 0.5  # menos que metade da velocidade anterior reprova
LEITORES = (1, 16)


class Pulada(Exception):
    """A máquina não deixa rodar esta prova."""


def exigir(condicao: object, motivo: str) -> None:
    if not condicao:
        raise AssertionError(motivo)


@dataclass
class Prova:
    nome: str
    titulo: str
    rodar: Callable[[Path], str]
    contra: bool = False  # precisa da versão anterior
    demorada: bool = False  # só pelo nome: tem um job dela no CI


PROVAS: list[Prova] = []


def prova(
    titulo: str, contra: bool = False, demorada: bool = False
) -> Callable[[Callable[[Path], str]], Callable[[Path], str]]:
    def guardar(f: Callable[[Path], str]) -> Callable[[Path], str]:
        PROVAS.append(Prova(f.__name__, titulo, f, contra, demorada))
        return f

    return guardar


# --- Apoio ------------------------------------------------------------------------------------


@contextmanager
def no_ar(pasta: Path, **env: str) -> Iterator[Servico]:
    pasta.mkdir(parents=True, exist_ok=True)
    s = Servico(pasta)
    s.env.update({f"DATALAKE_{k.upper()}": v for k, v in env.items()})
    s.subir()
    try:
        _cadastrar_clientes(s.url)
        yield s
    finally:
        s.parar()


def chamar(s: Servico, papel: str, metodo: str, rota: str, **kw: Any) -> httpx.Response:
    cab = {"Authorization": f"Bearer {TOKENS.get(papel, papel)}", **kw.pop("headers", {})}
    return httpx.request(metodo, s.url + rota, headers=cab, timeout=60, **kw)


def ferramenta(s: Servico, papel: str, metodo: str, **params: Any) -> dict[str, Any]:
    corpo = {"jsonrpc": "2.0", "id": 1, "method": metodo, "params": params}
    r = chamar(s, papel, "POST", "/mcp?perfil=completo", json=corpo, headers=ACEITA)
    exigir(r.status_code < 500, f"MCP {metodo}: {r.status_code} {r.text[:200]}")
    texto = r.text
    if "text/event-stream" in r.headers.get("content-type", ""):
        texto = next(li[5:] for li in texto.splitlines() if li.startswith("data:"))
    return {"http": r.status_code, **json.loads(texto)}


def juntos(n: int, f: Callable[[int], Any], vezes: int) -> list[Any]:
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(f, range(vezes)))


def esvaziar(s: Servico, limite: float = 90) -> None:
    fim = time.monotonic() + limite
    while chamar(s, "curador", "GET", "/v1/resumo").json()["na_fila"]:
        exigir(time.monotonic() < fim, "a fila não esvaziou")
        time.sleep(0.2)


def tudo_virou_ficha(s: Servico, aceitas: set[str]) -> None:
    esvaziar(s)
    fichas = {r[0] for r in s.ler("SELECT entidade FROM entidades WHERE consolidado IS NOT NULL")}
    exigir(aceitas <= fichas, f"{len(aceitas - fichas)} capturas aceitas não viraram ficha")
    s.conferir()


def contagem(s: Servico) -> dict[str, int]:
    """Linhas de cada tabela, menos as que o próprio uso alimenta."""
    fora = re.compile(r"sqlite_|busca|textos|uso|metric|alembic|auditoria|acessos")
    nomes = [r[0] for r in s.ler("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {n: s.ler(f'SELECT count(*) FROM "{n}"')[0][0] for n in nomes if not fora.search(n)}


# --- Um cliente e o outro ---------------------------------------------------------------------


@prova("Um cliente não vê nem percebe o processo do outro, por rota nem por ferramenta")
def isolamento(pasta: Path) -> str:
    with no_ar(pasta) as s:
        itens = [_captura(i) for i in range(12)]
        chamar(s, "robo", "POST", "/v1/brutos:lote", json={"itens": itens})
        esvaziar(s)
        alheio, ninguem = _numero(1), _numero(9_000)
        caminhos = httpx.get(s.url + "/openapi.json").json()["paths"]

        def sem_numero(texto: str, n: str) -> str:
            for parte in (n, re.sub(r"\D", "", n), f'"{n[:7]}"', f'"{n[8:10]}"'):
                texto = texto.replace(parte, "N")
            return texto

        rotas = 0
        for caminho, metodos in caminhos.items():
            if "get" not in metodos:
                continue
            nomes = [p["name"] for p in metodos["get"].get("parameters", []) if p["in"] == "query"]
            campos = [n for n in nomes if n in ("q", "entidade", "numeros", "numero", "processo")]
            if "{entidade}" not in caminho and not campos:
                continue
            respostas = []
            for n in (alheio, ninguem):
                rota = caminho.replace("{entidade}", n)
                rota = re.sub(r"\{[^}]+\}", "1", rota)
                filtro = {c: n for c in campos}
                r = chamar(s, "leitor_a", "GET", rota, params=filtro)
                respostas.append((r.status_code, sem_numero(r.text, n)))
            rotas += 1
            exigir(respostas[0] == respostas[1], f"{caminho} distingue o alheio: {respostas}")
        respostas = []
        for n in (alheio, ninguem):
            corpo = {"entidades": [n]}
            r = chamar(s, "leitor_a", "POST", "/v1/entidades:frescor", json=corpo)
            respostas.append((r.status_code, sem_numero(r.text, n)))
        exigir(respostas[0] == respostas[1], f"frescor distingue o alheio: {respostas}")
        tools = 0
        for t in ferramenta(s, "leitor_a", "tools/list")["result"]["tools"]:
            campos = [
                c
                for c in t["inputSchema"].get("properties", {})
                if c in ("numero", "numeros", "entidade", "consulta", "q", "texto")
            ]
            if not campos or not t.get("annotations", {}).get("readOnlyHint"):
                continue
            respostas = []
            for n in (alheio, ninguem):
                valores = {c: [n] if c == "numeros" else n for c in campos}
                r = ferramenta(s, "leitor_a", "tools/call", name=t["name"], arguments=valores)
                respostas.append(sem_numero(json.dumps(r, ensure_ascii=False), n))
            tools += 1
            exigir(respostas[0] == respostas[1], f"{t['name']} distingue o alheio: {respostas}")
        antes = contagem(s)
        escritas = 0
        for caminho, metodos in caminhos.items():
            for metodo in ("post", "put", "delete"):
                if metodo not in metodos or "oauth" in caminho or "conectar" in caminho:
                    continue
                rota = re.sub(r"\{[^}]+\}", "1", caminho.replace("{entidade}", alheio))
                r = chamar(s, "leitor_a", metodo.upper(), rota, json={})
                exigir(r.status_code < 500, f"{metodo} {caminho}: {r.status_code}")
                escritas += 1
        depois = contagem(s)
        mudou = {k: (antes.get(k), v) for k, v in depois.items() if antes.get(k) != v}
        exigir(not mudou, f"o leitor gravou: {mudou}")
        s.conferir()
        exigir(rotas > 8 and tools > 3, "a prova não achou as rotas e ferramentas que devia")
        return f"{rotas} rotas e {tools} ferramentas de leitura; {escritas} escritas sem efeito"


@prova("Código revogado para na chamada seguinte, por HTTP e por MCP")
def revogacao(pasta: Path) -> str:
    with no_ar(pasta) as s:
        novo = chamar(s, "curador", "POST", "/v1/compartilhamentos", json={"cliente": "a"}).json()
        token = str(novo["token"])
        exigir(chamar(s, token, "GET", "/v1/carteira").status_code == 200, "o código não entrou")
        exigir("result" in ferramenta(s, token, "tools/list"), "o código não entrou no MCP")
        ativos = chamar(s, "curador", "GET", "/v1/compartilhamentos").json()["ativos"]
        id_ = next(i["id"] for i in ativos if i.get("cliente") == "a")
        r = chamar(s, "curador", "POST", f"/v1/compartilhamentos/{id_}/revogar")
        exigir(r.status_code == 200, f"revogar: {r.status_code}")
        exigir(chamar(s, token, "GET", "/v1/carteira").status_code == 401, "HTTP seguiu aberto")
        corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        r = chamar(s, token, "POST", "/mcp", json=corpo, headers=ACEITA)
        exigir(r.status_code == 401, f"MCP seguiu aberto: {r.status_code}")
        return "401 nos dois na chamada seguinte"


# --- Dado perdido ou trocado ------------------------------------------------------------------


def _filhos(s: Servico) -> list[str]:
    """Os processos que o serviço abriu, onde há ``/proc`` para ver."""
    assert s.processo
    lista = Path(f"/proc/{s.processo.pid}/task/{s.processo.pid}/children")
    return lista.read_text().split() if lista.exists() else []


@prova("Queda sem aviso (kill -9), 4 vezes: nada do que foi aceito se perde nem fica para trás")
def queda(pasta: Path) -> str:
    with no_ar(pasta) as s:
        aceitas: set[str] = set()
        for volta in range(4):

            def enviar(i: int, volta: int = volta) -> None:
                corpo = _captura(1000 * volta + i)
                try:
                    r = chamar(s, "robo", "POST", "/v1/brutos", json=corpo)
                except httpx.TransportError:
                    return
                if r.status_code == 202:
                    aceitas.add(corpo["chave"].split(":")[1])

            with ThreadPoolExecutor(16) as ex:
                antes = len(aceitas)
                envios = [ex.submit(enviar, i) for i in range(200)]
                while len(aceitas) < antes + 40:
                    time.sleep(0.005)
                parsers = _filhos(s)
                s.parar(signal.SIGKILL)
                for e in envios:
                    e.result()
            fim = time.monotonic() + 5
            while vivos := [p for p in parsers if Path(f"/proc/{p}").exists()]:
                exigir(time.monotonic() < fim, f"processos de parser ficaram para trás: {vivos}")
                time.sleep(0.05)
            s.subir()
        tudo_virou_ficha(s, aceitas)
        return f"{len(aceitas)} capturas aceitas, 0 perdidas"


@prova("Pasta com 2 mil arquivos: passa do limite por minuto, cai no meio, continua e nada repete")
def pasta_grande(pasta: Path) -> str:
    programa = "import sys; from datalake.api.datalake import main; sys.exit(main(sys.argv[1:]))"
    arquivos, raiz = 2_000, pasta / "acervo"
    raiz.mkdir(parents=True)
    for i in range(arquivos):
        (raiz / f"{_numero(i)}.html").write_text(HTML.replace(CNJ, _numero(i)), encoding="utf-8")
    with no_ar(pasta / "s", limite_por_minuto="10") as s:
        corpo = {"agente": "pc", "permissoes": ["enviar"]}
        acesso = chamar(s, "curador", "POST", "/v1/compartilhamentos", json=corpo).json()["token"]
        env = {**os.environ, "DATALAKE_URL": s.url, "DATALAKE_TOKEN": acesso}

        def rodar(*args: str) -> subprocess.Popen[str]:
            comando = [sys.executable, "-c", programa, *args]
            saida = subprocess.PIPE
            return subprocess.Popen(
                comando, cwd=raiz, env=env, stdout=saida, stderr=subprocess.STDOUT, text=True
            )

        for args in (("ligar", "--endereco", s.url), ("olhar",)):
            texto = (p := rodar(*args)).communicate(timeout=120)[0]
            exigir(p.returncode == 0, texto[-500:])
        enviados = raiz / ".datalake/enviados.jsonl"
        caiu = rodar("enviar", "--confirmado")
        while caiu.poll() is None and not (enviados.exists() and enviados.stat().st_size):
            time.sleep(0.005)
        caiu.kill()
        caiu.communicate()
        foram = len(enviados.read_text(encoding="utf-8").splitlines())
        exigir(0 < foram < arquivos, f"não caiu no meio: {foram} de {arquivos}")
        texto = (p := rodar("enviar", "--confirmado")).communicate(timeout=300)[0]
        exigir(p.returncode == 0, texto[-500:])
        exigir("passou do limite por minuto" in texto, "não bateu no limite")
        tudo_virou_ficha(s, {_numero(i) for i in range(arquivos)})
        [(linhas, chaves)] = s.ler("SELECT count(*), count(DISTINCT chave) FROM brutos")
        exigir(linhas == chaves == arquivos, f"{linhas} capturas de {chaves} processos")
        return f"caiu com {foram} enviados; {arquivos} fichas, nenhuma repetida"


@prova("A mesma captura 200 vezes é uma só, e captura velha não apaga a nova")
def repeticao(pasta: Path) -> str:
    with no_ar(pasta) as s:
        igual = _captura(2)
        situacoes = juntos(
            50, lambda _: chamar(s, "robo", "POST", "/v1/brutos", json=igual).json()["status"], 200
        )
        exigir(Counter(situacoes)["novo"] == 1, f"{Counter(situacoes)}")
        n = _numero(6)
        for quando, vara in (("2025-05-02", "9ª Vara Cível de Natal"), ("2024-05-02", "1ª Vara")):
            capa = {**_capa(n), "orgao_julgador": vara}
            corpo = {"chave": f"jusbr:{n}:captura", "conteudo": capa}
            corpo["capturado_em"] = f"{quando}T10:00:00Z"
            exigir(
                chamar(s, "robo", "POST", "/v1/brutos", json=corpo).status_code == 202, "recusou"
            )
        tudo_virou_ficha(s, {n, _numero(2)})
        ficha = chamar(s, "curador", "GET", f"/v1/entidades/{n}?formato=simples").text
        exigir("9ª Vara Cível" in ficha or "1ª Vara" not in ficha, "a captura velha venceu")
        return "1 nova e 199 repetidas; a mais recente prevalece"


@prova("Backup tirado durante a carga abre em outro lugar, com tudo o que já estava pronto")
def backup(pasta: Path) -> str:
    with no_ar(pasta / "a") as s:
        chamar(
            s, "robo", "POST", "/v1/brutos:lote", json={"itens": [_captura(i) for i in range(60)]}
        )
        esvaziar(s)
        with ThreadPoolExecutor(4) as ex:
            carga = [
                ex.submit(chamar, s, "robo", "POST", "/v1/brutos", json=_captura(100 + i))
                for i in range(120)
            ]
            subprocess.run(s.comando("backup"), env=s.env, check=True, capture_output=True)
            for c in carga:
                c.result()
        copia = max((pasta / "a" / "backups").iterdir(), key=lambda p: p.stat().st_mtime)
        (pasta / "b").mkdir()
        outro = Servico(pasta / "b")
        subprocess.run(
            outro.comando("restaurar", str(copia)), env=outro.env, check=True, capture_output=True
        )
        outro.subir()
        try:
            tudo_virou_ficha(outro, {_numero(i) for i in range(60)})
            total = outro.ler("SELECT count(*) FROM entidades")[0][0]
        finally:
            outro.parar()
        esvaziar(s)
        s.conferir()
        return f"restaurado com {total} fichas"


@prova("Queda no meio da ida para a base auxiliar, 4 vezes: toda ficha volta igual, sem buraco")
def reciclagem(pasta: Path) -> str:
    """D-303: copia, confere e só então remove. O kill -9 cai em qualquer ponto disso."""
    contas = ("brutos", "limpos", "eventos", "lacunas", "textos")

    def ler(sql: str) -> list[Any]:
        with closing(sqlite3.connect(s.banco, timeout=30)) as conn:
            return conn.execute(sql).fetchall()

    def guardar() -> None:
        with suppress(httpx.TransportError):  # a queda corta esta chamada
            chamar(s, "curador", "POST", "/v1/manutencao")

    with base_grande.montar(pasta, 500) as s:
        nomes = [n for (n,) in ler("SELECT entidade FROM entidades ORDER BY entidade")]
        de = {t: ler(f"SELECT count(*) FROM {t}") for t in contas}

        def fichas() -> dict[str, Any]:
            lidas = {}
            for n in nomes:
                r = chamar(s, "curador", "GET", f"/v1/entidades/{n}")
                exigir(r.status_code == 200, f"{n} respondeu {r.status_code}: {r.text[:200]}")
                lidas[n] = r.json()["consolidado"]
            return lidas

        antes = fichas()
        s.parar()
        with closing(sqlite3.connect(s.banco)) as conn, conn:
            for coluna in ("recebido_em", "ultimo_recebimento", "visto_em", "processado_em"):
                conn.execute(f"UPDATE brutos SET {coluna} = {coluna} - 400 * 86400")
            conn.execute("UPDATE etiquetas SET criado_em = 1")
            conn.execute("DELETE FROM leituras")
            conn.execute("DELETE FROM acompanhamentos")
            conn.execute("INSERT INTO tamanhos VALUES ('2024-01-01', 1, 1)")
        quantos = "SELECT count(*) FROM guardados"
        for _ in range(4):
            [(havia,)] = ler(quantos)
            with closing(sqlite3.connect(s.banco)) as conn, conn:
                # Uma leva por semana: sem isto, a rodada seguinte não teria o que fazer.
                conn.execute("UPDATE guardados SET desde = desde - 8 * 86400")
            s.subir()
            with ThreadPoolExecutor(1) as ex:
                ida = ex.submit(guardar)
                fim = time.monotonic() + 30
                while ler(quantos)[0][0] < havia + 60:
                    exigir(time.monotonic() < fim, "a ida para a auxiliar não andou")
                    time.sleep(0.002)
                s.parar(signal.SIGKILL)
                ida.result()
        [(no_meio,)] = ler(quantos)
        exigir(no_meio < len(nomes), "tudo já tinha ido: a queda não caiu no meio")
        s.subir()
        depois = fichas()
        [(restam,)] = ler(quantos)
        exigir(restam == 0, f"{restam} processos não voltaram ao serem abertos")
        mudou = [n for n in nomes if antes[n] != depois[n]]
        exigir(not mudou, f"{len(mudou)} fichas voltaram diferentes: {mudou[:3]}")
        para = {t: ler(f"SELECT count(*) FROM {t}") for t in contas}
        exigir(de == para, f"linhas antes {de} e depois {para}")
        return f"{no_meio} de {len(nomes)} tinham ido quando caiu, e todos voltaram iguais"


@prova("Disco cheio: recusa clara, leitura de pé, e a fila retoma sozinha")
def disco(pasta: Path) -> str:
    raiz = [] if os.geteuid() == 0 else ["sudo", "-n"]
    volume = pasta / "volume"
    volume.mkdir(parents=True)
    opcoes = f"size=48m,uid={os.getuid()},gid={os.getgid()}"
    montar = [*raiz, "mount", "-t", "tmpfs", "-o", opcoes, "tmpfs", str(volume)]
    try:
        subprocess.run(montar, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Pulada("sem permissão para montar um volume pequeno") from exc
    try:
        with no_ar(volume, pipeline_backoff_seconds="0.2") as s:
            calco = volume / "calco"
            chamar(s, "robo", "POST", "/v1/brutos", json=_captura(0))
            esvaziar(s)
            aceitas, recusas = {_numero(0)}, Counter[int]()
            sorte = random.Random(7)
            calco.write_bytes(b"x" * (shutil.disk_usage(volume).free - 6_000_000))
            for i in range(1, 80):
                corpo = _captura(4 * i + 2)  # JSON
                corpo["conteudo"]["enchimento"] = sorte.randbytes(150_000).hex()
                r = chamar(s, "robo", "POST", "/v1/brutos", json=corpo)
                recusas[r.status_code] += 1
                if r.status_code == 202:
                    aceitas.add(corpo["chave"].split(":")[1])
                elif r.status_code == 507:
                    exigir("Retry-After" in r.headers and "disco" in r.text, r.text[:200])
            exigir(recusas[507] and set(recusas) <= {202, 507}, f"respostas: {dict(recusas)}")
            r = chamar(s, "curador", "GET", f"/v1/entidades/{_numero(0)}")
            exigir(r.status_code == 200, f"a leitura caiu com o disco cheio: {r.status_code}")
            calco.unlink()
            tudo = {r[0].split(":")[1] for r in s.ler("SELECT chave FROM brutos")}
            exigir(aceitas <= tudo, "uma captura aceita não está no banco")
            fim = time.monotonic() + 90
            while s.ler("SELECT count(*) FROM brutos WHERE estado = 'recebido'")[0][0]:
                exigir(time.monotonic() < fim, "a fila não retomou")
                time.sleep(0.3)
            exigir(s.ler("PRAGMA integrity_check") == [("ok",)], "banco corrompido")
            return f"{recusas[507]} recusas com 507; {len(aceitas)} aceitas, todas publicadas"
    finally:
        subprocess.run([*raiz, "umount", "-l", str(volume)], check=False, capture_output=True)


# --- Limites ----------------------------------------------------------------------------------


@prova("Corrida contra os limites: 40 pedidos juntos não passam do combinado")
def limites(pasta: Path) -> str:
    with no_ar(pasta, solicitacoes_diretas_por_dia="10") as s:
        acesso = "/v1/compartilhamentos"
        corpo: dict[str, Any] = {"cliente": "corre", "pedidos": "direto"}
        cliente = str(chamar(s, "curador", "POST", acesso, json=corpo).json()["token"])
        corpo = {"agente": "robozinho", "permissoes": ["enviar", "ler"], "por_dia": 5}
        agente = str(chamar(s, "curador", "POST", acesso, json=corpo).json()["token"])
        envios = Counter(
            juntos(
                40,
                lambda i: (
                    chamar(s, agente, "POST", "/v1/brutos", json=_captura(200 + i)).status_code
                ),
                40,
            )
        )
        exigir(envios[202] == 5, f"agente com 5 por dia: {dict(envios)}")
        juntos(
            40,
            lambda i: chamar(
                s, cliente, "POST", "/v1/processos", json={"numeros": [_numero(100 + i)]}
            ),
            40,
        )
        diretos = s.ler("SELECT count(*) FROM pedidos")[0][0]
        exigir(0 < diretos <= 10, f"{diretos} peças pedidas direto, o limite é 10")
        itens = [
            {"entidade": _numero(400 + i), "peca": "capa", "sistema": "pje"} for i in range(50)
        ]
        chamar(s, "ia", "POST", "/v1/pedidos:lote", json={"itens": itens})

        def reservar(i: int) -> list[int]:
            corpo = {"sistema": "pje", "worker": f"w{i}", "n": 3}
            r = chamar(s, "robo", "POST", "/v1/pedidos:reservar", json=corpo)
            return [p["id"] for p in r.json()["pedidos"]]

        ids = [i for lista in juntos(40, reservar, 40) for i in lista]
        exigir(ids and len(ids) == len(set(ids)), "um pedido saiu para dois robôs")
        s.conferir()
        return f"5 de 5 envios, {diretos} de 10 peças diretas, {len(ids)} reservas sem repetir"


@prova("Código errado em série e excesso por minuto são freados; quem é de casa continua")
def freio(pasta: Path) -> str:
    with no_ar(pasta, limite_por_minuto="200", falhas_por_minuto="30") as s:
        # As duas contas são por minuto cheio: a virada vem antes da primeira chamada contada.
        if (segundo := time.time() % 60) > 40:
            time.sleep(60.5 - segundo)
        for papel in ("ia", "leitor_a"):
            exigir(chamar(s, papel, "GET", "/v1/quem-sou").status_code == 200, "não entrou")
        errados = Counter(
            juntos(
                20,
                lambda i: chamar(s, f"chute-{i:040d}", "GET", "/v1/quem-sou").status_code,
                200,
            )
        )
        exigir(errados[401] <= 50 and errados[429] >= 150, f"códigos errados: {dict(errados)}")
        exigir(chamar(s, "ia", "GET", "/v1/quem-sou").status_code == 200, "barrou quem é de casa")
        uso = juntos(20, lambda _: chamar(s, "leitor_a", "GET", "/v1/carteira"), 230)
        contas = Counter(r.status_code for r in uso)
        lentas = sum("X-Datalake-Lento" in r.headers for r in uso)
        exigir(contas == {200: 230}, f"passar do limite não é erro (D-299): {dict(contas)}")
        exigir(lentas == 31, f"limite de 200 com 1 já usada: {lentas} lentas")
        return f"{errados[429]} de 200 chutes barrados; 230 chamadas atendidas, 31 devagar"


@prova("um cliente com 30 conexões sem parar não deixa os outros lentos")
def abusivo(pasta: Path) -> str:
    with no_ar(pasta, limite_por_minuto="120") as s:
        carteira = "/v1/entidades?limite=50"

        def medir(vezes: int) -> list[float]:
            tempos = []
            with httpx.Client(base_url=s.url, headers=cabecalho("leitor_b"), timeout=30) as http:
                for _ in range(vezes):
                    inicio = time.perf_counter()
                    exigir(http.get(carteira).status_code == 200, "o vizinho não foi atendido")
                    tempos.append((time.perf_counter() - inicio) * 1000)
                    time.sleep(0.1)
            return sorted(tempos)

        medir(5)
        sozinho = medir(25)
        parar = threading.Event()
        respostas: list[httpx.Response] = []

        def abusar() -> None:
            with httpx.Client(base_url=s.url, headers=cabecalho("leitor_a"), timeout=60) as http:
                while not parar.is_set():
                    respostas.append(http.get(carteira))

        conexoes = [threading.Thread(target=abusar) for _ in range(30)]
        for c in conexoes:
            c.start()
        junto = medir(60)
        parar.set()
        for c in conexoes:
            c.join(60)
        contas = Counter(r.status_code for r in respostas)
        lentas = sum("X-Datalake-Lento" in r.headers for r in respostas)
        antes, meio, pior = sozinho[12], junto[30], junto[56]
        exigir(set(contas) == {200}, f"o abusivo só fica lento: {dict(contas)}")
        exigir(lentas > 0, "o abusivo não ficou lento")
        exigir(meio < 3 * antes + 30, f"vizinho: de {antes:.0f} para {meio:.0f} ms")
        exigir(pior < 500, f"vizinho no pior momento: {pior:.0f} ms")
        return (
            f"vizinho {antes:.0f} ms sozinho, {meio:.0f} junto; {lentas} de {len(respostas)} lentas"
        )


@prova("400 conexões que começam um envio e param não prendem o serviço")
def paradas(pasta: Path) -> str:
    with no_ar(pasta, corpo_parado_seconds="2") as s:
        cab = f"POST /v1/brutos HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKENS['robo']}\r\n"
        abertas = []
        for _ in range(400):
            c = socket.create_connection(("127.0.0.1", s.porta), timeout=10)
            c.sendall(cab.encode() + b"Content-Length: 1000\r\n\r\n{")
            abertas.append(c)
        inicio = time.perf_counter()
        exigir(httpx.get(s.url + "/ready", timeout=10).status_code == 200, "/ready caiu")
        pronto = time.perf_counter() - inicio
        fechadas = 0
        fim = time.monotonic() + 15
        for c in abertas:
            c.settimeout(max(0.01, fim - time.monotonic()))
            with suppress(OSError):
                fechadas += b" 408 " in c.recv(4096)
            c.close()
        exigir(fechadas == 400, f"só {fechadas} de 400 foram fechadas com 408")
        exigir(pronto < 3, f"/ready levou {pronto:.1f} s")
        s.conferir()
        return f"/ready em {pronto * 1000:.0f} ms com as 400 abertas; todas fechadas com 408"


# --- Entrada hostil ---------------------------------------------------------------------------


@prova("Corpo torto, fundo ou enorme é recusado com clareza")
def entrada(pasta: Path) -> str:
    chave = f"jusbr:{_numero(2)}:captura".encode()
    dentro = b'{"chave":"' + chave + b'","conteudo":'
    tortos = {
        "quebrado": b"{",
        "vazio": b"",
        "100 mil níveis": dentro + b"[" * 100_000 + b"]" * 100_000 + b"}",
        "UTF-8 inválido": b'{"chave":"\xff\xfe"}',
        "inteiro de 5 mil dígitos": dentro + b'{"n":' + b"9" * 5000 + b"}}",
        "70 MB": b"a" * 70_000_000,
        "data no futuro": dentro + b'"x","capturado_em":"2099-01-01T00:00:00Z"}',
    }
    with no_ar(pasta) as s:
        pior = 0.0
        for nome, corpo in tortos.items():
            inicio = time.perf_counter()
            cab = {"Content-Type": "application/json"}
            try:
                status = chamar(
                    s, "robo", "POST", "/v1/brutos", content=corpo, headers=cab
                ).status_code
            except httpx.WriteError:
                status = 413  # o serviço recusou e fechou enquanto o corpo ainda subia
            pior = max(pior, time.perf_counter() - inicio)
            exigir(400 <= status < 500, f"{nome}: {status}")
        exigir(s.ler("SELECT count(*) FROM brutos")[0][0] == 0, "um corpo torto entrou")
        s.conferir()
        return f"{len(tortos)} recusados; o mais demorado, {pior:.1f} s"


@prova("Ferramenta com argumento inventado ou de tipo errado diz o que está errado")
def argumentos(pasta: Path) -> str:
    with no_ar(pasta) as s:
        vistas = 0
        for papel in ("leitor_a", "ia", "curador"):
            for t in ferramenta(s, papel, "tools/list")["result"]["tools"]:
                ensaio = {"name": t["name"], "arguments": {"parametro_inventado": 1}}
                r = ferramenta(s, papel, "tools/call", **ensaio)
                texto = json.dumps(r, ensure_ascii=False)
                erro = "error" in r or r.get("result", {}).get("isError")
                exigir(erro, f"{t['name']} aceitou calada um argumento inventado")
                exigir("parametro_inventado" in texto, f"{t['name']}: {texto[:200]}")
                exigir("Traceback" not in texto, f"{t['name']} mostrou o erro interno")
                vistas += 1
        s.conferir()
        return f"{vistas} chamadas, todas com o nome do argumento errado"


@prova("Consulta SQL sem fim ou gulosa não derruba nem atrasa a ficha")
def sql(pasta: Path) -> str:
    # As três primeiras gastam tempo ou memória: conforme a versão, o SQLite recusa ou resolve
    # com pouco. As outras são proibidas.
    ruins = (
        "with recursive x(n) as (select 1 union all select n+1 from x) select sum(n) from x",
        "select length(printf('%.*c',900000000,'x'))",
        "select replace(hex(zeroblob(100000000)),'0','aaaaaaaaaa')",
        "select * from auditoria",
        "delete from processos",
        "select load_extension('x')",
    )
    with no_ar(pasta, consulta_sql="ia", consulta_sql_segundos="2") as s:
        chamar(s, "robo", "POST", "/v1/brutos", json=_captura(0))
        esvaziar(s)
        with ThreadPoolExecutor(24) as ex:
            consultas = [
                ex.submit(chamar, s, "ia", "POST", "/v1/consultas:sql", json={"sql": q})
                for q in ruins * 4
            ]
            tempos = []
            while not all(c.done() for c in consultas):
                inicio = time.perf_counter()
                r = chamar(s, "leitor_a", "GET", f"/v1/entidades/{_numero(0)}")
                exigir(r.status_code == 200, f"a ficha caiu: {r.status_code}")
                tempos.append(time.perf_counter() - inicio)
        for q, c in zip(ruins * 4, consultas, strict=True):
            aceitas = {422, 429} | ({200} if "'x'" in q or "zeroblob" in q else set())
            exigir(c.result().status_code in aceitas, f"{q}: {c.result().status_code}")
        assert s.processo
        estado = Path(f"/proc/{s.processo.pid}/status").read_text()
        pico = int(estado.split("VmHWM:")[1].split()[0]) // 1024
        exigir(pico < 1200, f"pico de {pico} MB")
        p95 = sorted(tempos)[int(len(tempos) * 0.95)]
        exigir(p95 < 2, f"a ficha levou {p95:.1f} s durante as consultas")
        s.conferir()
        return (
            f"24 consultas ruins contidas; ficha com p95 de {p95 * 1000:.0f} ms; pico de {pico} MB"
        )


# --- Contra a versão anterior -----------------------------------------------------------------


class Anterior:
    """A versão publicada: o código dela e uma base que ela mesma montou."""

    rotulo = ""
    codigo = Path()
    base = Path()

    @classmethod
    def preparar(cls, pedido: str | None, pasta: Path) -> None:
        rotulo = pedido or ultima_versao()
        if not subprocess.run(
            ["git", "rev-parse", "-q", "--verify", f"refs/tags/{rotulo}"],
            cwd=RAIZ,
            capture_output=True,
        ).stdout:
            busca = [
                "git",
                "fetch",
                "-q",
                "--depth",
                "1",
                "origin",
                f"refs/tags/{rotulo}:refs/tags/{rotulo}",
            ]
            subprocess.run(busca, cwd=RAIZ, check=True)
        cls.rotulo, cls.codigo, cls.base = rotulo, pasta / "codigo", pasta / "base"
        cls.codigo.mkdir(parents=True)
        arquivo = subprocess.run(
            ["git", "archive", rotulo, "src", "pacotes"], cwd=RAIZ, check=True, capture_output=True
        )
        subprocess.run(["tar", "x", "-C", str(cls.codigo)], input=arquivo.stdout, check=True)
        # O número é o do pacote instalado, que aqui é o da nova: sem isto, ela se anotaria errado.
        dela = cls.codigo / "src" / f"datalake-{rotulo[1:]}.dist-info"
        dela.mkdir()
        dados = f"Metadata-Version: 2.1\nName: datalake\nVersion: {rotulo[1:]}\n"
        (dela / "METADATA").write_text(dados, encoding="utf-8")
        with base_grande.montar(cls.base, PROCESSOS, env=cls.env()):
            pass

    @classmethod
    def env(cls) -> dict[str, str]:
        """O código e as regras dela: como na imagem, um não anda sem o outro."""
        return {
            "PYTHONPATH": str(cls.codigo / "src"),
            "DATALAKE_PACOTES": str(cls.codigo / "pacotes" / "juridico"),
        }

    @classmethod
    def servico(cls, pasta: Path, anterior: bool) -> Servico:
        shutil.copytree(cls.base, pasta)
        s = Servico(pasta)
        if anterior:
            s.env |= cls.env()
        return s


def ultima_versao() -> str:
    saida = subprocess.run(
        ["git", "ls-remote", "--tags", "origin", "v*"], cwd=RAIZ, check=True, capture_output=True
    ).stdout.decode()
    versoes = re.findall(r"refs/tags/v(\d+)\.(\d+)\.(\d+)$", saida, re.M)
    exigir(versoes, "nenhuma versão publicada")
    return "v" + ".".join(map(str, max(tuple(map(int, v)) for v in versoes)))


@prova("Atualizar por cima da versão anterior não tira nenhum campo de nenhuma ficha", contra=True)
def atualizacao(pasta: Path) -> str:
    s = Anterior.servico(pasta / "a", anterior=False)
    antes = pasta / "antes.db"
    shutil.copy2(s.banco, antes)
    s.subir()
    try:
        esvaziar(s)
        # Versão que acrescenta algo a toda ficha faz de todas uma ficha que acabou de mudar.
        with closing(sqlite3.connect(s.banco, timeout=30)) as conn, conn:
            conn.execute("UPDATE entidades SET mudou_em = mudou_em - 60 * 86400")
        feito = chamar(s, "curador", "POST", "/v1/manutencao").json()
        compactas = s.ler("SELECT count(*) FROM entidades WHERE typeof(consolidado) = 'blob'")[0][0]
        exigir(compactas, f"nenhuma ficha parada foi compactada: {feito}")
        d = comparar(antes, s.banco)
        exigir(d.fichas >= PROCESSOS, f"a base anterior tem só {d.fichas} fichas")
        perdas = d.perdidos | d.menores
        exigir(not perdas, f"{len(perdas)} fichas perderam algo: {list(perdas.items())[:3]}")
        s.conferir()
    finally:
        s.parar()
    return f"{d.fichas} fichas da {Anterior.rotulo} conferidas, {compactas} já compactadas"


@prova("Cair no meio da atualização: na subida seguinte ela termina e a base abre", contra=True)
def atualizacao_interrompida(pasta: Path) -> str:
    s = Anterior.servico(pasta / "a", anterior=False)
    total = s.ler("SELECT count(*) FROM entidades")[0][0]
    for espera in (0.6, 0.9, 1.2, 1.6, 2.2):
        with s.registro.open("ab") as saida:
            p = subprocess.Popen(s.comando("serve"), env=s.env, stdout=saida, stderr=saida)
        time.sleep(espera)
        p.kill()
        p.wait()
    s.subir()
    try:
        esvaziar(s)
        exigir(s.ler("SELECT count(*) FROM entidades")[0][0] == total, "faltam fichas")
        s.conferir()
    finally:
        s.parar()
    return f"5 quedas durante a subida; as {total} fichas continuam lá"


@prova(
    "Voltar à versão anterior dias depois leva junto o que chegou, e ela abre e serve tudo",
    contra=True,
)
def voltar(pasta: Path) -> str:
    antiga = Anterior.servico(pasta / "a", anterior=True)
    antiga.subir()  # anota na auditoria que esteve no ar, como na VPS
    antiga.parar()
    s = Servico(antiga.pasta)
    s.subir()
    try:
        esvaziar(s)
        prazo = time.monotonic() + 120
        while (chamar(s, "ia", "GET", "/v1/curadoria/hoje").json()["atualizacao"] or {}).get(
            "relendo"
        ):
            exigir(time.monotonic() < prazo, "as fichas não acabaram de ser refeitas")
            time.sleep(0.5)
        depois = [_numero(n) for n in range(800_000, 800_030)]
        for i in range(800_000, 800_030):
            corpo = _captura(i) | {"etiquetas": "cliente_z"}
            chamar(s, "robo", "POST", "/v1/brutos", json=corpo).raise_for_status()
        esvaziar(s)
        chamar(s, "ia", "GET", f"/v1/entidades/{depois[0]}").raise_for_status()
    finally:
        s.parar()
    conta = "SELECT (SELECT count(*) FROM brutos), (SELECT count(*) FROM entidades)"
    antes, inicio = s.ler(conta), time.monotonic()
    feito = subprocess.run(
        [*s.comando("voltar"), Anterior.rotulo, "--sim"],
        env=s.env,
        capture_output=True,
        text=True,
        check=False,
    )
    durou = time.monotonic() - inicio
    exigir(feito.returncode == 0, f"não voltou: {feito.stdout}{feito.stderr}")
    exigir(f"versão {Anterior.rotulo[1:]}" in feito.stdout, f"voltou para outra: {feito.stdout}")
    antiga.subir()
    try:
        esvaziar(antiga)
        exigir(antiga.ler(conta) == antes, f"havia {antes} e ficou {antiga.ler(conta)}")
        for n in depois:
            chamar(antiga, "ia", "GET", f"/v1/entidades/{n}").raise_for_status()
        achadas = chamar(antiga, "ia", "GET", "/v1/entidades?etiqueta=cliente_z&limite=50").json()
        exigir(len(achadas["itens"]) == len(depois), "faltam os que chegaram depois")
        antiga.conferir()
    finally:
        antiga.parar()
    return (
        f"{antes[0][1]} fichas e {antes[0][0]} capturas na {Anterior.rotulo} depois de voltar, com "
        f"as {len(depois)} que chegaram na versão nova; {durou:.1f} s parado"
    )


@contextmanager
def pico_de_disco(pasta: Path) -> Iterator[list[int]]:
    """Quanto a mais o disco chegou a ter ocupado."""
    pico, antes, fim = [0], shutil.disk_usage(pasta).used, threading.Event()

    def olhar() -> None:
        while not fim.wait(0.05):
            pico[0] = max(pico[0], shutil.disk_usage(pasta).used - antes)

    linha = threading.Thread(target=olhar, daemon=True)
    linha.start()
    try:
        yield pico
    finally:
        fim.set()
        linha.join()


DESCER = """
import sys
from alembic import command
from datalake.config import get_settings
from datalake.db import alembic_config
command.downgrade(alembic_config(get_settings()), sys.argv[1])
"""


@prova(
    "Com 100 mil processos, a mudança do banco cabe no disco previsto, sobrevive a quedas e não "
    "perde nada",
    contra=True,
    demorada=True,
)
def atualizacao_grande(pasta: Path) -> str:
    with base_grande.montar(pasta, MUITOS, env=Anterior.env()) as s:
        pass
    for nome in Anterior.env():
        s.env.pop(nome)
    s.env["DATALAKE_PACOTES"] = str(RAIZ / "pacotes" / "juridico")
    exigir(backup_verificar(s.banco)["brutos"], "a base ficou vazia")
    agora = Settings(database_url=f"sqlite+aiosqlite:///{s.banco}", tokens=[])
    if troca.pendente(agora) is None:
        # A versão nova não muda o banco: ensaia a mudança mais pesada que já houve.
        subprocess.run([sys.executable, "-c", DESCER, PIOR_CASO], env=s.env, check=True)
    mudanca = troca.pendente(agora)
    exigir(mudanca, "não há o que mudar")
    de, para = mudanca or ("", "")
    andamento = troca.Andamento(s.banco)
    antes = backup_verificar(s.banco)

    def mudar() -> subprocess.Popen[bytes]:
        with s.registro.open("ab") as saida:
            return subprocess.Popen(s.comando("migrate"), env=s.env, stdout=saida, stderr=saida)

    for etapa in ("copiando", "mudando", "conferindo"):  # morto no meio de cada uma
        p = mudar()
        while p.poll() is None and not (andamento.agora() or "").startswith(etapa):
            time.sleep(0.01)
        time.sleep(0.1)
        exigir(p.poll() is None, f"acabou antes da queda em {etapa}")
        p.kill()
        p.wait()
        exigir(backup_verificar(s.banco) == antes, f"a queda em {etapa} mexeu no banco")

    for resto in pasta.glob("*.nova*"):  # a da última queda não entra na conta do disco
        resto.unlink()
    precisa, _ = troca.espaco(s.banco)
    tamanho, inicio = s.banco.stat().st_size, time.monotonic()
    with pico_de_disco(pasta) as pico:
        exigir(mudar().wait() == 0, "a mudança falhou: " + s.registro.read_text()[-1500:])
    durou = time.monotonic() - inicio
    exigir(pico[0] > tamanho / 2, "não medi o disco")
    exigir(pico[0] < precisa, f"usou {pico[0] / 1e9:.1f} GB, e pedia {precisa / 1e9:.1f} GB")
    exigir(durou < DEMORA, f"{durou:.0f} s com o serviço parado")
    [guardado] = troca.guardados(s.banco)
    exigir(backup_verificar(guardado) == antes, "o banco guardado não é o de antes")
    d = comparar(guardado, s.banco)
    exigir(d.fichas >= MUITOS and not (d.perdidos or d.menores or d.valores), f"fichas: {d}"[:500])
    s.subir()
    try:
        s.conferir()
    finally:
        s.parar()
    # E o caminho de volta (D-297): o banco de agora, no formato de antes, com o que chegou depois.
    with closing(sqlite3.connect(s.banco)) as conn, conn:
        conn.execute("UPDATE etiquetas SET autor = 'depois' WHERE rowid % 2")
    conta = "SELECT (SELECT count(*) FROM brutos), (SELECT count(*) FROM entidades)"
    agora_ha, inicio = s.ler(conta), time.monotonic()
    comando = [*s.comando("voltar"), de, "--sim"]
    volta = subprocess.run(comando, env=s.env, capture_output=True, text=True, check=False)
    voltou = time.monotonic() - inicio
    exigir(volta.returncode == 0, f"não voltou: {volta.stdout}{volta.stderr}"[-1500:])
    exigir(voltou < DEMORA, f"{voltou:.0f} s para voltar")
    exigir(s.ler(conta) == agora_ha, "a volta perdeu linhas")
    exigir(troca.pendente(agora) == (de, para), "o banco não ficou no formato de antes")
    depois = s.ler("SELECT count(*) FROM etiquetas WHERE autor = 'depois'")[0][0]
    exigir(depois, "o que mudou depois de atualizar não veio junto")
    return (
        f"{d.fichas} fichas iguais, da {de} para a {para}: {tamanho / 1e9:.1f} GB em {durou:.0f} s "
        f"com o serviço parado, e {pico[0] / 1e9:.1f} GB a mais de disco (o previsto era até "
        f"{precisa / 1e9:.1f} GB). Três quedas no meio não tocaram no banco. "
        f"A volta levou {voltou:.0f} s e trouxe tudo"
    )


CONTRATO = """
import json, sys
from datalake.api import contrato
from datalake.api.app import create_app
from datalake.config import Settings
json.dump(contrato.montar(create_app(Settings(tokens=[]), tarefas=False)), sys.stdout)
"""


@prova("Quem usava a versão anterior continua servido: nenhuma quebra sem aviso", contra=True)
def contrato(pasta: Path) -> str:
    pasta.mkdir(parents=True, exist_ok=True)

    def ler(raiz: Path) -> dict[str, Any]:
        env = os.environ | {"PYTHONPATH": str(raiz / "src")}
        p = subprocess.run(
            [sys.executable, "-c", CONTRATO], cwd=pasta, env=env, check=True, capture_output=True
        )
        lido: dict[str, Any] = json.loads(p.stdout)
        return lido

    antes = ler(Anterior.codigo)
    achadas = quebras(antes, ler(RAIZ))
    avisos = avisadas((RAIZ / "docs" / "versoes.md").read_text(encoding="utf-8"))
    sem_aviso = [q for q in achadas if q.split(": ", 1)[0] not in avisos]
    exigir(not sem_aviso, "quebra o cliente e não está em Muda para o cliente: " + str(sem_aviso))
    return f"{len(antes['paths'])} rotas da {Anterior.rotulo}; {len(achadas)} quebras avisadas"


ROTAS = {
    "ficha": ("leitor_a", "/v1/entidades/{}"),
    "ficha simples": ("leitor_a", "/v1/entidades/{}?formato=simples"),
    "lista": ("leitor_a", "/v1/entidades?limite=50"),
    "andamentos": ("leitor_a", "/v1/entidades/{}/andamentos"),
    "novidades": ("leitor_a", "/v1/eventos?limite=50"),
    "carteira": ("leitor_a", "/v1/carteira"),
    "hoje": ("ia", "/v1/curadoria/hoje"),
}
TABELA: list[str] = []


@prova("Nenhuma leitura ficou bem mais lenta que na versão anterior", contra=True)
def velocidade(pasta: Path) -> str:
    """As duas versões no ar ao mesmo tempo, medidas uma de cada vez e em vezes alternadas.

    Primeiro com as duas refazendo todas as fichas (D-298), e depois em repouso: só a versão que
    muda regras refaz, e medida assim perderia para a outra parada.
    """
    velha, nova = Anterior.servico(pasta / "v", True), Anterior.servico(pasta / "n", False)
    for s in (velha, nova):
        with closing(sqlite3.connect(s.banco)) as c, c:
            c.execute("UPDATE entidades SET regras_sha = 'outra'")
    try:
        # Juntas: subindo uma depois da outra, a primeira quase acabava antes de a medida começar.
        with ThreadPoolExecutor(2) as ao_mesmo_tempo:
            list(ao_mesmo_tempo.map(Servico.subir, (velha, nova)))
        esvaziar(nova)
        esvaziar(velha)
        numeros = [r[0] for r in nova.ler("SELECT entidade FROM etiquetas ORDER BY 1 LIMIT 100")]

        async def medir(s: Servico, rota: str, papel: str, n: int, segundos: float) -> float:
            cab = {"Authorization": f"Bearer {TOKENS[papel]}"}
            feitas = 0
            async with httpx.AsyncClient(base_url=s.url, headers=cab, timeout=60) as http:
                await http.get(rota.format(numeros[0]))
                fim = time.perf_counter() + segundos

                async def leitor(i: int) -> None:
                    nonlocal feitas
                    while time.perf_counter() < fim:
                        i += 1
                        r = await http.get(rota.format(numeros[i % len(numeros)]))
                        exigir(r.status_code in (200, 404), f"{rota}: {r.status_code}")
                        feitas += 1

                inicio = time.perf_counter()
                await asyncio.gather(*(leitor(i) for i in range(n)))
                return feitas / (time.perf_counter() - inicio)

        def comparar(
            rota: str, papel: str, n: int, segundos: float, voltas: int = 1
        ) -> tuple[float, float]:
            v, a, parte = 0.0, 0.0, 1 / (2 * voltas)
            # O que a máquina fizer à parte pesa nas duas.
            for s in (velha, nova, nova, velha) * voltas:
                x = asyncio.run(medir(s, rota, papel, n, segundos)) * parte
                v, a = (v + x, a) if s is velha else (v, a + x)
            return v, a

        TABELA[:] = [
            f"| Leitura | Juntos | {Anterior.rotulo} | Esta versão | Diferença |",
            "|---|---:|---:|---:|---:|",
        ]
        lentas = []

        def refazendo(s: Servico) -> bool:
            return bool(s.ler("SELECT 1 FROM entidades WHERE regras_sha = 'outra' LIMIT 1"))

        def medidas() -> Iterator[tuple[str, str, str, int]]:
            papel, rota = ROTAS["ficha"]
            yield "ficha, refazendo as outras", papel, rota, 1
            exigir(refazendo(velha) and refazendo(nova), "acabou de refazer antes de eu medir")
            fim = time.monotonic() + 90
            while refazendo(velha) or refazendo(nova):
                exigir(time.monotonic() < fim, "não acabou de refazer as fichas")
                time.sleep(0.2)
            for nome, (papel, rota) in ROTAS.items():
                yield from ((nome, papel, rota, n) for n in LEITORES)

        for nome, papel, rota, n in medidas():
            # Refazendo, a leitura vai de 17 a 90 por segundo conforme o lote que está gravando:
            # poucas fatias pegam sempre a mesma fase. E a janela é curta para confirmar devagar.
            curta, longa = ((0.3, 3), (0.3, 2)) if "refazendo" in nome else ((0.4, 1), (2, 1))
            v, a = comparar(rota, papel, n, *curta)
            if a < v * LENTO:  # confirma antes de reprovar
                v, a = comparar(rota, papel, n, *longa)
            if a < v * LENTO:
                lentas.append(f"{nome} com {n}: de {v:.0f} para {a:.0f} por segundo")
            TABELA.append(f"| {nome} | {n} | {v:.0f}/s | {a:.0f}/s | {a / v - 1:+.0%} |")
        exigir(not lentas, "; ".join(lentas))
        nova.conferir()
        return f"{len(TABELA) - 2} medidas; nenhuma abaixo de metade da {Anterior.rotulo}"
    finally:
        velha.parar()
        nova.parar()


# --- Programa ---------------------------------------------------------------------------------


def executar(p: Prova, pasta: Path) -> tuple[str, str, float]:
    inicio = time.perf_counter()
    try:
        situacao, texto = "passou", p.rodar(pasta / p.nome)
    except Pulada as exc:
        situacao, texto = "pulada", str(exc)
    except Exception as exc:
        situacao, texto = "FALHOU", f"{type(exc).__name__}: {exc}"[:1500]
        if not isinstance(exc, AssertionError):
            traceback.print_exc()
    segundos = time.perf_counter() - inicio
    print(f"{situacao:7} {p.nome:25} {segundos:5.1f} s  {texto}", flush=True)
    return situacao, texto, segundos


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m tests.provas", description=__doc__)
    ap.add_argument("nomes", nargs="*", choices=[[], *(p.nome for p in PROVAS)], metavar="PROVA")
    ap.add_argument("--contra", help="versão anterior (padrão: a última publicada) ou nenhuma")
    ap.add_argument("--relatorio", type=Path, help="acrescenta o resultado em Markdown aqui")
    a = ap.parse_args()
    escolhidas = [p for p in PROVAS if p.nome in a.nomes or not (a.nomes or p.demorada)]
    if a.contra == "nenhuma":
        escolhidas = [p for p in escolhidas if not p.contra]
    pasta = Path(tempfile.mkdtemp(prefix="provas-"))
    resultados = {}
    try:
        if any(p.contra for p in escolhidas):
            Anterior.preparar(a.contra, pasta / "anterior")
        # Três por vez; as que medem tempo rodam depois, sozinhas.
        sozinhas = [p for p in escolhidas if p.nome in ("sql", "paradas", "velocidade")]
        with ThreadPoolExecutor(3) as ex:
            lado = [p for p in escolhidas if p not in sozinhas]
            for p, r in zip(lado, ex.map(lambda p: executar(p, pasta), lado), strict=True):
                resultados[p.nome] = r
        for p in sozinhas:
            resultados[p.nome] = executar(p, pasta)
    finally:
        shutil.rmtree(pasta, ignore_errors=True)
    linhas = ["### Provas críticas", "", "| Prova | Resultado | |", "|---|---|---|"]
    for p in escolhidas:
        situacao, texto, _ = resultados[p.nome]
        limpo = texto.replace("|", "\\|").replace("\n", " ")
        linhas.append(f"| {p.titulo} | {situacao} | {limpo} |")
    if TABELA:
        linhas += ["", "### Velocidade contra a versão anterior", "", *TABELA]
        print("\n" + "\n".join(TABELA))
    if a.relatorio:
        with a.relatorio.open("a", encoding="utf-8") as f:
            f.write("\n".join(linhas) + "\n\n")
    contas = Counter(r[0] for r in resultados.values())
    print("\n" + ", ".join(f"{n} {s}" for s, n in contas.items()))
    return 1 if contas["FALHOU"] else 0


if __name__ == "__main__":
    sys.exit(main())
