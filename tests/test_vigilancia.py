"""O pedido de vigilância: o que entregar, onde pesquisar, a parada por token, o teto e o que chegou
(D-347 a D-349)."""

from __future__ import annotations

import sqlite3
import time
from typing import Any

import pytest

from datalake.api import captura
from datalake.api.vigiar import MudancaIn
from datalake.cotas import em_palavras
from datalake.pausas import token_vencido

from .conftest import Cliente, cabecalho, fixture_texto
from .test_agentes_ia import agente, chamada
from .test_autonomia import _cnj
from .test_captura import SCRIPT, Mundo, mundo  # noqa: F401
from .test_coletores import _salvar, sem_env  # noqa: F401
from .test_consumo_cliente import emitir, visao
from .test_dados_certos import _com_documentos, _doc
from .test_esteira import CNJ, HTML
from .test_mcp import _ferramenta
from .test_oficina import _pedir
from .test_vigias import CNPJ, A, B, _achar, _pendentes, _vigiar

CERTIDAO = "Certidão do TJRN"
LUGAR = "certidao_do_tjrn"


def _mudar(c: Cliente, codigo: int, papel: str = "ia", **corpo: Any) -> Any:
    return c.http.patch(f"/v1/vigias/{codigo}", headers=cabecalho(papel), json=corpo)


def _chegou(c: Cliente, papel: str = "ia", **filtro: Any) -> dict[str, Any]:
    r = c.http.get("/v1/chegadas", headers=cabecalho(papel), params=filtro)
    assert r.status_code == 200, r.text
    d: dict[str, Any] = r.json()
    return d


def _pedidos(c: Cliente, codigo: int) -> set[tuple[str, str]]:
    itens = c.get(f"/v1/pedidos?lote=vigia-{codigo}&limite=100", "ia").json()["pedidos"]
    return {(p["entidade"], p["peca"]) for p in itens}


def _de_cliente(c: Cliente, nome: str) -> dict[str, str]:
    acesso = emitir(c, nome, pedidos="direto")
    visao(c, nome, f"cliente_{nome}")
    return {"Authorization": f"Bearer {acesso['token']}"}


def _vigia(c: Cliente, codigo: int) -> dict[str, Any]:
    return next(v for v in c.get("/v1/vigias", "ia").json()["itens"] if v["id"] == codigo)


# --- O que entregar ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entrega", "pecas"),
    [
        (None, set()),
        ("chegada", set()),
        ("andamentos", {"capa", "movimentos"}),
        ("inicial", {"capa", "movimentos", "peticao_inicial"}),
    ],
)
def test_a_vigia_pede_o_que_promete(cliente: Cliente, entrega: str | None, pecas: set[str]) -> None:
    v = _vigiar(cliente, entrega=entrega).json()
    assert v["entrega"] == (entrega or "chegada")
    r = _achar(cliente, v["id"], A)
    assert r["capturas_pedidas"] == len(pecas)
    assert _pedidos(cliente, v["id"]) == {(A, p) for p in pecas}
    # Achar de novo não pede de novo, nem conta como novo.
    assert _achar(cliente, v["id"], A) == r | {"novos": [], "capturas_pedidas": 0}


def test_o_que_a_base_ja_tem_nao_e_pedido(cliente: Cliente) -> None:
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()  # a capa e os andamentos de hoje
    v = _vigiar(cliente, entrega="inicial").json()
    _achar(cliente, v["id"], CNJ)
    pedidas = _pedidos(cliente, v["id"])
    assert (CNJ, "peticao_inicial") in pedidas and (CNJ, "capa") not in pedidas


def test_processo_retirado_nao_e_pedido(cliente: Cliente) -> None:
    v = _vigiar(cliente, entrega="andamentos").json()
    _achar(cliente, v["id"], A)
    r = cliente.http.post(
        f"/v1/entidades/{A}/retirar",
        headers=cabecalho("curador"),
        json={"motivo": "pedido do titular", "aplicar": True},
    )
    assert r.status_code == 200, r.text
    corpo = {"coletor": "djen", "numeros": [A]}
    assert cliente.post(f"/v1/vigias/{v['id']}/achados", "robo", json=corpo).status_code == 200


