"""As publicações que um software de gestão já tem: classificadas e com a ficha (D-306 a D-310)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from datalake import atos, djen
from datalake.api import contrato
from datalake.schema import brutos, eventos

from .conftest import Cliente
from .test_autonomia import _cnj
from .test_consumo_cliente import emitir, headers
from .test_contribuir import contar, em_segredo, item, mandar, publicacao, software
from .test_esteira import CNJ, HTML

ROTA = "/v1/publicacoes"
SENTENCA = (
    "SENTENÇA. Ante o exposto, JULGO PROCEDENTE o pedido e condeno a ré a pagar R$ 5.000,00. "
    "Intime-se o autor para se manifestar no prazo de 15 dias."
)
AUDIENCIA = "DESPACHO. Designo audiência de conciliação para o dia {}, às 10h30. Intimem-se."


def pub(numero: str = CNJ, texto: str = SENTENCA, **extra: Any) -> dict[str, Any]:
    return {"numero": numero, "data": "02/03/2026", "texto": texto, **extra}


def mandar_pubs(c: Cliente, a: dict[str, Any], *pubs: Any, **extra: Any) -> dict[str, Any]:
    r = c.http.post(ROTA, headers=headers(a), json={"publicacoes": list(pubs), **extra})
    assert r.status_code == 200, r.text
    contrato.PublicacoesRecebidas.model_validate(r.json())
    dados: dict[str, Any] = r.json()
    return dados


# --- A leitura de cada uma ---------------------------------------------------------------------


def test_campos_simples_voltam_classificados_com_o_trecho_e_a_ficha(cliente: Cliente) -> None:
    a = software(cliente)
    r = mandar_pubs(cliente, a, pub(codigo="77", orgao="2ª Vara Cível", classe="COBRANÇA"))
    assert r["contribuicao"].startswith("c-") and r["contagem"] == {"na_ficha": 1}
    [p] = r["publicacoes"]
    assert (p["codigo"], p["numero"], p["nova"], p["cancelada"]) == ("77", CNJ, True, False)
    assert p["ato"]["tipo"] == "sentenca" and p["ato"]["trecho"]
    assert [(x["prazo"], x["para"]) for x in p["prazos"]] == [("15 dias", "autor")]
    assert p["indicadores"]["desfecho"]["valor"] == "procedente"
    assert "JULGO PROCEDENTE" in p["indicadores"]["desfecho"]["trecho"]
    [d] = r["processos"]
    assert d["na_carteira"] and d["mudou"] and d["ficha"]["situacao"]["desfecho"] == "procedente"
    assert d["ficha"]["classe"] == "COBRANÇA" and d["ficha"]["totais"]["publicacoes"] == 1
    assert cliente.processar() == 0, "nada ficou para a esteira"


def test_a_ficha_objetiva_e_a_mesma_da_leitura_e_nao_devolve_o_texto(cliente: Cliente) -> None:
    a = software(cliente)
    longo = SENTENCA + " Considerações finais." * 3000
    r = mandar_pubs(cliente, a, pub(texto=longo))
    depois = cliente.http.get(f"/v1/entidades/{CNJ}?formato=objetiva", headers=headers(a)).json()
    assert depois == r["processos"][0]["ficha"]
    assert len(json.dumps(r, ensure_ascii=False)) < 5000 < len(longo)


def test_repetida_nao_e_nova_e_nao_duplica(cliente: Cliente) -> None:
    a = software(cliente)
    primeira = mandar_pubs(cliente, a, pub())
    antes = contar(cliente, brutos)
    r = mandar_pubs(cliente, a, pub())
    assert contar(cliente, brutos) == antes
    assert (r["publicacoes"][0]["nova"], r["processos"][0]["mudou"]) == (False, [])
    assert r["publicacoes"][0]["id"] == primeira["publicacoes"][0]["id"]
    # Duas iguais na mesma chamada: só a primeira é novidade.
    dupla = mandar_pubs(cliente, a, pub(_cnj(1)), pub(_cnj(1)))
    assert [p["nova"] for p in dupla["publicacoes"]] == [True, False]


def test_a_mesma_que_um_robo_trouxe_do_djen_nao_e_nova(cliente: Cliente) -> None:
    pagina = publicacao(9, SENTENCA)
    cliente.enviar(f"djen:{CNJ}:publicacao", json.dumps(pagina), formato="json")
    cliente.processar()
    dia = pagina["items"][0]["data_disponibilizacao"]
    r = mandar_pubs(cliente, software(cliente), pub(data=dia))
    assert r["publicacoes"][0]["nova"] is False
    assert r["processos"][0]["ficha"]["totais"]["publicacoes"] == 1


def test_o_item_e_a_pagina_do_djen_servem_como_vieram(cliente: Cliente) -> None:
    a, outro = software(cliente), _cnj(2)
    um, dois = publicacao(1, SENTENCA), publicacao(2, AUDIENCIA.format("10/04/2099"), outro)
    pagina = {**um, "count": 2, "items": [um["items"][0], dois["items"][0]]}
    r = cliente.http.post(ROTA, headers=headers(a), json=pagina).json()
    assert [(p["codigo"], p["numero"]) for p in r["publicacoes"]] == [(1, CNJ), (2, outro)]
    assert [p["numero"] for p in r["processos"]] == [CNJ, outro]
    [audiencia] = r["processos"][1]["ficha"]["a_seguir"]["audiencias"]
    assert (audiencia["data"], audiencia["hora"]) == ("2099-04-10", "10:30")
    assert mandar_pubs(cliente, a, um["items"][0])["publicacoes"][0]["nova"] is False


def test_uma_ruim_nao_derruba_as_outras(cliente: Cliente) -> None:
    a = software(cliente)
    r = mandar_pubs(
        cliente,
        a,
        {"numero": "123", "codigo": "x"},
        "texto solto",
        pub("0801234-13.2024.8.20.0001"),
        pub(data="32/13/2026"),
        pub(sigilo=True),
        pub(),
    )
    assert r["contagem"] == {"recusada": 5, "na_ficha": 1}
    ruins = r["publicacoes"][:5]
    assert all(p["dica"] and p["id"] is None for p in ruins)
    assert ruins[0]["codigo"] == "x" and "dígito verificador" in ruins[2]["dica"]


@pytest.mark.parametrize(
    "corpo",
    [
        {},
        {"publicacoes": [], "items": []},
        {"publicacoes": [pub()] * 101},
        {"publicacoes": [pub()], "outra": 1},
        {"publicacoes": [pub()], "usuario": "123.456.789-09"},
    ],
)
def test_pedido_errado_e_422_e_nada_entra(cliente: Cliente, corpo: dict[str, Any]) -> None:
    r = cliente.http.post(ROTA, headers=headers(software(cliente)), json=corpo)
    assert r.status_code == 422, r.text
    assert contar(cliente, brutos) == 0


def test_so_quem_contribui_e_so_ate_o_limite(cliente: Cliente) -> None:
    leitor = emitir(cliente, "leitor")
    r = cliente.http.post(ROTA, headers=headers(leitor), json={"publicacoes": [pub()]})
    assert r.status_code == 403
    assert cliente.post(ROTA, "ia", json={"publicacoes": [pub()]}).status_code == 403
    a = software(cliente)
    corpo = {"publicacoes": [pub()] * 95, "usuario": "u-1"}
    r = cliente.http.post(ROTA, headers=headers(a), json=corpo)
    assert r.status_code == 422 and "divida" in r.text, "nunca caberia no limite do usuário"
    assert contar(cliente, brutos) == 0
    corpo.pop("usuario")
    assert cliente.http.post(ROTA, headers=headers(a), json=corpo).status_code == 200


def test_desfazer_tira_o_que_a_chamada_trouxe(cliente: Cliente) -> None:
    a = software(cliente)
    codigo = mandar_pubs(cliente, a, pub(), pub(_cnj(3)))["contribuicao"]
    r = cliente.http.post(
        f"/v1/contribuicoes/{codigo}/desfazer", headers=headers(a), json={"aplicar": True}
    )
    assert r.status_code == 200, r.text
    assert contar(cliente, brutos) == 0


# --- Cancelada (D-306) -------------------------------------------------------------------------


def test_publicacao_cancelada_sai_do_que_vale_e_fica_a_vista(cliente: Cliente) -> None:
    a = software(cliente)
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    assert mandar_pubs(cliente, a, pub())["processos"][0]["ficha"]["situacao"]["desfecho"]
    r = mandar_pubs(cliente, a, pub(cancelada=True, motivo_cancelamento="republicada"))
    [p] = r["publicacoes"]
    assert (p["nova"], p["cancelada"], p["prazos"], p["indicadores"]) == (False, True, [], {})
    ficha = r["processos"][0]["ficha"]
    assert "desfecho" not in ficha["situacao"] and ficha["valor_causa"] == 15000.0
    assert (ficha["totais"]["publicacoes"], ficha["totais"]["publicacoes_canceladas"]) == (0, 1)
    assert "1 publicação cancelada" in r["processos"][0]["mudou"]
    # Quem mandar de novo a versão velha não a ressuscita, e é avisado.
    velha = mandar_pubs(cliente, a, pub())
    assert velha["publicacoes"][0]["cancelada"] is True
    assert velha["publicacoes"][0]["prazos"] == []
    texto = cliente.get(f"/v1/entidades/{CNJ}?formato=md").text
    assert "canceladas pelo diário" in texto and "republicada" in texto


# --- Ensaio (D-310) ----------------------------------------------------------------------------


def test_ensaio_responde_igual_e_nao_grava(cliente: Cliente) -> None:
    a = software(cliente)
    r = mandar_pubs(cliente, a, pub(), ensaiar=True, pedir_captura=True)
    assert r["ensaio"] and r["contribuicao"] is None and r["contagem"] == {"na_ficha": 1}
    assert r["processos"][0]["captura"]["situacao"] == "seria_pedida"
    assert r["publicacoes"][0]["indicadores"]["desfecho"]["valor"] == "procedente"
    assert contar(cliente, brutos) == 0 and contar(cliente, eventos) == 0
    assert cliente.http.get("/v1/contribuicoes", headers=headers(a)).json()["contribuicoes"] == []
    # Com o processo já na carteira, o ensaio soma à ficha e prevê o que gravar faria.
    mandar_pubs(cliente, a, pub())
    outra = pub(texto=AUDIENCIA.format("10/04/2099"), data="2026-03-09")
    previsto = mandar_pubs(cliente, a, outra, ensaiar=True)
    feito = mandar_pubs(cliente, a, outra)
    assert previsto["publicacoes"] == feito["publicacoes"]
    assert previsto["processos"][0]["mudou"] == feito["processos"][0]["mudou"]
    a_ficha, b_ficha = (x["processos"][0]["ficha"] for x in (previsto, feito))
    assert a_ficha == b_ficha


def test_ensaio_nao_conta_o_que_a_base_tem_de_processo_alheio(cliente: Cliente) -> None:
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    r = mandar_pubs(cliente, software(cliente), pub(), ensaiar=True)
    [p] = r["processos"]
    assert not p["na_carteira"] and "valor_causa" not in p["ficha"] and p["mudou"] is None
    assert r["publicacoes"][0]["nova"] is None and "ensaio" in p["aviso"]


def test_em_segredo_so_devolve_o_que_veio(cliente: Cliente) -> None:
    em_segredo(cliente)
    for ensaiar in (True, False):
        r = mandar_pubs(cliente, software(cliente, f"s{ensaiar}"), pub(), ensaiar=ensaiar)
        [p] = r["processos"]
        assert p["em_segredo"] and not p["na_carteira"] and p["mudou"] is None
        assert "GUARDA" not in json.dumps(r) and p["ficha"]["totais"]["publicacoes"] == 1
        assert r["publicacoes"][0]["nova"] is None


# --- Captura do que falta (D-310) --------------------------------------------------------------


def test_pedir_captura_so_do_que_so_tem_publicacao(cliente: Cliente) -> None:
    a = software(cliente, pedidos="direto")
    outro = _cnj(4)
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    r = mandar_pubs(cliente, a, pub(outro), pedir_captura=True)
    assert r["processos"][0]["captura"]["situacao"] == "capturando"
    fila = cliente.http.get("/v1/solicitacoes", headers=headers(a)).json()["itens"]
    assert {i["numero"] for i in fila} == {outro}
    # Repetir não pede outra vez, e sem o parâmetro nada é pedido.
    mandar_pubs(cliente, a, pub(outro), pedir_captura=True)
    assert "captura" not in mandar_pubs(cliente, a, pub(_cnj(5)))["processos"][0]
    depois = cliente.http.get("/v1/solicitacoes", headers=headers(a)).json()["itens"]
    assert len(depois) == len(fila)


# --- A página com vários processos, na rota antiga ---------------------------------------------


def test_contribuicao_separa_a_pagina_do_djen_por_processo(cliente: Cliente) -> None:
    um, dois = publicacao(1, SENTENCA), publicacao(2, "Despacho. Cite-se a ré.", _cnj(6))
    pagina = {**um, "count": 2, "items": [um["items"][0], dois["items"][0]]}
    r = mandar(cliente, software(cliente), item(pagina, fonte="djen"))
    assert [(i["item"], i["numero"]) for i in r["itens"]] == [(0, CNJ), (0, _cnj(6))]
    assert [p["ficha"]["totais"]["publicacoes"] for p in r["processos"]] == [1, 1]
    # O número que não está na página continua recusado: é de outro processo.
    fora = mandar(cliente, software(cliente, "b"), item(pagina, numero=_cnj(7), fonte="djen"))
    assert fora["itens"][0]["situacao"] == "guardada" and len(fora["itens"]) == 1


def test_separar_so_a_pagina_com_mais_de_um_processo() -> None:
    um = publicacao(1, SENTENCA)
    assert djen.separar(um) == {} and djen.separar("<html>") == {} and djen.separar([1]) == {}


# --- O ato (D-307) -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("campos", "tipo", "de"),
    [
        ({"tipo_documento": "Sentença", "texto": "Vistos."}, "sentenca", "tribunal"),
        ({"tipo_documento": "ACÓRDÃO", "texto": "Vistos."}, "acordao", "tribunal"),
        ({"tipo_documento": "Intimação", "texto": "DECISÃO Defiro o pedido."}, "decisao", "titulo"),
        ({"texto": "ATO ORDINATÓRIO. Vista à parte."}, "ato_ordinatorio", "titulo"),
        ({"texto": "qualquer coisa sem título"}, "outro", "texto"),
        ({"corrigido": {"ato": {"valor": "edital", "trecho": None}}}, "edital", "curador"),
    ],
)
def test_tipo_do_ato(campos: dict[str, Any], tipo: str, de: str) -> None:
    lido = atos.classificar(campos)
    assert (lido["tipo"], lido["de"]) == (tipo, de)


def test_o_ato_aparece_nas_outras_leituras(cliente: Cliente) -> None:
    a = software(cliente)
    mandar_pubs(cliente, a, pub())
    h = headers(a)
    simples = cliente.http.get(f"/v1/entidades/{CNJ}?formato=simples", headers=h).json()
    assert simples["publicacoes"][0]["ato"] == {"tipo": "sentenca", "de": "titulo"}
    pagina = cliente.http.get(f"/v1/entidades/{CNJ}/andamentos?lista=publicacoes", headers=h)
    assert pagina.json()["itens"][0]["ato"]["tipo"] == "sentenca"
    assert "sentença" in cliente.get(f"/v1/entidades/{CNJ}?formato=md").text


@pytest.mark.parametrize(
    ("campos", "tipo"),
    [
        ({"tipo_comunicacao": "Edital"}, "edital"),
        ({"tipo_comunicacao": "Lista de distribuição"}, "distribuicao"),
        # O eproc não separa despacho de decisão: quem diz é o texto.
        ({"tipo_documento": "DESPACHO/DECISÃO", "texto": "Defiro a tutela."}, "decisao"),
        ({"tipo_documento": "DESPACHO/DECISÃO", "texto": "Aguarde-se em cartório."}, "despacho"),
        ({"texto": "DESPACHO/DECISÃO Indefiro o pedido de prazo."}, "decisao"),
        ({"texto": "A T O O R D I N A T Ó R I O Ciência às partes."}, "ato_ordinatorio"),
        ({"texto": "Ante o exposto, julgo procedente o pedido."}, "sentenca"),
        # A classe do processo não é o ato.
        ({"texto": "CUMPRIMENTO DE SENTENÇA. Intime-se o devedor."}, "despacho"),
        ({"texto": "x" * 7_000 + " Intime-se. " + "y" * 5_000 + " Defiro."}, "decisao"),
    ],
)
def test_ato_quando_o_tribunal_nao_diz_qual_e(campos: dict[str, Any], tipo: str) -> None:
    assert atos.classificar(campos)["tipo"] == tipo


@pytest.mark.parametrize(
    ("numero", "sigla"),
    [
        ("0801234-12.2024.8.20.0001", "TJRN"),
        ("0801234-12.2024.8.07.0001", "TJDFT"),
        ("0801234-12.2024.4.05.0001", "TRF5"),
        ("0801234-12.2024.5.21.0001", "TRT21"),
        ("0801234-12.2024.5.90.0001", "CSJT"),
        ("0801234-12.2024.5.00.0001", "TST"),
        ("0801234-12.2024.6.20.0001", "TRE-RN"),
        ("0801234-12.2024.3.00.0001", "STJ"),
        ("0801234-12.2024.8.99.0001", None),
        ("sem número", None),
    ],
)
def test_tribunal_que_o_numero_diz(numero: str, sigla: str | None) -> None:
    assert djen.tribunal_do_numero(numero) == sigla


def test_campos_simples_viram_o_item_do_djen() -> None:
    p = {
        "numero": CNJ,
        "data": "28/12/2026",
        "texto": "Intime-se.",
        "destinatarios": ["Fulano de Tal", {"nome": "Banco Exemplo", "polo": "Passivo"}],
        "advogados": ["Beltrano", {"nome": "Sicrana", "oab": "rn 12.345"}],
        "cancelada_em": "2026-12-29",
    }
    i = djen.de_campos(p)
    assert i["data_disponibilizacao"] == "2026-12-28" and i["ativo"] is False
    assert i["data_cancelamento"] == "2026-12-29"
    assert [d["polo"] for d in i["destinatarios"]] == [None, "P"]
    advogados = [a["advogado"] for a in i["destinatarioadvogados"]]
    assert [(a["uf_oab"], a["numero_oab"]) for a in advogados] == [(None, None), ("RN", "12.345")]
    with pytest.raises(ValueError, match="cancelada_em: use"):
        djen.de_campos({**p, "cancelada_em": "ontem de manhã"})
