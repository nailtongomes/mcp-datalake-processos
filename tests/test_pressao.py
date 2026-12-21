import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from datalake import profundidade, reparo
from datalake.config import Settings

from .conftest import TOKENS, Cliente
from .test_esteira import CAPA, CNJ, HTML
from .test_mcp import _ferramenta, _rpc


@pytest.mark.parametrize(
    "rota,corpo",
    [
        ("/v1/brutos", '{"a":' * 20000 + "1" + "}" * 20000),
        ("/v1/brutos", "[" * 5000 + "]" * 5000),
        ("/v1/brutos:lote", '{"itens":[{"conteudo":' + "[" * 3000 + "]" * 3000 + "}]}"),
        (
            "/v1/classificados:lote",
            '{"itens":[{"dados":' + '{"a":' * 3000 + "1" + "}" * 3000 + "}]}",
        ),
        (f"/v1/brutos/pje/{CNJ}/capa", "[" * 5000 + "]" * 5000),
    ],
)
def test_profundidade_http(cliente: Cliente, rota, corpo):
    r = cliente.http.post(
        rota,
        content=corpo,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + TOKENS["ia"]},
    )
    assert r.status_code == 422 and r.json()["detail"] == profundidade.MENSAGEM
    assert cliente.http.get("/ready").status_code == 200


@pytest.mark.parametrize("texto", ['{"a":' * 20000 + "1" + "}" * 20000, "[" * 5000 + "]" * 5000])
def test_json_embutido(cliente: Cliente, texto):
    item = dict(chave=CAPA, conteudo=texto)
    r = cliente.post("/v1/brutos", "robo", json=item)
    assert r.status_code == 422 and "níveis" in r.text
    lote = cliente.post(
        "/v1/brutos:lote", "robo", json={"itens": [item, dict(chave=CAPA, conteudo=HTML)]}
    )
    assert [i["status"] for i in lote.json()["resultados"]] == ["invalido", "novo"]


def test_limite_e_aspas():
    n = profundidade.MAX_NIVEIS
    assert not profundidade.excessiva(b"[" * n + b"]" * n)
    assert profundidade.excessiva(b"[" * (n + 1) + b"]" * (n + 1))
    assert not profundidade.excessiva(json.dumps(['"' + ("[" * 1000) + "\\", {}] * 100).encode())
    assert not profundidade.excessiva(json.dumps([{}] * 500).encode())
    assert profundidade.excessiva(("[" * 200 + "]" * 200).encode("utf-16"))


@pytest.mark.parametrize("tamanho", [0, 501, 100000])
def test_mcp_lote_excessivo(cliente: Cliente, tamanho, caplog):
    r = _rpc(
        cliente,
        "ia",
        "tools/call",
        {"name": "acompanhar_lote", "arguments": {"ids": list(range(tamanho))}},
    )
    resultado = r.json()["result"]
    texto = resultado["content"][0]["text"]
    assert resultado["isError"] and "next_action" in texto and "500" in texto and "422" in texto
    assert not any(r.exc_info for r in caplog.records)


def test_ruido_auditado(cliente: Cliente):
    cliente.enviar(CAPA, HTML, clientes=["a"])
    cliente.processar()
    antes = cliente.get(f"/v1/entidades/{CNJ}", "leitor_a").json()["consolidado"]
    cliente.servicos.settings.descartar_ruido_html = ["tjrn-pje-1g:capa"]
    pagina = "<html><body><h1>Sessão expirada!</h1>" + (" " * 700) + "</body></html>"
    bid = cliente.enviar(CAPA, pagina)["id"]
    cliente.processar()
    lote = json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=[bid]))
    assert lote["contagem"]["descartados"] == 1
    assert not cliente.get("/v1/grupos").json()["grupos"]
    assert cliente.get(f"/v1/entidades/{CNJ}", "leitor_a").json()["consolidado"] == antes
    [evento] = cliente.get("/v1/auditoria?acao=descartar_ruido_html").json()["itens"]
    assert evento["alvo"] == f"bruto:{bid}" and pagina not in str(evento)


@pytest.mark.parametrize(
    "regra,extra",
    [
        ([], ""),
        (["outra:capa"], ""),
        (["tjrn-pje-1g:capa"], "outras informações"),
        (["tjrn-pje-1g:capa"], " " * 2048),
    ],
)
def test_nao_descarta_por_tamanho_ou_trecho(cliente: Cliente, regra, extra):
    cliente.servicos.settings.descartar_ruido_html = regra
    cliente.enviar(CAPA, f"<html><body>Sessão expirada{extra}</body></html>")
    cliente.processar()
    assert cliente.get("/v1/grupos").json()["grupos"]


def test_config_ruido(monkeypatch):
    monkeypatch.setenv("DATALAKE_DESCARTAR_RUIDO_HTML", "pje:capa,outra:capa")
    assert Settings().descartar_ruido_html == ["pje:capa", "outra:capa"]
    with pytest.raises(ValueError):
        Settings(descartar_ruido_html=["*:capa"])


def test_ensaio_ocupado(cliente: Cliente, monkeypatch):
    iniciou = threading.Event()
    liberar = threading.Event()

    async def lento(*args):
        iniciou.set()
        await asyncio.to_thread(liberar.wait, 10)
        return {"valido": True}

    monkeypatch.setattr(reparo, "testar_parser", lento)
    url = "/v1/testes/script"
    item = dict(nome="teste", codigo="teste", entrada="teste")
    with ThreadPoolExecutor(1) as pool:
        primeiro = pool.submit(cliente.post, url, "ia", json=item)
        try:
            assert iniciou.wait(5)
            r = cliente.post(url, "ia", json=item)
            assert r.status_code == 409 and r.headers["Retry-After"] == "2"
            assert "Aguarde 2" in _ferramenta(cliente, "ia", "testar_script", **item)
        finally:
            liberar.set()
        assert primeiro.result().status_code == 200


def test_ruido_nao_descarta_acervo(cliente: Cliente) -> None:
    cliente.servicos.settings.descartar_ruido_html = ["tjrn-pje-1g:capa"]
    pagina = "<html><head><title>Bad Gateway</title></head></html>"
    atual = cliente.enviar(CAPA, pagina)["id"]
    antigo = cliente.enviar(CAPA, pagina, historico=True, capturado_em="2024-01-01T00:00:00Z")["id"]
    cliente.processar()
    lote = json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=[atual, antigo]))
    assert [i["estado"] for i in lote["itens"]] == ["descartado", "sem_script"]


def test_mcp_lote_no_limite(cliente: Cliente) -> None:
    ids = list(range(1, 501))
    lote = json.loads(_ferramenta(cliente, "ia", "acompanhar_lote", ids=ids))
    assert [i["id"] for i in lote["itens"]] == ids