def test_cliente_que_pede_mais_espera_a_equipe(cliente: Cliente) -> None:
    h = _de_cliente(cliente, "a")
    corpo = {"alvo": "RN 1234", "etiqueta": "cliente_a"}
    v = cliente.http.put("/v1/vigias", headers=h, json=corpo).json()
    assert v["estado"] == "ativa" and "fontes" not in v and "vencidas" not in v
    mais = corpo | {"entrega": "inicial"}
    v = cliente.http.put("/v1/vigias", headers=h, json=mais).json()
    assert v["estado"] == "em_analise" and "captura" in str(v)
    # Aprovada, fica; pedir de novo o mesmo, ou menos, não volta para a fila.
    r = cliente.post(f"/v1/vigias/{v['id']}/decidir", "curador", json={"acao": "aprovar"})
    assert r.status_code == 200, r.text
    assert cliente.http.put("/v1/vigias", headers=h, json=mais).json()["estado"] == "ativa"
    menos = corpo | {"entrega": "chegada"}
    assert cliente.http.put("/v1/vigias", headers=h, json=menos).json()["estado"] == "ativa"
    com_lugar = corpo | {"fontes": ["djen"]}
    assert cliente.http.put("/v1/vigias", headers=h, json=com_lugar).status_code == 403
    assert _mudar(cliente, v["id"], "leitor_a", pausar=True).status_code == 403


# --- Onde pesquisar ---------------------------------------------------------------------------


def test_lugar_sem_coletor_e_busca_a_mao(cliente: Cliente) -> None:
    v = _vigiar(cliente, CNPJ, fontes=[CERTIDAO]).json()
    assert v["a_mao"] == [LUGAR] and v["vencidas"] == [LUGAR] and "aviso" not in v
    d = _pendentes(cliente)
    assert not d["buscas"] and not d["buscas_sem_coletor"]
    [b] = d["buscas_a_mao"]
    assert (b["id"], b["onde"], b["valor"]) == (v["id"], LUGAR, CNPJ)
    _achar(cliente, v["id"], A, B, coletor=LUGAR)
    assert not _pendentes(cliente)["buscas_a_mao"]
    [i, _] = _chegou(cliente)["itens"]
    assert i["procurado"] == f"CNPJ {CNPJ}" and i["onde"] == LUGAR


def test_so_nas_fontes_escolhidas(cliente: Cliente) -> None:
    _salvar(cliente, "curador", buscas={"oab": "uv run empresa_x.py --oab {valor}"})
    todas = _vigiar(cliente).json()
    assert set(todas["coletores"]) == {"djen", "empresa_x"}
    v = _vigiar(cliente, fontes=["empresa_x", CERTIDAO]).json()
    assert v["id"] == todas["id"] and v["coletores"] == ["empresa_x"] and v["a_mao"] == [LUGAR]
    d = _pendentes(cliente)
    assert [b["coletor"]["nome"] for b in d["buscas"]] == ["empresa_x"]
    # Não dizer mantém; lista vazia volta a todas.
    assert _vigiar(cliente, dias=3).json()["fontes"] == ["empresa_x", LUGAR]
    assert _mudar(cliente, v["id"], fontes=[]).json()["coletores"] == todas["coletores"]
    assert _vigiar(cliente, fontes=["!!!"]).status_code == 422


# --- Pausar, voltar, errar --------------------------------------------------------------------


