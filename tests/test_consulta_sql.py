"""Consulta SQL segura (D-75): SELECT livre sobre visões, com permissão, carteira e limites.

O que se prova aqui: quem não está na lista leva 403; leitor só enxerga a carteira dele em
todas as visões; tabela interna, catálogo, PRAGMA, ATTACH, escrita, extensão e mais de um
comando são recusados; consulta que demora é interrompida; tudo vai para a auditoria.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from datalake import consulta_sql
from datalake.api.app import create_app
from datalake.config import Settings
from datalake.servicos import Servicos

from .conftest import Cliente, cabecalho
from .test_esteira import CAPA, CNJ, HTML

OUTRO = "0807777-31.2024.8.20.0001"


@pytest.fixture
def sql(settings: Settings) -> Iterator[Cliente]:
    ajustado = settings.model_copy(
        update={"consulta_sql": ["ia", "leitor@a"], "consulta_sql_segundos": 1.0}
    )
    servicos = Servicos(ajustado)
    with TestClient(create_app(ajustado, servicos, tarefas=False)) as client:
        c = Cliente(client, servicos)
        c.enviar(CAPA, HTML, etiquetas="cliente_a;interno_x")
        c.enviar(f"tjrn-pje-1g:{OUTRO}:capa", HTML.replace(CNJ, OUTRO), etiquetas="cliente_b")
        c.processar()
        for nome in ("a", "b"):
            r = c.http.put(
                "/v1/visoes",
                json={"cliente": nome, "etiqueta": f"cliente_{nome}", "ativa": True},
                headers=cabecalho("curador"),
            )
            assert r.status_code == 200, r.text
        yield c


def _sql(c: Cliente, papel: str, consulta: str, **extra: object) -> object:
    return c.post("/v1/consultas:sql", papel, json={"sql": consulta, **extra})


def test_permissao(sql: Cliente) -> None:
    assert _sql(sql, "leitor_b", "SELECT cnj FROM processos").status_code == 403
    assert _sql(sql, "robo", "SELECT cnj FROM processos").status_code == 403
    esquema = sql.get("/v1/consultas/esquema", "leitor_b").json()
    assert esquema["permitido"] is False and "processos" in esquema["visoes"]
    assert sql.get("/v1/consultas/esquema", "leitor_a").json()["permitido"] is True
    # Curador sempre pode, mesmo fora da lista.
    assert _sql(sql, "curador", "SELECT count(*) FROM processos").status_code == 200
    # Campo desconhecido é erro, não silêncio.
    assert _sql(sql, "ia", "SELECT 1", filtro="x").status_code == 422


def test_ia_ve_tudo_e_csv(sql: Cliente) -> None:
    r = _sql(sql, "ia", "SELECT cnj, tribunal FROM processos ORDER BY cnj")
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["colunas"] == ["cnj", "tribunal"]
    assert {linha[0] for linha in corpo["linhas"]} == {CNJ, OUTRO}
    assert corpo["truncado"] is False and corpo["total"] == 2
    partes = _sql(sql, "ia", "SELECT count(*) FROM partes p JOIN processos USING (cnj)").json()
    assert partes["linhas"][0][0] >= 2
    # Justiça e tribunal tirados do CNJ, mesmo quando a fonte não informa o tribunal.
    tr = _sql(sql, "ia", "SELECT DISTINCT justica_tr, ano FROM processos").json()
    assert tr["linhas"] == [["8.20", 2024]], tr
    # Limite pedido trunca.
    um = _sql(sql, "ia", "SELECT cnj FROM processos", limite=1).json()
    assert um["total"] == 1 and um["truncado"] is True
    # CSV com cabeçalho.
    csv = _sql(sql, "ia", "SELECT cnj FROM processos ORDER BY cnj", formato="csv")
    assert csv.headers["content-type"].startswith("text/csv")
    assert csv.text.splitlines()[0] == "cnj"
    # CTE e json_each valem.
    cte = _sql(
        sql,
        "ia",
        "WITH x AS (SELECT cnj, ficha FROM processos) SELECT count(*) FROM x, json_each(x.ficha)",
    )
    assert cte.status_code == 200, cte.text


INTERNAS_POR_DENTRO = [
    f"WITH a({coluna}) AS (SELECT 'x') SELECT {coluna} FROM a {juncao}"
    for tabela, coluna in (("entidades", "entidade"), ("entidades", "consolidado"))
    for nome in (tabela, f"main.{tabela}", f'"{tabela}"', f"temp.{tabela}")
    for juncao in (
        f"JOIN {nome} USING ({coluna})",
        f"FULL JOIN {nome} USING ({coluna})",
        f"RIGHT JOIN {nome} USING ({coluna})",
        f"NATURAL JOIN {nome}",
        f"NATURAL FULL JOIN {nome}",
    )
]


@pytest.mark.parametrize("autorizador", [True, False])
def test_tabela_interna_nao_tem_nome(
    sql: Cliente, monkeypatch: pytest.MonkeyPatch, autorizador: bool
) -> None:
    """Sem o autorizador também: ele já falhou numa versão do SQLite (D-270)."""
    if not autorizador:
        monkeypatch.setattr(consulta_sql, "_autorizador", lambda *_: sqlite3.SQLITE_OK)
    for papel in ("leitor_a", "ia"):
        for consulta in INTERNAS_POR_DENTRO:
            r = _sql(sql, papel, consulta)
            if r.status_code == 200:
                assert r.json()["linhas"] in ([], [["x"]]), consulta
            else:
                assert r.status_code == 422, consulta
        # As visões continuam com dados, e se juntam entre si.
        r = _sql(sql, papel, "SELECT count(*) FROM processos JOIN partes USING (cnj)")
        assert r.json()["linhas"][0][0] > 0
    for catalogo in ("sqlite_master", '"sqlite_schema"', "pragma_table_list", "temp.sqlite_master"):
        r = _sql(sql, "ia", f"SELECT * FROM {catalogo}")
        assert r.status_code == 422 and "catálogo" in r.text, catalogo


def test_leitor_ve_so_a_carteira(sql: Cliente) -> None:
    for consulta in (
        "SELECT cnj FROM processos",
        "SELECT DISTINCT cnj FROM partes",
        "SELECT DISTINCT cnj FROM etiquetas",
        "SELECT DISTINCT cnj FROM eventos WHERE cnj IS NOT NULL",
        "SELECT DISTINCT cnj FROM itens",
    ):
        r = _sql(sql, "leitor_a", consulta)
        assert r.status_code == 200, (consulta, r.text)
        assert {linha[0] for linha in r.json()["linhas"]} <= {CNJ}, consulta
    assert _sql(sql, "leitor_a", "SELECT cnj FROM processos").json()["linhas"] == [[CNJ]]
    # count(*) em cada visão respeita a carteira (o SQLite achata a visão; ver _sempre).
    for visao in ("processos", "partes", "etiquetas", "eventos", "itens"):
        for papel in ("leitor_a", "ia"):
            r = _sql(sql, papel, f"SELECT count(*) FROM {visao}")
            assert r.status_code == 200, (visao, papel, r.text)
    assert _sql(sql, "leitor_a", "SELECT count(*) FROM processos").json()["linhas"] == [[1]]
    # Etiqueta interna e a de outro cliente não aparecem.
    rotulos = {
        x[0] for x in _sql(sql, "leitor_a", "SELECT etiqueta FROM etiquetas").json()["linhas"]
    }
    assert rotulos == {"cliente_a"}
    # Ler a tabela por baixo da visão é recusado.
    assert _sql(sql, "leitor_a", "SELECT * FROM main.entidades").status_code == 422
    assert _sql(sql, "leitor_a", "SELECT * FROM temp._carteira").status_code == 422


@pytest.mark.parametrize(
    "consulta",
    [
        "SELECT * FROM entidades",
        "SELECT count(*) FROM main.entidades",
        "SELECT count(*) FROM processos, main.tokens",
        "SELECT * FROM brutos",
        "SELECT * FROM tokens",
        "SELECT name FROM sqlite_master",
        "SELECT sql FROM sqlite_temp_master",
        "PRAGMA table_info(entidades)",
        "SELECT * FROM pragma_table_info('entidades')",
        "ATTACH DATABASE ':memory:' AS x",
        "SELECT load_extension('x')",
        "SELECT abrir(ficha) FROM processos",
        "SELECT compactar(ficha) FROM processos",
        "INSERT INTO etiquetas VALUES ('x', 'y')",
        "DELETE FROM processos",
        "DROP VIEW processos",
        "CREATE TABLE x (a)",
        "SELECT 1; SELECT 2",
        "SELECT readfile('/etc/passwd')",
        "SELECT randomblob(100000000)",
    ],
)
def test_recusa(sql: Cliente, consulta: str) -> None:
    r = _sql(sql, "ia", consulta)
    assert r.status_code == 422, (consulta, r.status_code, r.text)


def test_tempo_limite_e_auditoria(sql: Cliente) -> None:
    lento = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n"
    r = _sql(sql, "ia", lento)
    assert r.status_code == 422 and "passou de" in r.json()["detail"], r.text
    # A base continua servindo depois da interrupção.
    assert _sql(sql, "ia", "SELECT count(*) FROM processos").status_code == 200
    auditoria = sql.get("/v1/auditoria", params={"acao": "consulta_sql"}).json()
    assert len(auditoria["itens"]) >= 2, auditoria
    assert any("erro" in str(i) for i in auditoria["itens"])


def test_rotas_do_painel(sql: Cliente) -> None:
    """O painel (D-76) lista as visões, lê os eventos mais novos primeiro e a reserva de
    pedidos recusa campo desconhecido em vez de ignorar."""
    visoes = sql.get("/v1/visoes").json()["visoes"]
    assert {"cliente": "a", "etiqueta": "cliente_a"} in visoes
    assert sql.get("/v1/visoes", "ia").status_code == 403
    itens = sql.get("/v1/eventos", "ia", params={"recentes": "true"}).json()["itens"]
    assert len(itens) >= 2 and itens[0]["id"] > itens[-1]["id"]
    r = sql.post(
        "/v1/pedidos:reservar", "robo", json={"sistema": "pje-tjrn-1g", "tribunal": "8.20"}
    )
    assert r.status_code == 422 and "extra" in r.text
    ui = sql.get("/ui").text
    assert 'data-aba="sql"' in ui and 'data-aba="propostas"' in ui
