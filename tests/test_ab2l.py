"""Regressões da consulta logada e do acesso temporário (issue 33)."""

from pathlib import Path
from typing import Any

from datalake.ab2l import exportar
from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar
from datalake.pipeline import _mesclar

from .conftest import PACOTE, Cliente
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
