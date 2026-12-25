import asyncio
import json

import pytest

from datalake.api import capacidades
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
        "solicitar_captura",  # quem pede é o cliente; quem cura usa a fila
    }


@pytest.mark.parametrize(
    ("papel", "permitida", "negada"),
    [
        ("leitor_a", "buscar_processos", "preparar_reparo"),
        ("robo", "ingerir_bruto", "propor_script"),
        ("supervisor", "ver_operacao", "testar_script"),
        ("ia", "propor_script", "decidir_proposta"),
        ("curador", "decidir_proposta", "solicitar_captura"),
    ],
)
def test_perfil(cliente: Cliente, papel, permitida, negada):
    r = cliente.get(URL, papel)
    assert "no-store" in r.headers["cache-control"] and "Authorization" in r.headers["vary"]
    dados = r.json()
    assert dados == json.loads(_ferramenta(cliente, papel, "minhas_capacidades"))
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
