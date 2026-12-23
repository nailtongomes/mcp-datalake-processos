"""Regressões da consulta logada e do acesso temporário (issue 33)."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from datalake.ab2l import exportar
from datalake.api.app import create_app
from datalake.biblioteca import carregar
from datalake.config import Settings
from datalake.consolidacao import Registro, consolidar
from datalake.pipeline import _mesclar, validar
from datalake.schema import brutos
from datalake.servicos import Servicos

from .conftest import PACOTE, TOKENS, Cliente
from .test_consumo import _gravar
from .test_esteira import CAPA, CNJ, HTML_NOVO, SCRIPT_NOVO
from .test_mcp import _base, _ferramenta, _rpc


def test_excecao_controlada(cliente: Cliente) -> None:
    bid = cliente.enviar(CAPA, HTML_NOVO)["id"]
    cliente.processar()
    for script, ok in [
        (SCRIPT_NOVO.replace('campos["Autor"]', 'campos["ausente"]'), False),
        (SCRIPT_NOVO, True),
    ]:
        r = cliente.post(
            "/v1/testes/script", "ia", json=dict(nome="teste_capa", codigo=script, bruto_id=bid)
        )
        assert r.status_code == 200, r.text
        assert r.json()["valido"] == ok
        prop = cliente.post("/v1/propostas", "ia", json=dict(nome="teste_capa", codigo=script))
        assert prop.status_code == 201 and "avaliação interrompida" not in prop.text
        assert prop.json()["aprovavel"] == ok, prop.text
        if not ok:
            assert "KeyError" in r.json()["erro"] and "linha" in r.json()["erro"]


def test_parcial_sql_e_replay(cliente: Cliente, pacote: Path) -> None:
    (pacote / "scripts" / "parcial.py").write_text("""import json
TIPO="capa"
VERSAO=1
FORMATOS=("json",)
def reconhece(item):
    return "classe" in item
def extrai(item):
    return json.loads(item)