def test_pausar_e_voltar_sem_perder_as_buscas(cliente: Cliente) -> None:
    codigo = _vigiar(cliente).json()["id"]
    _achar(cliente, codigo, A)
    v = _mudar(cliente, codigo, pausar=True, dias=1).json()
    assert v["estado"] == "pausada" and v["vencidas"] == [] and v["dias"] == 1
    assert _pendentes(cliente)["buscas"] == []
    v = _mudar(cliente, codigo, pausar=False, entrega="andamentos").json()
    assert v["estado"] == "ativa" and v["entrega"] == "andamentos"
    assert v["buscas"]["djen"]["achados"] == 1
    assert _mudar(cliente, 999, pausar=True).status_code == 404
    assert _mudar(cliente, codigo, outra=1).status_code == 422
    assert set(MudancaIn.model_fields) == {
        "pausar",
        "entrega",
        "fontes",
        "dias",
        "ate",
        "empresa",
    }


def test_a_busca_que_falhou_continua_por_fazer(cliente: Cliente) -> None:
    codigo = _vigiar(cliente).json()["id"]
    for n in range(12):
        corpo = {"coletor": "djen", "erro": f"HTTP 500 na página {n}"}
        r = cliente.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
        assert r.status_code == 200, r.text
    b = _vigia(cliente, codigo)["buscas"]["djen"]
    assert b["erro"].endswith("11") and "em" not in b and len(b["historico"]) == 10
    assert len(_pendentes(cliente)["buscas"]) == 1
    _achar(cliente, codigo, A)
    b = _vigia(cliente, codigo)["buscas"]["djen"]
    assert "erro" not in b and b["novos"] == 1 and b["historico"][1]["erro"]
    assert _pendentes(cliente)["buscas"] == []


@pytest.mark.parametrize(
    ("erro", "vencido"),
    [
        ("HTTP Error 401: Unauthorized", True),
        ("o token expirou", True),
        ("Client error '401 ' for url", True),
        ("Token inválido", True),
        ("HTTP Error 403: Forbidden", False),
        ("0800401-11.2024.8.20.0401: não achei", False),
        ('File "x.py", line 401, in main', False),
        ("HTTP 500", False),
    ],
)
def test_so_o_401_diz_que_o_token_venceu(erro: str, vencido: bool) -> None:
    assert token_vencido(erro) is vencido
    assert bool(captura.VENCIDO.search(erro)) is vencido  # o programa local lê igual


# --- A fonte parada e o teto ------------------------------------------------------------------


def _avisar(c: Cliente, papel: str = "robo", **corpo: Any) -> Any:
    return c.http.post("/v1/coletores/djen/consultas", headers=cabecalho(papel), json=corpo)


def test_token_vencido_para_a_fonte_ate_alguem_renovar(cliente: Cliente) -> None:
    codigo = _vigiar(cliente).json()["id"]
    corpo = {"coletor": "djen", "erro": "HTTP 401"}
    cliente.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    c = cliente.get("/v1/coletores/djen", "ia").json()
    assert c["parada"]["motivo"] == "login_vencido" and "renove" in (em_palavras(c) or "")
    [b] = _pendentes(cliente)["buscas"]  # continua na lista, com o motivo
    assert b["coletor"]["parada"]["motivo"] == "login_vencido"
    assert "parada" not in _avisar(cliente, resultado="ok").json()
    assert "parada" not in _pendentes(cliente)["buscas"][0]["coletor"]
    r = _avisar(cliente, resultado="fora_do_ar", motivo="timeout").json()
    assert r["parada"]["ate"] > time.time() and "tentar de novo" in (em_palavras(r) or "")
    assert _avisar(cliente, papel="leitor_a").status_code == 403


