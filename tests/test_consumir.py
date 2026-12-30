"""O cliente de consumo que o serviço entrega e o fluxo n8n de exemplo (D-112)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from datalake.api import consumir

from .conftest import RAIZ, TOKENS, Cliente, cabecalho
from .test_agentes import _muitos_andamentos
from .test_compartilhamentos import emitir
from .test_esteira import CAPA, CNJ, HTML, _cnj
from .test_mcp import OUTRO, _base

URL = "https://exemplo.test"


def _ponte(cliente: Cliente) -> httpx.Client:
    """O httpx de verdade do cliente, falando com o serviço do teste."""

    def responder(r: httpx.Request) -> httpx.Response:
        s = cliente.http.request(
            r.method, r.url.raw_path.decode(), content=r.content, headers=dict(r.headers)
        )
        cab = {k: v for k, v in s.headers.items() if k != "content-encoding"}
        return httpx.Response(s.status_code, content=s.content, headers=cab)

    return httpx.Client(base_url=URL, transport=httpx.MockTransport(responder))


def _cliente(cliente: Cliente, papel: str = "leitor_a") -> consumir.Datalake:
    return consumir.Datalake(URL, TOKENS[papel], http=_ponte(cliente))


def test_arquivo_servido_e_anunciado(cliente: Cliente) -> None:
    url = cliente.http.get("/integracoes.json").json()["cliente_consumo"]
    arquivo = cliente.http.get(url)
    assert "attachment" in arquivo.headers["content-disposition"]
    assert arquivo.text == Path(consumir.__file__).read_text("utf-8")
    assert url in cliente.http.get("/llms.txt").text and url in cliente.http.get("/").text


def test_ler_a_carteira(cliente: Cliente) -> None:
    _base(cliente)
    d = _cliente(cliente)
    assert [i["entidade"] for i in d.buscar(q="maria")] == [CNJ]
    ficha = d.ficha(CNJ)
    assert d.ficha(CNJ) is ficha  # 304: veio da memória
    estados = {i["numero"]: i["estado"] for i in d.fichas([CNJ, OUTRO, CNJ])}
    assert estados == {CNJ: "ok", OUTRO: "nao_encontrada"}
    itens, cursor = d.mudancas()
    assert itens and d.mudancas(cursor) == ([], cursor)
    with pytest.raises(httpx.HTTPStatusError):
        d.ficha(OUTRO)


def test_andamentos_atravessam_as_paginas(cliente: Cliente) -> None:
    _muitos_andamentos(cliente, 230)
    todos = list(_cliente(cliente, "ia").andamentos(CNJ))
    assert [i["posicao"] for i in todos] == list(range(230, 0, -1))


def test_solicitar_e_aviso_de_vencimento(cliente: Cliente) -> None:
    _base(cliente)
    token = emitir(cliente, solicitar=True)["token"]
    d = consumir.Datalake(URL, token, http=_ponte(cliente))
    r = d.solicitar([_cnj("0805555", "2024.8.20.0001"), "123"], ["dados"])
    assert r["contagem"]["invalido"] == 1 and len(r["itens"]) == 2
    assert d.dias_do_token is None


def test_sincronizar_baixa_so_o_que_mudou(cliente: Cliente, tmp_path: Path) -> None:
    _base(cliente)
    pasta = tmp_path / "processos"
    d = _cliente(cliente)
    assert d.sincronizar(pasta) == {
        "processos": 1,
        "baixadas": 1,
        "sem_mudanca": 0,
        "fora_da_carteira": 0,
    }
    assert json.loads((pasta / f"{CNJ}.json").read_text("utf-8"))["entidade"] == CNJ
    assert d.sincronizar(pasta)["baixadas"] == 0

    cliente.enviar(CAPA, HTML.replace("MARIA DE TESTE", "JOANA DE TESTE"))
    cliente.processar()
    assert d.sincronizar(pasta)["baixadas"] == 1
    assert "JOANA" in (pasta / f"{CNJ}.json").read_text("utf-8")

    # Processo antigo, liberado só agora: não gera evento, mas tem de chegar.
    corpo = {"entidades": [OUTRO], "etiquetas": ["cliente_a"], "avisar_clientes": False}
    assert cliente.post("/v1/etiquetas", json=corpo).status_code == 200
    assert d.sincronizar(pasta)["baixadas"] == 1 and (pasta / f"{OUTRO}.json").exists()

    # Saiu da carteira: o arquivo não some sozinho. Arquivo apagado volta.
    cliente.post("/v1/etiquetas", json={**corpo, "remover": True})
    (pasta / f"{CNJ}.json").unlink()
    r = d.sincronizar(pasta)
    assert (r["baixadas"], r["fora_da_carteira"]) == (1, 1)
    assert (pasta / f"{OUTRO}.json").exists() and not list(pasta.glob("*.parcial"))


def test_sincronizar_a_resumida_e_seguir_so_o_que_mudou(cliente: Cliente, tmp_path: Path) -> None:
    _base(cliente)
    d = _cliente(cliente)
    assert d.sincronizar(tmp_path, "resumida")["baixadas"] == 1
    gravada = json.loads((tmp_path / f"{CNJ}.json").read_text("utf-8"))
    assert gravada["numero"] == CNJ and "historico" in gravada

    ((primeira, cursor),) = d.mudadas()
    assert primeira == [gravada]
    assert list(d.mudadas(cursor)) == [([], cursor)]
    cliente.enviar(CAPA, HTML.replace("MARIA DE TESTE", "JOANA DE TESTE"))
    cliente.processar()
    ((mudou, novo),) = d.mudadas(cursor)
    assert "JOANA" in json.dumps(mudou) and novo != cursor


def test_espera_quando_o_servico_pede(monkeypatch: pytest.MonkeyPatch) -> None:
    pausas: list[float] = []
    monkeypatch.setattr(consumir.time, "sleep", pausas.append)
    respostas = iter(
        [
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(503),
            httpx.Response(
                200, json={"itens": [], "proximo": 5}, headers={"X-Datalake-Token-Dias": "2"}
            ),
        ]
    )
    http = httpx.Client(base_url=URL, transport=httpx.MockTransport(lambda r: next(respostas)))
    d = consumir.Datalake(URL, "x" * 20, http=http)
    assert d.mudancas() == ([], 5) and pausas == [7, 4] and d.dias_do_token == 2


def test_servico_em_atualizacao_nao_derruba_o_programa(monkeypatch: pytest.MonkeyPatch) -> None:
    pausas: list[float] = []
    monkeypatch.setattr(consumir.time, "sleep", pausas.append)
    fora = [httpx.ConnectError("recusada"), httpx.ReadError("caiu no meio"), httpx.Response(502)]
    volta = [*fora, httpx.Response(200, json={"itens": [], "proximo": 5})]

    def responder(_: httpx.Request) -> httpx.Response:
        r = volta.pop(0) if volta else fora[0]
        if isinstance(r, Exception):
            raise r
        return r

    http = httpx.Client(base_url=URL, transport=httpx.MockTransport(responder))
    d = consumir.Datalake(URL, "x" * 20, http=http)
    assert d.mudancas() == ([], 5) and pausas == [2, 4, 8]
    with pytest.raises(httpx.ConnectError):  # não voltou: desiste e diz
        d.mudancas()
    assert len(pausas) == 3 + consumir.TENTATIVAS - 1


@pytest.mark.parametrize(
    "origem", ["http://exemplo.test", "https://nome:senha@host", "https://host/?token=x"]
)
def test_token_so_vai_para_https(origem: str, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DATALAKE_TOKEN", "segredo-qualquer")
    with patch.object(consumir.httpx, "Client") as falso:
        assert consumir.main([origem, "buscar", "x"]) == 1
        falso.assert_not_called()
    erro = capsys.readouterr().err
    assert origem not in erro and "segredo" not in erro


def test_linha_de_comando(cliente: Cliente, tmp_path: Path, monkeypatch, capsys) -> None:
    _base(cliente)
    monkeypatch.setenv("DATALAKE_TOKEN", TOKENS["leitor_a"])
    ponte = _ponte(cliente)
    monkeypatch.setattr(ponte, "close", lambda: None)
    with patch.object(consumir.httpx, "Client", return_value=ponte):

        def rodar(*args: str) -> Any:
            assert consumir.main([URL, *args]) == 0, capsys.readouterr().err
            return json.loads(capsys.readouterr().out)

        assert rodar("ficha", CNJ)["entidade"] == CNJ
        assert rodar("resumos", CNJ, OUTRO)[1]["estado"] == "nao_encontrada"
        assert rodar("andamentos", CNJ, "--desde", "2000-01") is not None
        assert rodar("mudancas")["proximo"] > 0
        assert rodar("carteira", "parte ré", "--por", "tribunal")["processos"] == 1
        assert rodar("carteira", "parte ré", "--lista", "todos")["itens"][0]["numero"] == CNJ
        assert rodar("sincronizar", str(tmp_path / "p"))["baixadas"] == 1
        assert consumir.main([URL, "ficha", OUTRO]) == 1
        erro = capsys.readouterr().err
        assert "404" in erro and OUTRO not in erro and TOKENS["leitor_a"] not in erro
        assert consumir.main([URL, "ficha", "../../etc/passwd"]) == 1


def test_fluxo_n8n_ligado_e_com_rotas_que_existem(cliente: Cliente) -> None:
    fluxo = json.loads(
        (RAIZ / "examples" / "consumo" / "n8n-consumir-datalake.json").read_text("utf-8")
    )
    nomes = [n["name"] for n in fluxo["nodes"]]
    assert len(set(nomes)) == len(nomes) == len({n["id"] for n in fluxo["nodes"]})
    for origem, saida in fluxo["connections"].items():
        assert origem in nomes
        assert all(ligacao["node"] in nomes for ramo in saida["main"] for ligacao in ramo)
    codigo = json.dumps(fluxo, ensure_ascii=False)
    assert set(re.findall(r"\$\('([^']+)'\)", codigo)) <= set(nomes)
    assert "Bearer " not in codigo  # o token fica na credencial do n8n
    _base(cliente)
    valores = {"numeros": CNJ, "depois_de": "0"}
    for no in fluxo["nodes"]:
        if not no["type"].endswith("httpRequest"):
            continue
        p = no["parameters"]
        assert p["authentication"] == "genericCredentialType"
        params = {
            q["name"]: valores.get(q["name"], q["value"])
            for q in p["queryParameters"]["parameters"]
        }
        caminho = p["url"].removeprefix("https://datalake.exemplo.com")
        r = cliente.http.get(caminho, params=params, headers=cabecalho("leitor_a"))
        assert r.status_code == 200, r.text
