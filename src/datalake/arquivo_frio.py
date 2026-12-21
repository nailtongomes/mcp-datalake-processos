"""Arquivo frio do bruto (D-68): o corpo sai do banco, mas não some.

Depois de incorporado e vencida a retenção (D-05), o corpo comprimido vai para uma pasta,
endereçado pelo ``hash_bruto`` (``ab/abcdef....zlib``): conteúdo repetido continua ocupando
um arquivo só. O banco fica leve (só metadados, limpos e fichas) e a reanálise e o backtest
(D-39) leem o corpo daqui quando ele não está mais no banco: script corrigido refaz o passado
inteiro, não só os últimos 180 dias.

A pasta pode ser um disco barato, um volume montado de MinIO/S3 (``rclone mount``, s3fs) ou um
compartilhamento: a API só lê e escreve arquivos (ela não acessa a rede). Sem a pasta
configurada, o comportamento é o de antes: o corpo é apagado de vez.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_HASH = re.compile(r"^[0-9a-f]{64}$")


def caminho(base: Path, hash_: str, compressao: str) -> Path:
    if not _HASH.match(hash_) or not re.match(r"^[a-z0-9]{1,10}$", compressao):
        raise ValueError("hash ou compressão inválidos para o arquivo frio")
    return base / hash_[:2] / f"{hash_}.{compressao}"


def guardar(base: Path, hash_: str, corpo: bytes, compressao: str) -> None:
    """Escreve de forma atômica (temporário + rename); arquivo que já existe fica como está."""
    destino = caminho(base, hash_, compressao)
    if destino.exists():
        return
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = destino.with_suffix(destino.suffix + ".tmp")
    with open(temporario, "wb") as f:
        f.write(corpo)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporario, destino)


def localizar(base: Path, hash_: str) -> Path | None:
    if not _HASH.fullmatch(hash_):
        return None
    try:
        for arquivo in (base / hash_[:2]).iterdir():
            if (
                arquivo.name.startswith(hash_ + ".")
                and arquivo.suffix != ".tmp"
                and arquivo.is_file()
            ):
                return arquivo
    except (FileNotFoundError, NotADirectoryError):
        return None
    return None


def ler(base: Path, hash_: str) -> tuple[bytes, str] | None:
    arquivo = localizar(base, hash_)
    if arquivo is None:
        return None
    return arquivo.read_bytes(), arquivo.suffix.lstrip(".")


def origens(base: Path, hashes: set[str]) -> dict[str, str]:
    """Sonda somente metadados, uma vez por hash da página."""
    try:
        base.stat()
    except OSError:
        return dict.fromkeys(hashes, "indeterminado")
    resultado = {}
    for h in hashes:
        try:
            resultado[h] = "arquivo_frio" if localizar(base, h) else "ausente"
        except OSError:
            resultado[h] = "indeterminado"
    return resultado