def test_teto_do_dia_vale_para_todas_as_maquinas(cliente: Cliente, settings: Any) -> None:
    rota = "/v1/coletores/djen/cota"
    cota = {"por_minuto": 30, "por_dia": 5}
    assert cliente.http.put(rota, headers=cabecalho("ia"), json=cota).status_code == 403
    r = cliente.http.put(rota, headers=cabecalho("curador"), json=cota)
    assert r.json()["cota"] == cota | {"feitas": 0, "restam": 5}
    assert _avisar(cliente, quantas=4).json()["liberadas"] == 4
    assert _avisar(cliente, quantas=2).json()["liberadas"] == 0  # não cabem: nada é contado
    d = _avisar(cliente, quantas=1).json()
    assert d["liberadas"] == 1 and d["cota"]["restam"] == 0
    assert "teto" in (em_palavras(d) or "")
    # Mudar o teto não zera o dia; o dia seguinte zera.
    maior = {"por_dia": 6}
    r = cliente.http.put(rota, headers=cabecalho("curador"), json=maior)
    assert r.json()["cota"]["restam"] == 1
    with sqlite3.connect(settings.database_url.split("///")[1]) as conn:
        conn.execute("UPDATE cotas SET dia = '2020-01-01'")
    assert _avisar(cliente, quantas=6).json()["liberadas"] == 6
    nada = cliente.http.post(
        "/v1/coletores/nao_existe/consultas", headers=cabecalho("robo"), json={"quantas": 1}
    )
    assert nada.status_code == 404
    assert em_palavras({}) is None


# --- O programa local -------------------------------------------------------------------------

VENCIDO = SCRIPT.replace(
    "falhou = False\n",
    "falhou = False\n"
    'if os.path.exists(os.environ["DIARIO"] + ".erro"):\n'
    '    print(open(os.environ["DIARIO"] + ".erro").read(), file=sys.stderr); sys.exit(1)\n',
    1,
)


def _fonte_com_erro(m: Mundo, erro: str | None) -> None:
    arquivo = m.pasta / "diario.txt.erro"
    arquivo.unlink(missing_ok=True)
    if erro:
        arquivo.write_text(erro)


def _so_um_por_vez(m: Mundo, **extra: Any) -> list[str]:
    r = _salvar(
        m.cliente,
        "curador",
        codigo=VENCIDO,
        pecas=["publicacoes"],
        comando="uv run empresa_x.py {numero}",
        buscas={"oab": "uv run empresa_x.py --oab {valor}"},
        **extra,
    )
    assert r.status_code == 200, r.text
    certos = [_cnj(i) for i in range(1, 9)]
    _pedir(m.cliente, *((n, "publicacoes") for n in certos))
    return certos


def _coletor(m: Mundo) -> dict[str, Any]:
    d: dict[str, Any] = m.cliente.get("/v1/coletores/empresa_x", "ia").json()
    return d


def _rodar(m: Mundo) -> int:
    return m.rodar("--por-minuto", "0", "--paralelo", "1")


def test_token_vencido_para_na_primeira_e_volta_sem_perder(mundo: Mundo) -> None:  # noqa: F811
    todos = _so_um_por_vez(mundo)
    _fonte_com_erro(mundo, "HTTP Error 401: Unauthorized")
    assert _rodar(mundo) == 1
    assert len(mundo.rodou) == 1 and mundo.abertos() == len(todos)
    assert _coletor(mundo)["parada"]["motivo"] == "login_vencido"
    # Rodar de novo sem renovar gasta uma consulta só, de teste.
    assert _rodar(mundo) == 1
    assert len(mundo.rodou) == 2
    _fonte_com_erro(mundo, None)
    assert _rodar(mundo) == 0
    assert sorted(mundo.rodou[2:]) == todos  # cada um, uma vez
    assert mundo.abertos() == 0 and "parada" not in _coletor(mundo)


@pytest.mark.parametrize(
    ("acesso", "erro", "motivo"),
    [
        ("privada", "HTTP Error 403: Forbidden", "login_vencido"),
        ("publica", "HTTP Error 403: Forbidden", "fora_do_ar"),
        ("privada", "HTTP Error 429: Too Many Requests", "fora_do_ar"),
        ("publica", "connection timed out", "fora_do_ar"),
    ],
)
def test_so_a_terceira_seguida_para_a_fonte(
    mundo: Mundo,  # noqa: F811
    acesso: str,
    erro: str,
    motivo: str,
) -> None:
    _so_um_por_vez(mundo, acesso=acesso)
    _fonte_com_erro(mundo, erro)
    assert _rodar(mundo) == 1
    assert len(mundo.rodou) == 3 and _coletor(mundo)["parada"]["motivo"] == motivo
    if motivo == "fora_do_ar":  # espera a hora de tentar: nem uma consulta
        _rodar(mundo)
        assert len(mundo.rodou) == 3


