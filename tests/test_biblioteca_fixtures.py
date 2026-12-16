"""Cada caso aprovado é um teste (D-07): corrigir um formato não pode quebrar outro."""

from __future__ import annotations

import asyncio

import pytest

from datalake.cli import verificar_fixtures

from .conftest import PACOTE

RESULTADOS = asyncio.run(verificar_fixtures([PACOTE]))


def test_ha_casos() -> None:
    assert RESULTADOS


@pytest.mark.parametrize("resultado", RESULTADOS, ids=[r["caso"] for r in RESULTADOS])
def test_caso_aprovado(resultado: dict[str, object]) -> None:
    assert resultado["ok"], f"{resultado['erro']}\nobtido: {resultado.get('obtido')}"
