"""O que esperar: tempo de cada etapa, o que costuma vir e quanto o tribunal muda (D-340, D-341)."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest

from datalake import esperar, trajeto
from datalake.consolidacao import consolidar
from datalake.esperar import Esperar, mudancas, somar, tempo, tempos

from .carteira_sintetica import numero
from .conftest import Cliente, cabecalho
from .test_carteira import ROTA, _dia, _processo
from .test_compartilhamentos import headers
from .test_consumo_cliente import emitir, visao
from .test_fase import BIB, N, _registros

VARA = "1ª Vara Cível"
SENTENCA = "Julgado improcedente o pedido"


def _percurso(*andamentos: tuple[str, ...], capa: dict | None = None, pubs: tuple = ()) -> Any:
    capa = {"orgao_julgador": VARA, "data_distribuicao": "2024-01-02"} | (capa or {})
    return trajeto.percurso(consolidar(_registros(*andamentos, capa=capa, pubs=pubs), BIB))


# --- O percurso ---


def test_percurso_tem_cada_etapa_com_a_data() -> None:
    p = _percurso(
        ("2024-03-10", "Conclusos para despacho", "G1"),
        ("2025-01-10", SENTENCA, "G1"),
        ("2025-02-10", "Remetidos os autos ao Tribunal de Justiça em grau de recurso"),
        ("2025-08-10", "Conhecido o recurso e não provido", "G2"),
        ("2025-09-10", "Recebidos os autos do Tribunal de Justiça"),
        ("2025-09-20", "Transitado em Julgado em 20/09/2025"),
        ("2025-10-20", "Arquivado Definitivamente"),
        capa={"classe": "Procedimento Comum Cível", "comarca": "Natal"},
    )
    # A distribuição, e não o andamento mais antigo que se tem.
    assert p["etapas"][0] == ["Conhecimento", "2024-01-02"]
    assert [e[0] for e in p["etapas"]] == [
        *("Conhecimento", "Sentenciado", "Recursal"),
        *("De volta do recurso", "Transitado", "Arquivado"),
    ]
    assert p["vara"] == VARA and p["comarca"] == "Natal" and "suspenso" not in p
    assert p["classe"] == "Procedimento Comum Cível"


def test_sem_andamento_ou_em_segredo_nao_ha_percurso() -> None:
    assert _percurso(pubs=(("2025-01-10", "SENTENÇA. Julgo improcedente o pedido."),)) is None
    andamento = ("2024-03-10", "Conclusos para despacho")
    assert _percurso(andamento, capa={"segredo_justica": True}) is None
    assert _percurso(andamento) is not None


def test_sem_distribuicao_o_comeco_fica_sem_data() -> None:
    p = _percurso(("2024-03-10", "Conclusos para despacho"), capa={"data_distribuicao": None})
    assert p["etapas"] == [["Conhecimento", None]]
    contas: esperar.Contas = {}
    somar(contas, N, p, "2026-01-01")
    assert contas == {}


def test_so_com_o_recurso_a_vista_a_data_da_acao_nao_vale() -> None:
    p = _percurso(("2025-08-10", "Conhecido o recurso e não provido", "G2"))
    assert p["etapas"][0] == ["Recursal", None]


def test_a_vara_e_a_de_origem_mesmo_com_a_capa_do_recurso() -> None:
    c = consolidar(_registros(("2024-03-10", "Conclusos para despacho")), BIB)
    do_tribunal = {"datajud": {"orgao_julgador": "3ª Câmara Cível"}}
    c["campos"]["orgao_julgador"] = {"valor": "3ª Câmara Cível"}
    c["instancias"] = {"G2": do_tribunal}
    assert "vara" not in (trajeto.percurso(c) or {})
    c["instancias"]["G1"] = {"jusbr": {"classe": "X"}, "pje": {"orgao_julgador": VARA}}
    assert (trajeto.percurso(c) or {})["vara"] == VARA


# --- As contas ---


def test_quem_ainda_espera_conta_no_tempo() -> None:
    """Só pelos que saíram, metade seria 100 dias. Com os que esperam há 400, é mais."""
    sairam = Counter({(100, "Sentenciado"): 20, (300, "Sentenciado"): 10})
    sozinhos = tempos(sairam)
    assert sozinhos and (sozinhos["metade"], sozinhos["tres_quartos"]) == (100, 300)
    com_espera = tempos(sairam + Counter({(400, None): 25}))
    assert com_espera and com_espera["metade"] == 300
    assert com_espera["tres_quartos"] is None, "quase metade ainda espera: não se sabe"
    assert com_espera["casos"] == 55


def test_quem_acabou_de_chegar_nao_encurta_nem_alonga() -> None:
    casos = Counter({(100, "Sentenciado"): 20, (300, "Sentenciado"): 20})
    novos = tempos(casos + Counter({(5, None): 500}))
    assert novos and (novos["metade"], novos["tres_quartos"]) == (100, 300)


def test_os_ultimos_poucos_nao_decidem_o_prazo() -> None:
    """Quase todos ainda esperam há pouco tempo; sobram três, e a saída deles não é o comum."""
    casos = Counter({(50, "Sentenciado"): 20, (90, None): 80, (3556, "Sentenciado"): 3})
    t = tempos(casos)
    assert t and (t["metade"], t["tres_quartos"]) == (None, None)


def test_menos_de_vinte_nao_diz_nada() -> None:
    assert tempos(Counter({(100, "Sentenciado"): 19, (50, None): 500})) is None
    assert mudancas(Counter({"mantida": 19})) is None


def test_o_que_costuma_vir_deixa_de_fora_o_raro() -> None:
    casos = Counter({(9, "Recursal"): 70, (9, "Transitado"): 27, (9, "Arquivado"): 3})
    t = tempos(casos)
    assert t and t["depois"] == [
        {"etapa": "Recursal", "pct": 70},
        {"etapa": "Transitado", "pct": 27},
    ]


def test_mudancas_conta_reforma_e_anulacao() -> None:
    casos = Counter({"mantida": 15, "reformada": 3, "reformada em parte": 1, "anulada": 1})
    assert mudancas(casos) == {"casos": 20, "pct": 25}


def test_cada_etapa_conta_uma_vez_e_data_trocada_nao_conta() -> None:
    p = {
        "etapas": [
            ["Conhecimento", "2024-01-01"],
            ["Arquivado", "2024-06-01"],
            ["Conhecimento", "2024-07-01"],
            ["Sentenciado", "2024-05-01"],
            ["Recursal", None],
        ]
    }
    contas: esperar.Contas = {}
    somar(contas, N, p, "2025-01-01")
    tribunal = (N[16:20],)
    assert contas == {(tribunal, "Conhecimento"): Counter({(152, "Arquivado"): 1})}


@pytest.mark.parametrize(
    ("dias", "dito"),
    [
        (1, "1 dia"),
        (45, "45 dias"),
        (90, "3 meses"),
        (700, "23 meses"),
        (731, "2 anos"),
        (770, "2 anos e 1 mês"),
        (1000, "2 anos e 9 meses"),
    ],
)
def test_tempo_em_palavras(dias: int, dito: str) -> None:
    assert tempo(dias) == dito


# --- Com a base ---


@pytest.fixture
def contar(cliente: Cliente) -> Callable[[], int]:
    servicos = cliente.servicos
    return lambda: cliente.http.portal.call(servicos.esperar.calcular, servicos.db)  # type: ignore[union-attr]


def _vara(cliente: Cliente, quantos: int, inicio: int = 5000, **capa: Any) -> list[str]:
    """Sentença 300 dias depois da distribuição; metade recorre 30 dias depois."""
    capa = {"data_distribuicao": _dia(900), **capa}
    return [
        _processo(
            cliente,
            inicio + i,
            (600, SENTENCA),
            *([(570, "Juntada de Petição de apelação")] if i % 2 else []),
            **capa,
        )
        for i in range(quantos)
    ]


def _ficha(cliente: Cliente, cnj: str, acesso: dict[str, Any] | None = None) -> dict[str, Any]:
    cab = headers(acesso) if acesso else cabecalho("curador")
    r = cliente.http.get(f"/v1/entidades/{cnj}?formato=resumida", headers=cab)
    assert r.status_code == 200, r.text
    ficha: dict[str, Any] = r.json()
    return ficha


def test_ficha_diz_o_que_esperar(cliente: Cliente, contar: Callable[[], int]) -> None:
    novo = _processo(cliente, 1, data_distribuicao=_dia(200))
    assert _ficha(cliente, novo)["esperar"] is None, "sem casos, não diz nada"
    _vara(cliente, 20)
    assert contar() == 21
    e = _ficha(cliente, novo)["esperar"]
    assert (e["etapa"], e["ha_dias"], e["metade_em_dias"]) == ("Conhecimento", 200, 300)
    assert e["onde"] == VARA and e["casos"] == 21 and e["demorando"] is False
    assert e["depois"] == [{"etapa": "Sentenciado", "pct": 100}] and e["recurso"] is None
    assert e["dito"] == (
        "Espera a sentença há 7 meses. Dos parecidos (1ª Vara Cível), 3 de cada 4 saem desta "
        "etapa em até 10 meses. Depois costuma vir sentença (100%)."
    )


def test_ficha_que_demora_mais_que_o_comum(cliente: Cliente, contar: Callable[[], int]) -> None:
    lento = _processo(cliente, 1, (10, "Conclusos para despacho"), data_distribuicao=_dia(800))
    visto_faz_tempo = _processo(cliente, 2, data_distribuicao=_dia(800), visto=790)
    _vara(cliente, 20)
    contar()
    e = _ficha(cliente, lento)["esperar"]
    assert e["demorando"] is True and "Este demora mais que o comum" in e["dito"]
    # Sem consulta ao tribunal há dois anos, não dá para dizer que demora.
    assert _ficha(cliente, visto_faz_tempo)["esperar"]["demorando"] is False


def test_arquivado_suspenso_e_segredo_nao_esperam(
    cliente: Cliente, contar: Callable[[], int]
) -> None:
    dia = {"data_distribuicao": _dia(800)}
    arquivado = _processo(cliente, 1, (500, SENTENCA), (30, "Arquivado Definitivamente"), **dia)
    suspenso = _processo(cliente, 2, (100, "Processo suspenso por decisão judicial"), **dia)
    segredo = _processo(cliente, 3, segredo_justica=True, **dia)
    _vara(cliente, 20)
    assert contar() == 22, "o processo em segredo não entra na conta"
    for cnj in (arquivado, suspenso, segredo):
        assert _ficha(cliente, cnj)["esperar"] is None


def test_poucos_casos_na_vara_vai_para_a_classe_no_tribunal(
    cliente: Cliente, contar: Callable[[], int]
) -> None:
    _vara(cliente, 20)
    outra = _processo(cliente, 1, orgao_julgador="7ª Vara Cível", data_distribuicao=_dia(50))
    execucao = _processo(
        cliente, 2, orgao_julgador="8ª Vara", classe="Mandado de Segurança Cível",
        data_distribuicao=_dia(50),
    )  # fmt: skip
    contar()
    assert _ficha(cliente, outra)["esperar"]["onde"] == "TJRJ, Procedimento Comum Cível"
    assert _ficha(cliente, execucao)["esperar"]["onde"] == "TJRJ"


def test_vara_do_mesmo_nome_em_outra_comarca_e_outra(
    cliente: Cliente, contar: Callable[[], int]
) -> None:
    _vara(cliente, 20)
    contar()
    servicos = cliente.servicos
    p = {"etapas": [["Conhecimento", _dia(50)]], "vara": VARA}
    daqui, dali = numero(77), numero(77).replace(".0001", ".0044")
    assert servicos.esperar.comparar(daqui, p, _dia(0))["onde"] == VARA
    assert servicos.esperar.comparar(dali, p, _dia(0))["onde"] == "TJRJ"
    assert servicos.esperar.comparar("cnpj:00000000000191", p, _dia(0)) is None


def test_quanto_o_tribunal_muda(cliente: Cliente, contar: Callable[[], int]) -> None:
    for i in range(20):
        dito = "Conhecido o recurso e provido" if i < 5 else "Conhecido o recurso e não provido"
        _processo(
            cliente,
            6000 + i,
            (600, SENTENCA, "G1"),
            (500, "Remetidos os autos ao Tribunal de Justiça em grau de recurso"),
            (300, dito, "G2"),
            data_distribuicao=_dia(900),
        )
    sentenciado = _processo(cliente, 1, (20, SENTENCA), data_distribuicao=_dia(400))
    contar()
    e = _ficha(cliente, sentenciado)["esperar"]
    assert e["recurso"] == {
        "muda_pct": 25,
        "casos": 20,
        "onde": "TJRJ, Procedimento Comum Cível",
    }
    assert (
        "O recurso muda a sentença em 25% dos casos (TJRJ, Procedimento Comum Cível)" in e["dito"]
    )


def test_a_conta_do_dia_nao_muda_o_etag(cliente: Cliente, contar: Callable[[], int]) -> None:
    novo = _processo(cliente, 1, data_distribuicao=_dia(200))
    url = f"/v1/entidades/{novo}?formato=resumida"
    antes = cliente.get(url)
    _vara(cliente, 20)
    contar()
    depois = cliente.get(url)
    assert antes.json()["esperar"] is None and depois.json()["esperar"]
    assert antes.headers["ETag"] == depois.headers["ETag"]


def test_relatorio_mostra_as_varas_e_quem_demora(cliente: Cliente) -> None:
    quem = {"em_nome_de": "parte ré"}
    assert cliente.get(ROTA, params=quem).json()["esperar"] == {
        "demorando": {"processos": 0, "valor_causa": 0},
        "etapas": [],
        "recursos": [],
    }
    lento = _processo(cliente, 1, (10, "Conclusos para despacho"), data_distribuicao=_dia(800))
    visto_faz_tempo = _processo(cliente, 2, data_distribuicao=_dia(800), visto=790)
    _vara(cliente, 20)
    # O botão da manutenção refaz as contas na hora.
    assert cliente.post("/v1/manutencao").json()["comparados"] == 22
    r = cliente.get(ROTA, params=quem).json()["esperar"]
    conhecimento = next(g for g in r["etapas"] if g["etapa"] == "Conhecimento")
    assert conhecimento["onde"] == VARA and conhecimento["processos"] == 2
    assert conhecimento["demorando"] == 1 == r["demorando"]["processos"]
    lista = cliente.get(ROTA, params={**quem, "lista": "demorando"}).json()
    (item,) = lista["itens"]
    assert item["numero"] == lento != visto_faz_tempo
    assert item["motivo"] == "Há 2 anos e 2 meses em conhecimento; o comum é até 10 meses"
    texto = cliente.get(ROTA, params={**quem, "formato": "md"}).text
    assert "## O que esperar" in texto and "Não é prazo nem promessa" in texto
    assert "- 1 processo há mais tempo que o comum (`demorando`)" in texto


def test_cliente_recebe_a_conta_da_base_e_nenhum_numero_de_processo(
    cliente: Cliente, contar: Callable[[], int]
) -> None:
    """A conta usa a base inteira; o cliente lê o total, nunca de quem são os casos (D-340)."""
    outros = _vara(cliente, 20)
    meu = _processo(cliente, 1, data_distribuicao=_dia(200))
    cliente.post("/v1/etiquetas", "ia", json={"etiquetas": ["cliente_x"], "entidades": [meu]})
    visao(cliente, "x", "cliente_x")
    acesso = emitir(cliente, "x")
    contar()
    ficha = _ficha(cliente, meu, acesso)
    assert ficha["esperar"]["casos"] == 21
    assert not any(n in str(ficha) for n in outros)


def test_a_conta_se_refaz_sozinha_e_uma_falha_nao_a_para(monkeypatch: pytest.MonkeyPatch) -> None:
    vezes: list[str] = []
    e = Esperar()

    async def rodar() -> None:
        parar = asyncio.Event()

        async def calcular(_db: Any) -> int:
            vezes.append("conta")
            if len(vezes) == 1:
                raise RuntimeError("base ocupada")
            if len(vezes) == 3:
                parar.set()
            return 0

        monkeypatch.setattr(e, "calcular", calcular)
        monkeypatch.setattr(esperar, "UMA_HORA", 0.01)
        await asyncio.wait_for(e.laco(None, parar), 5)  # type: ignore[arg-type]

    asyncio.run(rodar())
    assert len(vezes) == 3


def test_conta_de_novo_quando_as_fichas_ficam_prontas(monkeypatch: pytest.MonkeyPatch) -> None:
    """Depois de atualizar, a primeira conta acha poucas fichas prontas: a hora cheia é tarde."""
    vezes: list[bool] = []
    e = Esperar()
    refazendo = True

    async def rodar() -> None:
        nonlocal refazendo
        parar = asyncio.Event()

        async def calcular(_db: Any) -> int:
            vezes.append(refazendo)
            if len(vezes) == 2:
                parar.set()
            return 0

        monkeypatch.setattr(e, "calcular", calcular)
        monkeypatch.setattr(esperar, "OLHAR", 0.01)
        laco = asyncio.create_task(e.laco(None, parar, lambda: refazendo))  # type: ignore[arg-type]
        await asyncio.sleep(0.1)
        assert vezes == [True], "enquanto refaz, não conta de novo a cada olhada"
        refazendo = False
        await asyncio.wait_for(laco, 5)

    asyncio.run(rodar())
    assert vezes == [True, False]


def test_dia_visto_e_o_mais_novo() -> None:
    assert esperar.dia_visto(None, "2026-01-02T10:00:00") == "2026-01-02"
    assert esperar.dia_visto(0.0, "2026-01-02") == "2026-01-02"
    assert date.fromisoformat(esperar.dia_visto(86_400.0 * 20_000, None)) > date(2024, 1, 1)