def test_erro_comum_nao_para_a_fonte(mundo: Mundo) -> None:  # noqa: F811
    todos = _so_um_por_vez(mundo)
    _fonte_com_erro(mundo, "KeyError: 'capa'")
    assert _rodar(mundo) == 1
    assert len(mundo.rodou) == len(todos) and "parada" not in _coletor(mundo)


def test_o_teto_do_dia_segura_o_programa(mundo: Mundo) -> None:  # noqa: F811
    todos = _so_um_por_vez(mundo)
    rota = "/v1/coletores/empresa_x/cota"
    mundo.cliente.http.put(rota, headers=cabecalho("curador"), json={"por_dia": 3})
    assert _rodar(mundo) == 1
    assert len(mundo.rodou) == 3 and mundo.abertos() == len(todos) - 3
    _rodar(mundo)
    assert len(mundo.rodou) == 3
    mundo.cliente.http.put(rota, headers=cabecalho("curador"), json={})
    assert _rodar(mundo) == 0
    assert sorted(mundo.rodou) == todos


def test_a_busca_da_vigia_que_falha_fica_escrita(mundo: Mundo) -> None:  # noqa: F811
    _so_um_por_vez(mundo)
    codigo = _vigiar(mundo.cliente).json()["id"]
    _fonte_com_erro(mundo, "erro em https://fonte.exemplo/busca?token=segredo sem resposta")
    _rodar(mundo)
    b = _vigia(mundo.cliente, codigo)["buscas"]["empresa_x"]
    assert "https://fonte.exemplo/busca" in b["erro"] and "segredo" not in str(b)


# --- O que chegou -----------------------------------------------------------------------------


def test_o_que_chegou_em_que_etapa_esta(cliente: Cliente) -> None:
    v = _vigiar(cliente, "Fulana de Tal", entrega="inicial").json()
    _achar(cliente, v["id"], A, B, CNJ)
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    d = _chegou(cliente)
    por = {i["numero"]: i for i in d["itens"]}
    assert d["total"] == 3 and not d["cortado"]
    assert por[A]["etapa"] == "captura_pedida" and por[A]["inicial"] == "pedida"
    assert por[A]["procurado"] == "nome Fulana de Tal" and por[A]["onde"] == "djen"
    assert por[CNJ]["classe"] and por[CNJ]["etapa"] == "captura_pedida"  # faltam os andamentos
    autos = fixture_texto("pje_autos_html/caso_pagina_unica.html")
    cliente.enviar(f"pje:{CNJ}:captura", autos)
    cliente.processar()
    d = _chegou(cliente)
    por = {i["numero"]: i for i in d["itens"]}
    assert por[CNJ]["etapa"] == "completa"
    assert d["etapas"] == {"captura_pedida": 2, "completa": 1}
    assert _chegou(cliente, limite=1)["cortado"]
    assert _chegou(cliente, etiqueta="carteira_teste")["total"] == 3
    assert _chegou(cliente, etiqueta="projeto_outro")["total"] == 0
    assert _chegou(cliente, desde_data=time.strftime("%Y-%m-%d"))["total"] in (0, 3)


def test_o_que_chegou_diz_o_que_falhou(cliente: Cliente, settings: Any) -> None:
    v = _vigiar(cliente, entrega="andamentos").json()
    _achar(cliente, v["id"], A)
    assert _chegou(cliente)["itens"][0]["inicial"] == "sem_pedido"
    with sqlite3.connect(settings.database_url.split("///")[1]) as conn:
        conn.execute("UPDATE pedidos SET estado = 'falhou', motivo = 'layout novo'")
    [i] = _chegou(cliente)["itens"]
    assert i["etapa"] == "captura_falhou" and i["conferir"] == ["captura: layout novo"]


