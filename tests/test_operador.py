"""O agente que ajuda no dia a dia e a lista de problemas que ele alimenta (D-215, D-216)."""

from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake import desenvolvimento

from .conftest import Cliente
from .test_agentes_ia import agente, chamada
from .test_autonomia import _cnj, chamar, ferramentas
from .test_compartilhamentos import headers, rpc
from .test_consumo_cliente import emitir
from .test_esteira import CNJ, HTML
from .test_mcp import _base

SINAIS = "/v1/sinais"


@pytest.fixture
def operador(cliente: Cliente) -> dict[str, Any]:
    _base(cliente)
    return agente(cliente, "operador", "operar")


def anotar(c: Cliente, a: dict[str, Any], texto: str, **extra: Any) -> dict[str, Any]:
    r = chamada(c, a, SINAIS, categoria=extra.pop("categoria", "erro"), texto=texto, **extra)
    assert r.status_code == 201, r.text
    dados: dict[str, Any] = r.json()
    return dados


# --- O que ele alcança ------------------------------------------------------------------------


def test_o_operador_toca_o_dia_sem_decidir(cliente: Cliente, operador: dict[str, Any]) -> None:
    nomes = ferramentas(cliente, operador["token"])
    assert len(nomes) <= 25
    assert {
        "o_que_fazer_hoje",
        "buscar_processos",
        "obter_processos",
        "o_que_mudou",
        "etiquetar_processos",
        "anotar_processos",
        "pedir_capturas",
        "reportar_problema",
        "listar_sinais",
    } <= nomes
    decisao = {"decidir_solicitacao", "decidir_proposta", "compartilhar", "resolver_conflitos"}
    assert not (decisao | {"consultar_sql", "propor_script"}) & nomes
    assert CNJ in chamar(cliente, operador, "obter_processos", numeros=[CNJ])
    for metodo, rota in (
        ("GET", "/v1/compartilhamentos"),
        ("POST", "/v1/solicitacoes:decidir"),
        ("POST", f"{SINAIS}/1/resolver"),
        ("GET", "/v1/auditoria"),
    ):
        r = cliente.http.request(metodo, rota, headers=headers(operador), json={})
        assert r.status_code == 403, (rota, r.text)


def test_as_instrucoes_dizem_por_onde_comecar(cliente: Cliente, operador: dict[str, Any]) -> None:
    def ler(a: dict[str, Any]) -> str:
        return str(
            rpc(
                cliente,
                a,
                "initialize",
                protocolVersion="2025-06-18",
                capabilities={},
                clientInfo={"name": "t", "version": "1"},
            ).json()["result"]["instructions"]
        )

    so_opera = ler(operador)
    assert "o_que_fazer_hoje" in so_opera and "reportar_problema" in so_opera
    assert "Trabalho em fila" not in so_opera  # não manda buscar tarefa que ele não tem
    completo = ler(agente(cliente, "completo", "operar", "enviar", "ler"))
    assert completo.index("Dia a dia") < completo.index("Trabalho em fila")


def test_o_que_e_do_curador_ele_leva_ao_curador(cliente: Cliente, operador: dict[str, Any]) -> None:
    emitir(cliente, pedidos="revisar")
    cliente.http.post(
        "/v1/processos",
        headers=headers(emitir(cliente, "outro", pedidos="revisar")),
        json={"numeros": [_cnj(50)], "pecas": ["capa"]},
    ).raise_for_status()
    texto = chamar(cliente, operador, "o_que_fazer_hoje")
    assert "decidir_solicitacao" in texto and "deixe para o curador" in texto
    assert "/mcp?perfil=" not in texto


def test_etiqueta_de_cliente_e_so_do_curador(cliente: Cliente, operador: dict[str, Any]) -> None:
    """Pôr a etiqueta de um cliente é mostrar o processo a ele."""
    a = emitir(cliente)
    novo = _cnj(60)
    cliente.enviar(f"tjrn-pje-1g:{novo}:capa", "<html>x</html>")
    rota = "/v1/etiquetas"
    organizar = chamada(cliente, operador, rota, entidades=[CNJ], etiquetas=["urgente"])
    assert organizar.status_code == 200, organizar.text
    for corpo in ({}, {"remover": True}):
        r = chamada(cliente, operador, rota, entidades=[CNJ], etiquetas=["cliente_a"], **corpo)
        assert r.status_code == 403 and "cliente_a" in r.text, r.text
    envia = agente(cliente, "pasta", "enviar", "operar")
    linhas = {"dados": [{"numero": novo}], "fonte": "planilha", "etiquetas": ["cliente_a"]}
    r = chamada(cliente, envia, "/v1/relacoes", **linhas)
    assert r.status_code == 403, r.text
    assert cliente.http.get(f"/v1/entidades/{novo}", headers=headers(a)).status_code == 404
    # O curador continua podendo.
    r = cliente.post(rota, json={"entidades": [CNJ], "etiquetas": ["cliente_a"], "remover": True})
    assert r.status_code == 200, r.text


