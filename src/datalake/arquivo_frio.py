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


def ler(base: Path, hash_: str) -> tuple[bytes, str] | None:
    if not _HASH.match(hash_):
        return None
    pasta = base / hash_[:2]
    if not pasta.is_dir():
        return None
    for arquivo in pasta.glob(f"{hash_}.*"):
        if arquivo.suffix != ".tmp":
            return arquivo.read_bytes(), arquivo.suffix.lstrip(".")
    return None
