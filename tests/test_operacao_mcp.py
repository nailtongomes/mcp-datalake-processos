"""Fluxo do acervo ao teste de regressão (issue 35)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake.cli import main

from .conftest import Cliente
from .test_conhecimento import CNJ_SOLTO, PROCESSO, _peticao
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO
from .test_mcp import _ferramenta, _rpc
from .test_trilha_e_replay import _eventos


def erro(c: Cliente, papel: str, nome: str, /, **args: Any) -> None:
    r = _rpc(c, papel, "tools/call", {"name": nome, "arguments": args}).json()["result"]
    assert r["isError"] and "next_action" in r["content"][0]["text"], r


def test_historico(cliente: Cliente) -> None:
    args = dict(chave=CAPA, conteudo=HTML, historico=True)
    erro(cliente, "robo", "ingerir_bruto", **args)
    erro(cliente, "leitor_a", "ingerir_bruto", **args, capturado_em="2020-01-01T00:00:00Z")
    r = json.loads(
        _ferramenta(cliente, "robo", "ingerir_bruto", **args, capturado_em="2024-05-01T00:00:00Z")
    )
    assert r["id"]
    cliente.processar()
    assert not _eventos(cliente)
    velho = dict(**args, capturado_em="2024-04-01T00:00:00Z")
    velho["conteudo"] = HTML.replace("15.000", "10.000")
    assert cliente.post("/v1/brutos:lote", "robo", json={"itens": [velho]}).status_code == 200
    cliente.processar()
    assert not _eventos(cliente)

    def valor() -> float:
        return cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"]["campos"]["valor_causa"][
            "valor"
        ]

    assert valor() == 15000
    cliente.enviar(CAPA, HTML.replace("15.000", "18.000"))
    cliente.processar()
    assert valor() == 18000
    eventos = _eventos(cliente)
    assert eventos
    cliente.enviar(
        CAPA, HTML.replace("15.000", "12.000"), historico=True, capturado_em="2024-06-01T00:00:00Z"
    )
    cliente.processar()
    assert valor() == 18000 and _eventos(cliente) == eventos
    sim = cliente.post(f"/v1/entidades/{CNJ}/reanalisar", "ia").json()
    assert sim["resumo"]["muda"] == 0


def test_referencia(cliente: Cliente, pacote: Path) -> None:
    bid = cliente.enviar(CAPA, HTML)["id"]
    cliente.processar()
    erro(cliente, "ia", "salvar_referencia", bruto_id=bid)
    rid = json.loads(_ferramenta(cliente, "curador", "salvar_referencia", bruto_id=bid))["id"]
    erro(cliente, "leitor_a", "listar_referencias", id=rid)
    ref = json.loads(_ferramenta(cliente, "ia", "listar_referencias", id=rid))
    assert CNJ not in str(ref) and "MARIA" not in str(ref)
    assert ref["amostra"]["consolidado"] and ref["amostra"]["bruto"]
    lista = json.loads(
        _ferramenta(
            cliente, "ia", "listar_referencias", fonte="tjrn-pje-1g", tipo="capa", formato="html"
        )
    )
    assert lista["itens"][0]["id"] == rid
    assert not json.loads(_ferramenta(cliente, "ia", "listar_referencias", formato="json"))["itens"]
    nome = ref["script"]
    codigo = json.loads(_ferramenta(cliente, "ia", "consultar_script", nome=nome, versao=1))[
        "codigo"
    ]
    for texto, ok in [
        (codigo, True),
        (
            codigo
            + '\n_original=extrai\ndef extrai(x):\n    return {**_original(x),"valor_causa":111}\n',
            False,
        ),
    ]:
        r = json.loads(
            _ferramenta(cliente, "ia", "testar_script", nome=nome, codigo=texto, referencia_id=rid)
        )
        assert r["extracao_igual"] == ok and bool(r["diff"]["caminhos"]) != ok, r
    (pacote / "scripts" / f"{nome}.py").write_text(codigo.replace("VERSAO = 1", "VERSAO = 2"))
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    h = json.loads(
        _ferramenta(cliente, "ia", "consultar_script", nome=nome, versao=1, comparar_com=2)
    )
    assert len(h["versoes"]) == 2 and "+VERSAO = 2" in h["diff"]
    # A versão em uso passou a ler mais do que a da referência: compara-se com ela (D-287).
    mais = codigo.replace("VERSAO = 1", "VERSAO = 3") + (
        '\n_original=extrai\ndef extrai(x):\n    return {**_original(x),"comarca":"Natal"}\n'
    )
    (pacote / "scripts" / f"{nome}.py").write_text(mais)
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    for texto, ok in [(mais, True), (codigo, False)]:
        r = json.loads(
            _ferramenta(cliente, "ia", "testar_script", nome=nome, codigo=texto, referencia_id=rid)
        )
        assert r["valido"] and r["extracao_igual"] == ok, r
    erro(cliente, "ia", "consultar_script", nome=nome, versao=99)


def test_curadoria(cliente: Cliente) -> None:
    bid = cliente.enviar(CAPA, HTML_NOVO, historico=True, capturado_em="2024-01-01T00:00:00Z")["id"]
    cliente.processar()
    [g] = cliente.get("/v1/grupos").json()["grupos"]
    motivo = "sessão expirada"
    erro(cliente, "ia", "decidir_pendencia", acao="descartar", motivo=motivo, grupo_id=g["id"])
    erro(
        cliente,
        "curador",
        "decidir_pendencia",
        acao="descartar",
        motivo=motivo,
        grupo_id=g["id"],
        bruto_id=bid,
    )
    assert (
        json.loads(
            _ferramenta(
                cliente,
                "curador",
                "decidir_pendencia",
                acao="descartar",
                motivo=motivo,
                grupo_id=g["id"],
            )
        )["descartados"]
        == 1
    )
    assert motivo in cliente.get("/v1/auditoria?acao=descartar").text
    bid = cliente.enviar(CAPA, "falha")["id"]
    cliente.processar()
    assert "descartado" in _ferramenta(
        cliente, "curador", "decidir_pendencia", acao="descartar", motivo=motivo, bruto_id=bid
    )
    cliente.enviar(f"jusbr:{CNJ_SOLTO}:captura", PROCESSO)
    cliente.enviar(f"autos:{CNJ_SOLTO}:peticao-inicial", _peticao("6.000,00"))
    cliente.processar()
    item = {"entidade": CNJ_SOLTO, "campo": "valor_causa", "valor": 6000}
    args = {"itens": [item], "motivo": "conferido", "aplicar": True, "valor_novo": True}
    erro(cliente, "ia", "resolver_conflitos", **args)
    _ferramenta(cliente, "curador", "resolver_conflitos", **args)
    assert not cliente.get(f"/v1/entidades/{CNJ_SOLTO}").json()["consolidado"]["conflitos"]


def test_manifesto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATALAKE_INGESTAO_TOKEN", "teste")
    arquivo = tmp_path / "itens.jsonl"
    (tmp_path / "a.html").write_text(HTML)
    arquivo.write_text(
        (json.dumps(dict(arquivo="a.html", chave=CAPA, capturado_em="2024-05-01T00:00:00Z")) + "\n")
        * 3
    )
    lotes = []

    def enviar(self: Any, url: str, json: Any) -> httpx.Response:
        lotes.append(json["itens"])
        return httpx.Response(
            200, request=httpx.Request("POST", url), json={"resultados": [{"status": "novo"}]}
        )

    monkeypatch.setattr(httpx.Client, "post", enviar)
    assert (
        main(
            [
                "ingerir",
                str(arquivo),
                "--url",
                "https://teste.invalid",
                "--historico",
                "--lote",
                "2",
            ]
        )
        == 0
    )
    assert list(map(len, lotes)) == [2, 1]
    assert lotes[0][0]["historico"] and lotes[0][0]["conteudo"] == HTML


def test_recencia_entre_fontes_e_falha_historica(cliente: Cliente) -> None:
    sem_data = HTML.replace("Consulta realizada em", "Consulta em")
    cliente.enviar(f"autos:{CNJ}:capa", sem_data, capturado_em="2025-01-01T00:00:00Z")
    cliente.processar()
    antes = _eventos(cliente)
    cliente.enviar(
        CAPA,
        sem_data.replace("PROCEDIMENTO COMUM CÍVEL", "EXECUÇÃO FISCAL"),
        historico=True,
        capturado_em="2024-01-01T00:00:00Z",
    )
    cliente.enviar(CAPA, HTML_NOVO, historico=True, capturado_em="2024-02-01T00:00:00Z")
    cliente.processar()
    c = cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"]
    assert c["campos"]["classe"]["fonte"] == "autos", c["campos"]["classe"]
    assert _eventos(cliente) == antes
    assert not cliente.get("/v1/operacao/radar", "ia").json()["falhas_recentes"]
    [g] = cliente.get("/v1/grupos").json()["grupos"]
    assert cliente.post(f"/v1/grupos/{g['id']}/reservar", "ia").json()["itens"]
    erro(
        cliente,
        "curador",
        "decidir_pendencia",
        acao="descartar",
        grupo_id=g["id"],
        motivo="captcha",
    )