""")
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    p = dict(nome="Maria Teste", polo="ativo")
    dados = dict(
        classe="Cível",
        valor_causa=15000,
        assuntos=["Indenização"],
        cargo_judicial="Juiz",
        magistrado="José Teste",
        partes=[
            dict(**p, advogados=[dict(nome="Ana Teste", oab="123", uf="RN")]),
            dict(nome="Banco Teste", polo="passivo"),
        ],
    )
    for entrada in [
        dados,
        dict(classe="Cível", partes=[p]),
        dict(classe="Cível", partes=[], tribunal="TJRN"),
        dict(classe="Sessão expirada"),
        "<html>Sessão expirada</html>" + " " * 1100,
    ]:
        cliente.enviar(CAPA, entrada)
        cliente.processar()
    r = cliente.get(f"/v1/entidades/{CNJ}/ab2l")
    assert r.status_code == 200, r.text
    [ab] = r.json()["dados"]
    assert ab["capa"]["assunto"] == "Indenização" and ab["capa"]["magistrado"] == "José Teste"
    assert ab["capa"]["orgao"]["nome"] == "TJRN"
    assert len(ab["envolvidos"]) == 2 and ab["advogados"][0]["ufOab"] == "RN"
    assert float(ab["valores"][0]["valor"]) == 15000
    assert cliente.post("/v1/consultas:sql", json={"sql": "SELECT assunto FROM processos"}).json()[
        "linhas"
    ] == [["Indenização"]]
    sim = cliente.post(f"/v1/entidades/{CNJ}/reanalisar", "ia")
    assert sim.status_code == 200 and sim.json()["resumo"]["muda"] == 0


def test_instancias_movimentos_e_arquivos() -> None:
    bib = carregar([PACOTE])

    def reg(f: str, t: str, d: dict[str, Any]) -> Registro:
        assert not bib.schemas[t].erros(d), bib.schemas[t].erros(d)
        return Registro(f"{f}:x:{t}", f, t, d, 1)

    def mov(f: str, seg: str, grau: str) -> Registro:
        return reg(
            f,
            "movimentacao",
            dict(
                movimentos=[
                    dict(
                        id="mov-" + f,
                        data_hora="2026-01-10T10:30:" + seg,
                        descricao="Distribuição" if f == "pje" else "Distribuído por sorteio",
                        documento="9002",
                        grau=grau,
                    )
                ]
            ),
        )

    assert not bib.schemas["movimentacao"].erros(
        dict(movimentos=[dict(id="mov-9002", data_hora="2026-01-10", descricao="Juntada")])
    )

    def arquivo(local: str) -> dict[str, Any]:
        return dict(
            arquivos=[
                dict(
                    id="integral",
                    escopo="integral",
                    local="s3://" + local,
                    indice=[dict(documento="9002")],
                )
            ]
        )

    arqs = _mesclar(arquivo("a"), arquivo("b"), bib.schemas["arquivo"])
    arqs["arquivos"].append(
        dict(id="doc:9002", escopo="documento", documento="9002", local="s3://9002", paginas=8)
    )
    c = consolidar(
        [
            reg("tjrn-pje", "capa", dict(classe="Cível", grau="G1", valor_causa=15000)),
            reg("autos", "capa", dict(classe="Apelação", grau="G2", valor_causa=5000)),
            mov("pje", "01", "G1"),
            mov("djen", "04", "G1"),
            mov("pdpj", "01", "G2"),
            reg("pje", "arquivo", arqs),
            reg(
                "pje",
                "documentos",
                dict(documentos=[dict(id="9002", nome="Sentença", tipo="Sentença")]),
            ),
        ],
        bib,
    )
    assert c["campos"]["valor_causa"]["valor"] == 15000
    assert not c["campos"]["grau"]["conflito"] and set(c["instancias"]) == {"G1", "G2"}
    assert not c["campos"]["classe"]["conflito"]
    assert len(c["listas"]["movimentos"]) == 2
    pontual, integral = c["listas"]["documentos"][0]["arquivos"]
    assert (
        c["listas"]["arquivos"][1]["historico"][0]["local"] == "s3://a" and pontual["paginas"] == 8
    )
    assert integral["local"] == "s3://b"
    [ab] = exportar(CNJ, c)
    assert ab["movimentacoes"][0]["documento"] == "9002" and len(ab["documentos"]) == 2


def test_mcp_e_painel(cliente: Cliente) -> None:
    _base(cliente)
    prompt = _rpc(cliente, "ia", "prompts/get", {"name": "diagnosticar_ab2l"}).json()
    assert "inspecionar_captura" in prompt["result"]["messages"][0]["content"]["text"]
    assert CNJ in _ferramenta(cliente, "leitor_a", "ficha_processo", numero=CNJ, formato="ab2l")
    assert cliente.get(f"/v1/entidades/{CNJ}/ab2l", "leitor_b").status_code == 404
    html = cliente.http.get("/ui").text
    assert "data-ab2l" in html and "data-inspecao" in html and "sanitizar=true" in html


@pytest.fixture
def temporario(settings: Settings, tmp_path: Path) -> Iterator[Cliente]:
    settings.tokens_arquivo = tmp_path / "tokens"
    settings.amostras_limite = 1
    _gravar(settings.tokens_arquivo, "# vazio")
    servicos = Servicos(settings)
    with TestClient(create_app(settings, servicos, tarefas=False)) as client:
        yield Cliente(client, servicos)


def test_amostras(temporario: Cliente, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c = temporario
    arquivo = tmp_path / "tokens"
    url = "/v1/amostras"
    for papel in ["ia", "curador", "supervisor", "leitor_a"]:
        assert c.get(url, papel).status_code == 403
    for papel in ["primeiro", "segundo"]:
        monkeypatch.setitem(TOKENS, papel, papel + "-segredo-0123456789abcdef")
    _gravar(arquivo, "amostras:" + TOKENS["primeiro"])
    ferramentas = _rpc(c, "primeiro", "tools/list", {}).json()["result"]["tools"]
    permitidas = c.get("/v1/capacidades", "primeiro").json()["ferramentas"]
    assert sorted(t["name"] for t in ferramentas) == permitidas
    assert "amostras_recentes" in permitidas and "buscar_processos" not in permitidas
    assert len(_rpc(c, "ia", "tools/list", {}).json()["result"]["tools"]) > len(permitidas)
    assert c.get("/v1/entidades", "primeiro").status_code == 403
    for q in ["?dias=3", "?limite=2", "?limite=0"]:
        assert c.get(url + q, "primeiro").status_code == 422
    c.enviar(CAPA, "fora da janela")

    async def envelhecer() -> None:
        async with c.servicos.db.escrita() as conn:
            await conn.execute(update(brutos).values(recebido_em=0))

    c.http.portal.call(envelhecer)
    assert c.get(url, "primeiro").json()["amostras"] == []
    c.enviar(CAPA, HTML_NOVO)
    amostra = _ferramenta(c, "primeiro", "amostras_recentes")
    assert CNJ not in amostra and json.loads(amostra)["amostras"][0]["tipo"] == "capa"
    assert CNJ in c.get(url + "?sanitizar=false", "primeiro").text
    _gravar(arquivo, "amostras:" + TOKENS["segundo"])
    assert c.get(url, "primeiro").status_code == 401
    c.enviar(CAPA, "outro")
    assert c.get(url, "segundo").json()["amostras"] == []
    _gravar(arquivo, "linha invalida")
    assert c.get(url, "segundo").status_code == 401
    assert c.get("/v1/entidades", "ia").status_code == 200
    _gravar(arquivo, "# revogado")
    assert c.get(url, "segundo").status_code == 401


def test_mesma_fonte_em_dois_graus() -> None:
    bib = carregar([PACOTE])
    s = bib.schemas["capa"]
    g1 = dict(grau="G1", classe="Cível", orgao_julgador="Vara")
    g2 = dict(grau="G2", classe="Apelação", orgao_julgador="Câmara")
    dados = _mesclar(_mesclar(g1, g2, s), dict(grau="G1", classe="Cível"), s)
    c = consolidar([Registro("pje:x:capa", "pje", "capa", dados, 1)], bib)
    assert c["instancias"]["G2"]["pje"]["orgao_julgador"] == "Câmara"
    assert c["instancias"]["G1"]["pje"]["orgao_julgador"] == "Vara"
    mov = dict(id="mov-1", data_hora="2026-02-01", descricao="Juntada")
    itens = _mesclar(
        {},
        dict(movimentos=[dict(**mov, grau=g) for g in ["G1", "G2"]]),
        bib.schemas["movimentacao"],
    )
    assert len(itens["movimentos"]) == 2


def test_html_curto_com_erro_reconhecido_pelo_parser() -> None:
    bib = carregar([PACOTE])
    saida = dict(
        status="ok", script="sintetico", versao=1, sha="teste", dados={"classe": "Exemplo"}
    )
    for html in ["<title>Sessão expirada</title>", "<h1>Bad Gateway</h1>" + " " * 2000]:
        assert validar(bib.schemas, "capa", saida, entrada=html).motivo == "implausivel"
    assert validar(bib.schemas, "capa", saida, entrada="<h1>Exemplo</h1>").motivo is None


def test_duas_copias_no_mesmo_envio(cliente: Cliente) -> None:
    cliente.enviar(
        f"pje:{CNJ}:arquivo", [dict(escopo="integral", uri="s3://autos/" + k) for k in ["a", "b"]]
    )
    cliente.processar()
    [arq] = cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"]["listas"]["arquivos"]
    assert arq["local"] == "s3://autos/b" and arq["historico"][0]["local"] == "s3://autos/a"