def test_cada_cliente_ve_so_as_suas_chegadas(cliente: Cliente) -> None:
    visao(cliente, "a", "cliente_a")
    v = _vigiar(cliente, "Fulana de Tal", etiqueta="cliente_b").json()
    _achar(cliente, v["id"], A)
    assert _chegou(cliente, "leitor_a")["total"] == 0
    # O mesmo processo passa a ser também do cliente_a: sem dizer por quem a equipe procurava.
    corpo = {"entidades": [A], "etiquetas": ["cliente_a"], "avisar_clientes": False}
    assert cliente.post("/v1/etiquetas", "ia", json=corpo).is_success
    _vigiar(cliente, "RN 777", etiqueta="cliente_a")
    [i] = _chegou(cliente, "leitor_a")["itens"]
    assert i["etiqueta"] == "cliente_a" and i["procurado"] is None and i["onde"] is None
    assert _chegou(cliente, etiqueta="cliente_a")["itens"][0]["procurado"] == "nome Fulana de Tal"
    r = cliente.http.get(
        "/v1/chegadas", headers=cabecalho("leitor_a"), params={"etiqueta": "cliente_b"}
    )
    assert r.status_code == 422 and "da sua carteira" in r.text


def test_agente_de_captura_cuida_da_vigilancia(cliente: Cliente) -> None:
    v = _vigiar(cliente).json()
    a = agente(cliente)
    h = {"Authorization": f"Bearer {a['token']}"}
    assert cliente.http.get("/v1/vigias", headers=h).status_code == 200
    corpo = {"coletor": "djen", "numeros": [A]}
    r = chamada(cliente, a, f"/v1/vigias/{v['id']}/achados", **corpo)
    assert r.status_code == 200, r.text
    cliente.processar()
    assert cliente.http.get("/v1/chegadas", headers=h).json()["total"] == 1
    assert chamada(cliente, a, "/v1/coletores/djen/consultas", quantas=1).status_code == 200
    r = cliente.http.patch(f"/v1/vigias/{v['id']}", headers=h, json={"pausar": True})
    assert r.status_code == 403  # quem muda o pedido é a equipe


# --- Pelo MCP ---------------------------------------------------------------------------------


def test_a_rotina_da_ia_pelo_mcp(cliente: Cliente) -> None:
    """O dia de uma IA: cria o pedido, vê o que fazer, conta o que achou e o que chegou."""
    alvo = {"alvo": CNPJ, "etiqueta": "carteira_teste"}
    texto = _ferramenta(cliente, "ia", "vigiar", **alvo, entrega="andamentos", onde=[CERTIDAO])
    assert "com os andamentos" in texto and f"por fazer: {LUGAR}" in texto and "Aviso" not in texto
    fazer = _ferramenta(cliente, "ia", "capturas_pendentes")
    assert f"À mão: vigia 1, CNPJ {CNPJ} em {LUGAR}" in fazer and "registrar_busca(vigia=1" in fazer
    conta = {"vigia": 1, "onde": LUGAR}
    falhou = _ferramenta(cliente, "ia", "registrar_busca", **conta, erro_da_busca="site fora do ar")
    assert "continua por fazer" in falhou
    assert "FALHOU" in _ferramenta(cliente, "ia", "vigiar")
    feito = _ferramenta(cliente, "ia", "registrar_busca", **conta, numeros=[A, "123"])
    assert "1 processo(s), 1 novo(s)" in feito and "2 captura(s)" in feito and "123" in feito
    cliente.processar()
    assert "À mão" not in _ferramenta(cliente, "ia", "capturas_pendentes")
    chegou = _ferramenta(cliente, "ia", "o_que_mudou", chegaram=True)
    assert f"{A} (carteira_teste), por CNPJ {CNPJ} em {LUGAR}: captura pedida" in chegou
    assert "PAUSADA" in _ferramenta(cliente, "ia", "vigiar", pausar=1)
    assert "PAUSADA" not in _ferramenta(cliente, "ia", "vigiar", voltar=1)
    # Não achou nada também é resposta.
    assert "0 processo(s)" in _ferramenta(cliente, "ia", "registrar_busca", **conta)


