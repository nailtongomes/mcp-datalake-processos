import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from datalake.api import integrar

from .conftest import TOKENS, Cliente
from .test_esteira import CAPA, CNJ, HTML

URL = "https://exemplo.test"


def test_descoberta_e_mcp(cliente: Cliente) -> None:
    http = cliente.http
    dados = integrar.executar(http, "descobrir", None, "")
    assert "/v1/brutos" in dados["rotas"]
    url = dados["integracoes"]["cliente_python"]
    assert url in http.get("/llms.txt").text and url in http.get("/").text
    arquivo = http.get(url)
    assert "attachment" in arquivo.headers["content-disposition"]
    assert arquivo.text == Path(integrar.__file__).read_text()
    assert integrar.executar(http, "identidade", None, TOKENS["ia"]) == {"papel": "ia"}
    ferramentas = integrar.executar(http, "ferramentas", None, TOKENS["ia"])["ferramentas"]
    assert {"diagnostico_operacional", "preparar_reparo"} <= set(ferramentas)


def test_ingestao_consulta(cliente: Cliente, tmp_path: Path) -> None:
    arq = tmp_path / "captura.json"
    arq.write_text(json.dumps(dict(chave=CAPA, conteudo=HTML, clientes=["a"])))
    r = integrar.executar(cliente.http, "enviar", str(arq), TOKENS["robo"])
    assert r["status"] == "novo" and r["id"]
    cliente.processar()
    ficha = integrar.executar(cliente.http, "consultar", CNJ, TOKENS["leitor_a"])
    assert ficha == {"tipos": ["capa"], "registros": 1}


@pytest.mark.parametrize(
    "origem", ["http://exemplo.test", "https://nome:senha@host", "https://host/?token=x"]
)
def test_recusa_origem(origem, capsys):
    with patch.object(integrar.httpx, "Client") as cliente:
        assert integrar.main([origem]) == 1
        cliente.assert_not_called()
    assert origem not in capsys.readouterr().err


@pytest.mark.parametrize("status", [401, 403, 404, 422, 429, 307])
def test_cli_sem_vazar_segredos(status, monkeypatch, capsys):
    monkeypatch.setenv("DATALAKE_TOKEN", "segredo-invalido")

    def falha(request):
        assert request.url.host == "exemplo.test"
        return httpx.Response(
            status, text="detalhe privado", headers={"location": "https://outro.test"}
        )

    client = httpx.Client

    def criar(**kw):
        return client(transport=httpx.MockTransport(falha), **kw)

    with patch.object(integrar.httpx, "Client", side_effect=criar):
        assert integrar.main([URL, "consultar", CNJ]) == 1
    erro = capsys.readouterr().err
    assert str(status) in erro
    assert all(x not in erro for x in ("segredo-invalido", CNJ, "detalhe privado"))


def test_padrao_apenas_descobre(monkeypatch, capsys):
    monkeypatch.setenv("DATALAKE_TOKEN", "segredo")

    def publico(request):
        assert request.method == "GET" and "Authorization" not in request.headers
        return httpx.Response(200, json={"paths": {}})

    client = httpx.Client(base_url=URL, transport=httpx.MockTransport(publico))
    with patch.object(integrar.httpx, "Client", return_value=client):
        assert integrar.main([URL]) == 0
    assert json.loads(capsys.readouterr().out)["rotas"] == []