def test_captura_pedida_conta_no_limite_do_dia(cliente: Cliente) -> None:
    _base(cliente)
    a = agente(cliente, "contido", "operar", por_dia=2)
    corpo = {"numeros": [_cnj(1), _cnj(2)], "pecas": ["capa"], "formato": "nenhum"}
    r = chamada(cliente, a, "/v1/processos", **corpo)
    assert r.status_code == 200, r.text
    r = chamada(cliente, a, "/v1/processos", **{**corpo, "numeros": [_cnj(3)]})
    assert r.status_code == 429, r.text
    [dele] = cliente.get("/v1/compartilhamentos").json()["agentes"]
    assert dele["hoje"] == {"solicitados": 2}


# --- A lista de problemas ---------------------------------------------------------------------


def test_o_mesmo_problema_soma_e_o_parecido_avisa(
    cliente: Cliente, operador: dict[str, Any]
) -> None:
    primeiro = anotar(cliente, operador, "Partes  trocadas na CAPA", entidade=CNJ)["id"]
    de_novo = anotar(cliente, operador, "partes trocadas na capa", entidade=CNJ)
    assert de_novo == {"id": primeiro, "estado": "aberto", "repetido": True}
    # Outro processo, outra categoria ou outras palavras: é outro problema.
    outro = anotar(cliente, operador, "partes trocadas na capa", entidade=_cnj(9))["id"]
    r = anotar(cliente, operador, "falta o valor", entidade=CNJ, categoria="situacao_incomum")
    assert len({primeiro, outro, r["id"]}) == 3
    assert [p["id"] for p in r["mesmo_processo"]] == [primeiro]

    [s] = [
        s for s in cliente.get(SINAIS, params={"entidade": CNJ}).json()["sinais"] if s["vezes"] > 1
    ]
    assert (s["id"], s["vezes"], s["quem"]) == (primeiro, 2, "agente:operador")
    assert s["visto_em"] > s["criado_em"] and s["fase"] == "aberto"
    # A repetição não vira etapa: a trilha continua sendo o que se fez.
    assert [h["fase"] for h in cliente.get(f"{SINAIS}/{primeiro}").json()["historico"]] == [
        "aberto"
    ]
    # Resolvido o primeiro, o mesmo relato abre outro: voltou a acontecer.
    cliente.post(f"{SINAIS}/{primeiro}/resolver", json={"resolucao": "corrigido"})
    assert anotar(cliente, operador, "partes trocadas na capa", entidade=CNJ)["id"] != primeiro


def test_o_aviso_do_cliente_nunca_se_mistura(cliente: Cliente, operador: dict[str, Any]) -> None:
    a = emitir(cliente)
    do_operador = anotar(cliente, operador, "ficha errada", entidade=CNJ)["id"]
    dele = anotar(cliente, a, "ficha errada", entidade=CNJ)
    assert dele["id"] != do_operador and dele.keys() == {"id", "estado"}
    assert cliente.http.get(f"{SINAIS}/{do_operador}", headers=headers(a)).status_code == 404
    detalhe = cliente.http.get(f"{SINAIS}/{dele['id']}", headers=headers(a)).json()
    assert detalhe.keys() == {"id", "estado", "historico"}
    # Agente sem operar vê só o andamento do que anotou.
    le = agente(cliente, "leitor", "ler")
    assert cliente.http.get(f"{SINAIS}/{do_operador}", headers=headers(le)).status_code == 404
    inteiro = cliente.http.get(f"{SINAIS}/{do_operador}", headers=headers(operador)).json()
    assert inteiro["texto"] == "ficha errada" and inteiro["entidade"] == CNJ


def test_a_lista_vem_curta_em_paginas(cliente: Cliente, operador: dict[str, Any]) -> None:
    for i in range(25):
        anotar(cliente, operador, f"problema {i} " + "detalhe " * 200, contexto={"a": "b" * 900})
    d = rpc(cliente, operador, "tools/call", name="listar_sinais", arguments={}).json()["result"][
        "content"
    ][0]["text"]
    assert len(d) < 10_000 and "contexto" not in d
    vistos: list[int] = []
    antes: int | None = None
    while True:
        params = {"limite": 10, "curto": "true"} | ({"depois_de": antes} if antes else {})
        pagina = cliente.get(SINAIS, params=params).json()
        assert pagina["total"] == 25
        vistos += [s["id"] for s in pagina["sinais"]]
        antes = pagina["proximo"]
        if antes is None:
            break
    assert len(vistos) == len(set(vistos)) == 25 and vistos == sorted(vistos, reverse=True)
    so = cliente.get(SINAIS, params={"categoria": "situacao_incomum"}).json()
    assert so == {"sinais": [], "total": 0, "proximo": None}


