"""A ficha não diz mais do que sabe: data da captura, valor, contestação e petição inicial."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import pytest

from datalake import inicial, telemetria
from datalake.api.auth import ip_de
from datalake.db import migrate

from . import carteira_sintetica as base
from .conftest import Cliente
from .test_consumo_cliente import visao
from .test_mcp import _ferramenta

CNJ = base.numero(700)
DIA = 86_400


def _ha(dias: float) -> str:
    return datetime.fromtimestamp(time.time() - dias * DIA, UTC).isoformat()


# --- Quando o tribunal foi visto (D-279) --------------------------------------------------------


def _capturar(cliente: Cliente, quando: str | None, classe: str = "Monitória") -> None:
    andamento = {"id": "m1", "data_hora": "2026-01-10T10:00:00", "descricao": "Distribuído"}
    base.gravar(
        cliente,
        [
            ("pje", CNJ, "capa", {"numero": CNJ, "classe": classe}),
            ("pje", CNJ, "movimentacao", {"movimentos": [andamento]}),
        ],
        quando,
    )


def _idade(cliente: Cliente) -> tuple[str, int]:
    """A situação, e a idade igual nas três perguntas: ficha, frescor e telemetria."""
    c = base.ficha(cliente, CNJ)["confianca"]
    r = cliente.post("/v1/entidades:frescor", json={"entidades": [CNJ], "dias": 30}).json()
    fresca = r["itens"][0]["estado"] == "fresca"

    async def contar() -> dict[str, int]:
        async with cliente.servicos.db.leitura() as conn:
            return await telemetria.atualidade(conn, time.time())

    t = cliente.http.portal.call(contar)  # type: ignore[union-attr]
    assert fresca is (c["situacao"] == "em_dia") is (t["em_dia"] == 1), (c, r, t)
    return c["situacao"], round(c["idade_dias"])


def test_captura_antiga_nao_fica_em_dia_por_ter_chegado_hoje(cliente: Cliente) -> None:
    _capturar(cliente, _ha(60))
    assert _idade(cliente) == ("recapturar", 60)
    # Um robô viu a mesma página hoje: está em dia. O arquivo antigo de novo não muda nada.
    _capturar(cliente, None)
    assert _idade(cliente) == ("em_dia", 0)
    _capturar(cliente, _ha(60))
    assert _idade(cliente) == ("em_dia", 0)


def test_reenviar_o_antigo_nao_renova(cliente: Cliente) -> None:
    _capturar(cliente, _ha(60))
    _capturar(cliente, _ha(50))
    assert _idade(cliente) == ("recapturar", 50)
    _capturar(cliente, _ha(90))
    assert _idade(cliente) == ("recapturar", 50)
    # Quem pede "se for mais velho que 30 dias" recebe o pedido.
    corpo = {"itens": [{"entidade": CNJ, "peca": "capa"}], "se_mais_velho_que_dias": 30}
    assert cliente.post("/v1/pedidos:lote", json=corpo).json()["criados"] == 1


def test_a_base_que_ja_existe_ganha_a_data_certa(cliente: Cliente) -> None:
    _capturar(cliente, _ha(60))
    banco = cliente.servicos.settings.arquivo_banco
    assert banco
    with sqlite3.connect(banco) as conn:
        capa, andamentos = (i for (i,) in conn.execute("SELECT id FROM brutos ORDER BY id"))
        conn.executescript(
            "DROP TABLE sais; DROP TABLE correcoes; DROP TABLE guardados; DROP TABLE leituras;"
            "DROP TABLE tamanhos; DROP TABLE conferencias; DROP TABLE cadernos"
        )
        for indice in ("ix_limpos_bruto", "ix_entidades_uf", "ix_entidades_so_numero"):
            conn.execute(f"DROP INDEX {indice}")
        conn.execute("ALTER TABLE brutos DROP COLUMN visto_em")
        # Repetida, sem se saber de quando era a repetição: fica como estava.
        conn.execute("UPDATE brutos SET repeticoes = 3 WHERE id = ?", (andamentos,))
        conn.execute("UPDATE alembic_version SET version_num = '0036'")
    migrate(cliente.servicos.settings)
    with sqlite3.connect(banco) as conn:
        visto = dict(conn.execute("SELECT id, visto_em FROM brutos"))
    dias = {i: round((time.time() - v) / DIA) for i, v in visto.items()}
    assert dias == {capa: 60, andamentos: 0}


# --- O endereço de quem chama (D-286) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("chegou", "cloudflare", "vale"),
    [
        ("172.18.0.14", "203.0.113.9", "203.0.113.9"),  # o proxy entregou o do túnel
        ("172.18.0.14", "2001:db8::1", "2001:db8::1"),
        ("172.18.0.14", "", "172.18.0.14"),  # robô na própria rede
        ("172.18.0.14", "qualquer coisa", "172.18.0.14"),
        ("8.8.8.8", "203.0.113.9", "8.8.8.8"),  # de fora do túnel, o cabeçalho é de quem escreveu
    ],
)
def test_o_endereco_que_vale(chegou: str, cloudflare: str, vale: str) -> None:
    h = [(b"cf-connecting-ip", cloudflare.encode())] if cloudflare else []
    assert ip_de({"client": (chegou, 1), "headers": h}) == vale


# --- Valor da causa e contestação (D-280, D-281) ------------------------------------------------


def _doc(tipo: str, i: int = 1, dia: str = "2026-03-04") -> dict[str, Any]:
    return {"id": f"d{i}", "nome": tipo, "tipo": tipo, "data_juntada": f"{dia}T10:00:00"}


def _com_documentos(cliente: Cliente, cnj: str, *docs: dict[str, Any], **capa: Any) -> None:
    base.gravar(
        cliente,
        [
            ("jusbr", cnj, "capa", {"numero": cnj, "classe": "Monitória", **capa}),
            ("jusbr", cnj, "documentos", {"documentos": list(docs)}),
        ],
    )


def test_zero_e_valor_nao_informado(cliente: Cliente) -> None:
    base.gravar(
        cliente, [("pje", CNJ, "capa", {"numero": CNJ, "classe": "Monitória", "valor_causa": 0})]
    )
    nota = base.ficha(cliente, CNJ)
    assert "valor_causa" not in nota["consolidado"]["campos"]
    assert "valor_causa" in {f["codigo"] for f in nota["falta"]}
    # Outra fonte sabe: vale o dela, sem conflito com o zero.
    capa = {"numero": CNJ, "classe": "Monitória", "valor_causa": 20000}
    base.gravar(cliente, [("jusbr", CNJ, "capa", capa)])
    valor = base.ficha(cliente, CNJ)["consolidado"]["campos"]["valor_causa"]
    assert (valor["valor"], valor["conflito"]) == (20000, False)


def test_contestacao_juntada_como_documento(cliente: Cliente) -> None:
    _com_documentos(cliente, CNJ, _doc("Contestação"))
    c = base.ficha(cliente, CNJ)["consolidado"]["indicadores"]["contestacao"]
    assert (c["lista"], c["data"][:10]) == ("documentos", "2026-03-04")
    # Documento não é o último movimento do processo.
    [item] = cliente.get("/v1/entidades").json()["itens"]
    assert item["ultimo_evento"] is None

    outro = base.numero(701)
    _com_documentos(cliente, outro, _doc("Impugnação à contestação"), _doc("Réplica", 2))
    assert "contestacao" not in base.ficha(cliente, outro)["consolidado"]["indicadores"]


def test_o_andamento_vale_mais_que_o_documento(cliente: Cliente) -> None:
    _com_documentos(cliente, CNJ, _doc("Contestação", dia="2026-05-01"))
    andamento = {"id": "m1", "data_hora": "2026-03-01T10:00:00", "descricao": "Contestação"}
    base.gravar(cliente, [("jusbr", CNJ, "movimentacao", {"movimentos": [andamento]})])
    c = base.ficha(cliente, CNJ)["consolidado"]["indicadores"]["contestacao"]
    assert (c["lista"], c["data"][:10]) == ("movimentos", "2026-03-01")


# --- Onde está a petição inicial (D-285) --------------------------------------------------------

TEXTO = "Excelentíssimo Senhor Doutor Juiz de Direito. " * 20
LINK = "https://arquivos.exemplo.test/inicial.pdf"


def _anexar(cliente: Cliente, cnj: str, **corpo: Any) -> None:
    corpo = {"peca": "peticao_inicial", **corpo}
    r = cliente.post(f"/v1/entidades/{cnj}/arquivos", "robo", json=corpo)
    assert r.status_code in (200, 202), r.text
    cliente.processar()


def _triagem(cliente: Cliente) -> dict[str, str]:
    """Um processo de cada, na etiqueta do trabalho; diz a situação esperada de cada um."""
    texto, link, listada, anexos, nada = (base.numero(710 + i) for i in range(5))
    _com_documentos(cliente, texto, _doc("Petição Inicial"))
    _anexar(cliente, texto, texto=TEXTO)
    _anexar(cliente, link, link=LINK)
    _com_documentos(cliente, listada, _doc("Petição inicial"), _doc("PETIÇÃO INICIAL", 2))
    _com_documentos(
        cliente, anexos, _doc("Anexos da petição inicial"), _doc("Emenda à petição inicial", 2)
    )
    _com_documentos(cliente, nada, _doc("Certidão"))
    todos = {
        texto: "texto",
        link: "link",
        listada: "listada",
        anexos: "nao_localizada",
        nada: "nao_localizada",
    }
    corpo = {"entidades": list(todos), "etiquetas": ["projeto_triagem"]}
    assert cliente.post("/v1/etiquetas", json=corpo).status_code == 200
    return todos


def test_cada_processo_tem_uma_situacao(cliente: Cliente) -> None:
    todos = _triagem(cliente)
    da = "etiqueta=projeto_triagem"
    for cnj, situacao in todos.items():
        assert base.ficha(cliente, cnj)["inicial"]["situacao"] == situacao
    lista = cliente.get(f"/v1/entidades?{da}").json()["itens"]
    assert {i["entidade"]: i["inicial"]["situacao"] for i in lista} == todos

    conta = cliente.get(f"/v1/analises/contagem?{da}&por=inicial").json()
    achado = {g["inicial"]: g["entidades"] for g in conta["grupos"]}
    assert achado == Counter(todos.values()) and set(achado) == set(inicial.SITUACOES)
    for situacao in inicial.SITUACOES:
        certos = {n for n, s in todos.items() if s == situacao}
        da_lista = cliente.get(f"/v1/entidades?{da}&inicial={situacao}").json()["itens"]
        assert {i["entidade"] for i in da_lista} == certos
        r = cliente.get(
            f"/v1/analises/tabela?{da}&inicial={situacao}&formato=jsonl"
            "&campos=entidade,inicial,inicial_truncada"
        )
        tabela = [json.loads(linha) for linha in r.text.splitlines()]
        assert {i["entidade"] for i in tabela} == certos
        assert {i["inicial"] for i in tabela} == {situacao}
        no_mcp = _ferramenta(
            cliente, "ia", "buscar_processos", etiqueta="projeto_triagem", inicial=situacao
        )
        assert certos == {n for n in todos if n in no_mcp} and "petição inicial: " in no_mcp
        corpo = {"filtro": {"inicial": situacao}, "etiquetas": [f"projeto_{situacao}"]}
        r = cliente.post("/v1/etiquetas:filtro", json=corpo)
        assert r.json()["alteradas"] == len(certos), r.text
    assert cliente.get("/v1/entidades?inicial=emenda").status_code == 422


def test_pede_so_onde_da_para_trazer(cliente: Cliente) -> None:
    todos = _triagem(cliente)
    dito = _ferramenta(
        cliente,
        "ia",
        "pedir_capturas",
        inicial="listada",
        etiqueta="projeto_triagem",
        aplicar=True,
    )
    assert dito.startswith("1 pedido(s) na fila"), dito
    [p] = cliente.get("/v1/pedidos").json()["pedidos"]
    assert todos[p["entidade"]] == "listada" and p["peca"] == "peticao_inicial"
    corpo = {"inicial": "nao_localizada", "etiqueta": "projeto_triagem"}
    assert cliente.post("/v1/pedidos:lote", json=corpo).status_code == 422
    corpo = {"inicial": "listada", "pecas": ["capa"]}
    assert "já escolhe a peça" in cliente.post("/v1/pedidos:lote", json=corpo).text


def test_o_texto_cortado_aparece_cortado(cliente: Cliente) -> None:
    arquivo = {"id": "doc:peticao_inicial", "escopo": "documento", "nome": "Petição inicial"}
    dados = {
        "texto": TEXTO,
        "truncado": True,
        "caracteres_originais": 90_000,
        "arquivos": [{**arquivo, "tem_texto": True}],
    }
    base.gravar(cliente, [("autos", CNJ, "peticao-inicial", dados)])
    peca = base.ficha(cliente, CNJ)["inicial"]
    assert peca == {
        "situacao": "texto",
        "truncado": True,
        "caracteres": len(TEXTO),
        "caracteres_originais": 90_000,
    }
    assert "cortado: 920 caracteres" in cliente.get(f"/v1/entidades/{CNJ}?formato=md").text


def test_dois_candidatos_vao_os_dois(cliente: Cliente) -> None:
    _com_documentos(cliente, CNJ, _doc("Petição inicial"), _doc("Petição inicial", 2))
    assert [d["id"] for d in base.ficha(cliente, CNJ)["inicial"]["documentos"]] == ["d1", "d2"]
    assert "2 documentos têm esse tipo" in cliente.get(f"/v1/entidades/{CNJ}?formato=md").text


def test_o_cliente_so_filtra_o_que_e_dele(cliente: Cliente) -> None:
    todos = _triagem(cliente)
    fora = [n for n, s in todos.items() if s == "listada"]
    assert cliente.get("/v1/entidades?inicial=listada", "leitor_a").json()["itens"] == []
    corpo = {"entidades": fora, "etiquetas": ["cliente_a"]}
    assert cliente.post("/v1/etiquetas", json=corpo).status_code == 200
    visao(cliente, "a", "cliente_a")
    r = cliente.get("/v1/entidades?inicial=listada", "leitor_a").json()["itens"]
    assert [i["entidade"] for i in r] == fora


# --- Filtro que não existe (D-285) --------------------------------------------------------------


def test_filtro_que_nao_existe_e_erro_tambem_para_a_equipe(cliente: Cliente) -> None:
    for papel in ("ia", "curador", "leitor_a"):
        r = cliente.get("/v1/entidades?tipo=peticao-inicial", papel)
        assert r.status_code == 422 and "tipo não existe" in r.text, papel
        r = cliente.get("/v1/entidades?tem=peticao_inicial", papel)
        assert r.status_code == 422 and "contestacao" in r.text, papel
    corpo = {"filtro": {"tem": ["peticao_inicial"]}, "etiquetas": ["projeto_x"]}
    assert cliente.post("/v1/etiquetas:filtro", json=corpo).status_code == 422
    assert cliente.get("/v1/entidades?tem=contestacao&tem=anot_risco").status_code == 200
