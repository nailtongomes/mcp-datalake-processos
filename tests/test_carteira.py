"""O relatório da carteira do lado de quem se diz em cada consulta (D-338, D-339)."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import func, update

from datalake import carteira
from datalake.api import auth
from datalake.consolidacao import consolidar
from datalake.schema import entidades

from .carteira_sintetica import gravar, numero
from .conftest import Cliente, cabecalho
from .test_compartilhamentos import headers, rpc
from .test_consumo_cliente import emitir
from .test_fase import BIB, N, _registros
from .test_mcp import _ferramenta

HOJE = date.today()
AUTORA, BANCO, FILIAL = "00000000191", "00000000000191", "00000000000272"
RAIZ = "00.000.000"
ROTA = "/v1/analises/carteira"
JULGADO = "Julgado {} o pedido"
TRANSITO = "Transitado em Julgado em 01/01/2026"


def _dia(atras: int) -> str:
    return (HOJE - timedelta(days=atras)).isoformat()


def _processo(
    cliente: Cliente,
    i: int,
    *andamentos: tuple[int, str] | tuple[int, str, str],
    ativo: dict[str, Any] | None = None,
    passivo: dict[str, Any] | None = None,
    visto: int = 0,
    **capa: Any,
) -> str:
    """Um processo de mentira: cada andamento com quantos dias faz."""
    cnj = numero(i)
    movimentos = [
        {"id": f"m{n}", "data_hora": f"{_dia(a[0])}T10:00:00", "descricao": a[1]}
        | ({"grau": a[2]} if len(a) > 2 else {})
        for n, a in enumerate(((900, "Distribuído por sorteio"), *andamentos))
    ]
    partes = [
        {"polo": "ativo", "nome": "FULANA DE TAL", "documento": AUTORA, **(ativo or {})},
        {"polo": "passivo", "nome": "BANCO EXEMPLO S.A.", "documento": BANCO, **(passivo or {})},
    ]
    dados = {
        "numero": cnj,
        "tribunal": "TJRJ",
        "classe": "Procedimento Comum Cível",
        "orgao_julgador": "1ª Vara Cível",
        "valor_causa": 1000.0,
        "partes": partes,
        **capa,
    }
    gravar(
        cliente,
        [
            ("jusbr", cnj, "capa", dados),
            ("jusbr", cnj, "movimentacao", {"movimentos": movimentos}),
        ],
        em=f"{_dia(visto)}T00:00:00Z" if visto else None,
    )
    return cnj


def _relatorio(cliente: Cliente, quem: str, papel: str = "curador", **params: Any) -> Any:
    r = cliente.get(ROTA, papel, params={"em_nome_de": quem, **params})
    assert r.status_code == 200, r.text
    return r.json()


def _grupos(r: dict[str, Any]) -> dict[str, list[str]]:
    return {g["lista"]: [i["numero"] for i in g["itens"]] for g in r["atencao"] if g["itens"]}


def _placar(r: dict[str, Any]) -> dict[str, int]:
    return {p["lista"]: p["processos"] for p in r["placar"] if p["processos"]}


@pytest.fixture
def base(cliente: Cliente) -> dict[str, str]:
    """Um processo para cada motivo de atenção, visto do lado do réu e do lado da autora."""
    improcedente, procedente = JULGADO.format("improcedente"), JULGADO.format("procedente")
    nomes = {
        "nova": _processo(cliente, 1, (10, improcedente)),
        "mudou": _processo(
            cliente,
            2,
            (400, improcedente, "G1"),
            (5, "Conhecido o recurso de FULANA DE TAL e provido", "G2"),
        ),
        "final": _processo(cliente, 3, (300, procedente), (200, TRANSITO)),
        "cobrado": _processo(
            cliente,
            4,
            (300, procedente),
            (200, TRANSITO),
            (100, "Iniciado o cumprimento de sentença"),
        ),
        "conclusos": _processo(cliente, 5, (250, "Conclusos para julgamento")),
        "suspenso": _processo(cliente, 6, (240, "Processo suspenso")),
        "parado": _processo(cliente, 7, (220, "Juntada de Petição de petição")),
        "velho": _processo(cliente, 8, (220, "Juntada de Petição de petição"), visto=210),
        "andando": _processo(cliente, 9, (3, "Juntada de Petição de petição")),
        "de_outro": _processo(
            cliente,
            10,
            (3, "Juntada de Petição de petição"),
            passivo={"nome": "LOJA EXEMPLO LTDA", "documento": None},
        ),
    }
    return nomes


def test_o_mesmo_fato_visto_dos_dois_lados(cliente: Cliente, base: dict[str, str]) -> None:
    banco, autora = _relatorio(cliente, BANCO), _relatorio(cliente, AUTORA)
    assert _placar(banco) == {"ganhou": 1, "perdeu": 3, "sem_sentenca": 5}
    assert _placar(autora) == {"ganhou": 3, "perdeu": 1, "sem_sentenca": 6}
    comuns = {
        "tribunal_mudou": [base["mudou"]],
        "sentenca_nova": [base["nova"]],
        "espera_sentenca": [base["conclusos"]],
        "suspenso": [base["suspenso"]],
        "parado": [base["parado"]],
        "desatualizado": [base["velho"]],
    }
    assert _grupos(banco) == comuns | {"pagar": [base["final"]]}
    assert _grupos(autora) == comuns | {"cobrar": [base["final"]]}
    assert (banco["processos"], banco["valor_causa"], banco["fora"]) == (9, 9000.0, None)


def test_o_motivo_diz_o_que_houve_e_desde_quando(cliente: Cliente, base: dict[str, str]) -> None:
    r = _relatorio(cliente, BANCO)
    motivos = {g["lista"]: g["itens"][0] for g in r["atencao"] if g["itens"]}
    br = {n: "/".join(reversed(_dia(n).split("-"))) for n in (5, 10, 210, 220, 250)}
    assert motivos["tribunal_mudou"]["motivo"] == (
        f"O tribunal mudou a sentença em {br[5]}. Hoje: perdeu"
    )
    assert motivos["sentenca_nova"]["motivo"] == f"Sentença de {br[10]}: improcedente. Hoje: ganhou"
    assert motivos["espera_sentenca"]["desde"] == _dia(250)
    # Capturado há 210 dias: não prova que está parado desde então.
    assert motivos["desatualizado"]["motivo"].endswith(f"visto no tribunal em {br[210]}")


def test_recurso_a_favor_ou_contra(cliente: Cliente, base: dict[str, str]) -> None:
    banco, autora = (_relatorio(cliente, q)["recursos"] for q in (BANCO, AUTORA))
    assert (banco["julgados"], banco["mudaram"], banco["mudaram_pct"]) == (1, 1, None)
    assert (banco["a_favor"], banco["contra"]) == (0, 1)
    assert (autora["a_favor"], autora["contra"]) == (1, 0)


def test_o_recorte_vale_e_diz_quem_ficou_de_fora(cliente: Cliente, base: dict[str, str]) -> None:
    r = _relatorio(cliente, BANCO, tribunal="TJRJ")
    assert (r["processos"], r["fora"]) == (9, 1) and "ficaram de fora" in r["avisos"][0]
    assert _relatorio(cliente, "parte ré", tribunal="TJRJ")["processos"] == 10
    assert _relatorio(cliente, "parte ré")["em_nome_de"] == ["parte ré"]


def test_a_raiz_do_cnpj_traz_as_filiais(cliente: Cliente) -> None:
    _processo(cliente, 1, passivo={"documento": FILIAL})
    _processo(cliente, 2)
    assert _relatorio(cliente, BANCO)["processos"] == 1
    assert _relatorio(cliente, f"{BANCO};{FILIAL}")["processos"] == 2
    assert _relatorio(cliente, RAIZ)["processos"] == 2


def test_pela_oab_vale_o_lado_que_o_advogado_defende(cliente: Cliente) -> None:
    dr = {"advogados": [{"nome": "DR. EXEMPLO", "oab": "RJ12345"}]}
    procedente = (100, JULGADO.format("procedente"))
    da_autora = _processo(cliente, 1, procedente, ativo=dr)
    do_reu = _processo(cliente, 2, procedente, passivo=dr)
    _processo(cliente, 3, procedente, ativo=dr, passivo=dr)
    r = _relatorio(cliente, "12.345/RJ")
    assert _placar(r) == {"ganhou": 1, "perdeu": 1, "a_conferir": 1}
    assert r["sem_lado"] == 1 and "sem lado" in " ".join(r["avisos"])
    for lista, certo in (("ganhou", da_autora), ("perdeu", do_reu)):
        r = _relatorio(cliente, "RJ12345", lista=lista)
        assert [i["numero"] for i in r["itens"]] == [certo]


def test_capa_do_recurso_nao_diz_de_que_lado_esta(cliente: Cliente) -> None:
    """O banco recorreu e virou o primeiro polo: continua sendo o réu, e o serviço não chuta."""
    _processo(
        cliente,
        1,
        (100, JULGADO.format("procedente")),
        classe="Apelação Cível",
        ativo={"nome": "BANCO EXEMPLO S.A.", "documento": BANCO, "papel": "APELANTE"},
        passivo={"nome": "FULANA DE TAL", "documento": AUTORA, "papel": "APELADO"},
    )
    r = _relatorio(cliente, BANCO)
    assert _placar(r) == {"a_conferir": 1} and r["sem_lado"] == 1
    assert "cobrar" not in _grupos(r)


def test_percentual_so_com_vinte_casos(cliente: Cliente) -> None:
    for i in range(1, 20):
        _processo(cliente, i, (100, JULGADO.format("procedente" if i <= 5 else "improcedente")))
    r = _relatorio(cliente, BANCO, por="tribunal")
    assert r["aproveitamento"]["decididos"] == 19 and r["aproveitamento"]["ganhou_pct"] is None
    _processo(cliente, 20, (100, JULGADO.format("improcedente")))
    r = _relatorio(cliente, BANCO, por="tribunal")
    assert (r["aproveitamento"]["ganhou_pct"], r["aproveitamento"]["perdeu_pct"]) == (75, 25)
    [tj] = r["por"]
    assert (tj["tribunal"], tj["processos"], tj["ganhou"], tj["ganhou_pct"]) == ("TJRJ", 20, 15, 75)


def test_lista_em_paginas_e_planilha(cliente: Cliente) -> None:
    nomes = [_processo(cliente, i, (200 + i, "Juntada de Petição de petição")) for i in range(1, 6)]
    vistos, cursor = [], None
    for _ in range(3):
        params = {"depois_de": cursor} if cursor else {}
        p = _relatorio(cliente, BANCO, lista="parado", limite=2, **params)
        vistos += [i["numero"] for i in p["itens"]]
        cursor = p["proximo"]
    # O que está quieto há mais tempo vem primeiro.
    assert (vistos, cursor, p["total"]) == (nomes[::-1], None, 5)
    r = cliente.get(ROTA, params={"em_nome_de": BANCO, "lista": "todos", "formato": "csv"})
    linhas = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff")), delimiter=";"))
    assert {x["numero"] for x in linhas} == set(nomes) and linhas[0]["resultado"] == "sem_sentenca"
    assert "carteira-todos-" in r.headers["content-disposition"]


def test_novidade_em_paginas_do_mais_novo_ao_mais_velho(cliente: Cliente) -> None:
    dito = JULGADO.format("procedente")
    nomes = [_processo(cliente, i, (i, dito)) for i in range(1, 4)]
    um = _relatorio(cliente, BANCO, lista="sentenca_nova", limite=2)
    dois = _relatorio(cliente, BANCO, lista="sentenca_nova", limite=2, depois_de=um["proximo"])
    assert [i["numero"] for i in um["itens"] + dois["itens"]] == nomes


def test_em_texto(cliente: Cliente, base: dict[str, str]) -> None:
    r = cliente.get(ROTA, params={"em_nome_de": BANCO, "formato": "md", "por": "tribunal,classe"})
    assert r.headers["content-type"].startswith("text/markdown")
    assert (
        "**Perdeu de vez, mesmo que em parte, e a cobrança ainda não veio: 1** (`pagar`)" in r.text
    )
    assert "| TJRJ | Procedimento Comum Cível | 9 | 1 | 0 | 3 | — |" in r.text
    assert "pouco para falar em percentual" in r.text


def test_o_cliente_so_ve_a_carteira_dele(cliente: Cliente, base: dict[str, str]) -> None:
    corpo = {"entidades": [base["nova"], base["de_outro"]], "etiquetas": ["cliente_a"]}
    cliente.post("/v1/etiquetas", "ia", json=corpo).raise_for_status()
    visao = {"cliente": "a", "etiqueta": "cliente_a", "ativa": True}
    r = cliente.http.put("/v1/visoes", json=visao, headers=cabecalho("curador"))
    assert r.status_code == 200, r.text
    r = _relatorio(cliente, BANCO, "leitor_a")
    assert (r["processos"], r["fora"]) == (1, 1)
    assert _relatorio(cliente, BANCO, "leitor_b")["processos"] == 0


@pytest.mark.parametrize(
    ("params", "dito"),
    [
        ({}, "em_nome_de"),
        ({"em_nome_de": " ; "}, "Use CPF, CNPJ"),
        ({"em_nome_de": "BANCO EXEMPLO"}, "não entendi"),
        ({"em_nome_de": "11111111111"}, "não entendi"),
        ({"em_nome_de": ";".join(["RJ12345"] * 21)}, "até 20"),
        ({"em_nome_de": BANCO, "lista": "x"}, "tribunal_mudou"),
        ({"em_nome_de": BANCO, "formato": "csv"}, "diga a lista"),
        ({"em_nome_de": BANCO, "formato": "md", "lista": "parado"}, "relatório inteiro"),
        ({"em_nome_de": BANCO, "por": "etiqueta"}, "por: use"),
        ({"em_nome_de": BANCO, "por": "uf,ano,classe"}, "até 2"),
    ],
)
def test_pedido_errado_ensina_o_certo(cliente: Cliente, params: dict[str, str], dito: str) -> None:
    r = cliente.get(ROTA, params=params)
    assert r.status_code == 422 and dito in r.text


# --- Na ficha de um processo ------------------------------------------------------------------


def test_a_resumida_diz_se_ganhou(cliente: Cliente, base: dict[str, str]) -> None:
    url = f"/v1/entidades/{base['nova']}"
    r = cliente.get(url, params={"formato": "resumida", "em_nome_de": BANCO})
    assert r.json()["em_nome_de"] == {"lado": "parte ré", "resultado": "ganhou", "dito": "Ganhou"}
    outro = cliente.get(url, params={"formato": "resumida", "em_nome_de": AUTORA})
    assert outro.json()["em_nome_de"]["resultado"] == "perdeu"
    assert outro.headers["etag"] != r.headers["etag"]
    assert "em_nome_de" not in cliente.get(url, params={"formato": "resumida"}).json()
    r = cliente.get(url, params={"em_nome_de": BANCO})
    assert r.status_code == 422 and "formato=resumida" in r.text
    estranho = cliente.get(url, params={"formato": "resumida", "em_nome_de": "RJ999"}).json()
    assert estranho["em_nome_de"] == {
        "lado": None,
        "resultado": "a_conferir",
        "dito": "A conferir na decisão",
    }


def test_o_lote_diz_se_ganhou(cliente: Cliente, base: dict[str, str]) -> None:
    params = {"formato": "resumida", "em_nome_de": BANCO}
    itens = cliente.get("/v1/fichas", params=params).json()["itens"]
    ditos = {i["numero"]: i["ficha"]["em_nome_de"]["resultado"] for i in itens}
    assert (ditos[base["nova"]], ditos[base["final"]]) == ("ganhou", "perdeu")


def test_na_ficha_que_nao_esta_na_base() -> None:
    capa = {
        "partes": [
            {"polo": "ativo", "nome": "FULANA DE TAL", "documento": AUTORA},
            {"polo": "passivo", "nome": "BANCO EXEMPLO S.A.", "documento": FILIAL},
        ]
    }
    c = consolidar(_registros(("2025-02-01", JULGADO.format("procedente")), capa=capa), BIB)
    for dito, lado in ((RAIZ, "parte ré"), (AUTORA, "parte autora"), ("réu", "parte ré")):
        assert carteira.lado_no_que_veio(carteira.ler(dito), N, c) == lado
    assert carteira.lado_no_que_veio(carteira.ler(BANCO), N, c) is None
    assert carteira.na_ficha("parte ré", c)["resultado"] == "perdeu"


def test_ficha_de_versao_anterior_nao_vira_sem_sentenca(
    cliente: Cliente, base: dict[str, str]
) -> None:
    """Antes da 0.63.0 a ficha não dizia quem ganhou, e ela só se refaz aos poucos."""

    async def envelhecer() -> None:
        async with cliente.servicos.db.escrita() as conn:
            sem = func.json_remove(entidades.c.resumo, "$.indicadores.vencedor")
            alvo = entidades.c.entidade == base["final"]
            await conn.execute(update(entidades).where(alvo).values(resumo=func.json(sem)))

    cliente.http.portal.call(envelhecer)  # type: ignore[union-attr]
    r = cliente.get(ROTA, params={"em_nome_de": BANCO, "lista": "a_conferir"}).json()
    assert [i["numero"] for i in r["itens"]] == [base["final"]]
    esperam = cliente.get(ROTA, params={"em_nome_de": BANCO, "lista": "espera_sentenca"}).json()
    assert base["final"] not in [i["numero"] for i in esperam["itens"]]


@pytest.mark.parametrize(
    ("julgado", "esperado"),
    [
        ("Julgado procedente em parte o pedido", "em_parte"),
        ("Homologada a Transação", "acordo"),
        ("Extinto o processo por abandono da causa pelo autor", "sem_vencedor"),
    ],
)
def test_sem_vencedor_de_um_lado_so(julgado: str, esperado: str) -> None:
    c = consolidar(_registros(("2025-02-01", julgado)), BIB)
    for lado in ("parte autora", "parte ré", None):  # o lado não muda este resultado
        assert carteira.na_ficha(lado, c)["resultado"] == esperado


def test_a_publicacao_volta_dizendo_se_ganhou(cliente: Cliente) -> None:
    # O software manda a publicação do dia e diz quem é o cliente dele (D-338).
    cnj = _processo(cliente, 1, (400, "Conclusos para julgamento"))
    corpo_ = {"entidades": [cnj], "etiquetas": ["cliente_a"]}
    cliente.post("/v1/etiquetas", "ia", json=corpo_).raise_for_status()
    acesso = emitir(cliente, contribuir=True)
    texto = "SENTENÇA. Ante o exposto, JULGO IMPROCEDENTE o pedido. Intimem-se."
    nova = {"numero": cnj, "data": _dia(1), "texto": texto, "tipo": "Sentença"}
    corpo = {"publicacoes": [nova], "em_nome_de": BANCO}

    def mandar(**mais: Any) -> Any:
        return cliente.http.post("/v1/publicacoes", headers=headers(acesso), json=corpo | mais)

    r = mandar(em_nome_de="FULANA DE TAL")
    assert r.status_code == 422 and "não entendi" in r.text
    antes = cliente.get(f"/v1/entidades/{cnj}", params={"formato": "resumida"}).json()
    assert not antes["ganhou"]  # recusou antes de gravar
    for mais in ({"ensaiar": True}, {}):
        r = mandar(**mais)
        assert r.status_code == 200, r.text
        ficha = r.json()["processos"][0]["ficha"]
        assert (ficha["em_nome_de"]["lado"], ficha["em_nome_de"]["resultado"]) == (
            "parte ré",
            "ganhou",
        ), mais
    r = mandar(em_nome_de=AUTORA)
    assert r.json()["processos"][0]["ficha"]["em_nome_de"]["resultado"] == "perdeu"


# --- No MCP -----------------------------------------------------------------------------------


def test_o_que_preciso_olhar_numa_chamada(cliente: Cliente, base: dict[str, str]) -> None:
    texto = _ferramenta(cliente, "ia", "contar_processos", em_nome_de=BANCO, por="classe")
    assert texto.startswith(f"# Carteira em nome de {BANCO}")
    assert "(`pagar`)" in texto and "## Por classe" in texto
    lista = _ferramenta(cliente, "ia", "contar_processos", em_nome_de=BANCO, por="pagar")
    assert lista.startswith("**Perdeu de vez") and base["final"] in lista
    ganhou = _ferramenta(cliente, "ia", "contar_processos", em_nome_de=BANCO, por="ganhou")
    assert f"- {base['nova']}: " in ganhou and "TJRJ, 1ª Vara Cível" in ganhou
    assert "não entendi" in _ferramenta(cliente, "ia", "contar_processos", em_nome_de="FULANA")
    # O filtro vale aqui também, e recorte vazio não é erro.
    nada = _ferramenta(cliente, "ia", "contar_processos", em_nome_de=BANCO, filtro={"uf": "RN"})
    assert "0 processos" in nada and "Nada agora." in nada


def test_o_acesso_compartilhado_ve_so_o_relatorio_dele(
    cliente: Cliente, base: dict[str, str]
) -> None:
    corpo = {"entidades": [base["nova"], base["de_outro"]], "etiquetas": ["cliente_a"]}
    cliente.post("/v1/etiquetas", "ia", json=corpo).raise_for_status()
    acesso = emitir(cliente)
    for params in ({}, {"formato": "md"}, {"lista": "todos"}, {"lista": "todos", "formato": "csv"}):
        r = cliente.http.get(ROTA, params={"em_nome_de": BANCO, **params}, headers=headers(acesso))
        assert r.status_code == 200, r.text
        assert not any(base[c] in r.text for c in base if c not in ("nova", "de_outro"))
    r = cliente.http.get(ROTA, params={"em_nome_de": BANCO}, headers=headers(acesso)).json()
    assert (r["processos"], r["fora"]) == (1, 1)
    pergunta = {"em_nome_de": BANCO}
    dito = rpc(cliente, acesso, "tools/call", name="contar_processos", arguments=pergunta).text
    assert "O que pede atenção" in dito or "1 processo" in dito, dito
    assert "fora do compartilhamento" not in dito


def test_rota_de_leitura_nova_diz_se_e_do_cliente(cliente: Cliente) -> None:
    """O relatório saiu na 0.64.0 fechado para quem mais ia usá-lo. Rota de leitor nova: ponha em
    LEITURAS_COMPARTILHADAS ou, se não é do cliente, aqui."""
    abertas = (
        auth.LEITURAS_COMPARTILHADAS
        | auth.ESCRITAS_COMPARTILHADAS
        | auth.SOLICITAR_COMPARTILHADO
        | auth.CONTRIBUIR_COMPARTILHADO
    )
    app: Any = cliente.http.app
    de_leitor = {
        rota.endpoint.__name__
        for rota in app.routes
        if "GET" in (getattr(rota, "methods", None) or ()) and hasattr(rota, "dependant")
        for d in rota.dependant.dependencies
        for celula in getattr(d.call, "__closure__", None) or ()
        if isinstance(celula.cell_contents, frozenset) and "leitor" in celula.cell_contents
    }
    assert len(de_leitor) > 20
    assert de_leitor - abertas == {
        "consulta_esquema",
        "perfil_da_pessoa",
        "contatos_da_pessoa",
        "exportar_itens",
        "chave_versoes",
    }