def test_agente_tambem_tem_teto_de_avisos_por_dia(
    cliente: Cliente, operador: dict[str, Any]
) -> None:
    codigos = [
        chamada(cliente, operador, SINAIS, categoria="erro", texto=f"nota {i}").status_code
        for i in range(51)
    ]
    assert codigos == [201] * 50 + [429]
    enorme = {"a": "b" * 9_000}
    r = chamada(cliente, operador, SINAIS, categoria="erro", texto="nova", contexto=enorme)
    assert r.status_code == 413


def test_reportar_pelo_mcp(cliente: Cliente, operador: dict[str, Any]) -> None:
    args = {"texto": "comarca impossível", "categoria": "situacao_incomum", "numero": CNJ}
    assert "Registrado" in chamar(cliente, operador, "reportar_problema", **args)
    assert "mais uma vez" in chamar(cliente, operador, "reportar_problema", **args)
    outro = chamar(cliente, operador, "reportar_problema", **{**args, "texto": "sem partes"})
    assert "já tem em aberto" in outro and "comarca impossível" in outro
    assert "comarca impossível" in chamar(cliente, operador, "listar_sinais", numero=CNJ)


# --- O link para quem desenvolve --------------------------------------------------------------


def _link(c: Cliente) -> str:
    return "https://testserver" + str(c.post("/v1/amostras/links", json={}).json()["caminho"])


def _ler(c: Cliente, link: str, limite: int = 20) -> str:
    def repassar(r: httpx.Request) -> httpx.Response:
        x = c.http.get(
            r.url.raw_path.decode(), headers={"Authorization": r.headers["authorization"]}
        )
        return httpx.Response(x.status_code, content=x.content)

    http = httpx.Client(transport=httpx.MockTransport(repassar))
    return desenvolvimento.problemas(link, limite, http)


def test_o_link_do_dia_mostra_os_problemas(
    cliente: Cliente, operador: dict[str, Any], tmp_path: Path
) -> None:
    link = _link(cliente)
    assert _ler(cliente, link) == "Nenhum problema em aberto."
    n = anotar(cliente, operador, "partes trocadas", entidade=CNJ, contexto={"campo": "partes"})
    anotar(cliente, operador, "partes trocadas", entidade=CNJ)
    cliente.post(
        f"{SINAIS}/{n['id']}/andamentos", json={"fase": "investigando", "nota": "é do PJe"}
    )
    for i in range(3):
        anotar(cliente, operador, f"outro {i}")
    texto = _ler(cliente, link)
    assert "4 problema(s)" in texto and "agente:operador" in texto and "visto 2 vezes" in texto
    assert f"Processo: {CNJ}" in texto and '"campo": "partes"' in texto and "é do PJe" in texto
    assert "Há mais 2" in _ler(cliente, link, 2)

    # A chave só lê, e só isto; sem ela, só o curador.
    rota = "/v1/amostras/problemas"
    chave = {"Authorization": "Bearer " + link.partition("#")[2]}
    assert cliente.http.get(rota, headers=chave).status_code == 200
    assert cliente.http.get(SINAIS, headers=chave).status_code == 401
    assert cliente.http.get(rota, headers=headers(operador)).status_code == 403
    assert cliente.get(rota, "ia").status_code == 403
    assert cliente.http.get(rota).status_code == 401
    for x in cliente.get("/v1/amostras/links").json()["links"]:
        cliente.post(f"/v1/amostras/links/{x['id']}/revogar")
    with pytest.raises(desenvolvimento.ErroAmostras):
        _ler(cliente, link)


def test_o_pacote_traz_primeiro_o_processo_com_problema(
    cliente: Cliente, operador: dict[str, Any], tmp_path: Path
) -> None:
    """Muitos processos do mesmo formato: sem o aviso, este ficaria de fora."""
    todos = [_cnj(i) for i in range(1, 9)]
    for n in todos:
        cliente.enviar(f"tjrn-pje-1g:{n}:capa", HTML.replace(CNJ, n))
    cliente.processar()
    com_problema = todos[0]
    for i, vai in enumerate((False, True)):
        r = cliente.post("/v1/amostras/links", json={})
        chave = {"Authorization": "Bearer " + r.json()["caminho"].partition("#")[2]}
        rota = "/v1/amostras/pacote?por_formato=1"
        pacote = cliente.http.get(rota, headers=chave)
        assert pacote.status_code == 200, pacote.text
        arquivo = tmp_path / f"{i}.zip"
        arquivo.write_bytes(pacote.content)
        with zipfile.ZipFile(arquivo) as z:
            [banco] = [n for n in z.namelist() if n.endswith(".db")]
            z.extract(banco, tmp_path / str(i))
        with sqlite3.connect(tmp_path / str(i) / banco) as conn:
            achou = conn.execute(
                "SELECT count(*) FROM entidades WHERE entidade = ?", (com_problema,)
            ).fetchone()[0]
        assert bool(achou) is vai
        anotar(cliente, operador, "sem partes", entidade=com_problema)
