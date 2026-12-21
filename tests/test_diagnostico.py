import json

from .conftest import Cliente
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO
from .test_mcp import _ferramenta


def test_compacto(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML)
    cliente.processar()

    def ler(**args: object) -> str:
        return _ferramenta(cliente, "ia", "inspecionar_captura", entidade=CNJ, **args)

    completa = ler()
    curta = ler(secoes=["qualidade"])
    assert len(curta) < len(completa) / 3 and json.loads(curta)["qualidade"]["completude_pct"] > 50
    assert "…" in ler(limite_texto=50)
    assert "next_action" in ler(secoes=["xyz"])
    bid = cliente.enviar(CAPA, HTML_NOVO)["id"]
    cliente.processar()
    assert json.loads(ler(bruto_id=bid))["capturas"][0]["proxima_acao"] == "propor_script"


def test_cache(cliente: Cliente) -> None:
    b = cliente.servicos.biblioteca
    for url in ["/v1/biblioteca", "/v1/tipos/capa/schema"]:
        assert cliente.get(url).json() == cliente.get(url).json()
    assert b.catalogo_json and b.schemas_json["capa"]
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    assert cliente.servicos.biblioteca is not b and not cliente.servicos.biblioteca.schemas_json
