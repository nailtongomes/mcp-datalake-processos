"""Backup local consistente e restauração (D-43).

``VACUUM INTO`` copia o banco com o serviço no ar (uma transação de leitura, sem travar a
recepção). A cópia passa por ``PRAGMA quick_check``, é compactada (``.db.gz``, D-211) e relida até
o fim antes de contar como backup. Os ``.db`` das versões anteriores continuam valendo.
A restauração é com o serviço parado, e ela confere isso: verifica a cópia, guarda o banco atual ao
lado, com a data, e apaga ``-wal``/``-shm`` (senão o SQLite reaplicaria o WAL velho sobre a cópia).
"""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import zlib
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from itertools import count
from pathlib import Path
from typing import Any

from .auxiliar import Auxiliar, AuxiliarFora
from .config import Settings
from .db import COMO_VOLTAR, ESPERA_SEGUNDOS

log = logging.getLogger(__name__)
PREFIXO = "datalake-"
BLOCO = 1024 * 1024
PEDACO = 8 * BLOCO  # quanto o backup escreve antes de esperar o disco
PASSOS = 2_000  # instruções do SQLite entre uma olhada e outra no tamanho da cópia
NIVEL = 3  # o 6 encolhe só mais uns 5% e leva 50% mais tempo
SOBRA = 86_400  # arquivo provisório mais velho que isto é resto de uma queda
# Cópias feitas antes de atualizar ou de ação grande: não disputam lugar com as diárias (D-255).
A_PARTE = ("atualizacao", "antes")
MANTER_A_PARTE = 3
PEDIDA = "pedida"  # a que a IA da saúde pede (D-367): uma só, e não conta como a do dia


class BackupInvalido(RuntimeError):
    pass


def _banco(settings: Settings) -> Path:
    banco = settings.arquivo_banco
    if banco is None:
        raise BackupInvalido("backup só para SQLite em arquivo")
    return banco


def compactado(arquivo: Path) -> bool:
    return arquivo.suffix == ".gz"


def _blocos(arquivo: Path) -> Iterator[bytes]:
    """O banco de dentro do backup. O gzip confere a soma no fim: chegar lá prova que está bom."""
    if not arquivo.is_file():
        raise BackupInvalido(f"arquivo não existe: {arquivo}")
    try:
        with gzip.open(arquivo, "rb") if compactado(arquivo) else arquivo.open("rb") as f:
            while bloco := f.read(BLOCO):
                yield bloco
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
        raise BackupInvalido(f"backup compactado com defeito: {exc}") from exc


def tamanho(arquivo: Path) -> int:
    """Bytes do banco depois de aberto."""
    if not compactado(arquivo):
        return arquivo.stat().st_size
    return sum(map(len, _blocos(arquivo)))


class AosPoucos:
    """Leva o arquivo ao disco a cada ``PEDACO`` escrito (D-230). Sem isto o sistema guarda a cópia
    inteira na memória e a despeja de uma vez: a gravação do banco que vem junto espera por tudo.

    Fechar o arquivo aqui solta as travas do SQLite nele. Na cópia, que é só deste backup, não faz
    diferença; no banco em uso, faria."""

    def __init__(self, arquivo: Path) -> None:
        self.arquivo = arquivo
        self.levado = 0

    def __call__(self) -> int:
        try:
            tamanho = self.arquivo.stat().st_size
        except FileNotFoundError:
            return 0
        if tamanho - self.levado >= PEDACO:
            with self.arquivo.open("rb+") as f:
                os.fsync(f.fileno())
            self.levado = tamanho
        return 0  # outro valor interromperia o SQLite


def descompactar(arquivo: Path, destino: Path) -> None:
    with destino.open("wb") as f:
        aos_poucos = AosPoucos(destino)
        for bloco in _blocos(arquivo):
            f.write(bloco)
            aos_poucos()


@contextmanager
def aberto(arquivo: Path, pasta: Path | None = None) -> Iterator[Path]:
    """O arquivo do banco pronto para ler. O compactado é aberto numa pasta provisória."""
    if not compactado(arquivo):
        yield arquivo
        return
    with tempfile.TemporaryDirectory(dir=pasta or arquivo.parent, prefix="abrindo-") as provisoria:
        banco = Path(provisoria) / "datalake.db"
        descompactar(arquivo, banco)
        yield banco


