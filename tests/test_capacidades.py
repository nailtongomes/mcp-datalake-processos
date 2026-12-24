import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from datalake.api import capacidades, integrar
from datalake.api.app import create_app
from datalake.api.declaracao import FERRAMENTAS
from datalake.api.servidor_mcp import criar_servidor_mcp

from .conftest import TOKENS, Cliente
from .test_mcp import _ferramenta

URL = "/v1/capacidades"


def test_contrato(cliente: Cliente) -> None:
    assert cliente.http.get(URL).status_code == 401
    assert cliente.http.get("/integracoes.json").json()["capacidades"] == URL
    # Toda ferramenta tem rota mapeada, e toda rota mapeada tem ferramenta.
    registradas = asyncio.run(criar_servidor_mcp(cliente.http.app).list_tools())
    assert {t.name for t in registradas} == set(FERRAMENTAS)
    indice = capacidades.indexar(cliente.http.app)
    mapeadas = {r for f in FERRAMENTAS.values() for r in f.rotas}
    assert mapeadas - indice.keys() == {"ver_telemetria_md"}
    assert set(cliente.get(URL, "curador").json()["ferramentas"]) == set(FERRAMENTAS) - {
        "amostras_recentes",
        "solicitar_captura",  # quem pede é o cliente; quem cura usa a fila
    }


@pytest.mark.parametrize(
    ("papel", "permitida", "negada"),
    [
        ("leitor_a", "buscar_processos", "preparar_reparo"),
        ("robo", "ingerir_bruto", "propor_script"),
        ("supervisor", "ver_operacao", "testar_script"),
        ("ia", "propor_script", "decidir_proposta"),
        ("curador", "decidir_proposta", "amostras_recentes"),
    ],
)
def test_perfil(cliente: Cliente, papel, permitida, negada):
    r = cliente.get(URL, papel)
    assert "no-store" in r.headers["cache-control"] and "Authorization" in r.headers["vary"]
    dados = r.json()
    assert dados == json.loads(_ferramenta(cliente, papel, "minhas_capacidades"))
    assert dados == integrar.executar(cliente.http, "capacidades", None, TOKENS[papel])
    assert permitida in dados["ferramentas"] and negada not in dados["ferramentas"]
    assert dados["escopo_cliente"] == (papel == "leitor_a")
    assert TOKENS[papel] not in r.text and "token:" not in r.text


def test_condicoes(cliente: Cliente) -> None:
    settings = cliente.servicos.settings
    settings.consulta_sql = ["leitor@a"]
    settings.telemetria_publica = False
    a = cliente.get(URL, "leitor_a").json()
    assert "consultar_sql" in a["ferramentas"] and "ver_operacao" not in a["ferramentas"]
    assert "consultar_sql" not in cliente.get(URL, "leitor_b").json()["ferramentas"]
    assert a["restricoes"]["consultar_script"] == {"nome": None}
    assert cliente.get("/v1/operacao/scripts/teste", "leitor_a").status_code == 403
    assert cliente.get(URL, "ia").json()["restricoes"]["reanalisar"] == {"aplicar": False}
    assert cliente.get(URL, "supervisor").json()["restricoes"]["pendencias"] == {"sanitizar": True}
    settings.telemetria_publica = True
    # O leitor pode perguntar pela saúde, mas não carrega uma ferramenta de onze visões que não usa.
    assert "ver_operacao" not in cliente.get(URL, "leitor_b").json()["ferramentas"]


def test_token_temporario(settings, monkeypatch):
    token = "temporario-de-teste-0123456789"
    fim = int(time.time()) + 3600
    settings.tokens = [f"amostras@{fim}:{token}"]
    settings.telemetria_publica = False
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(settings, tarefas=False)) as http:
        dados = http.get(URL, headers=headers).json()
        assert dados["ferramentas"] == ["amostras_recentes", "minhas_capacidades"]
        assert dados["restricoes"]["amostras_recentes"] == {
            "dias_max": settings.amostras_dias,
            "limite_max": settings.amostras_limite,
            "expira_em": fim,
        }
        with monkeypatch.context() as m:
            m.setattr(time, "time", lambda: fim)
            assert http.get(URL, headers=headers).status_code == 401
