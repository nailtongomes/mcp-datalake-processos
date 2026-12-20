import json

import pytest

from datalake.config import validar_tokens

from .conftest import TOKENS, Cliente
from .test_esteira import CAPA
from .test_mcp import _base, _ferramenta

P = "supervisor"


def test_identidade() -> None:
    for papel in ("supervisor", "supervisor@", "supervisor@*", "supervisor@a@b"):
        with pytest.raises(ValueError):
            validar_tokens([f"{papel}:{TOKENS[P]}"])
    with pytest.raises(ValueError, match="repetido"):
        validar_tokens([f"supervisor@a:{TOKENS[P]}", f"supervisor@a:{TOKENS['ia']}"])


def test_diagnostico(cliente: Cliente) -> None:
    assert cliente.get("/v1/quem-sou", P).json()["nome"] == "plantao"
    cliente.enviar(CAPA, "formato desconhecido")
    cliente.processar()
    assert json.loads(_ferramenta(cliente, P, "resumo_operacional"))["itens_parados"] == 1
    [falha] = json.loads(_ferramenta(cliente, P, "listar_falhas"))["falhas"]
    assert falha["itens"] == 1
    assert cliente.get("/v1/operacao/falhas?fonte=outra", P).json()["falhas"] == []
    assert "formato desconhecido" in _ferramenta(
        cliente, P, "amostra_pendencia", grupo_id=falha["grupo_id"]
    )
    assert cliente.get("/v1/pendencias/exportar?limite=1", P).status_code == 403
    assert cliente.get("/v1/pendencias/exportar?grupo_id=1&limite=6", P).status_code == 403
    script = json.loads(_ferramenta(cliente, P, "consultar_script", nome="pje_capa_html"))
    assert script["historico"][0]["sha"] == script["sha"]
    assert "extrai" in script["codigo"] and script["schema"]
    log = _ferramenta(cliente, P, "consultar_auditoria", acao="leitura_supervisor")
    assert "supervisor@plantao" in log and "pendencias/exportar" in log
    assert TOKENS[P] not in log and "formato desconhecido" not in log
    for papel in ("robo", "leitor_a", "leitor_b"):
        assert cliente.get("/v1/operacao/falhas", papel).status_code == 403
        assert "Sem permissão" in _ferramenta(
            cliente, papel, "consultar_script", nome="pje_capa_html"
        )


def test_somente_leitura(cliente: Cliente) -> None:
    _base(cliente)
    assert len(cliente.get("/v1/entidades", P).json()["itens"]) == 2
    r = cliente.post("/v1/sinais", "ia", json={"categoria": "erro", "texto": "falha na captura"})
    assert r.status_code == 201
    assert cliente.get("/v1/operacao/resumo", P).json()["sinais_abertos"] == 1
    for rota in (
        "sinais/1/resolver",
        "grupos/1/reservar",
        "grupos/1/reprocessar",
        "propostas",
        "propostas/1/aprovar",
        "biblioteca/recarregar",
        "consultas:sql",
        "brutos",
        "pedidos:lote",
        "reanalises:lote",
    ):
        assert cliente.post("/v1/" + rota, P, json={}).status_code == 403, rota
    assert "Sem permissão" in _ferramenta(
        cliente, P, "decidir_proposta", proposta_id=1, aprovar=True
    )
    assert "Sem permissão" in _ferramenta(cliente, P, "propor_script", nome="teste", codigo="pass")
    assert "falha na captura" in _ferramenta(cliente, P, "listar_sinais")


def test_toda_rota_de_mutacao_recusa_supervisor(cliente: Cliente) -> None:
    """Uma rota nova também precisa negar acesso antes de validar o corpo."""
    import re

    from .conftest import cabecalho

    verificadas = set()
    for caminho, metodos in cliente.http.get("/openapi.json").json()["paths"].items():
        if not caminho.startswith("/v1/"):
            continue
        for metodo in {"put", "patch", "post", "delete"} & metodos.keys():
            url = re.sub(r"\{[^}]+\}", "1", caminho)
            r = cliente.http.request(metodo, url, headers=cabecalho(P), json={})
            assert r.status_code == 403, (metodo, caminho, r.status_code)
            verificadas.add(caminho)
    assert {"/v1/propostas", "/v1/brutos", "/v1/visoes"} <= verificadas