def verificar(arquivo: Path, andamento: Callable[[], int] | None = None) -> dict[str, Any]:
    """Integridade e revisão do Alembic de um arquivo de banco, compactado ou não."""
    if not arquivo.is_file():
        raise BackupInvalido(f"arquivo não existe: {arquivo}")
    if compactado(arquivo):
        with aberto(arquivo) as banco:
            return verificar(banco)
    conn = sqlite3.connect(f"file:{arquivo}?mode=ro", uri=True)
    try:
        if andamento:
            conn.set_progress_handler(andamento, 100_000)
        try:
            resultado = conn.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise BackupInvalido(str(exc)) from exc
        if resultado != "ok":
            raise BackupInvalido(f"quick_check: {resultado}")
        try:
            revisao = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        except sqlite3.DatabaseError:
            revisao = None
        brutos = conn.execute("SELECT count(*) FROM brutos").fetchone()[0] if revisao else 0
        if revisao and revisao[0] >= "0039":  # a base toda parada também tem dado (D-303)
            brutos += conn.execute("SELECT count(*) FROM guardados").fetchone()[0]
    finally:
        conn.close()
    return {"revisao": revisao[0] if revisao else None, "brutos": brutos}


def listar(settings: Settings) -> list[Path]:
    """Backups do mais novo para o mais velho."""
    pasta = settings.backup_dir
    if not pasta.is_dir():
        return []
    achados = [*pasta.glob(f"{PREFIXO}*.db"), *pasta.glob(f"{PREFIXO}*.db.gz")]
    return sorted(achados, key=lambda p: p.name, reverse=True)


def _motivo(arquivo: Path) -> str:
    return arquivo.name.partition(".")[0].rpartition("-")[2]


def ultimo(settings: Settings, pedidas: bool = True) -> dict[str, Any] | None:
    """O mais novo. ``pedidas=False``: sem contar a que a IA pediu."""
    arquivos = [a for a in listar(settings) if pedidas or _motivo(a) != PEDIDA]
    if not arquivos:
        return None
    a = arquivos[0]
    info = a.stat()
    return {
        "arquivo": a.name,
        "idade_seconds": round(time.time() - info.st_mtime),
        "bytes": info.st_size,
    }


def boa(settings: Settings) -> Path:
    """A cópia mais nova que abre e tem captura dentro. É a que ``restaurar`` usa sem nome."""
    for arquivo in listar(settings):
        try:
            info = verificar(arquivo)
        except BackupInvalido as exc:
            log.warning("cópia pulada, %s: %s", arquivo.name, exc)
            continue
        if info["brutos"]:
            return arquivo
    raise BackupInvalido(f"nenhuma cópia com captura dentro em {settings.backup_dir}")


def conferir_base(settings: Settings) -> None:
    """Antes de subir (D-258). Base que sumiu passava por instalação nova: subia vazia, e em uma
    semana as cópias vazias tomavam o lugar das boas."""
    banco = settings.arquivo_banco
    if banco is None or (banco.exists() and banco.stat().st_size):
        return
    if copias := listar(settings):
        raise BackupInvalido(
            f"a base sumiu ou está vazia ({banco}), mas há cópias dela. A mais nova é "
            f"{copias[0].name}. {COMO_VOLTAR} Quer mesmo começar do zero? Mova a pasta "
            f"{settings.backup_dir} para outro lugar"
        )


def _limpar_sobras(pasta: Path) -> None:
    for resto in (*pasta.glob(f"{PREFIXO}*.parcial*"), *pasta.glob("abrindo-*")):
        if resto.stat().st_mtime < time.time() - SOBRA:
            if resto.is_dir():
                shutil.rmtree(resto, ignore_errors=True)
            else:
                resto.unlink(missing_ok=True)


def fazer(settings: Settings, motivo: str = "diario") -> dict[str, Any]:
    """Cria o backup, confere, compacta e apaga os excedentes. Síncrono: rode em thread."""
    banco = _banco(settings)
    pasta = settings.backup_dir
    pasta.mkdir(parents=True, exist_ok=True)
    _limpar_sobras(pasta)
    inicio = time.time()
    nome = f"{PREFIXO}{time.strftime('%Y%m%d-%H%M%S', time.gmtime(inicio))}-{motivo}"
    destino = pasta / f"{nome}.db.gz"
    copia, pacote = pasta / f"{nome}.parcial", pasta / f"{nome}.parcial.gz"
    for velho in (copia, pacote):
        velho.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(banco, timeout=ESPERA_SEGUNDOS)) as conn:
            # A cópia para por um instante a cada pedaço, até ele chegar ao disco.
            conn.set_progress_handler(AosPoucos(copia), PASSOS)
            conn.execute("VACUUM INTO ?", (str(copia),))
        info = verificar(copia)
        aos_poucos = AosPoucos(pacote)
        with copia.open("rb") as de, gzip.open(pacote, "wb", compresslevel=NIVEL) as para:
            while bloco := de.read(BLOCO):
                para.write(bloco)
                aos_poucos()
        aberto_bytes = copia.stat().st_size
        if sum(map(len, _blocos(pacote))) != aberto_bytes:
            raise BackupInvalido("o backup compactado não confere com a cópia")
        os.replace(pacote, destino)
    finally:
        copia.unlink(missing_ok=True)
        pacote.unlink(missing_ok=True)
    todos = listar(settings)
    a_parte = [p for p in todos if _motivo(p) in A_PARTE]
    pedidas = [p for p in todos if _motivo(p) == PEDIDA]
    diarios = [p for p in todos if p not in a_parte and p not in pedidas]
    sobram = diarios[max(settings.backup_manter, 1) :] + a_parte[MANTER_A_PARTE:] + pedidas[1:]
    if not info["brutos"]:
        sobram = []  # cópia de base vazia nunca toma o lugar de uma com dados (D-258)
    apagados = [p.name for p in sobram]
    for nome_velho in apagados:
        (pasta / nome_velho).unlink(missing_ok=True)
    return {
        "arquivo": str(destino),
        "bytes": destino.stat().st_size,
        "bytes_aberto": aberto_bytes,
        "segundos": round(time.time() - inicio, 2),
        "apagados": apagados,
        "auxiliar": copiar_auxiliar(settings),
        **info,
    }


