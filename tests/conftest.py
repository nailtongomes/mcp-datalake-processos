from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from datalake.api.app import create_app
from datalake.config import Settings
from datalake.servicos import Servicos

RAIZ = Path(__file__).resolve().parent.parent
PACOTE = RAIZ / "pacotes" / "juridico"
FIXTURES = PACOTE / "fixtures"

TOKENS = {
    "supervisor": "supervisor-teste-0123456789abcdef",
    "robo": "robo-token-0123456789abcdef",
    "leitor_a": "leitor-a-token-0123456789ab",
    "leitor_b": "leitor-b-token-0123456789ab",
    "ia": "ia-token-0123456789abcdefgh",
    "curador": "curador-token-0123456789abcd",
}


def cabecalho(papel: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[papel]}"}


@pytest.fixture
def pacote(tmp_path: Path) -> Path:
    """Cópia do pacote jurídico, para os testes poderem acrescentar scripts."""
    destino = tmp_path / "pacotes" / "juridico"
    shutil.copytree(PACOTE, destino)
    return destino


@pytest.fixture
def settings(tmp_path: Path, pacote: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'datalake.db'}",
        data_dir=tmp_path,
        pacotes=[pacote],
        tokens=[
            f"supervisor@plantao:{TOKENS['supervisor']}",
            f"robo:{TOKENS['robo']}",
            f"leitor@a:{TOKENS['leitor_a']}",
            f"leitor@b:{TOKENS['leitor_b']}",
            f"ia:{TOKENS['ia']}",
            f"curador:{TOKENS['curador']}",
        ],
        executor_processos=1,
        script_timeout_seconds=5,
        sqlite_synchronous="NORMAL",
        reler_fichas=False,  # os testes que olham a releitura ligam (D-149)
    )


class Cliente:
    """TestClient com atalhos: ``processar()`` roda o worker até esvaziar a fila."""

    def __init__(self, client: TestClient, servicos: Servicos) -> None:
        self.http = client
        self.servicos = servicos

    def processar(self) -> int:
        n: int = self.http.portal.call(self.servicos.pipeline.processar_tudo)  # type: ignore[union-attr]
        return n

    def enviar(self, chave: str, conteudo: Any, **extra: Any) -> dict[str, Any]:
        r = self.http.post(
            "/v1/brutos",
            json={"chave": chave, "conteudo": conteudo, **extra},
            headers=cabecalho("robo"),
        )
        assert r.status_code == 202, r.text
        resultado: dict[str, Any] = r.json()
        return resultado

    def get(self, url: str, papel: str = "curador", **kw: Any) -> Any:
        return self.http.get(url, headers=cabecalho(papel), **kw)

    def post(self, url: str, papel: str = "curador", **kw: Any) -> Any:
        return self.http.post(url, headers=cabecalho(papel), **kw)


@pytest.fixture
def cliente(settings: Settings) -> Iterator[Cliente]:
    servicos = Servicos(settings)
    app = create_app(settings, servicos, tarefas=False)
    with TestClient(app) as client:
        yield Cliente(client, servicos)


# Casos aprovados antigos com CNJ de dígito verificador errado. O id das publicações deles é
# hash do texto (que contém o número), então trocar no arquivo mudaria o esperado sem o script
# mudar. Nos testes que passam pelo pipeline (que recusa DV errado, D-52), troca ao carregar.
_DV_CORRIGIDO = {
    "1000001-11.2026.8.19.0001": "1000001-52.2026.8.19.0001",
    "1000003-33.2020.8.20.0001": "1000003-05.2020.8.20.0001",
}


def fixture_texto(caminho: str) -> str:
    texto = (FIXTURES / caminho).read_text(encoding="utf-8")
    for velho, novo in _DV_CORRIGIDO.items():
        texto = texto.replace(velho, novo)
        texto = texto.replace(
            velho.replace("-", "").replace(".", ""), novo.replace("-", "").replace(".", "")
        )
    return texto
