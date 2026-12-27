"""O que cai enquanto o serviço funciona, e volta sozinho (D-257 a D-261)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from datalake import backup, cli, estados
from datalake.api import app as api
from datalake.config import Settings
from datalake.db import migrate
from datalake.pipeline import TROPECOS
from datalake.schema import brutos
from datalake.servicos import Servicos

from .conftest import Cliente, cabecalho
from .test_autonomia import _cnj
from .test_contribuir import item, mandar, software
from .test_esteira import CNJ, HTML, SCRIPT_NOVO, _script

# Morre como quem o sistema mata por falta de memória: sem exceção, sem aviso.
MATADOR = SCRIPT_NOVO.replace("""'class="capa"' in item""", "'MATA' in item").replace(
    "def extrai(item):\n", "def extrai(item):\n    import os\n    os._exit(9)\n"
)


def mandar_capas(cliente: Cliente, *numeros: int) -> None:
    for n in numeros:
        cliente.enviar(f"tjrn-pje-1g:{_cnj(n)}:capa", HTML.replace(CNJ, _cnj(n)))


def capturas(cliente: Cliente) -> list[Any]:
    async def ler() -> list[Any]:
        async with cliente.servicos.db.leitura() as conn:
            q = await conn.execute(select(brutos.c.entidade, brutos.c.estado, brutos.c.erro))
            return list(q.all())

    return cliente.http.portal.call(ler)  # type: ignore[union-attr, no-any-return]


def matar_os_processos(cliente: Cliente) -> None:
    pool = cliente.servicos.executor._pool
    assert pool is not None
    filhos = list(pool._processes.values())
    assert filhos
    for p in filhos:
        assert p.pid
        os.kill(p.pid, signal.SIGKILL)
        p.join(10)


def test_processo_de_parser_morto_nao_para_a_leitura(cliente: Cliente) -> None:
    mandar_capas(cliente, 1)
    cliente.processar()
    matar_os_processos(cliente)
    mandar_capas(cliente, *range(2, 10))
    cliente.processar()
    assert Counter(c.estado for c in capturas(cliente)) == {estados.LIMPO: 9}


def test_so_o_parser_que_derruba_leva_a_culpa(cliente: Cliente, pacote: Path) -> None:
    _script(pacote, "capa_matadora", MATADOR)
    cliente.post("/v1/biblioteca/recarregar")
    mandar_capas(cliente, *range(1, 7))
    culpada = _cnj(50)
    cliente.enviar(f"tjrn-pje-1g:{culpada}:capa", f"<html>MATA {culpada}</html>")
    mandar_capas(cliente, *range(7, 13))
    cliente.processar()
    presas = [c for c in capturas(cliente) if c.estado != estados.LIMPO]
    assert [c.entidade for c in presas] == [culpada]
    assert presas[0].erro == "excecao: o parser derrubou o processo: ele morreu"


def test_software_que_manda_com_o_processo_morto_recebe_a_ficha(cliente: Cliente) -> None:
    mandar_capas(cliente, 1)
    cliente.processar()
    matar_os_processos(cliente)
    r = mandar(cliente, software(cliente), item(tipo="capa"))
    assert r["contagem"] == {"na_ficha": 1} and r["processos"][0]["ficha"]


def test_o_que_falhou_por_isso_volta_a_fila_ao_subir(cliente: Cliente) -> None:
    """A versão anterior deixou pendências com o nome do erro do Python. Outras ficam onde estão."""
    mandar_capas(cliente, 1)
    cliente.enviar(f"tjrn-pje-1g:{_cnj(2)}:capa", "<html>formato que ninguém conhece</html>")

    async def morto(*_: Any, **__: Any) -> dict[str, Any]:
        raise RuntimeError("BrokenProcessPool: A child process terminated abruptly")

    normal = cliente.servicos.executor.executar
    cliente.servicos.executor.executar = morto  # type: ignore[method-assign]
    for _ in range(TROPECOS):
        with contextlib.suppress(RuntimeError):
            cliente.processar()
    cliente.servicos.executor.executar = normal  # type: ignore[method-assign]

    async def outra() -> None:
        async with cliente.servicos.db.escrita() as conn:
            alvo = brutos.c.entidade == _cnj(2)
            await conn.execute(update(brutos).where(alvo).values(erro="nenhum parser reconhece"))

    cliente.http.portal.call(outra)  # type: ignore[union-attr]
    assert {c.estado for c in capturas(cliente)} == {estados.FALHOU}

    cliente.http.portal.call(cliente.servicos.recarregar_biblioteca)  # type: ignore[union-attr]
    cliente.processar()
    assert {c.entidade: c.estado for c in capturas(cliente)} == {
        _cnj(1): estados.LIMPO,
        _cnj(2): estados.FALHOU,
    }


# --- Parser guardado com defeito (D-258) --------------------------------------------------------


def guardar(settings: Settings, nome: str, texto: str) -> Path:
    destino = settings.pacote_local / nome
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(texto, encoding="utf-8")
    return destino


SEM_SCHEMA = SCRIPT_NOVO.replace('TIPO = "capa"', 'TIPO = "tipo_que_nao_existe"')


def test_arquivo_local_com_defeito_nao_impede_a_subida(settings: Settings) -> None:
    guardar(settings, "scripts/quebrado.py", "def extrai(:\n")
    guardar(settings, "scripts/sem_schema.py", SEM_SCHEMA)
    guardar(settings, "schemas/torto.json", "{")
    (settings.pacote_local / "scripts" / "binario.py").write_bytes(b"\xff\xfe\x00")
    servicos = Servicos(settings)
    with TestClient(api.create_app(settings, servicos, tarefas=False)) as http:
        cli_ = Cliente(http, servicos)
        mandar_capas(cli_, 1)
        cli_.processar()
        assert [x.estado for x in capturas(cli_)] == [estados.LIMPO]
        [aviso] = [
            i
            for i in cli_.get("/v1/curadoria/hoje").json()["itens"]
            if i["tipo"] == "script_defeito"
        ]
        assert aviso["para"] == "curador" and aviso["titulo"].startswith("4 ")

        locais = {x["script"]: x for x in cli_.get("/v1/biblioteca/locais").json()["scripts"]}
        assert set(locais) == {"quebrado", "sem_schema", "binario"}
        assert "erro de sintaxe" in locais["quebrado"]["passa_a_valer"]
        r = cli_.post("/v1/biblioteca/locais/quebrado/arquivar", json={"aplicar": True})
        assert r.status_code == 200, r.text
        assert (settings.pacote_local / "arquivados" / "quebrado@defeito.py").exists()
        assert "quebrado" not in cli_.get("/v1/biblioteca/locais").text


def test_defeito_novo_com_o_servico_no_ar_continua_recusado(
    cliente: Cliente, settings: Settings
) -> None:
    antes = set(cliente.servicos.biblioteca.scripts)
    guardar(settings, "scripts/quebrado.py", "def extrai(:\n")
    r = cliente.post("/v1/biblioteca/recarregar")
    assert r.status_code == 422 and "erro de sintaxe" in r.json()["detail"]
    assert set(cliente.servicos.biblioteca.scripts) == antes


def test_defeito_no_pacote_da_imagem_impede_a_subida(settings: Settings, pacote: Path) -> None:
    """A atualização vê que não subiu e volta para a imagem anterior."""
    _script(pacote, "quebrado", "def extrai(:\n")
    with (
        pytest.raises(api.BibliotecaInvalida, match="erro de sintaxe"),
        TestClient(api.create_app(settings, tarefas=False)),
    ):
        pass


# --- A base que some ou estraga (D-258, D-259) --------------------------------------------------


def base_com_copia(settings: Settings, capturas: int = 2) -> Path:
    servicos = Servicos(settings)
    with TestClient(api.create_app(settings, servicos, tarefas=False)) as http:
        mandar_capas(Cliente(http, servicos), *range(1, capturas + 1))
    return Path(backup.fazer(settings, "diario")["arquivo"])


def sumir(settings: Settings) -> Path:
    banco = settings.arquivo_banco
    assert banco is not None
    for arquivo in banco.parent.glob(f"{banco.name}*"):
        arquivo.unlink()
    return banco


def estragar(settings: Settings) -> None:
    banco = settings.arquivo_banco
    assert banco is not None
    with contextlib.closing(sqlite3.connect(banco)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
    tamanho = banco.stat().st_size
    with banco.open("r+b") as f:
        f.seek(4096 * 2)
        f.write(b"\xa5" * (tamanho - 4096 * 2))


@pytest.fixture
def do_terminal(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    return settings


@pytest.mark.parametrize("resta", [None, b""])
def test_base_que_sumiu_nao_sobe_vazia(
    do_terminal: Settings, capsys: pytest.CaptureFixture[str], resta: bytes | None
) -> None:
    copia = base_com_copia(do_terminal)
    banco = sumir(do_terminal)
    if resta is not None:
        banco.write_bytes(resta)
    assert cli.main(["serve"]) == 2
    dito = capsys.readouterr().err
    assert copia.name in dito and "datalake restaurar" in dito and "Traceback" not in dito
    assert not banco.exists() or not banco.stat().st_size, "não criou base nova por cima"


def test_servidor_novo_sobe_sem_perguntar(settings: Settings) -> None:
    backup.conferir_base(settings)


def test_copia_de_base_vazia_nao_apaga_as_boas(settings: Settings) -> None:
    settings.backup_manter = 1
    boa = base_com_copia(settings)
    sumir(settings)
    migrate(settings)
    time.sleep(1.1)  # o nome da cópia tem a hora com segundos
    assert backup.fazer(settings)["apagados"] == [] and boa.exists()


def test_restaurar_sem_nome_escolhe_a_ultima_boa(
    do_terminal: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    boa = base_com_copia(do_terminal)
    pasta = do_terminal.backup_dir
    (pasta / "datalake-29990101-000000-diario.db.gz").write_bytes(b"isto nao abre")
    banco = sumir(do_terminal)
    migrate(do_terminal)
    backup.fazer(do_terminal, "manual")
    assert cli.main(["restaurar", "--sim"]) == 0
    assert f"Cópia escolhida: {boa}" in capsys.readouterr().err
    with contextlib.closing(sqlite3.connect(banco)) as conn:
        assert conn.execute("SELECT count(*) FROM brutos").fetchone() == (2,)


def test_restaurar_sem_nenhuma_copia_boa_diz(
    do_terminal: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    migrate(do_terminal)
    assert cli.main(["restaurar", "--sim"]) == 1
    assert "nenhuma cópia com captura dentro" in capsys.readouterr().err


def test_base_estragada_no_ar_e_na_subida(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    servicos = Servicos(settings)
    with TestClient(
        api.create_app(settings, servicos, tarefas=False), raise_server_exceptions=False
    ) as http:
        mandar_capas(Cliente(http, servicos), *range(1, 30))
        assert http.get("/health").status_code == 200
        http.portal.call(servicos.db.engine.dispose)  # type: ignore[union-attr]
        servicos.db._motor().dispose()
        estragar(settings)
        r = http.get("/v1/entidades", headers=cabecalho("curador"))
        assert r.status_code == 503 and "restaurada" in r.json()["detail"]
        saude = http.get("/health")
        assert saude.status_code == 503 and saude.json()["status"] == "base_com_defeito"
        assert sum(x.levelno == logging.CRITICAL for x in caplog.records) == 1
    with (
        pytest.raises(backup.BackupInvalido, match=r"com defeito.*datalake restaurar"),
        TestClient(api.create_app(settings, tarefas=False)),
    ):
        pass


# --- O serviço que trava, o laço que cai, o backup que falha (D-259) ----------------------------

TRAVA = """
import asyncio, re, sys
from datalake.api import app
app.TRAVADO = 1.2
async def main():
    asyncio.create_task(app._bater(asyncio.Event()))
    await asyncio.sleep(0.3)
    print("andando", flush=True)
    await asyncio.sleep(2)  # passa do prazo sem travar: não pode sair
    print("ainda andando", flush=True)
    re.match(r"(a+)+$", "a" * 60 + "b")  # segura o Python inteiro, até as outras threads
