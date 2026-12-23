import json
from unittest.mock import patch

from datalake import ingestao
from datalake.config import Settings

from .conftest import Cliente
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO
from .test_mcp import _ferramenta


def test_acompanhamento(cliente: Cliente) -> None:
    novo = {"chave": CAPA, "conteudo": HTML_NOVO}
    itens = [
        novo,
        novo,
        {"chave": f"outra:{CNJ}:capa", "conteudo": HTML_NOVO},
        {"chave": CAPA, "conteudo": HTML},
    ]
    with patch.object(ingestao, "assinatura", wraps=ingestao.assinatura) as assinatura:
        resposta = cliente.post("/v1/brutos:lote", "robo", json={"itens": itens}).json()
        assert assinatura.call_count == 2
    ids = [r["id"] for r in resposta["resultados"]] + [99999]
    assert ids[0] == ids[1] != ids[2]
    lote = json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=ids))
    assert [i["id"] for i in lote["itens"]] == ids
    assert lote["contagem"]["aguardando"] == 4
    assert lote["contagem"]["ausentes"] == 1
    cliente.processar()
    lote = json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=ids))
    assert lote["contagem"]["retidos"] == 3
    assert lote["contagem"]["processados"] == 1
    familias = json.loads(_ferramenta(cliente, "ia", "ver_operacao", visao="formatos_parecidos"))[
        "familias"
    ]
    assert len(familias) == 1 and familias[0]["itens"] == 2
    grupos = cliente.get("/v1/grupos").json()["grupos"]
    assert {g["id"] for g in grupos} == {g["id"] for g in familias[0]["grupos"]}
    assert all(g["exemplo"]["trecho"] for g in grupos)
    cliente.post(f"/v1/brutos/{ids[0]}/descartar", json={"motivo": "teste"})
    assert (
        json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=ids))["contagem"][
            "descartados"
        ]
        == 2
    )
    assert not json.loads(_ferramenta(cliente, "ia", "ver_operacao", visao="formatos_parecidos"))[
        "familias"
    ]


def test_limites_lote(cliente: Cliente) -> None:
    assert cliente.get("/v1/operacao/lote?ids=1", "leitor_a").status_code == 403
    assert cliente.get("/v1/operacao/falhas-similares", "leitor_a").status_code == 403
    assert cliente.get("/v1/operacao/lote?" + "&".join(["ids=1"] * 501)).status_code == 422


def test_cache_respeita_formato() -> None:
    cache: dict[tuple[str, str], tuple[str, str]] = {}
    settings = Settings()
    html = ingestao.Entrada(CAPA, HTML, formato="html")
    texto = ingestao.Entrada(CAPA, HTML, formato="texto")
    primeiro = ingestao.preparar(html, settings, cache)
    segundo = ingestao.preparar(texto, settings, cache)
    assert primeiro.hash == segundo.hash
    assert primeiro.trecho != segundo.trecho
    assert segundo == ingestao.preparar(texto, settings)
