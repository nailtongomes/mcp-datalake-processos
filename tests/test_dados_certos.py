"""A ficha não diz mais do que sabe: data da captura, valor, contestação e petição inicial."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import pytest

from datalake import acompanhar, inicial
from datalake.api.auth import ip_de
from datalake.consolidacao import cem_vezes
from datalake.db import migrate

from . import carteira_sintetica as base
from .conftest import FIXTURES, Cliente
from .test_consumo_cliente import visao
from .test_mcp import _ferramenta

CNJ = base.numero(700)
PDPJ = "0801234-12.2024.8.20.0001"  # o das amostras fictícias da API do CNJ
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

    # Só se cobra o que tem regra (D-354).
    regra: dict[str, Any] = {"etiqueta": None, "numero": CNJ, "dias": 30, "pecas": ["dados"]}
    regra["autor"] = "curador"

    async def contar() -> dict[str, int]:
        async with cliente.servicos.db.escrita() as conn:
            await acompanhar.definir(conn, **regra)
            return await acompanhar.em_dia(conn, time.time())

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
        for coluna in ("papel", "entrega", "fontes", "ate", "empresa", "mantida", "unica_em"):
            conn.execute(f"ALTER TABLE vigias DROP COLUMN {coluna}")
        conn.execute("DROP TABLE cotas")
        conn.execute("DROP TABLE acervo")
        conn.execute("DROP TABLE fora_do_mcp")
        conn.execute("DROP TABLE aceitos")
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


# --- Vírgula perdida (D-328) e o filtro de ficha velha (D-329) ------------------------------


@pytest.mark.parametrize(
    ("campo", "valores", "cem"),
    [
        ("valor_causa", [3_141_592.0, 31_415.92], (3_141_592.0, 31_415.92)),
        ("valor_causa", [15_000, 1_500_000.0], (1_500_000.0, 15_000)),
        ("valor_causa", [80_000.1, 50_000.0], None),  # a inicial e o tribunal divergem mesmo
        ("valor_causa", [3_141_592.01, 31_415.92], None),
        ("valor_causa", [0, 0.0], None),
        ("valor_causa", ["3141592", 31_415.92, True], None),
        ("paginas", [100, 1], None),
    ],
)
def test_so_cem_vezes_exatas(campo: str, valores: list[Any], cem: Any) -> None:
    conflito = {"campo": campo, "valores": [{"valor": v, "fontes": ["x"]} for v in valores]}
    assert cem_vezes(conflito) == cem


def test_a_virgula_perdida_no_tribunal_e_dita(cliente: Cliente) -> None:
    certo, dobrado = base.numero(1), base.numero(2)
    for cnj, valor, inicial_ in ((certo, 50_000.0, 80_000.1), (dobrado, 3_141_592.0, 31_415.92)):
        # Duas fontes copiam o mesmo cadastro do tribunal: não vencem por serem duas.
        capa = {"numero": cnj, "classe": "Monitória", "valor_causa": valor}
        base.gravar(cliente, [(fonte, cnj, "capa", capa) for fonte in ("jusbr", "pdpj")])
        arquivo = {"id": "doc:peticao_inicial", "escopo": "documento", "nome": "inicial.pdf"}
        arquivos = [{**arquivo, "tem_texto": False}]
        peticao = {"valor_causa": inicial_, "truncado": False, "arquivos": arquivos}
        base.gravar(cliente, [("autos", cnj, "peticao-inicial", peticao)])
    ficha = cliente.get(f"/v1/entidades/{dobrado}").json()
    dito = "R$ 3.141.592,00 é exatamente 100 vezes R$ 31.415,92, parece vírgula perdida"
    assert any(dito in m for m in ficha["confianca"]["motivos"])
    # O valor da ficha não muda sozinho: quem decide é o curador.
    assert ficha["consolidado"]["campos"]["valor_causa"]["valor"] == 3_141_592.0
    assert dito in cliente.get(f"/v1/entidades/{dobrado}?formato=md").text
    outra = cliente.get(f"/v1/entidades/{certo}").json()["confianca"]
    assert outra["situacao"] == ficha["confianca"]["situacao"]
    assert not any("vírgula" in m for m in outra["motivos"])

    assert cliente.get("/v1/conflitos/padroes").json()["cem_vezes"] == [dobrado]
    itens = {i["entidade"]: i["sugestao"] for i in cliente.get("/v1/conflitos").json()["itens"]}
    assert (itens[dobrado]["valor"], itens[dobrado]["certeza"]) == (31_415.92, "media")
    assert "vírgula perdida" in itens[dobrado]["motivo"]
    decisao = {"entidade": dobrado, "campo": "valor_causa", "valor": 31_415.92}
    corpo = {"itens": [decisao], "motivo": "conferi na inicial", "aplicar": True}
    assert cliente.post("/v1/conflitos:resolver", json=corpo).json()["erros"] == []
    ficha = cliente.get(f"/v1/entidades/{dobrado}").json()
    assert ficha["consolidado"]["campos"]["valor_causa"]["valor"] == 31_415.92
    assert not any("vírgula" in m for m in ficha["confianca"]["motivos"])
    assert cliente.get("/v1/conflitos/padroes").json()["cem_vezes"] == []


def test_ficha_velha_e_a_que_o_tribunal_nao_ve_ha_tempo(cliente: Cliente) -> None:
    """A ficha refeita ontem com captura de 60 dias passava por nova (D-329)."""

    def velhas(dias: int) -> int:
        r = cliente.get("/v1/entidades", params={"sem_atualizacao_dias": dias}).json()
        return len(r["itens"])

    _capturar(cliente, _ha(60))
    assert (velhas(30), velhas(90)) == (1, 0)
    # A mínima não é velha: tem o filtro dela.
    r = cliente.post("/v1/relacoes", json={"dados": f"Processo;Fonte\n{base.numero(7)};Certidão"})
    assert r.status_code == 200
    assert velhas(30) == 1
    _capturar(cliente, _ha(1), "Execução")
    assert velhas(30) == 0 and velhas(0) == 1
    # Só a petição enviada, sem captura: pede uma, como o frescor já dizia.
    arquivo = {"id": "doc:peticao_inicial", "escopo": "documento", "nome": "inicial.pdf"}
    peticao = {"truncado": False, "arquivos": [{**arquivo, "tem_texto": False}]}
    base.gravar(cliente, [("autos", base.numero(8), "peticao-inicial", peticao)])
    pergunta = {"entidades": [CNJ, base.numero(7), base.numero(8)], "dias": 30}
    r = cliente.post("/v1/entidades:frescor", json=pergunta).json()
    assert [i["estado"] for i in r["itens"]].count("velha") == velhas(30) == 1


# --- A resposta da API do CNJ (D-343) e qual documento é a inicial (D-344) -----------------------


def _pdpj(nome: str) -> str:
    return (FIXTURES / f"captura_jusbr_json/{nome}.json").read_text(encoding="utf-8")


def _polos(nota: dict[str, Any]) -> dict[str, str]:
    return {p["nome"]: p["polo"] for p in nota["consolidado"]["listas"]["partes"]}


def test_o_polo_e_o_do_primeiro_grau_e_quem_recorreu_nao_vira_autor(cliente: Cliente) -> None:
    cliente.enviar(f"apicnj:{PDPJ}:captura", json.loads(_pdpj("caso_dois_graus_reu_recorreu")))
    cliente.processar()
    nota = base.ficha(cliente, PDPJ)
    assert _polos(nota) == {
        "AUTOR EXEMPLO": "ativo",
        "REU EXEMPLO UM": "passivo",
        "REU EXEMPLO LTDA.": "passivo",
        "SEGURADORA EXEMPLO S.A.": "passivo",  # só está no recurso, do lado de quem apelou
    }
    assert nota["ganhou"]["quem"] == "parte autora"


def test_a_busca_de_todo_dia_nao_estraga_a_ficha_completa(cliente: Cliente) -> None:
    detalhe, busca = _pdpj("caso_detalhe_por_numero"), _pdpj("caso_busca_inconsistente")
    for texto in (_pdpj("caso_item_de_busca"), detalhe, busca):
        cliente.enviar(f"apicnj:{PDPJ}:captura", json.loads(texto))
        cliente.processar()
        nota = base.ficha(cliente, PDPJ)
        campos = nota["consolidado"]["campos"]
        assert campos["orgao_julgador"]["valor"] == "3ª Vara Cível de Natal"
        assert campos["comarca"]["valor"] == "Natal" and not campos["orgao_julgador"]["conflito"]
    assert len(nota["consolidado"]["listas"]["movimentos"]) == 2


@pytest.mark.parametrize(
    ("capa", "dito"),
    [
        ({"classe": "Procedimento do Juizado Especial Cível", "grau": "G1"}, "dispensada"),
        ({"classe": "Execução", "orgao_julgador": "2º Juizado Especial Cível"}, "dispensada"),
        ({"classe": "Procedimento do Juizado Especial Cível", "grau": "TR"}, "não encontrada"),
        ({"classe": "Procedimento Comum Cível", "grau": "G1"}, "não encontrada"),
    ],
)
def test_gratuidade_sem_pedido_e_esperada_no_juizado(
    cliente: Cliente, capa: dict[str, str], dito: str
) -> None:
    dados = {"numero": CNJ, "justica_gratuita": True, **capa}
    base.gravar(cliente, [("apicnj", CNJ, "capa", dados)])
    _anexar(cliente, CNJ, texto=TEXTO)
    nota = base.ficha(cliente, CNJ)
    campos = nota["consolidado"]["campos"]
    assert campos["pedido_gratuidade_inicial"]["valor"] is False
    assert campos["justica_gratuita"]["valor"] is True
    assert campos["justica_gratuita"]["decisao"].startswith(dito)
    assert not campos["justica_gratuita"]["conflito"]
    assert nota["consolidado"]["conflitos"] == []


def test_a_ficha_diz_qual_documento_foi_lido_como_inicial(cliente: Cliente) -> None:
    dia, depois = "2026-03-04", "2026-05-10"
    _com_documentos(
        cliente,
        CNJ,
        _doc("Petição inicial", 1, dia),
        _doc("Outros documentos", 2, dia),
        _doc("Petição inicial", 3, depois),
        _doc("Certidão", 4, depois),
    )
    i = base.ficha(cliente, CNJ)["inicial"]
    assert "escolhido" not in i and [d["id"] for d in i["proximos"]] == ["d2"]
    assert "confira qual é" in inicial.em_palavras(i) and "(d2)" in inicial.em_palavras(i)
    assert "Outros documentos (d2)" in cliente.get(f"/v1/entidades/{CNJ}?formato=md").text
    # A lista é da ficha: na busca de muitos processos ela não vai.
    [linha] = cliente.get("/v1/entidades?inicial=listada").json()["itens"]
    assert "proximos" not in linha["inicial"]

    _anexar(cliente, CNJ, texto=TEXTO, documento="d2")
    i = base.ficha(cliente, CNJ)["inicial"]
    assert i["situacao"] == "texto"
    assert i["escolhido"] == {
        "id": "d2",
        "nome": "Outros documentos",
        "data_juntada": "2026-03-04T10:00:00",
        "por": "quem entregou a peça",
    }
    assert "confira" not in inicial.em_palavras(i)


def test_com_um_documento_so_a_escolha_e_do_tribunal(cliente: Cliente) -> None:
    _com_documentos(cliente, CNJ, _doc("Petição inicial"))
    lido = base.ficha(cliente, CNJ)["inicial"]["escolhido"]
    assert lido["id"] == "d1" and lido["por"] == "o tipo que o tribunal deu"
    _anexar(cliente, CNJ, link=LINK, documento="fora-do-indice")
    lido = base.ficha(cliente, CNJ)["inicial"]["escolhido"]
    assert lido == {"id": "fora-do-indice", "por": "quem entregou a peça"}
