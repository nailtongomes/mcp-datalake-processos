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
    assert json.loads(_ferramenta(cliente, P, "ver_operacao"))["itens_parados"] == 1
    [falha] = json.loads(_ferramenta(cliente, P, "ver_operacao", visao="falhas"))["falhas"]
    assert falha["itens"] == 1
    assert cliente.get("/v1/operacao/falhas?fonte=outra", P).json()["falhas"] == []
    assert "formato desconhecido" not in _ferramenta(
        cliente, P, "amostra_pendencia", grupo_id=falha["grupo_id"]
    )
    assert cliente.get("/v1/pendencias/exportar?limite=1", P).status_code == 403
    assert cliente.get("/v1/pendencias/exportar?grupo_id=1&limite=6", P).status_code == 403
    script = json.loads(_ferramenta(cliente, P, "consultar_script", nome="pje_capa_html"))
    assert script["historico"][0]["sha"] == script["sha"]
    assert "extrai" in script["codigo"] and script["schema"]
    log = _ferramenta(cliente, P, "ver_operacao", visao="auditoria", motivo="leitura_supervisor")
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


def test_monitoramento(cliente: Cliente) -> None:
    import time

    from sqlalchemy import update

    from datalake import estados
    from datalake.schema import brutos

    url = "/v1/operacao/monitoramento"
    for papel in ("leitor_a", "robo"):
        assert cliente.get(url, papel).status_code == 403
    assert cliente.get(url + "?minimo=0", P).status_code == 422
    fim = int(time.time()) // 86400 * 86400
    ids = [cliente.enviar(CAPA, f"conteudo {i}")["id"] for i in range(7)]

    async def preparar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            for i, (tempo, estado, versao) in enumerate(
                [
                    (-172801, estados.FALHOU, 1),
                    (-172800, estados.LIMPO, 1),
                    (-86401, estados.LIMPO, 1),
                    (-86400, estados.FALHOU, 2),
                    (-1, estados.LIMPO, 2),
                    (0, estados.FALHOU, 2),
                    (-2, estados.RECEBIDO, 2),
                ]
            ):
                await conn.execute(
                    update(brutos)
                    .where(brutos.c.id == ids[i])
                    .values(
                        recebido_em=fim + tempo,
                        estado=estado,
                        script="parser",
                        script_versao=versao,
                    )
                )

    cliente.http.portal.call(preparar)
    r = cliente.get(url, P, params={"minimo": 2, "aumento_pp": 50}).json()
    total, v1, v2 = r["grupos"]
    assert total["anterior"]["total"] == 2 and total["atual"]["percentual"] == 50
    assert total["situacao"] == "alerta" and total["chave_alerta"]
    assert v1["situacao"] == v2["situacao"] == "amostra_insuficiente"
    assert v1["atual"]["percentual"] is None and v2["anterior"]["total"] == 0
    assert (
        json.loads(
            _ferramenta(cliente, P, "ver_operacao", visao="comparacao", minimo=2, queda_pp=50)
        )
        == r
    )
    assert cliente.get(url, P).json()["grupos"][0]["chave_alerta"] is None