def copiar_auxiliar(settings: Settings) -> dict[str, Any]:
    """A base auxiliar tem cópia própria, refeita só quando ela muda (D-305). O que der errado aqui
    não desfaz o backup do banco, que já está pronto."""
    auxiliar = Auxiliar(settings.arquivo_auxiliar)
    try:
        return {"feita": auxiliar.copiar(), "erro": None}
    except (sqlite3.Error, OSError, AuxiliarFora) as exc:
        log.error("backup da base auxiliar: %s", exc)
        return {"feita": None, "erro": str(exc)}
    finally:
        auxiliar.close()


def parado(banco: Path) -> None:
    """Recusa banco em uso (D-255) e junta a ele o que estava no WAL. Trocar o arquivo com o serviço
    no ar perderia o que chega entre a troca e a próxima subida, sem aviso nenhum."""
    if not banco.exists():
        return
    try:
        with closing(sqlite3.connect(banco, timeout=1)) as conn:
            # Sair do WAL exige que ninguém mais esteja com o banco aberto.
            conn.execute("PRAGMA journal_mode=DELETE").fetchone()
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise BackupInvalido("o serviço está no ar: pare o datalake e repita") from exc
        raise
    except sqlite3.DatabaseError:
        return  # banco com defeito: é para isso que se restaura


def _retrato(banco: Path) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{banco}?mode=ro", uri=True)
    try:
        n, ultima = conn.execute("SELECT count(*), max(recebido_em) FROM brutos").fetchone()
        return {"capturas": n, "ultima": ultima}
    except sqlite3.DatabaseError:
        return {"capturas": None, "ultima": None}
    finally:
        conn.close()


def o_que_se_perde(settings: Settings, arquivo: Path) -> dict[str, Any]:
    """A cópia e o banco de agora, lado a lado. ``depois``: as capturas que a cópia não tem."""
    banco = _banco(settings)
    parado(banco)
    with aberto(arquivo) as copia:
        verificar(copia)
        da_copia = _retrato(copia)
    agora = _retrato(banco) if banco.exists() else {"capturas": 0, "ultima": None}
    depois = None
    if agora["capturas"] is not None:
        depois = 0
        if agora["capturas"]:
            with closing(sqlite3.connect(f"file:{banco}?mode=ro", uri=True)) as conn:
                sql = "SELECT count(*) FROM brutos WHERE recebido_em > ?"
                depois = conn.execute(sql, (da_copia["ultima"] or 0,)).fetchone()[0]
    return {"copia": da_copia, "agora": agora, "depois": depois}


def restaurar(settings: Settings, arquivo: Path) -> dict[str, Any]:
    """Põe ``arquivo`` no lugar do banco. Só com o serviço parado."""
    banco = _banco(settings)
    parado(banco)
    temporario = banco.with_name(banco.name + ".restaurando")
    guardado = None
    try:
        descompactar(arquivo, temporario)
        info = verificar(temporario)
        if info["revisao"] is None:
            raise BackupInvalido("esta cópia não tem a base do datalake dentro")
        if banco.exists():
            guardado = livre(banco, "antes")
            shutil.copy2(banco, guardado)
        for sufixo in ("-wal", "-shm"):
            banco.with_name(banco.name + sufixo).unlink(missing_ok=True)
        os.replace(temporario, banco)
    finally:
        temporario.unlink(missing_ok=True)
    return {
        "restaurado": str(arquivo),
        "banco": str(banco),
        "guardado": str(guardado) if guardado else None,
        **info,
    }


def livre(caminho: Path, motivo: str) -> Path:
    """Nome com a hora, que ninguém usa ainda: o de antes nunca é sobrescrito (D-255)."""
    base = f"{caminho.name}.{motivo}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
    nomes = (base if n == 0 else f"{base}-{n}" for n in count())
    return next(p for p in map(caminho.with_name, nomes) if not p.exists())
