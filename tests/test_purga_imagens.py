"""A purga do GHCR (D-119) nunca pode levar a imagem em uso nem uma parte dela."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

CAMINHO = Path(__file__).parents[1] / ".github/scripts/purgar_imagens.py"
_spec = importlib.util.spec_from_file_location("purgar_imagens", CAMINHO)
assert _spec and _spec.loader
purga: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(purga)


class Registro:
    """Cada imagem com tag aponta para duas partes sem tag, como as do buildx."""

    def __init__(self) -> None:
        self.imagens: list[dict[str, Any]] = []
        self.partes: dict[str, list[str]] = {}

    def _por(self, nome: str, tags: list[str]) -> None:
        n = len(self.imagens)
        self.imagens.append(
            {
                "id": n,
                "name": nome,
                "created_at": f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}Z",
                "metadata": {"container": {"tags": tags}},
            }
        )

    def publicar(self, *tags: str) -> None:
        nome = "+".join(tags)
        self.partes[nome] = [f"{nome}/amd64", f"{nome}/atestado"]
        for parte in self.partes[nome]:
            self._por(parte, [])
        self._por(nome, list(tags))

    def apagadas(self) -> set[str]:
        return {v["name"] for v in purga.escolher(self.imagens, self.partes.__getitem__)}


def test_guarda_as_recentes_e_as_partes_delas() -> None:
    r = Registro()
    r.publicar("estavel")  # tag posta à mão: não é da purga
    for i in range(12):
        r.publicar(f"0.{i}.0")
        r.publicar(f"sha-{i:07x}")
    r._por("orfa", [])
    r.publicar("latest", "sha-abcdef0")
    apagadas = r.apagadas()
    com_tag = {n for n in apagadas if n in r.partes}
    # 0.10.0 é mais nova que 0.9.0: a ordem é a da versão, não a do texto.
    assert com_tag == {f"0.{i}.0" for i in range(7)} | {f"sha-{i:07x}" for i in range(3)}
    assert apagadas - com_tag == {"orfa"} | {p for n in com_tag for p in r.partes[n]}


def test_poucas_imagens_ou_sem_latest_nao_apaga() -> None:
    r = Registro()
    r.publicar("0.1.0", "sha-0000001")
    with pytest.raises(RuntimeError, match="latest"):
        r.apagadas()
    r.publicar("latest", "sha-0000002")
    assert r.apagadas() == set()


def test_latest_antiga_e_parte_compartilhada_ficam() -> None:
    r = Registro()
    r.publicar("latest", "sha-0000000")
    r.publicar("sha-0000001")
    r.partes["sha-0000001"] = r.partes["latest+sha-0000000"]  # mesmo conteúdo, duas imagens
    for i in range(2, 14):
        r.publicar(f"sha-{i:07x}")
    apagadas = r.apagadas()
    assert "latest+sha-0000000" not in apagadas and "sha-0000001" in apagadas
    assert not apagadas & set(r.partes["latest+sha-0000000"])


def test_falha_ao_ler_uma_imagem_interrompe() -> None:
    r = Registro()
    r.publicar("latest")

    def quebra(_: str) -> list[str]:
        raise OSError("registro fora do ar")

    with pytest.raises(OSError):
        purga.escolher(r.imagens, quebra)
