"""O aviso único depois de trocar a imagem (D-191)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from datalake import atualizacao
from datalake.schema import auditoria

from .conftest import Cliente
from .test_mcp import _ferramenta
from .test_qualidade import _script
from .test_releitura import _duas_fichas, _reler

HOJE = "/v1/curadoria/hoje"


def _no_banco(cliente: Cliente, fazer: Any) -> Any:
    async def rodar() -> Any:
        async with cliente.servicos.db.escrita() as conn:
            return await fazer(conn)

    return cliente.http.portal.call(rodar)


def _subir(cliente: Cliente, monkeypatch: pytest.MonkeyPatch, versao: str) -> bool:
    monkeypatch.setattr(atualizacao, "__version__", versao)
    novo: bool = _no_banco(cliente, atualizacao.registrar)
    return novo


def _aviso(cliente: Cliente, papel: str = "curador") -> Any:
    return cliente.get(HOJE, papel).json()["atualizacao"]


def test_base_nova_nao_avisa(cliente: Cliente) -> None:
    assert _aviso(cliente) is None


def test_resume_o_que_a_versao_fez_e_some_quando_visto(
    cliente: Cliente, pacote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _duas_fichas(cliente, pacote)
    assert _subir(cliente, monkeypatch, "9.1.0")
    assert not _subir(cliente, monkeypatch, "9.1.0")  # reiniciar não é atualizar
    parado = _aviso(cliente)
    assert parado["melhoraram"] == 0 and "Nenhuma ficha precisou mudar." in parado["texto"]

    _script(pacote, 2, corrigido=True)
    feito = _reler(cliente)
    a = _aviso(cliente)
    assert (a["versao"], a["relendo"]) == ("9.1.0", False)
    assert a["melhoraram"] == feito["atualizadas"] and len(a["exemplos"]) == a["melhoraram"]
    assert a["em_espera"] == feito["esperando"] == 1
    assert "1 ficha espera a decisão do curador" in a["texto"]
    assert a["decisoes"] >= 1 and a["scripts_novos"]
    assert _ferramenta(cliente, "ia", "o_que_fazer_hoje").startswith(a["texto"])

    assert cliente.post(f"{HOJE}:visto", papel="ia").status_code == 403
    assert cliente.post(f"{HOJE}:visto").json() == {"visto": True}
    assert _aviso(cliente) is None

    assert _subir(cliente, monkeypatch, "9.2.0")  # a próxima versão avisa de novo, do zero
    a = _aviso(cliente)
    assert (a["de"], a["melhoraram"], a["em_espera"]) == ("9.1.0", 0, 1)
    assert a["texto"].startswith("Versão 9.2.0 no ar (antes, 9.1.0).")


def test_sai_sozinho_em_uma_semana(
    cliente: Cliente, pacote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _duas_fichas(cliente, pacote)
    _subir(cliente, monkeypatch, "9.1.0")
    assert _aviso(cliente)
    velho = time.time() - atualizacao.PRAZO - 60
    _no_banco(
        cliente,
        lambda conn: conn.execute(
            update(auditoria).where(auditoria.c.acao == atualizacao.ACAO).values(quando=velho)
        ),
    )
    assert _aviso(cliente) is None
