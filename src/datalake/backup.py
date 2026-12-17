"""Backup local consistente e restauração (D-43).

``VACUUM INTO`` copia o banco com o serviço no ar (uma transação de leitura, sem travar a
recepção) e já compacta. A cópia passa por ``PRAGMA quick_check`` antes de contar como backup.
A restauração é com o serviço parado: confere a cópia, guarda o banco atual como ``.antes`` e
apaga ``-wal``/``-shm`` (senão o SQLite reaplicaria o WAL velho sobre a cópia).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import Settings

PREFIXO = "datalake-"


class BackupInvalido(RuntimeError):
    pass


def _banco(settings: Settings) -> Path:
    banco = settings.arquivo_banco
    if banco is None:
        raise BackupInvalido("backup só para SQLite em arquivo")
    return banco


def verificar(arquivo: Path) -> dict[str, Any]:
    """Integridade e revisão do Alembic de um arquivo de banco."""
    if not arquivo.is_file():
        raise BackupInvalido(f"arquivo não existe: {arquivo}")
    conn = sqlite3.connect(f"file:{arquivo}?mode=ro", uri=True)
    try:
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
    finally:
        conn.close()
    return {"revisao": revisao[0] if revisao else None, "brutos": brutos}


def listar(settings: Settings) -> list[Path]:
    """Backups do mais novo para o mais velho."""
    pasta = settings.backup_dir
    if not pasta.is_dir():
        return []
    return sorted(pasta.glob(f"{PREFIXO}*.db"), key=lambda p: p.name, reverse=True)


def ultimo(settings: Settings) -> dict[str, Any] | None:
    arquivos = listar(settings)
    if not arquivos:
        return None
    a = arquivos[0]
    info = a.stat()
    return {
        "arquivo": a.name,
        "idade_seconds": round(time.time() - info.st_mtime),
        "bytes": info.st_size,
    }


def fazer(settings: Settings, motivo: str = "diario") -> dict[str, Any]:
    """Cria o backup, confere e apaga os excedentes. Síncrono: rode em thread."""
    banco = _banco(settings)
    pasta = settings.backup_dir
    pasta.mkdir(parents=True, exist_ok=True)
    inicio = time.time()
    nome = f"{PREFIXO}{time.strftime('%Y%m%d-%H%M%S', time.gmtime(inicio))}-{motivo}.db"
    destino = pasta / nome
    parcial = destino.with_suffix(".parcial")
    parcial.unlink(missing_ok=True)
    conn = sqlite3.connect(banco, timeout=settings.sqlite_busy_timeout_ms / 1000)
    try:
        conn.execute("VACUUM INTO ?", (str(parcial),))
    finally:
        conn.close()
    try:
        info = verificar(parcial)
    except BackupInvalido:
        parcial.unlink(missing_ok=True)
        raise
    os.replace(parcial, destino)
    apagados = [p.name for p in listar(settings)[max(settings.backup_manter, 1) :]]
    for nome_velho in apagados:
        (pasta / nome_velho).unlink(missing_ok=True)
    return {
        "arquivo": str(destino),
        "bytes": destino.stat().st_size,
        "segundos": round(time.time() - inicio, 2),
        "apagados": apagados,
        **info,
    }


def restaurar(settings: Settings, arquivo: Path) -> dict[str, Any]:
    """Põe ``arquivo`` no lugar do banco. Só com o serviço parado."""
    banco = _banco(settings)
    info = verificar(arquivo)
    if banco.exists():
        shutil.copy2(banco, banco.with_name(banco.name + ".antes"))
    for sufixo in ("-wal", "-shm"):
        banco.with_name(banco.name + sufixo).unlink(missing_ok=True)
    temporario = banco.with_name(banco.name + ".restaurando")
    shutil.copy2(arquivo, temporario)
    os.replace(temporario, banco)
    return {"restaurado": str(arquivo), "banco": str(banco), **info}
