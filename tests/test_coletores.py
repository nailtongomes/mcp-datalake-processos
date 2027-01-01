"""Coletores: guardar, rever e entregar scripts que rodam fora do serviço (D-121)."""

import ast
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from datalake import coletores

from .conftest import Cliente, cabecalho
from .test_mcp import _ferramenta

CODIGO = 'import os\nprint(os.environ["MINHA_CHAVE"], os.getenv("OUTRA"))\n'
FICHA = {"codigo": CODIGO, "descricao": "API da empresa X", "acesso": "privada"}
CNJ = "0801234-12.2024.8.20.0001"


def _salvar(cliente: Cliente, papel: str, nome: str = "empresa_x", **extra: Any) -> httpx.Response:
    return cliente.http.put(  # type: ignore[return-value]
        f"/v1/coletores/{nome}", json={**FICHA, **extra}, headers=cabecalho(papel)
    )


def test_curador_salva_e_ja_vale(cliente: Cliente) -> None:
    r = _salvar(cliente, "curador", uso="uv run empresa_x.py")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "nome": "empresa_x",
        "versao": 1,
        "situacao": "aprovado",
        "status": "novo",
        "variaveis": ["MINHA_CHAVE", "OUTRA"],
    }
    assert _salvar(cliente, "curador", uso="uv run empresa_x.py").json()["status"] == "sem_mudanca"
    assert _salvar(cliente, "curador", codigo=CODIGO + "# v2\n").json()["versao"] == 2
    c = cliente.get("/v1/coletores/empresa_x", "robo").json()
    assert (c["versao"], c["linguagem"], len(c["versoes"])) == (2, "python", 2)
    arquivo = cliente.get("/v1/coletores/empresa_x/codigo?versao=1", "robo")
    assert arquivo.text == CODIGO and "empresa_x.py" in arquivo.headers["content-disposition"]
    acoes = cliente.get("/v1/auditoria?acao=salvar_coletor", "curador").json()["itens"]
    assert len(acoes) == 3 and CODIGO not in json.dumps(acoes)


def test_rascunho_da_ia_so_vale_depois_de_aprovado(cliente: Cliente) -> None:
    _salvar(cliente, "curador")
    assert _salvar(cliente, "ia", codigo=CODIGO + "# da ia\n").json()["situacao"] == "rascunho"
    assert cliente.get("/v1/coletores/empresa_x", "ia").json()["versao"] == 1
    assert cliente.get("/v1/coletores/empresa_x?versao=2", "robo").status_code == 404
    assert cliente.get("/v1/coletores/empresa_x?versao=2", "ia").json()["situacao"] == "rascunho"
    item = next(c for c in _lista(cliente, "ia") if c["nome"] == "empresa_x")
    assert (item["versao"], item["rascunho"]) == (1, 2)
    fila = cliente.get("/v1/curadoria/hoje", "curador").json()["itens"]
    assert [i["exemplos"] for i in fila if i["tipo"] == "coletores"] == [
        [{"nome": "empresa_x", "versao": 2}]
    ]
    rota = "/v1/coletores/empresa_x/aprovar"
    assert cliente.http.post(rota, json={"versao": 2}, headers=cabecalho("ia")).status_code == 403
    for esperado in (200, 404):  # aprovar duas vezes: a segunda diz que não há rascunho
        r = cliente.http.post(rota, json={"versao": 2}, headers=cabecalho("curador"))
        assert r.status_code == esperado
    assert cliente.get("/v1/coletores/empresa_x", "robo").json()["versao"] == 2
    fila = cliente.get("/v1/curadoria/hoje", "curador").json()["itens"]
    assert "coletores" not in {i["tipo"] for i in fila}


def _lista(cliente: Cliente, papel: str) -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = cliente.get("/v1/coletores", papel).json()["coletores"]
    return itens


def test_so_rascunho_nao_e_entregue_sem_pedir(cliente: Cliente) -> None:
    _salvar(cliente, "ia")
    r = cliente.get("/v1/coletores/empresa_x", "ia")
    assert r.status_code == 404 and "versão 1" in r.json()["detail"]
    assert "empresa_x" not in {c["nome"] for c in _lista(cliente, "robo")}
    # O curador salva o mesmo conteúdo: aprova o rascunho, sem criar outra versão.
    assert _salvar(cliente, "curador").json() | {"variaveis": []} == {
        "nome": "empresa_x",
        "versao": 1,
        "situacao": "aprovado",
        "status": "sem_mudanca",
        "variaveis": [],
    }
    assert cliente.get("/v1/coletores/empresa_x", "robo").json()["versao"] == 1


