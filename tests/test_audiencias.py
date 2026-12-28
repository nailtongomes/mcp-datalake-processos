"""Agenda de audiências: marcada, remarcada, cancelada, realizada, e onde isso aparece (D-170)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from datalake import audiencias

from . import carteira_sintetica as base
from .conftest import Cliente
from .test_compartilhamentos import emitir, headers
from .test_consumo_cliente import visao
from .test_mcp import _ferramenta
from .test_resumo_do_dia import envelhecer

DITO = "2027-01-05"


def _dia(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _br(iso: str) -> str:
    a, m, d = iso.split("-")
    return f"{d}/{m}/{a}"


@pytest.mark.parametrize(
    ("texto", "andamento", "esperado"),
    [
        (  # PJe
            "Audiência Conciliação designada para 06/10/2027 14:00 21º Juizado Especial Cível da"
            " Comarca da Capital.",
            True,
            {
                "ato": "marca",
                "data": "2027-10-06",
                "hora": "14:00",
                "tipo": "Conciliação",
                "local": "21º Juizado Especial Cível da Comarca da Capital",
            },
        ),
        (  # eproc
            "Audiência de Conciliação - designada - Local Sala Virtual 2 - 10/03/2027 14:30."
            " Refer. Evento 5",
            True,
            {"ato": "marca", "data": "2027-03-10", "hora": "14:30", "local": "Sala Virtual 2"},
        ),
        (  # Projudi
            "AUDIÊNCIA DE CONCILIAÇÃO DESIGNADA (Agendada para 12 de março de 2027 às 10:00)",
            True,
            {"ato": "marca", "data": "2027-03-12", "hora": "10:00"},
        ),
        (
            "Audiência Inicial por videoconferência designada para 03/02/2027 09:20 3ª VARA DO"
            " TRABALHO DE NATAL.",
            True,
            {"tipo": "Inicial", "modo": "virtual", "local": "3ª VARA DO TRABALHO DE NATAL"},
        ),
        (
            "Designo o dia 20/02/2027, às 15h30min, para a realização da audiência de conciliação,"
            " por videoconferência. Link: https://us02web.zoom.us/j/123?pwd=a. Intimem-se.",
            False,
            {
                "ato": "marca",
                "data": "2027-02-20",
                "hora": "15:30",
                "modo": "virtual",
                "link": "https://us02web.zoom.us/j/123?pwd=a",
            },
        ),
        (
            "Ficam as partes intimadas da audiência de conciliação que será realizada às 14h do"
            " dia 05/05/2027 no CEJUSC da Comarca de Serra, situado na Rua A.",
            False,
            {
                "ato": "marca",
                "data": "2027-05-05",
                "hora": "14:00",
                "local": "CEJUSC da Comarca de Serra",
            },
        ),
        (
            "Redesigno a audiência de instrução do dia 10/03/2027 para o dia 15/04/2027, às 14h,"
            " na sala de audiências da 2ª Vara Cível, de forma presencial.",
            False,
            {
                "ato": "remarca",
                "data": "2027-04-15",
                "era": ("2027-03-10", None),
                "modo": "presencial",
            },
        ),
        (
            "Fica antecipada a audiência de 10/06/2027 para 02/06/2027 às 10:00.",
            False,
            {"ato": "remarca", "data": "2027-06-02", "era": ("2027-06-10", None)},
        ),
        (
            "Cancelo a audiência de 10/03/2027 e designo nova para 20/04/2027 às 9h.",
            False,
            {"ato": "remarca", "data": "2027-04-20", "hora": "09:00"},
        ),
        (
            "Audiência Conciliação cancelada para 06/10/2027 14:00 21º Juizado Especial Cível.",
            True,
            {"ato": "cancela", "data": "2027-10-06", "hora": "14:00"},
        ),
        ("Audiência de instrução cancelada", True, {"ato": "cancela", "data": None}),
        (  # condição não é cancelamento
            "Caso não haja interesse, a audiência designada para 10/03/2027 às 14:00 será"
            " cancelada.",
            False,
            {"ato": "marca", "data": "2027-03-10"},
        ),
        (
            "Audiência Mediação não-realizada para 04/01/2027 11:00 CEJUSC.",
            True,
            {"ato": "nao_houve", "data": "2027-01-04"},
        ),
        (  # aconteceu; o acordo é que não veio
            "A audiência realizada em 10/12/2026 restou infrutífera.",
            False,
            {"ato": "houve", "data": "2026-12-10"},
        ),
    ],
)
def test_uma_frase(texto: str, andamento: bool, esperado: dict[str, Any]) -> None:
    [lida] = audiencias.ler(texto, DITO, andamento)
    assert {k: lida[k] for k in esperado} == esperado


@pytest.mark.parametrize(
    "texto",
    [
        "Aguarde-se a audiência que será realizada na forma presencial.",
        "Conforme as manifestações posteriores à audiência, os réus se opuseram.",
        "O autor faltou à audiência designada para 10/03/2020 às 14:00.",
        "Designo audiência, no dia a ser indicado pelo cartório. Prazo até 31/01/2027.",
        "Juntada de Ata da Audiência",
        "A audiência designada para 31/02/2027 fica mantida.",
    ],
)
def test_o_que_nao_e_agenda(texto: str) -> None:
    assert audiencias.ler(texto, DITO) == []


def _m(quando: str, texto: str) -> dict[str, str]:
    return {"data_hora": quando, "descricao": texto}


def _p(quando: str, texto: str) -> dict[str, str]:
    return {"data_disponibilizacao": quando, "texto": texto}


VARA = "21º Juizado Especial Cível."


def test_a_historia_de_uma_audiencia() -> None:
    marcada = _m(
        "2027-01-05T10:00:00", f"Audiência Conciliação designada para 10/03/2027 14:00 {VARA}"
    )
    [a] = audiencias.montar([marcada], [])
    assert (a["situacao"], a["origem"], a["dito_em"]) == ("marcada", "andamento", "2027-01-05")

    # O diário repete a mesma e acrescenta o link: continua uma só.
    link = _p(
        "2027-01-07",
        "Intimem-se da audiência de conciliação do dia 10/03/2027, às 14h: https://meet.google.com/abc",
    )
    [a] = audiencias.montar([marcada], [link])
    assert a["link"] == "https://meet.google.com/abc" and a["local"] == VARA[:-1]

    # Remarcada sem dizer a data antiga: a que estava em aberto é a que saiu.
    muda = _p("2027-02-01", "Redesigno a audiência para o dia 20/04/2027, às 15h.")
    nova, velha = audiencias.montar([marcada], [link, muda])
    assert (nova["data"], nova["situacao"], nova["era"]) == (
        "2027-04-20",
        "marcada",
        "2027-03-10 14:00",
    )
    assert (velha["situacao"], velha["para"]) == ("remarcada", "2027-04-20 15:00")

    # Cancelada sem data vale para a que está em aberto, não para a que já tinha saído.
    fim = _m("2027-04-01T09:00:00", "Audiência Conciliação cancelada")
    nova, velha = audiencias.montar([marcada, fim], [link, muda])
    assert (nova["situacao"], velha["situacao"]) == ("cancelada", "remarcada")


def test_o_diario_atrasado_nao_reabre_a_cancelada() -> None:
    andamentos = [
        _m("2027-01-05T10:00:00", f"Audiência Conciliação designada para 10/03/2027 14:00 {VARA}"),
        _m("2027-01-08T10:00:00", f"Audiência Conciliação cancelada para 10/03/2027 14:00 {VARA}"),
    ]
    diario = [_p("2027-01-10", "Intime-se da audiência designada para 10/03/2027 às 14:00.")]
    [a] = audiencias.montar(andamentos, diario)
    assert a["situacao"] == "cancelada"
    # O próprio sistema marcar de novo é outra coisa.
    andamentos.append(
        _m("2027-01-12T10:00:00", f"Audiência Conciliação designada para 10/03/2027 14:00 {VARA}")
    )
    [a] = audiencias.montar(andamentos, diario)
    assert a["situacao"] == "marcada"


def test_duas_no_mesmo_dia_sao_duas() -> None:
    itens = [
        _m("2027-01-05T10:00:00", f"Audiência Conciliação designada para 10/03/2027 14:00 {VARA}"),
        _m("2027-01-05T10:01:00", f"Audiência Instrução designada para 10/03/2027 15:00 {VARA}"),
    ]
    assert [a["hora"] for a in audiencias.montar(itens, [])] == ["15:00", "14:00"]


MARCADA = "Audiência Conciliação designada para 10/03/2027 14:00 " + VARA
NOVA_DATA = "Foi marcada nova data de audiência. "


@pytest.mark.parametrize(
    ("andamentos", "publicacao", "esperado"),
    [
        (  # diz que há nova data e, na mesma publicação, qual é: uma audiência só, marcada
            [("2026-11-20", MARCADA)],
            NOVA_DATA + "Ciência da Audiência de Conciliação designada para 10/03/2027 às 14:00.",
            ("2027-03-10", "14:00", "marcada"),
        ),
        (  # o diário cola as palavras
            [("2026-11-20", MARCADA)],
            NOVA_DATA + "PARA CIÊNCIA DAAudiência de Conciliação designada para 10/03/2027"
            " às 14:00.",
            ("2027-03-10", "14:00", "marcada"),
        ),
        (  # antecipado é o julgamento
            [("2026-11-20", MARCADA)],
            "Caso não concorde com o julgamento antecipado, diga as provas que pretende produzir"
            " em audiência.",
            ("2027-03-10", "14:00", "marcada"),
        ),
        (  # já passou: a publicação sem data não fala dela
            [("2026-01-20", MARCADA.replace("2027", "2026"))],
            "Certifique-se a intimação sobre a data da redesignação da audiência.",
            ("2026-03-10", "14:00", "marcada"),
        ),
        (
            [],
            "Audiência de Conciliação designada para o dia 26/01/2027, às 13h e 40min.",
            ("2027-01-26", "13:40", "marcada"),
        ),
        (  # sem data e com a audiência pela frente: esta cancela
            [("2026-11-20", MARCADA)],
            "Fica adiada a audiência de conciliação.",
            ("2027-03-10", "14:00", "cancelada"),
        ),
    ],
)
def test_marcada_nao_vira_cancelada(
    andamentos: list[tuple[str, str]], publicacao: str, esperado: tuple[str, str, str]
) -> None:
    movimentos = [_m(f"{dia}T10:00:00", texto) for dia, texto in andamentos]
    dia = "2026-05-22" if "2026" in esperado[0] else "2026-11-22"
    [a] = audiencias.montar(movimentos, [_p(dia, publicacao)])
    assert (a["data"], a["hora"], a["situacao"]) == esperado


# --- No serviço -------------------------------------------------------------------------------


def _designada(dia: str, ato: str = "designada", hora: str = "14:00") -> dict[str, str]:
    return _m(f"{_dia(-2)}T10:00:00", f"Audiência Conciliação {ato} para {_br(dia)} {hora} {VARA}")


def _gravar(cliente: Cliente, numero: str, *andamentos: dict[str, str]) -> None:
    movimentos = [{"id": f"m{i}", **m} for i, m in enumerate(andamentos)]
    base.gravar(
        cliente,
        [
            ("pje", numero, "capa", {"numero": numero, "classe": "Procedimento Comum Cível"}),
            ("pje", numero, "movimentacao", {"movimentos": movimentos}),
        ],
    )


def test_a_agenda_da_base(cliente: Cliente) -> None:
    a, b, c = base.numero(601), base.numero(602), base.numero(603)
    _gravar(cliente, a, _designada(_dia(20)))
    _gravar(cliente, b, _designada(_dia(5)), _designada(_dia(5), "cancelada"))
    _gravar(cliente, c, _designada(_dia(90)))
    r = cliente.get("/v1/audiencias", "ia").json()
    assert [(i["numero"], i["situacao"]) for i in r["itens"]] == [
        (b, "cancelada"),
        (a, "marcada"),
    ]
    assert (r["total"], r["marcadas"], r["proximo"]) == (2, 1, None)
    assert r["itens"][1]["local"] == VARA[:-1] and r["itens"][1]["hora"] == "14:00"
    pagina = cliente.get("/v1/audiencias?dias=120&limite=2", "ia").json()
    assert pagina["proximo"] == 2
    [resto] = cliente.get("/v1/audiencias?dias=120&limite=2&depois_de=2", "ia").json()["itens"]
    assert resto["numero"] == c
    assert cliente.get(f"/v1/audiencias?de={_dia(60)}&dias=60", "ia").json()["total"] == 1
    assert cliente.get("/v1/audiencias?de=2027-02-31", "ia").status_code == 422

    # O cliente vê a da carteira dele, e a ficha conta a mesma história em todos os formatos.
    visao(cliente, "a", "cli-a")
    corpo = {"entidades": [a], "etiquetas": ["cli-a"], "avisar_clientes": False}
    cliente.post("/v1/etiquetas", "ia", json=corpo).raise_for_status()
    h = headers(emitir(cliente, "a"))
    r = cliente.http.get("/v1/audiencias?dias=365", headers=h).json()
    assert [i["numero"] for i in r["itens"]] == [a]
    ficha = f"/v1/entidades/{a}"
    assert cliente.http.get(f"{ficha}?formato=simples", headers=h).json()["audiencias"][0][
        "data"
    ] == _dia(20)
    for formato in ("md", "sintese"):
        texto = cliente.http.get(f"{ficha}?formato={formato}", headers=h).text
        assert f"{_dia(20)} às 14:00: **marcada**. Conciliação; {VARA[:-1]}" in texto, formato


def test_a_agenda_no_mcp(cliente: Cliente) -> None:
    _gravar(cliente, base.numero(601), _designada(_dia(20)))
    texto = _ferramenta(cliente, "ia", "agenda", ver="audiencias")
    assert "1 audiência(s) marcada(s)" in texto and base.numero(601) in texto
    assert "Nenhuma audiência" in _ferramenta(cliente, "ia", "agenda", ver="audiencias", dias=3)
    assert "Nenhuma publicação com prazo" in _ferramenta(cliente, "ia", "agenda", ver="prazos")
    assert "oab só vale" in _ferramenta(cliente, "ia", "agenda", ver="audiencias", oab="RJ1")
    assert 'agenda(ver="prazos")' in _ferramenta(cliente, "ia", "intimacoes_com_prazo")


def test_a_mudanca_vira_noticia_uma_vez(cliente: Cliente) -> None:
    n = base.numero(601)
    _gravar(cliente, n, _m(f"{_dia(-9)}T10:00:00", "Distribuído por sorteio"))
    envelhecer(cliente, 48)

    def noticias() -> list[dict[str, Any]]:
        r = cliente.get("/v1/eventos?tipo=audiencia", "ia").json()
        return [e["detalhes"] for e in r["itens"]]

    assert noticias() == []
    _gravar(cliente, n, _designada(_dia(20)), _designada(_dia(-30)))
    [nova] = noticias()
    assert (nova["situacao"], nova["data"]) == ("marcada", _dia(20))
    muda = _m(
        f"{_dia(-1)}T10:00:00",
        f"Audiência Conciliação redesignada de {_br(_dia(20))} 14:00 para {_br(_dia(40))} 15:00.",
    )
    _gravar(cliente, n, _designada(_dia(20)), muda)
    assert len(noticias()) == 2
    outra = noticias()[-1]
    assert outra["data"] == _dia(40) and outra["era"].startswith(_dia(20))
    dia = cliente.get("/v1/eventos/resumo", "ia").json()["grupos"][0]
    assert dia["grupo"] == "audiencias"
    assert any("audiência remarcada" in t for t in dia["itens"][0]["o_que"])