def test_a_ia_nao_insiste_na_fonte_parada(cliente: Cliente) -> None:
    _vigiar(cliente)
    _pedir(cliente, (CNJ, "publicacoes"), (A, "publicacoes"))
    antes = _ferramenta(cliente, "ia", "capturas_pendentes")
    assert "NÃO INSISTA" not in antes and "--oab" in antes
    _avisar(cliente, resultado="login_vencido", motivo="HTTP 401")
    texto = _ferramenta(cliente, "ia", "capturas_pendentes")
    assert texto.startswith("NÃO INSISTA: djen: o token venceu") and "de teste" in texto
    assert "--oab" not in texto and texto.count("```bash") == 1
    hoje = {i["tipo"]: i for i in cliente.get("/v1/curadoria/hoje", "ia").json()["itens"]}
    assert "Login vencido em djen" in hoje["login_vencido"]["titulo"]
    # Quem renovou pode dizer à mão que voltou.
    _ferramenta(cliente, "ia", "devolver_tarefa", reabrir=["pausa:coletor:djen"])
    assert _ferramenta(cliente, "ia", "capturas_pendentes") == antes


def test_a_busca_que_falhou_aparece_em_hoje(cliente: Cliente) -> None:
    codigo = _vigiar(cliente).json()["id"]
    corpo = {"coletor": "djen", "erro": "HTTP 500"}
    cliente.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    hoje = {i["tipo"]: i for i in cliente.get("/v1/curadoria/hoje", "ia").json()["itens"]}
    assert hoje["vigias_com_erro"]["total"] == 1
    _achar(cliente, codigo)
    hoje = {i["tipo"]: i for i in cliente.get("/v1/curadoria/hoje", "ia").json()["itens"]}
    assert "vigias_com_erro" not in hoje


# --- Direto à petição inicial -------------------------------------------------------------------


def test_o_comando_leva_o_id_da_inicial_quando_a_ficha_sabe(cliente: Cliente) -> None:
    direto = "uv run djen.py {numero} --pecas {pecas} --documento {documento}"
    pecas = ["capa", "peticao_inicial"]
    assert _salvar(cliente, "curador", nome="djen", comando=direto, pecas=pecas).is_success
    _com_documentos(cliente, CNJ, _doc("Petição inicial"))
    codigo = cliente.get(f"/v1/entidades/{CNJ}").json()["inicial"]["escolhido"]["id"]
    _pedir(cliente, (CNJ, "peticao_inicial"), (A, "peticao_inicial"))

    def linhas() -> list[str]:
        [grupo] = cliente.get("/v1/pedidos/a-capturar", "robo").json()["grupos"]
        return sorted(grupo["comandos"])

    sem_id = f"uv run djen.py {A} --pecas peticao_inicial"
    assert linhas() == sorted(
        [sem_id, f"uv run djen.py {CNJ} --pecas peticao_inicial --documento {codigo}"]
    )
    # Pediu mais do que a inicial: a consulta é do processo inteiro.
    _pedir(cliente, (CNJ, "capa"))
    assert linhas() == sorted([sem_id, f"uv run djen.py {CNJ} --pecas peticao_inicial,capa"])


def test_documento_e_de_um_processo_por_vez(cliente: Cliente) -> None:
    errado = "uv run x.py {numeros} --documento {documento}"
    r = _salvar(cliente, "curador", comando=errado)
    assert r.status_code == 422 and "{numero}" in r.text