asyncio.run(main())
"""


def test_servico_travado_sai_e_diz_onde_estava() -> None:
    r = subprocess.run(
        [sys.executable, "-c", TRAVA], capture_output=True, text=True, timeout=60, check=False
    )
    assert r.stdout.split("\n")[:2] == ["andando", "ainda andando"]
    assert r.returncode == 1 and "Timeout" in r.stderr and "re/__init__.py" in r.stderr


def test_laco_de_fundo_que_cai_recomeca(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "RECOMECO", 0.01)
    voltas = 0

    async def main() -> None:
        parar = asyncio.Event()

        async def laco() -> None:
            nonlocal voltas
            voltas += 1
            if voltas < 3:
                raise RuntimeError("defeito fora do try do laço")
            parar.set()

        await asyncio.wait_for(api._manter(laco, parar), 5)

    asyncio.run(main())
    assert voltas == 3


@pytest.mark.parametrize("onde", ["datalake.backup.fazer", "datalake.api.app.descartar_corpos"])
def test_backup_ou_limpeza_que_falha_tenta_em_uma_hora(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch, onde: str
) -> None:
    esperas: list[float] = []

    async def esperar(coisa: Any, segundos: float) -> None:
        coisa.close()
        esperas.append(segundos)
        parar.set()

    def quebra(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    parar = asyncio.Event()
    monkeypatch.setattr(api.asyncio, "wait_for", esperar)
    cliente.http.portal.call(api._laco_manutencao, cliente.servicos, parar)  # type: ignore[union-attr]
    parar.clear()
    for copia in backup.listar(cliente.servicos.settings):
        copia.unlink()
    monkeypatch.setattr(onde, quebra)
    cliente.http.portal.call(api._laco_manutencao, cliente.servicos, parar)  # type: ignore[union-attr]
    assert esperas == [api.DIA, 3600]
