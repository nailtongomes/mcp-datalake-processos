import json
from pathlib import Path

import pytest

from .conftest import TOKENS, Cliente
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO, SCRIPT_NOVO, _script
from .test_mcp import _ferramenta


def test_descoberta_publica(cliente: Cliente) -> None:
    http = cliente.http
    home = http.get("/")
    assert home.status_code == 200 and "service-desc" in home.headers["link"]
    assert "default-src 'none'" in home.headers["content-security-policy"]
    catalogo = http.get("/integracoes.json").json()
    guia = http.get(catalogo["guia"])
    assert guia.headers["content-type"].startswith("text/plain")
    assert catalogo["mcp"]["endpoint"] == "/mcp" and "/mcp" in guia.text
    for caminho in [
        catalogo["guia"],
        catalogo["painel"],
        *catalogo["api"].values(),
        "/integracoes.json",
    ]:
        assert f'href="{caminho}"' in home.text
        assert http.get(caminho).status_code == 200
    for token in TOKENS.values():
        assert token not in home.text + guia.text + str(catalogo)
    assert http.post("/mcp", json={}).status_code == 401
    assert http.get("/v1/operacao/grupos/1/reparo").status_code == 401


@pytest.mark.parametrize("com_parser", [True, False])
def test_pacote_grupo(cliente: Cliente, pacote: Path, com_parser: bool) -> None:
    codigo = SCRIPT_NOVO.replace('"classe": campos["Classe"],', '"classe": 7,')
    if com_parser:
        _script(pacote, "capa_errada", codigo)
        cliente.post("/v1/biblioteca/recarregar")
    bid = cliente.enviar(CAPA, HTML_NOVO)["id"]
    cliente.processar()
    gid = cliente.get("/v1/grupos", "ia").json()["grupos"][0]["id"]
    url = f"/v1/operacao/grupos/{gid}/reparo"
    for papel in ("leitor_a", "robo"):
        assert cliente.get(url, papel).status_code == 403
    texto = _ferramenta(cliente, "supervisor", "preparar_reparo", grupo_id=gid)
    assert CNJ not in texto and "MARIA DE TESTE" not in texto
    dados = json.loads(texto)
    via_http = cliente.get(url, "ia").json()
    assert "MARIA DE TESTE" not in str(via_http)
    # A máscara usa um segredo novo por requisição.
    via_http["amostras"][0].pop("conteudo")
    assert via_http["amostras"][0] == {
        k: v for k, v in dados["amostras"][0].items() if k != "conteudo"
    }
    assert dados["schema"] and dados["validacao"] and dados["referencias"] == []
    [amostra] = dados["amostras"]
    assert amostra["bruto_id"] == bid and amostra["conteudo"] and not amostra["truncado"]
    if com_parser:
        assert dados["parser"]["codigo"].strip() == codigo.strip()
        assert dados["parser"]["nome"] == "capa_errada"
    else:
        assert dados["parser"] is None
    cliente.post(f"/v1/brutos/{bid}/descartar", json={"motivo": "teste"})
    assert cliente.get(url, "ia").status_code == 404


def test_reparo_sem_script_busca_referencias_ativas(cliente: Cliente) -> None:
    bid = cliente.enviar(CAPA, HTML)["id"]
    cliente.processar()
    rid = cliente.post(f"/v1/referencias/{bid}").json()["id"]
    for i in range(4):
        cliente.enviar(CAPA, HTML_NOVO + " " * i)
    cliente.processar()
    gid = cliente.get("/v1/grupos", "ia").json()["grupos"][0]["id"]
    url = f"/v1/operacao/grupos/{gid}/reparo"
    dados = cliente.get(url, "ia").json()
    assert len(dados["amostras"]) == 3
    [referencia] = dados["referencias"]
    assert referencia["id"] == rid and "amostra" not in referencia
    cliente.post(f"/v1/referencias/{rid}/arquivar", json={"motivo": "nova estrutura"})
    assert not cliente.get(url, "ia").json()["referencias"]
