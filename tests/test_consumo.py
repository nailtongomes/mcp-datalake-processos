"""Consumo por token observado, teto opcional e tokens recarregáveis de arquivo (D-55)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from datalake.api.app import create_app
from datalake.config import Settings
from datalake.servicos import Servicos

from .conftest import TOKENS, cabecalho

NOVO = "novo-leitor-token-0123456789"


def _cliente(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings, Servicos(settings), tarefas=False)) as client:
        yield client


@pytest.fixture
def arquivo(tmp_path: Path) -> Path:
    caminho = tmp_path / "tokens.txt"
    caminho.write_text("# tokens extras\n", encoding="utf-8")
    return caminho


@pytest.fixture
def http(settings: Settings, arquivo: Path) -> Iterator[TestClient]:
    settings = settings.model_copy(update={"tokens_arquivo": arquivo, "limite_por_minuto": 3})
    yield from _cliente(settings)


def _gravar(caminho: Path, texto: str) -> None:
    caminho.write_text(texto, encoding="utf-8")
    info = caminho.stat()  # garante mtime novo mesmo no mesmo tique do relógio
    os.utime(caminho, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


def test_token_novo_no_arquivo_vale_sem_reiniciar(http: TestClient, arquivo: Path) -> None:
    novo = {"Authorization": f"Bearer {NOVO}"}
    assert http.get("/v1/entidades", headers=novo).status_code == 401
    _gravar(arquivo, f"# cliente C\nleitor@c:{NOVO}\n")
    assert http.get("/v1/entidades", headers=novo).status_code == 200
    # Arquivo quebrado não derruba ninguém: fica a lista anterior, e o erro aparece.
    _gravar(arquivo, f"leitor@c:{NOVO}\nsem-papel\n")
    assert http.get("/v1/entidades", headers=novo).status_code == 200
    consumo = http.get("/v1/telemetria/consumo", headers=cabecalho("ia")).json()
    assert "token inválido" in consumo["arquivo_tokens"]["erro"]
    assert NOVO not in str(consumo)
    # Tirou do arquivo: deixa de valer. Os do ambiente continuam.
    _gravar(arquivo, "")
    assert http.get("/v1/entidades", headers=novo).status_code == 401
    assert http.get("/v1/entidades", headers=cabecalho("leitor_a")).status_code == 200


def test_acima_do_limite_fica_lento_e_so_depois_recusa_mas_nunca_o_curador(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("datalake.ritmo.COMECO", 0.02)
    monkeypatch.setattr("datalake.ritmo.MAIOR", 0.02)
    for n in range(1, 10):
        r = http.get("/v1/entidades", headers=cabecalho("leitor_a"))
        assert r.status_code == 200 and ("x-datalake-lento" in r.headers) == (n > 3)
    r = http.get("/v1/entidades", headers=cabecalho("leitor_a"))
    assert r.status_code == 429
    assert 1 <= int(r.headers["retry-after"]) <= 61  # até o minuto virar
    assert http.get("/v1/entidades", headers=cabecalho("leitor_b")).status_code == 200
    for _ in range(12):
        r = http.get("/v1/entidades", headers=cabecalho("curador"))
        assert r.status_code == 200 and "x-datalake-lento" not in r.headers


def test_consumo_publico_por_papel_e_detalhe_so_para_ia(http: TestClient) -> None:
    http.get("/v1/entidades", headers=cabecalho("leitor_a"))
    http.get("/v1/entidades", headers={"Authorization": "Bearer errado"})
    publico = http.get("/v1/telemetria").json()
    papeis = {p["papel"]: p for p in publico["http"]["consumo"]}
    assert papeis["leitor"]["n"] == 1
    assert publico["http"]["falhas_autenticacao"] == 1
    texto = str(publico)
    assert "leitor@a" not in texto and "testclient" not in texto and "token:" not in texto
    for token in TOKENS.values():
        assert token not in texto

    assert http.get("/v1/telemetria/consumo", headers=cabecalho("leitor_a")).status_code == 403
    detalhe = http.get("/v1/telemetria/consumo", headers=cabecalho("ia")).json()
    quem = {t["quem"]: t for t in detalhe["tokens"]}
    assert quem["leitor@a"]["n"] == 2  # o que foi negado também conta (D-246)
    assert quem["leitor@a"]["token"].startswith("token:")
    assert detalhe["falhas_autenticacao"] == {"testclient": 1}
    assert detalhe["limite_por_minuto"] == 3


def test_alerta_de_consumo_alto_sem_teto(settings: Settings) -> None:
    from datalake.telemetria import PICO_ALERTA

    for http in _cliente(settings.model_copy(update={"limite_por_minuto": 0})):
        medidor = http.app.state.medidor  # type: ignore[attr-defined]
        # Simula o pico sem fazer 600 requisições.
        http.get("/v1/entidades", headers=cabecalho("leitor_a"))
        next(iter(medidor.tokens.values())).pico_minuto = PICO_ALERTA
        melhorias = http.get("/v1/telemetria").json()["melhorias"]
        assert any(m["codigo"] == "consumo_leitor" for m in melhorias), melhorias