def test_arquivar_tira_da_lista_e_salvar_traz_de_volta(cliente: Cliente) -> None:
    _salvar(cliente, "curador")
    r = cliente.http.post("/v1/coletores/empresa_x/arquivar", headers=cabecalho("curador"))
    assert r.status_code == 200
    assert "empresa_x" not in {c["nome"] for c in _lista(cliente, "curador")}
    assert cliente.get("/v1/coletores/empresa_x", "ia").status_code == 404
    assert cliente.get("/v1/coletores/empresa_x?versao=1", "ia").status_code == 200
    assert _salvar(cliente, "curador").json()["versao"] == 2
    assert cliente.get("/v1/coletores/empresa_x", "ia").json()["versao"] == 2


def test_o_seu_fica_no_lugar_do_padrao(cliente: Cliente) -> None:
    padrao = cliente.get("/v1/coletores/datajud", "ia").json()
    assert padrao["origem"] == "padrao" and "datajud" in padrao["codigo"]
    _salvar(cliente, "ia", nome="datajud")
    assert cliente.get("/v1/coletores/datajud", "ia").json()["origem"] == "padrao"
    _salvar(cliente, "curador", nome="datajud", codigo="# meu\n")
    assert cliente.get("/v1/coletores/datajud", "ia").json()["codigo"] == "# meu\n"
    assert [c["nome"] for c in _lista(cliente, "ia")].count("datajud") == 1
    cliente.http.post("/v1/coletores/datajud/arquivar", headers=cabecalho("curador"))
    assert cliente.get("/v1/coletores/datajud", "ia").json()["origem"] == "padrao"


@pytest.mark.parametrize("papel", ["leitor_a", "supervisor"])
def test_cliente_e_supervisor_nao_veem(cliente: Cliente, papel: str) -> None:
    assert cliente.get("/v1/coletores", papel).status_code == 403
    assert cliente.get("/v1/coletores/datajud/codigo", papel).status_code == 403


@pytest.mark.parametrize("papel", ["robo", "leitor_a"])
def test_quem_nao_salva(cliente: Cliente, papel: str) -> None:
    assert _salvar(cliente, papel).status_code == 403


@pytest.mark.parametrize(
    "linha",
    [
        'TOKEN = "a8f3k2j9d0s7x6"',
        "senha: 'Natal#2024x'",
        '{"api_key": "9f8e7d6c5b4a3210"}',
        'API_KEY: str = "9f8e7d6c5b4a3210"',
        'h = {"Authorization": "Bearer 8d7f6a5s4d3f2g1h0j9k8l7m"}',
        "curl -H 'Authorization: APIKey cDZHYzlZa0JadVREZDJCendQbXY6SkJl'",
        'url = "https://ana:s3gr3do@api.empresa.com"',
        "-----BEGIN RSA PRIVATE KEY-----",
        'x = "ghp_abcdefghij0123456789"',
        'dl = "dlr_abcdefghij0123456789"',
    ],
)
def test_segredo_no_codigo_e_recusado(cliente: Cliente, linha: str) -> None:
    r = _salvar(cliente, "curador", codigo=f"import os\n{linha}\n")
    assert r.status_code == 422 and "linha 2" in r.json()["detail"]
    assert linha not in r.text  # diz onde, nunca o quê
    assert "empresa_x" not in {c["nome"] for c in _lista(cliente, "curador")}


@pytest.mark.parametrize(
    "linha",
    [
        'token = os.environ["MINHA_API_TOKEN"]',
        'TOKEN_VAR = "MINHA_API_TOKEN"',
        'headers = {"Authorization": f"Bearer {token}"}',
        'senha = "coloque-a-sua"',
        'tokens = tokenizar("um texto qualquer")',
        'curl -H "Authorization: Bearer $TOKEN"',
        '"""Authorization: Bearer <token>"""',
        'url = "https://api.empresa.com/v1:lote"',
    ],
)
def test_codigo_normal_nao_e_confundido_com_segredo(linha: str) -> None:
    assert coletores.segredos(linha) == []


@pytest.mark.parametrize(
    ("nome", "extra"),
    [
        ("Com Espaço", {}),
        ("ok_nome", {"codigo": "  \n"}),
        ("ok_nome", {"arquivo": "../fora.py"}),
        ("ok_nome", {"arquivo": "semextensao"}),
        ("ok_nome", {"acesso": "secreta"}),
        ("ok_nome", {"uso": "TOKEN='a8f3k2j9d0s7x6' uv run x.py"}),
    ],
)
def test_entrada_invalida(cliente: Cliente, nome: str, extra: dict[str, Any]) -> None:
    assert _salvar(cliente, "curador", nome=nome, **extra).status_code == 422


