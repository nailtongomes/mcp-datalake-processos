"""Cópia de ensaio (D-202): a versão nova sobe sobre o último backup, ao lado da produção.

Quem roda é a imagem nova, antes da troca. O banco vai para uma pasta à parte, o serviço sobe
sobre ele numa porta à parte, relê o que tiver de reler e responde ao smoke. No fim, cada ficha é
comparada com a do backup. Da pasta da produção só se lê, e nenhuma ``DATALAKE_*`` da produção
passa para a cópia: ela não manda backup para fora nem aceita os códigos dos clientes no lugar
dos de lá.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from . import backup
from .compactado import abrir
from .config import DIA, Settings
from .troca import perdas_da_ficha
from .verificacao import smoke

MB = 1024 * 1024
MEMORIA_LIVRE = 700 * MB
EXEMPLOS = 5
SUBIDA_SECONDS = 1800


class SemEnsaio(RuntimeError):
    """Não dá para ensaiar aqui; a produção não foi tocada."""


# --- O que mudou nas fichas -------------------------------------------------------------------


@dataclass
class Diferenca:
    fichas: int = 0
    valores: int = 0  # fichas com algum valor diferente
    perdidos: dict[str, list[str]] = field(default_factory=dict)  # a ficha, um campo ou uma lista
    menores: dict[str, list[str]] = field(default_factory=dict)  # lista com menos itens


def _fichas(banco: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    with contextlib.closing(sqlite3.connect(f"file:{banco}?mode=ro", uri=True, timeout=30)) as c:
        for nome, texto in c.execute(
            "SELECT entidade, consolidado FROM entidades ORDER BY entidade"
        ):
            yield nome, json.loads(abrir(texto)) or {}


def _so_o_que_esta_no_banco(banco: Path) -> None:
    """Os processos da base auxiliar ficam fora do ensaio: a versão nova não mexe neles, e copiar
    a auxiliar inteira só gastaria disco."""
    with contextlib.closing(sqlite3.connect(banco)) as c, c:
        if c.execute("SELECT 1 FROM sqlite_master WHERE name = 'guardados'").fetchone():
            c.execute("DELETE FROM entidades WHERE entidade IN (SELECT entidade FROM guardados)")
            c.execute("DELETE FROM guardados")


def comparar(antes: Path, depois: Path) -> Diferenca:
    """As duas bases lado a lado, em ordem: nenhuma das duas cabe inteira na memória."""
    d, novas = Diferenca(), _fichas(depois)
    nome, nova = next(novas, (None, {}))
    for ficha, velha in _fichas(antes):
        d.fichas += 1
        while nome is not None and nome < ficha:
            nome, nova = next(novas, (None, {}))
        if nome != ficha:
            d.perdidos[ficha] = ["a ficha inteira"]
            continue
        perdidos, menores = perdas_da_ficha(velha, nova)
        if perdidos:
            d.perdidos[ficha] = perdidos
        if menores:
            d.menores[ficha] = menores
        agora = nova.get("campos", {})
        d.valores += any(
            c in agora and v.get("valor") != agora[c].get("valor")
            for c, v in velha.get("campos", {}).items()
        )
    return d


# --- A cópia no ar ----------------------------------------------------------------------------


def _memoria_livre() -> int | None:
    try:
        for linha in Path("/proc/meminfo").read_text().splitlines():
            if linha.startswith("MemAvailable:"):
                return int(linha.split()[1]) * 1024
    except OSError:
        pass
    return None


def _origem(s: Settings, arquivo: Path | None) -> tuple[Path, str]:
    """O backup pedido ou o mais novo; sem nenhum, o banco em uso. O compactado só é conferido
    depois de aberto, em ``_copiar``."""
    if arquivo is None and (prontos := backup.listar(s)):
        arquivo = prontos[0]
    if arquivo is not None:
        if not backup.compactado(arquivo):
            backup.verificar(arquivo)
        horas = (time.time() - arquivo.stat().st_mtime) / 3600
        return arquivo, f"{arquivo.name}, de {horas:.0f} h atrás"
    banco = s.arquivo_banco
    if banco is None or not banco.is_file():
        raise SemEnsaio("não achei backup nem banco: rode na pasta da produção ou diga o arquivo")
    return banco, "o banco em uso (não há backup)"


def _copiar(origem: Path, destino: Path) -> None:
    """Cópia consistente mesmo com o banco em uso. Não grava nada na origem."""
    if backup.compactado(origem):
        backup.descompactar(origem, destino)
        backup.verificar(destino)
        return
    with contextlib.closing(sqlite3.connect(f"file:{origem}?mode=ro", uri=True, timeout=30)) as c:
        c.execute("VACUUM INTO ?", (str(destino),))


def _ambiente(s: Settings, pasta: Path, porta: int, token: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("DATALAKE_")}
    imagem = {k: v for k, v in os.environ.items() if k.startswith("DATALAKE_IMAGEM_")}
    nossas = {
        "DATA_DIR": pasta,
        "DATABASE_URL": f"sqlite+aiosqlite:///{pasta / 'datalake.db'}",
        "PACOTES": ",".join(str(p.resolve()) for p in s.pacotes),
        "TOKENS": f"curador:{token}",
        # Dentro do contêiner, só a porta que você publicar chega aqui.
        "HOST": "0.0.0.0" if Path("/.dockerenv").exists() else "127.0.0.1",  # noqa: S104
        "PORT": porta,
        "BACKUP_DIARIO": "false",
        # A releitura alcança as capturas antigas, e nada novo vai para a pasta delas.
        "RETENCAO_BRUTO_SECONDS": 3650 * DIA,
        "AUXILIAR_DIAS": 0,
    }
    if s.arquivo_frio and s.arquivo_frio.is_dir():
        nossas["ARQUIVO_FRIO"] = s.arquivo_frio.resolve()
    return env | imagem | {f"DATALAKE_{k}": str(v) for k, v in nossas.items()}


def _no_ar(processo: subprocess.Popen[bytes], url: str) -> bool:
    fim = time.monotonic() + SUBIDA_SECONDS
    while processo.poll() is None and time.monotonic() < fim:
        with contextlib.suppress(httpx.TransportError):
            if httpx.get(f"{url}/ready", timeout=5).status_code == 200:
                return True
        time.sleep(0.3)
    return False


def _releitura(url: str, token: str, segundos: float) -> tuple[bool, dict[str, Any] | None]:
    """Espera a fila e a releitura das fichas (D-149). Diz se acabou e o aviso da versão."""
    fim = time.monotonic() + segundos
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
        while True:
            fila = http.get(f"{url}/v1/resumo").raise_for_status().json()["na_fila"]
            hoje = http.get(f"{url}/v1/curadoria/hoje").raise_for_status().json()
            aviso = hoje.get("atualizacao")
            if not fila and not (aviso and aviso["relendo"]):
                return True, aviso
            if time.monotonic() > fim:
                return False, aviso
            time.sleep(1)


def _exemplos(casos: dict[str, list[str]]) -> None:
    for ficha, itens in list(casos.items())[:EXEMPLOS]:
        print(f"         {ficha}: {', '.join(itens)}")
    if len(casos) > EXEMPLOS:
        print(f"         e mais {len(casos) - EXEMPLOS}")


def ensaiar(
    s: Settings,
    arquivo: Path | None = None,
    porta: int = 8090,
    ficar: bool = False,
    minutos: float = 30,
) -> bool:
    """Diz se pode atualizar. Com ``ficar``, deixa a cópia no ar até Ctrl+C."""
    origem, rotulo = _origem(s, arquivo)
    tamanho = backup.tamanho(origem)
    pasta = Path(tempfile.mkdtemp(prefix="datalake-ensaio-"))
    processo = None
    try:
        # O disco e a memória são os mesmos da produção: na dúvida, não começa.
        livre, precisa = shutil.disk_usage(pasta).free, 4 * tamanho + 1024 * MB
        if livre < precisa:
            raise SemEnsaio(f"faltam {(precisa - livre) / MB:.0f} MB livres em disco")
        memoria = _memoria_livre()
        if memoria is not None and memoria < MEMORIA_LIVRE:
            raise SemEnsaio(f"só há {memoria / MB:.0f} MB de memória livre; a produção usa a mesma")
        print(f"Ensaio com {rotulo} ({tamanho / MB:.0f} MB). A produção continua como está.")
        antes, banco = pasta / "antes.db", pasta / "datalake.db"
        _copiar(origem, antes)
        _so_o_que_esta_no_banco(antes)
        shutil.copy2(antes, banco)
        if s.pacote_local.is_dir():
            shutil.copytree(s.pacote_local, pasta / "pacote-local")
        token, registro = secrets.token_urlsafe(32), pasta / "servico.log"
        url, inicio = f"http://127.0.0.1:{porta}", time.monotonic()
        with registro.open("wb") as saida:
            processo = subprocess.Popen(
                [sys.executable, "-m", "datalake", "serve"],
                env=_ambiente(s, pasta, porta, token),
                stdout=saida,
                stderr=saida,
                preexec_fn=lambda: os.nice(10),  # a produção tem a vez
            )
        if not _no_ar(processo, url):
            print("  FALHOU a versão nova não subiu. Fim do registro:")
            print("\n".join(registro.read_text(errors="replace").splitlines()[-15:]))
            return False
        de, para = (backup.verificar(b)["revisao"] for b in (antes, banco))
        migrou = f"migração {de} -> {para}" if de != para else f"migração {para}, sem mudança"
        print(f"  ok     subiu em {time.monotonic() - inicio:.1f} s; {migrou}")

        acabou, aviso = _releitura(url, token, minutos * 60)
        passos = smoke(url, token)
        falhas = [p for p in passos if not p.ok]
        for p in falhas:
            print(f"  FALHOU {p.passo}: {p.detalhe}")
        if not falhas:
            print(f"  ok     smoke: {len(passos)} checagens")
        d = comparar(antes, banco)
        if d.perdidos:
            print(f"  FALHOU {len(d.perdidos)} de {d.fichas} fichas perderam dado:")
            _exemplos(d.perdidos)
        elif not d.fichas:
            print("  FALHOU a cópia não tem ficha nenhuma: nada foi conferido")
        else:
            print(f"  ok     {d.fichas} fichas conferidas, nenhuma perdeu campo")
        if d.valores:
            print(f"  veja   {d.valores} fichas com algum valor diferente")
        if d.menores:
            print(f"  veja   {len(d.menores)} fichas com lista menor (repetido que saiu, talvez):")
            _exemplos(d.menores)
        if not acabou:
            print(f"  veja   a releitura não acabou em {minutos:g} min; o resto não foi conferido")
        if erros := registro.read_text(errors="replace").count("Traceback"):
            print(f"  FALHOU {erros} erro(s) no registro do serviço")
        parou = bool(aviso and aviso["parada"])
        if aviso:
            print(f"  {'FALHOU ' if parou else ''}{aviso['texto']}")
        pode = bool(d.fichas) and not (falhas or d.perdidos or erros or parou)
        print("Pode atualizar." if pode else "Não atualize ainda.")
        if ficar:
            print(f"No ar em {url}, com o código de curador {token}\nCtrl+C encerra e apaga.")
            sys.stdout.flush()
            with contextlib.suppress(KeyboardInterrupt):
                processo.wait()
        return pode
    finally:
        if processo is not None and processo.poll() is None:
            processo.terminate()
            try:
                processo.wait(20)
            except subprocess.TimeoutExpired:
                processo.kill()
        shutil.rmtree(pasta, ignore_errors=True)
