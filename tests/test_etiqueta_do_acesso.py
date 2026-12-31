"""A etiqueta que cada acesso põe no que manda ou pede (D-234)."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import Cliente, cabecalho
from .test_agentes_ia import agente
from .test_autonomia import _cnj
from .test_consumo_cliente import abertos, emitir, headers, visao
from .test_contribuir import em_segredo, item, mandar, software
from .test_esteira import CNJ, HTML

PJE = "tjrn-pje-1g"


def marcas(cli: Cliente, numero: str = CNJ) -> list[str]:
    r = cli.get(f"/v1/entidades/{numero}?formato=simples")
    assert r.status_code == 200, r.text
    lidas: list[str] = r.json()["etiquetas"]
    return lidas


def pagina(numero: str) -> str:
    return HTML.replace(CNJ, numero)


# --- Software do cliente ------------------------------------------------------------------------


def test_visao_geral_marca_o_que_manda(cliente: Cliente) -> None:
    a = software(cliente, "parceiro", acesso="geral", etiqueta_automatica="Parceiro_Norte")
    assert a["etiqueta_automatica"] == "parceiro_norte" and a["abre_para"] == []
    mandar(cliente, a, item())
    assert marcas(cliente) == ["parceiro_norte"]


def test_soma_a_etiqueta_da_carteira_e_o_cliente_nao_ve_a_interna(cliente: Cliente) -> None:
    a = software(cliente, "erp", etiqueta_automatica="projeto_x")
    mandar(cliente, a, item())
    assert marcas(cliente) == ["cliente_erp", "projeto_x"]
    vista = cliente.http.get(f"/v1/entidades/{CNJ}?formato=simples", headers=headers(a)).json()
    assert "projeto_x" not in str(vista)
    eu = cliente.http.get("/v1/quem-sou", headers=headers(a)).json()
    assert "projeto_x" not in str(eu)


def test_dois_softwares_do_mesmo_cliente_tem_etiquetas_proprias(cliente: Cliente) -> None:
    a = software(cliente, "erp", etiqueta_automatica="erp_matriz")
    b = software(cliente, "erp", etiqueta_automatica="erp_filial")
    um, dois = _cnj(1), _cnj(2)
    mandar(cliente, a, item(pagina(um), numero=um))
    mandar(cliente, b, item(pagina(dois), numero=dois))
    assert marcas(cliente, um) == ["cliente_erp", "erp_matriz"]
    assert marcas(cliente, dois) == ["cliente_erp", "erp_filial"]


def test_etiqueta_do_acesso_escolhe_a_carteira_quando_ha_mais_de_uma(cliente: Cliente) -> None:
    a = software(cliente, "erp", etiqueta_automatica="erp_filial")
    visao(cliente, "erp", "erp_filial")
    mandar(cliente, a, item())  # sem dizer a etiqueta, que seria dúvida
    assert marcas(cliente) == ["erp_filial"]


def test_mesma_ficha_para_dois_parceiros_com_as_duas_etiquetas(cliente: Cliente) -> None:
    a = software(cliente, "norte", etiqueta_automatica="parceiro_norte")
    b = software(cliente, "sul", etiqueta_automatica="parceiro_sul")
    mandar(cliente, a, item())
    rota = f"/v1/entidades/{CNJ}"
    assert cliente.http.get(rota, headers=headers(b)).status_code == 404
    mandar(cliente, b, item())
    assert cliente.http.get(rota, headers=headers(b)).status_code == 200
    assert marcas(cliente) == ["cliente_norte", "cliente_sul", "parceiro_norte", "parceiro_sul"]


def test_segredo_nao_recebe_etiqueta(cliente: Cliente) -> None:
    em_segredo(cliente)
    a = software(cliente, "parceiro", acesso="geral", etiqueta_automatica="parceiro_x")
    mandar(cliente, a, item())
    assert marcas(cliente) == []


def test_desfazer_tira_as_duas_etiquetas(cliente: Cliente) -> None:
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML, etiquetas=["da-equipe"])
    cliente.processar()
    a = software(cliente, "erp", etiqueta_automatica="projeto_x")
    novo = HTML.replace("15.000,00", "99.000,00")
    r = mandar(cliente, a, item(novo, fonte="tjrn-pje-2g"))
    assert marcas(cliente) == ["cliente_erp", "da-equipe", "projeto_x"]
    rota = f"/v1/contribuicoes/{r['contribuicao']}/desfazer"
    feito = cliente.http.post(rota, headers=headers(a), json={"aplicar": True})
    assert feito.status_code == 200 and feito.json()["restam"] == 0
    assert marcas(cliente) == ["da-equipe"]


# --- Pedido de captura --------------------------------------------------------------------------


@pytest.mark.parametrize("modo", ["direto", "revisar"])
def test_o_que_o_acesso_pede_tambem_ganha_a_etiqueta(cliente: Cliente, modo: str) -> None:
    a = emitir(cliente, "erp", pedidos=modo, etiqueta_automatica="projeto_x")
    r = cliente.http.post("/v1/solicitacoes", headers=headers(a), json={"numero": CNJ})
    assert r.status_code == 202, r.text
    if modo == "revisar":
        rota = f"/v1/solicitacoes/{r.json()['id']}/decidir"
        corpo = {"acao": "encaminhar", "liberar": True}
        assert cliente.post(rota, "curador", json=corpo).status_code == 200
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    assert marcas(cliente) == ["cliente_erp", "projeto_x"]


# --- Agente da equipe ---------------------------------------------------------------------------


def test_agente_marca_captura_lote_planilha_e_classificado(cliente: Cliente) -> None:
    a = agente(cliente, "robo", "enviar", etiqueta_automatica="projeto_x")
    um, lote, planilha, pronto = (_cnj(i) for i in range(1, 5))
    h = headers(a)
    corpo = {"chave": f"{PJE}:{um}:capa", "conteudo": pagina(um), "etiquetas": "minha"}
    assert cliente.http.post("/v1/brutos", headers=h, json=corpo).status_code == 202
    corpo = {"itens": [{"chave": f"{PJE}:{lote}:capa", "conteudo": pagina(lote)}]}
    assert cliente.http.post("/v1/brutos:lote", headers=h, json=corpo).status_code == 200
    linhas = [{"numero": planilha, "cliente": "x"}]
    for _ in range(2):  # a repetida, que não grava captura, também fica marcada
        r = cliente.http.post(
            "/v1/relacoes", headers=h, json={"dados": linhas, "fonte": "certidão"}
        )
        assert r.status_code == 200, r.text
    dados = {"numero": pronto, "classe": "Monitória"}
    corpo = {"itens": [{"chave": f"planilha-x:{pronto}:capa", "dados": dados}]}
    assert cliente.http.post("/v1/classificados:lote", headers=h, json=corpo).status_code == 200
    cliente.processar()
    assert marcas(cliente, um) == ["minha", "projeto_x"]
    assert [marcas(cliente, n) for n in (lote, planilha, pronto)] == [["projeto_x"]] * 3


def test_relacao_repetida_ganha_a_etiqueta_nova(cliente: Cliente) -> None:
    a = agente(cliente, "robo", "enviar")
    corpo = {"dados": [{"numero": CNJ}], "fonte": "certidão"}
    cliente.http.post("/v1/relacoes", headers=headers(a), json=corpo)
    cliente.processar()
    mudar(cliente, a["id"], etiqueta_automatica="depois")
    cliente.http.post("/v1/relacoes", headers=headers(a), json=corpo)
    cliente.processar()
    assert marcas(cliente) == ["depois"]


def test_curador_pode_dedicar_um_agente_a_um_cliente_e_e_avisado(cliente: Cliente) -> None:
    c = emitir(cliente, "acme")
    a = agente(cliente, "robo", "enviar", etiqueta_automatica="cliente_acme")
    assert a["abre_para"] == ["acme"]
    corpo = {"chave": f"{PJE}:{CNJ}:capa", "conteudo": HTML}
    assert cliente.http.post("/v1/brutos", headers=headers(a), json=corpo).status_code == 202
    cliente.processar()
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(c)).status_code == 200
    # O agente continua sem poder pôr etiqueta de cliente por conta própria (D-215).
    corpo2 = {"dados": [{"numero": _cnj(3)}], "fonte": "x1", "etiquetas": "cliente_acme"}
    r = cliente.http.post("/v1/relacoes", headers=headers(a), json=corpo2)
    assert r.status_code == 403


# --- Mudar e recusar ----------------------------------------------------------------------------


def mudar(cli: Cliente, codigo: int, **corpo: Any) -> dict[str, Any]:
    r = cli.http.patch(f"/v1/compartilhamentos/{codigo}", headers=cabecalho("curador"), json=corpo)
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def test_muda_e_tira_sem_trocar_o_token(cliente: Cliente) -> None:
    a = software(cliente, "erp", acesso="geral")
    assert a["etiqueta_automatica"] is None
    assert mudar(cliente, a["id"], etiqueta_automatica="fase_1")["etiqueta_automatica"] == "fase_1"
    mandar(cliente, a, item())
    assert mudar(cliente, a["id"], etiqueta_automatica="")["etiqueta_automatica"] is None
    outro = _cnj(5)
    mandar(cliente, a, item(pagina(outro), numero=outro))
    assert marcas(cliente) == ["fase_1"] and marcas(cliente, outro) == []
    [t] = cliente.get("/v1/compartilhamentos", "curador").json()["ativos"]
    assert t["etiqueta_automatica"] is None


@pytest.mark.parametrize("ruim", ["*", "com espaço", "x" * 81])
def test_etiqueta_invalida_e_recusada(cliente: Cliente, ruim: str) -> None:
    corpo = {"cliente": "erp", "etiqueta_automatica": ruim}
    r = cliente.post("/v1/compartilhamentos", "curador", json=corpo)
    assert r.status_code == 422
    assert cliente.get("/v1/compartilhamentos", "curador").json()["ativos"] == []


def test_tirar_a_etiqueta_automatica(cliente: Cliente) -> None:
    corpo = {"cliente": "erp", "etiqueta_automatica": "fase_1"}
    t = cliente.post("/v1/compartilhamentos", "curador", json=corpo).json()
    assert t["etiqueta_automatica"] == "fase_1"
    rota = f"/v1/compartilhamentos/{t['id']}"
    h = cabecalho("curador")
    assert cliente.http.patch(rota, headers=h, json={"etiqueta_automatica": ""}).is_success
    [t] = cliente.get("/v1/compartilhamentos", "curador").json()["ativos"]
    assert t["etiqueta_automatica"] is None


# --- O que a base já tem é reaproveitado (D-236) ------------------------------------------------


def pedido(cli: Cliente, a: dict[str, Any], *pecas: str, numero: str = CNJ, **extra: Any) -> Any:
    corpo = {"numero": numero, "pecas": list(pecas), **extra}
    r = cli.http.post("/v1/solicitacoes", headers=headers(a), json=corpo)
    assert r.status_code == 202, r.text
    return r.json()


def do_robo(cli: Cliente) -> None:
    """Um robô da equipe capturou para um cliente, com a etiqueta genérica dele."""
    r = agente(cli, "robo", "enviar", etiqueta_automatica="monitoramento")
    corpo = {"chave": f"{PJE}:{CNJ}:capa", "conteudo": HTML}
    assert cli.http.post("/v1/brutos", headers=headers(r), json=corpo).status_code == 202
    cli.processar()


@pytest.mark.parametrize("modo", ["direto", "revisar"])
def test_o_que_ja_tem_sai_na_hora_com_a_etiqueta_de_cada_cliente(
    cliente: Cliente, modo: str
) -> None:
    do_robo(cliente)
    for nome in ("norte", "sul"):
        a = emitir(cliente, nome, pedidos=modo)
        r = pedido(cliente, a, "capa")
        assert r["situacao"] == "pronto" and "aviso" not in r
        ficha = cliente.http.get(f"/v1/entidades/{CNJ}?formato=simples", headers=headers(a))
        assert ficha.status_code == 200 and "monitoramento" not in ficha.text
        assert ("cliente_norte" in ficha.text) == (nome == "norte")
    assert marcas(cliente) == ["cliente_norte", "cliente_sul", "monitoramento"]
    assert abertos(cliente) == [], "nenhum robô foi ocupado"
    # Pedir de novo não conta outra vez: é uma etiqueta por cliente e processo.
    pedido(cliente, a, "capa")
    assert marcas(cliente) == ["cliente_norte", "cliente_sul", "monitoramento"]


def test_com_revisao_a_ficha_sai_e_so_a_captura_nova_espera(cliente: Cliente) -> None:
    do_robo(cliente)
    a = emitir(cliente, "norte", pedidos="revisar")
    r = pedido(cliente, a, "capa", "copia_integral")
    assert {i["peca"]: i["situacao"] for i in r["itens"]} == {
        "capa": "pronto",
        "copia_integral": "em_analise",
    }
    assert abertos(cliente) == []
    # Quem insiste em captura nova ocupa robô: a equipe decide.
    assert pedido(cliente, a, "capa", atualizar=True)["situacao"] == "em_analise"


def test_obter_numa_chamada_reaproveita_com_revisao(cliente: Cliente) -> None:
    do_robo(cliente)
    a = emitir(cliente, "norte", pedidos="revisar")
    r = cliente.http.post(
        "/v1/processos", headers=headers(a), json={"numeros": [CNJ], "pecas": ["capa"]}
    )
    [i] = r.json()["itens"]
    assert i["situacao"] == "pronto" and i["ficha"]["dados"]["valor_causa"] == 15000.0


@pytest.mark.parametrize("modo", ["direto", "revisar"])
def test_segredo_nunca_e_reaproveitado_sem_o_curador(cliente: Cliente, modo: str) -> None:
    em_segredo(cliente)
    a = emitir(cliente, "norte", pedidos=modo)
    r = pedido(cliente, a, "capa")
    assert r["situacao"] == "em_analise" and abertos(cliente) == []
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(a)).status_code == 404
    # Nada na resposta conta ao cliente o que a base sabe (D-197).
    fila = cliente.http.get("/v1/solicitacoes", headers=headers(a))
    assert "segredo" not in str(r) and "segredo" not in fila.text
    [visto] = cliente.get("/v1/solicitacoes", "ia").json()["itens"]
    assert visto["segredo"] is True and not visto["excedente"]
    corpo = {"acao": "encaminhar", "liberar": True}
    rota = f"/v1/solicitacoes/{r['id']}/decidir"
    negado = cliente.post(rota, "ia", json=corpo)
    assert negado.status_code == 403 and "só o curador" in negado.text
    assert cliente.post(rota, "curador", json=corpo).status_code == 200
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(a)).status_code == 200


def test_so_o_numero_achado_numa_busca_nao_e_ficha(cliente: Cliente) -> None:
    corpo = {"dados": [{"numero": CNJ}], "busca": "11.222.333/0001-81", "fonte": "certidão"}
    assert cliente.post("/v1/relacoes", "ia", json=corpo).status_code == 200
    cliente.processar()
    a = emitir(cliente, "norte", pedidos="revisar")
    assert pedido(cliente, a, "capa")["situacao"] == "em_analise"
    assert marcas(cliente) == []


def test_reaproveitar_respeita_o_limite_do_dia(cliente: Cliente) -> None:
    do_robo(cliente)
    cliente.servicos.settings.solicitacoes_diretas_por_dia = 1
    a = emitir(cliente, "norte", pedidos="revisar")
    assert pedido(cliente, a, "capa")["situacao"] == "pronto"
    r = pedido(cliente, a, "capa")
    assert r["situacao"] == "em_analise" and "limite" in r["aviso"]


def test_visao_geral_com_etiqueta_conta_o_que_pediu(cliente: Cliente) -> None:
    do_robo(cliente)
    a = emitir(cliente, "norte", acesso="geral", pedidos="revisar", etiqueta_automatica="norte")
    assert pedido(cliente, a, "capa")["situacao"] == "pronto"
    assert marcas(cliente) == ["monitoramento", "norte"]


def test_carteira_em_duvida_deixa_a_equipe_dizer(cliente: Cliente) -> None:
    do_robo(cliente)
    a = emitir(cliente, "norte", pedidos="revisar")
    visao(cliente, "norte", "extra")
    assert pedido(cliente, a, "capa")["situacao"] == "em_analise"
    assert pedido(cliente, a, "capa", etiqueta="extra")["situacao"] == "pronto"
    assert marcas(cliente) == ["extra", "monitoramento"]