def test_variaveis_de_outras_linguagens() -> None:
    codigo = "process.env.CHAVE_JS; $env:CHAVE_PS; ${CHAVE_SH} os.environ.get('CHAVE_PY')"
    assert coletores.variaveis(codigo) == ["CHAVE_JS", "CHAVE_PS", "CHAVE_SH", "CHAVE_PY"]


def test_pelo_mcp(cliente: Cliente) -> None:
    lista = _ferramenta(cliente, "ia", "coletores")
    assert "datajud" in lista and "djen" in lista
    texto = _ferramenta(
        cliente, "ia", "salvar_coletor", nome="empresa_x", uso="uv run empresa_x.py", **FICHA
    )
    assert "falta o curador aprovar" in texto and "MINHA_CHAVE" in texto
    texto = _ferramenta(cliente, "ia", "coletores", nome="empresa_x", versao=1)
    assert "RASCUNHO" in texto and CODIGO.strip() in texto and "não peça o valor" in texto
    assert "empresa_x" not in _ferramenta(cliente, "robo", "coletores")


# --- Os padrões -----------------------------------------------------------------------------


def _modulo(nome: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(nome, coletores._PASTA / f"{nome}.py")
    assert spec and spec.loader
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.mark.parametrize("nome", sorted(coletores.PADRAO))
def test_padrao_cumpre_as_proprias_regras(nome: str) -> None:
    codigo = (coletores._PASTA / f"{nome}.py").read_text(encoding="utf-8")
    assert codigo.startswith("# /// script") and ast.get_docstring(ast.parse(codigo))
    assert coletores.segredos(codigo) == []
    assert set(coletores.variaveis(codigo)) == set(coletores.PADRAO[nome]["variaveis"])
    assert {p.stem for p in coletores._PASTA.glob("*.py")} == set(coletores.PADRAO)


@pytest.fixture
def sem_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    monkeypatch.chdir(tmp_path)
    for v in ("DATAJUD_API_KEY", "DATALAKE_URL", "DATALAKE_TOKEN", "MINHA_API_TOKEN"):
        monkeypatch.setenv(v, "")  # ler_env usa setdefault: apaga depois do teste
        monkeypatch.delenv(v)
    return monkeypatch


CHAVE_FALSA = "QUJD" * 14


def _cnj_falso(pedidos: list[httpx.Request], achou: bool = True) -> httpx.Client:
    def responder(r: httpx.Request) -> httpx.Response:
        pedidos.append(r)
        if "wiki" in r.url.host:
            return httpx.Response(
                200, text=f"<p><b>APIKey atual:</b> APIKey <i>{CHAVE_FALSA}==</i>"
            )
        hits = [{"_source": {"numeroProcesso": "08012341220248200001"}}] if achou else []
        return httpx.Response(200, json={"took": 7, "hits": {"total": len(hits), "hits": hits}})

    return httpx.Client(transport=httpx.MockTransport(responder))


def test_datajud_le_a_chave_vigente(
    sem_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pedidos: list[httpx.Request] = []
    m = _modulo("datajud")
    assert m.main([CNJ, CNJ.replace("-", "").replace(".", "")], _cnj_falso(pedidos)) == 0
    linhas = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert linhas[0]["entidade"] == CNJ and "took" not in linhas[0]["conteudo"]
    assert pedidos[1].url.path == "/api_publica_tjrn/_search"
    assert pedidos[1].headers["authorization"] == f"APIKey {CHAVE_FALSA}=="


def test_datajud_sem_resultado_e_tribunal_desconhecido(
    sem_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sem_env.setenv("DATAJUD_API_KEY", "do-env")
    pedidos: list[httpx.Request] = []
    m = _modulo("datajud")
    assert m.main([CNJ, "0000001-00.2024.1.00.0000"], _cnj_falso(pedidos, achou=False)) == 1
    saida = capsys.readouterr()
    assert (
        saida.out == "" and "não está no DataJud" in saida.err and "não tem o tribunal" in saida.err
    )
    assert [p.headers["authorization"] for p in pedidos] == ["APIKey do-env"]


@pytest.mark.parametrize(
    ("trecho", "indice"),
    [
        ("8.20", "tjrn"),
        ("8.26", "tjsp"),
        ("8.07", "tjdft"),
        ("5.21", "trt21"),
        ("5.00", "tst"),
        ("4.05", "trf5"),
        ("6.20", "tre-rn"),
        ("6.07", "tre-dft"),
        ("3.00", "stj"),
        ("9.26", "tjmsp"),
    ],
)
def test_datajud_escolhe_o_tribunal(trecho: str, indice: str) -> None:
    assert _modulo("datajud").tribunal(f"0000001-00.2024.{trecho}.0001") == indice


def test_djen_do_coletor_ate_a_ficha(
    cliente: Cliente, sem_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A saída do coletor entra na API como está e vira publicação na ficha."""
    caso = Path(__file__).parent.parent / (
        "pacotes/juridico/fixtures/djen_publicacao_json/caso_duas_publicacoes.json"
    )
    itens = json.loads(caso.read_text(encoding="utf-8"))["items"]
    pedidos: list[httpx.Request] = []

    def responder(r: httpx.Request) -> httpx.Response:
        pedidos.append(r)
        return httpx.Response(200, json={"status": "success", "count": 2, "items": itens})

    http = httpx.Client(transport=httpx.MockTransport(responder))
    assert _modulo("djen").main(["--oab", "rn 1234", "--desde", "2024-01-01"], http) == 0
    assert dict(pedidos[0].url.params) == {
        "dataDisponibilizacaoInicio": "2024-01-01",
        "ufOab": "RN",
        "numeroOab": "1234",
        "pagina": "1",
        "itensPorPagina": "100",
    }
    lote = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    r = cliente.http.post("/v1/brutos:lote", json={"itens": lote}, headers=cabecalho("robo"))
    assert r.json()["resultados"][0]["status"] == "novo"
    cliente.processar()
    ficha = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()
    assert len(ficha["consolidado"]["listas"]["publicacoes"]) == 2


def test_djen_de_fora_do_brasil(sem_env: pytest.MonkeyPatch) -> None:
    http = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(403)))
    with pytest.raises(SystemExit, match="Brasil"):
        _modulo("djen").main(["--processo", CNJ], http)


def test_modelo_privado_so_captura(
    sem_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sem_env.setenv("MINHA_API_TOKEN", "abc")
    pedidos: list[httpx.Request] = []
    outro = CNJ.replace("2024", "2023")

    def responder(r: httpx.Request) -> httpx.Response:
        pedidos.append(r)
        return httpx.Response(404 if outro in r.url.path else 200, json={"ok": 1})

    http = httpx.Client(transport=httpx.MockTransport(responder))
    assert _modulo("modelo_privado").main([CNJ, outro], http) == 1  # um falhou, o outro saiu
    assert pedidos[0].headers["authorization"] == "Bearer abc"
    [linha] = capsys.readouterr().out.splitlines()
    item = json.loads(linha)
    assert (item["entidade"], item["conteudo"]) == (CNJ, {"ok": 1})


@pytest.mark.parametrize("nome", sorted(coletores.PADRAO))
def test_padrao_espera_o_minuto(nome: str, sem_env: pytest.MonkeyPatch) -> None:
    modulo = _modulo(nome)
    pausas: list[float] = []
    sem_env.setattr(modulo.time, "sleep", pausas.append)

    def responder(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if pausas else 429, headers={"Retry-After": "33"})

    with httpx.Client(transport=httpx.MockTransport(responder)) as http:
        assert modulo.chamar(http, "GET", "https://fonte.exemplo").status_code == 200
    assert pausas == [33]
    codigo = (coletores._PASTA / f"{nome}.py").read_text(encoding="utf-8")
    assert "DATALAKE_TOKEN" not in codigo  # o coletor só captura; quem entrega é o programa


def test_djen_diz_que_procurou_e_nao_ha_publicacao(
    cliente: Cliente, capsys: pytest.CaptureFixture[str]
) -> None:
    def vazio() -> httpx.Client:
        resposta = {"status": "success", "count": 0, "items": []}
        return httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=resposta))
        )

    djen = _modulo("djen")
    assert djen.main(["--processo", CNJ], vazio()) == 0
    item = json.loads(capsys.readouterr().out)
    cliente.post("/v1/pedidos:lote", "ia", json={"numeros": [CNJ], "pecas": ["publicacoes"]})
    assert cliente.post("/v1/brutos", "robo", json=item).status_code == 202
    cliente.processar()
    [pedido] = cliente.get("/v1/pedidos", "ia").json()["pedidos"]
    assert pedido["estado"] == "atendido"
    # Com período, ou por pessoa, vazio não diz nada sobre o processo.
    for filtro in (["--processo", CNJ, "--desde", "2026-12-01"], ["--oab", "RN1234"]):
        assert djen.main(filtro, vazio()) == 0
        assert capsys.readouterr().out == ""
