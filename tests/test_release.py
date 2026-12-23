"""Fluxo de integração pública até o consumo de uma captura reparada."""

import json
from pathlib import Path

import pytest

from datalake import __version__
from datalake.api import integrar

from .conftest import TOKENS, Cliente
from .test_esteira import CAPA, CNJ, HTML_NOVO, SCRIPT_NOVO
from .test_mcp import _ferramenta


@pytest.mark.parametrize("rota", ["/v1/telemetria", "/v1/telemetria.md"])
def test_telemetria_privada_sem_cache_compartilhado(cliente: Cliente, rota: str) -> None:
    settings = cliente.servicos.settings
    settings.telemetria_publica = True
    publica = cliente.http.get(rota)
    assert publica.status_code == 200
    assert publica.headers["cache-control"] == "public, max-age=30"
    assert publica.headers["access-control-allow-origin"] == "*"
    settings.telemetria_publica = False
    assert cliente.http.get(rota).status_code == 401
    assert cliente.get(rota, "leitor_a").status_code == 403
    privada = cliente.get(rota, "supervisor")
    assert privada.status_code == 200
    assert privada.headers["cache-control"] == "private, no-store"
    assert "Authorization" in privada.headers["vary"]
    assert "access-control-allow-origin" not in privada.headers


def test_reparo_ponta_a_ponta(cliente: Cliente, tmp_path: Path) -> None:
    http = cliente.http
    catalogo = http.get("/integracoes.json").json()
    assert http.get(catalogo["api"]["openapi"]).json()["info"]["version"] == __version__
    assert http.get(catalogo["capacidades"]).status_code == 401
    perfil = integrar.executar(http, "capacidades", None, TOKENS["ia"])
    assert "preparar_reparo" in perfil["ferramentas"]
    assert "decidir_proposta" not in perfil["ferramentas"]

    arquivo = tmp_path / "captura.json"
    arquivo.write_text(json.dumps({"chave": CAPA, "conteudo": HTML_NOVO, "clientes": ["a"]}))
    bid = integrar.executar(http, "enviar", str(arquivo), TOKENS["robo"])["id"]
    cliente.processar()
    [grupo] = json.loads(_ferramenta(cliente, "supervisor", "ver_operacao", visao="diagnostico"))[
        "grupos"
    ]
    assert grupo["ultimo_motivo"] == "sem_script"
    gid = grupo["grupo_id"]
    url = f"/v1/operacao/grupos/{gid}/reparo"
    assert cliente.get(url, "leitor_a").status_code == 403
    assert "no-store" in cliente.get(url, "ia").headers["cache-control"]
    pacote = json.loads(_ferramenta(cliente, "ia", "preparar_reparo", grupo_id=gid))
    assert pacote["parser"] is None and pacote["schema"]
    assert pacote["amostras"][0]["bruto_id"] == bid
    assert CNJ not in str(pacote) and "MARIA DE TESTE" not in str(pacote)

    script = {"nome": "capa_mcp", "codigo": SCRIPT_NOVO}
    ensaio = json.loads(_ferramenta(cliente, "ia", "testar_script", bruto_id=bid, **script))
    assert ensaio["valido"]
    proposta = _ferramenta(
        cliente, "ia", "propor_script", grupo_id=gid, exemplos=[{"entrada": HTML_NOVO}], **script
    )
    assert "APROVÁVEL" in proposta
    pid = cliente.get("/v1/propostas", "ia").json()["propostas"][0]["id"]
    decisao = {"proposta_id": pid, "aprovar": True, "motivo": "exemplo conferido"}
    assert "Sem permissão" in _ferramenta(cliente, "ia", "decidir_proposta", **decisao)
    assert cliente.get(f"/v1/entidades/{CNJ}", "leitor_a").status_code == 404
    assert "aprovada" in _ferramenta(cliente, "curador", "decidir_proposta", **decisao)
    cliente.processar()
    lote = json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=[bid]))
    assert lote["contagem"]["processados"] == 1
    assert cliente.get(url, "ia").status_code == 404
    assert integrar.executar(http, "consultar", CNJ, TOKENS["leitor_a"])["tipos"] == ["capa"]
    assert cliente.get(f"/v1/entidades/{CNJ}", "leitor_b").status_code == 404
    _ferramenta(cliente, "curador", "salvar_referencia", bruto_id=bid)
    [ref] = json.loads(
        _ferramenta(
            cliente,
            "ia",
            "listar_referencias",
            script=script["nome"],
            arquivada=False,
            ficha_alterada=False,
        )
    )["itens"]
    assert ref["origem_corpo"] == "banco"
