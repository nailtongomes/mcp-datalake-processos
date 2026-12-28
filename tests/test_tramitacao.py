"""Onde o processo tramita hoje: sistema e instância (D-274)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datalake import pedidos, tramitacao
from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar, resumo
from datalake.eventos import derivar
from datalake.ficha import ficha_markdown
from datalake.sintese import sintese

from .conftest import Cliente, fixture_texto

BIB = carregar([Path(__file__).parents[1] / "pacotes" / "juridico"])
RJ = "0800123-32.2024.8.19.0202"  # PJe, eproc e portal no catálogo
RN = "0800123-28.2024.8.20.5001"  # só PJe, nas duas instâncias
MIGROU = "Migrada a tramitação do processo do sistema eletrônico originário para o outro sistema"
SUBIU = "Remetidos os Autos (em grau de recurso) para o Tribunal de Justiça"
DESCEU = "Recebidos os autos"


def _mov(*andamentos: tuple[str, ...], fonte: str = "pdpj", numero: str = RJ) -> Registro:
    movimentos = [
        {"id": f"m{i}", "data_hora": f"{dia}T10:00:00", "descricao": texto}
        | ({"grau": grau[0]} if grau else {})
        for i, (dia, texto, *grau) in enumerate(andamentos)
    ]
    dados = {"numero_processo": numero, "movimentos": movimentos}
    return Registro(f"{fonte}:{numero}:movimentacao", fonte, "movimentacao", dados, 1)


def _acesso(*codigos: tuple[str, str], fonte: str = "pdpj", **migrados: str) -> Registro:
    itens = []
    for i, (codigo, ultimo) in enumerate(codigos):
        extras = {"ultimo_andamento": ultimo} if ultimo else {}
        if dia := migrados.get(codigo.split("-")[-1]):
            extras["migrado_em"] = dia
        itens.append({"id": codigo, "sistema": codigo, "id_interno": str(i), "extras": extras})
    dados = {"numero_processo": RJ, "acessos": itens}
    return Registro(f"{fonte}:{RJ}:acesso", fonte, "acesso", dados, 1)


def _capa(fonte: str = "pdpj", numero: str = RJ, **dados: Any) -> Registro:
    return Registro(f"{fonte}:{numero}:capa", fonte, "capa", {"numero": numero, **dados}, 1)


def _pub(dia: str, orgao: str, numero: str = RJ) -> Registro:
    item = {"id": dia, "data_disponibilizacao": dia, "orgao": orgao, "texto": "Intimação."}
    dados = {"numero_processo": numero, "publicacoes": [item]}
    return Registro(f"djen:{numero}:publicacao", "djen", "publicacao", dados, 1)


def _onde(*registros: Registro, **k: Any) -> dict[str, Any]:
    return dict(consolidar(list(registros), BIB, **k)["tramitacao"])


def _curto(t: dict[str, Any]) -> tuple[Any, ...]:
    return t.get("sistema"), t["grau"], t["certeza"]


INICIO = ("2024-01-10", "Distribuído por sorteio", "G1")
SENTENCA = ("2025-02-01", "Julgado procedente o pedido", "G1")


@pytest.mark.parametrize(
    ("andamentos", "grau", "certeza"),
    [
        ([INICIO, SENTENCA], "G1", "confirmada"),
        # Saiu a remessa e ninguém viu a chegada: provável. O 2º grau andou: confirmado.
        ([INICIO, SENTENCA, ("2025-03-01", SUBIU, "G1")], "G2", "provavel"),
        (
            [INICIO, ("2025-03-01", SUBIU, "G1"), ("2025-04-01", "Conclusos ao relator", "G2")],
            "G2",
            "confirmada",
        ),
        # Certidão na origem com os autos no tribunal não traz o processo de volta.
        (
            [
                INICIO,
                ("2025-04-01", "Conclusos ao relator", "G2"),
                ("2025-05-01", "Expedição de certidão", "G1"),
            ],
            "G2",
            "confirmada",
        ),
        # A baixa traz; o cumprimento de sentença também, mesmo que a baixa não apareça.
        (
            [
                INICIO,
                ("2025-04-01", "Conclusos ao relator", "G2"),
                ("2025-09-01", "Baixa definitiva", "G2"),
            ],
            "G1",
            "confirmada",
        ),
        (
            [
                INICIO,
                ("2025-04-01", "Conclusos ao relator", "G2"),
                ("2025-09-01", "Iniciado o cumprimento de sentença", "G1"),
            ],
            "G1",
            "confirmada",
        ),
        ([INICIO, ("2025-03-01", SUBIU), ("2025-08-01", DESCEU)], "G1", "confirmada"),
        # Subiu do 2º grau: tribunal superior.
        (
            [
                INICIO,
                ("2025-04-01", "Conclusos ao relator", "G2"),
                ("2025-10-01", "Remetidos os autos para instância superior", "G2"),
            ],
            "SUP",
            "provavel",
        ),
        # Juizado: o recurso vai para a turma recursal.
        (
            [("2024-01-10", "Distribuído por sorteio", "JE"), ("2025-03-01", SUBIU, "JE")],
            "TR",
            "provavel",
        ),
        # Nenhum grau dito: o número não termina em 0000, então nasceu na origem.
        ([("2024-01-10", "Distribuído por sorteio")], "G1", "provavel"),
    ],
)
def test_instancia(andamentos: list[tuple[str, ...]], grau: str, certeza: str) -> None:
    onde = _onde(_mov(*andamentos, numero=RN))
    assert onde["grau"] == grau
    # O RN só tem PJe, e isso saiu do catálogo: sem fonte que o mostre, o conjunto é provável.
    if grau == "SUP":
        assert ("sistema" in onde, onde["certeza"]) == (False, certeza)
    else:
        assert (onde["sistema"], onde["certeza"]) == ("pje", "provavel")
    visto = _onde(_mov(*andamentos, fonte="tjrn-pje", numero=RN))
    assert (visto["grau"], visto["certeza"]) == (grau, certeza)


def test_o_numero_e_o_orgao_dizem_a_instancia_quando_ninguem_diz() -> None:
    def grau(numero: str, orgao: str | None = None) -> str:
        capa = {"orgao_julgador": orgao} if orgao else {}
        movs = _mov(("2024-01-10", "Conclusos"), numero=numero)
        return str(_onde(_capa(numero=numero, **capa), movs)["grau"])

    assert grau("0800123-08.2024.8.20.0000") == "G2"  # nasceu no tribunal
    assert grau("0000123-32.2024.3.00.0000") == "SUP"
    assert grau(RN, "3ª Câmara Cível") == "G2"
    assert grau(RN, "2ª Vara Cível da Comarca de Natal") == "G1"
    assert grau(RN, "Gabinete do Juízo da 3ª Vara") == "G1"  # os dois sinais: fica o número


def test_a_publicacao_mostra_onde_ele_esta() -> None:
    movs = _mov(INICIO, SENTENCA)
    assert _onde(movs, _pub("2025-06-01", "Gabinete do Des. Fulano"))["grau"] == "G2"
    turma = _onde(movs, _pub("2025-06-01", "2ª Turma Recursal"))
    assert (turma["grau"], turma["desde"]) == ("TR", "2025-06-01")
    assert turma["evidencia"] == "publicação de 2ª Turma Recursal"
    volta = _onde(movs, _pub("2025-06-01", "5ª Câmara"), _mov(("2025-07-01", DESCEU, "G1")))
    assert volta["grau"] == "G2"  # "Recebidos os autos" sozinho, sem remessa antes, não é volta


@pytest.mark.parametrize(
    ("registros", "esperado"),
    [
        # Um sistema só, visto pela fonte.
        ([_acesso(("tjrj-1g-pje", "2025-02-01"))], ("pje", "tjrj-1g-pje", "confirmada")),
        # O DCP se consulta pelo portal do tribunal.
        ([_acesso(("tjrj-1g-dcp", "2025-02-01"))], ("dcp", "tjrj-1g-portal", "confirmada")),
        # Dois sistemas: vale o que andou por último; quem migrou fica para trás mesmo se andou.
        (
            [_acesso(("tjrj-1g-pje", "2025-02-01"), ("tjrj-1g-eproc", "2025-03-01"))],
            ("eproc", "tjrj-1g-eproc", "confirmada"),
        ),
        (
            [
                _acesso(
                    ("tjrj-1g-pje", "2025-03-01T10:09"),
                    ("tjrj-1g-eproc", "2025-03-01T10:00"),
                    pje="2025-03-01T10:09",
                )
            ],
            ("eproc", "tjrj-1g-eproc", "confirmada"),
        ),
        # Só a página do PJe, que termina na migração: para onde foi se deduz do catálogo.
        (
            [_mov(INICIO, ("2025-03-01", MIGROU, "G1"), fonte="tjrj-pje-1g")],
            ("eproc", "tjrj-1g-eproc", "provavel"),
        ),
        # O andamento que diz o destino vale para ele.
        (
            [
                _mov(INICIO, ("2025-03-01", "Processo migrado para o sistema eproc", "G1")),
                _acesso(("tjrj-1g-pje", "2025-02-20")),
            ],
            ("eproc", "tjrj-1g-eproc", "confirmada"),
        ),
        # O físico que virou eletrônico e continuou no PJe não saiu de lá.
        (
            [
                _mov(
                    ("2019-05-01", "Processo migrado para o PJe", "G1"),
                    ("2025-02-01", "Conclusos", "G1"),
                    fonte="tjrj-pje-1g",
                )
            ],
            ("pje", "tjrj-1g-pje", "confirmada"),
        ),
        # Ninguém disse, e o tribunal tem mais de um: não se inventa.
        ([_mov(INICIO)], (None, None, "confirmada")),
    ],
)
def test_sistema(registros: list[Registro], esperado: tuple[Any, ...]) -> None:
    capa = _capa(grau="G1", classe="Procedimento Comum")
    onde = _onde(capa, *registros)
    assert (onde.get("sistema"), onde.get("codigo"), onde["certeza"]) == esperado
    assert onde["instancia"] == "1º grau"


def test_segundo_grau_no_sistema_da_origem_e_provavel() -> None:
    """O PJe do RN atende as duas instâncias: subiu, continua no PJe, agora no do 2º grau."""
    onde = _onde(_mov(INICIO, ("2025-03-01", SUBIU, "G1"), fonte="tjrn-pje-1g", numero=RN))
    assert (onde["codigo"], onde["instancia"], onde["certeza"]) == (
        "tjrn-2g-pje",
        "2º grau",
        "provavel",
    )
    assert onde["outros"] == [{"sistema": "pje", "grau": "G1", "situacao": "outra instância"}]


def test_so_o_numero_nao_tem_resposta_e_o_curador_decide() -> None:
    dados = {"numero": RJ, "origens": [{"id": "o", "fonte": "certidao"}]}
    so_numero = Registro(f"descoberta:{RJ}:descoberta", "descoberta", "descoberta", dados, 1)
    assert "tramitacao" not in consolidar([so_numero], BIB)
    decisao = {"valor": "G2", "valores_vistos": [], "autor": "token:c", "criado_em": 1.0}
    onde = _onde(_capa(grau="G1"), _mov(INICIO), resolucoes={"grau": decisao})
    assert (onde["grau"], "evidencia" in onde) == ("G2", False)


def test_a_capa_e_a_de_onde_ele_esta() -> None:
    """O Jus.br mostra a vara e o robô, a câmara: com o processo no 2º grau, vale a câmara."""
    capas = [
        _capa(grau="G1", classe="Procedimento Comum", orgao_julgador="2ª Vara Cível"),
        _capa("tjrj-2g-eproc", grau="G2", classe="Apelação", orgao_julgador="5ª Câmara"),
    ]
    movs = [INICIO, ("2025-04-01", "Conclusos ao relator", "G2")]
    campos = consolidar([*capas, _mov(*movs)], BIB)["campos"]
    assert [campos[c]["valor"] for c in ("grau", "classe", "orgao_julgador")] == [
        "G2",
        "Apelação",
        "5ª Câmara",
    ]
    # Voltou: a vara outra vez.
    voltou = consolidar([*capas, _mov(*movs, ("2025-09-01", "Baixa definitiva", "G2"))], BIB)
    assert voltou["campos"]["orgao_julgador"]["valor"] == "2ª Vara Cível"


def test_onde_aparece() -> None:
    c = consolidar(
        [
            _capa(grau="G1"),
            _mov(INICIO),
            _acesso(
                ("tjrj-1g-pje", "2025-03-01"), ("tjrj-1g-eproc", "2025-03-02"), pje="2025-03-01"
            ),
        ],
        BIB,
    )
    dito = "eproc, 1º grau; saiu do PJe em 2025-03-01"
    assert tramitacao.em_palavras(c["tramitacao"]) == dito
    nota = {"entidade": RJ, "consolidado": c, "fontes": c["fontes"], "registros": []}
    assert f"**Tramita hoje:** {dito}." in ficha_markdown(nota)
    assert f"Tramita hoje: {dito}." in sintese(nota)
    # Mudou de sistema ou de instância: é notícia, e uma vez só.
    antes = resumo(consolidar([_capa(grau="G1"), _acesso(("tjrj-1g-pje", "2025-02-01"))], BIB), BIB)
    mudou = [
        (e["detalhes"]["campo"], e["detalhes"]["antes"], e["detalhes"]["depois"])
        for e in derivar(RJ, antes, resumo(c, BIB), set(), set())
        if e["tipo"] == "campo_mudou"
    ]
    assert mudou == [("sistema", "PJe", "eproc")]


# --- Para onde vai o pedido -------------------------------------------------------------------


def _vai(onde: dict[str, Any] | None, peca: str, conhecidos: list[str], *nao: str) -> str | None:
    return pedidos.rotear(BIB, RJ, None, conhecidos, list(nao), onde, peca).sistema


def test_o_pedido_vai_aonde_ele_tramita() -> None:
    migrou = _onde(
        _capa(grau="G1"),
        _acesso(("tjrj-1g-pje", "2025-03-01"), ("tjrj-1g-eproc", "2025-03-01"), pje="2025-03-01"),
    )
    conhecidos = ["tjrj-1g-eproc", "tjrj-1g-pje"]
    assert _vai(None, "capa", conhecidos) == "tjrj-1g-pje"  # como era: o primeiro do catálogo
    assert _vai(migrou, "capa", conhecidos) == "tjrj-1g-eproc"
    assert _vai(migrou, "capa", ["tjrj-1g-pje"]) == "tjrj-1g-eproc"  # nem se só o PJe é conhecido
    # O sistema antigo fica por último, mas continua na fila.
    outros = ["tjrj-1g-eproc", "tjrj-2g-eproc", "tjrj-1g-portal", "tjrj-2g-portal"]
    assert _vai(migrou, "capa", conhecidos, *outros) == "tjrj-1g-pje"

    subiu = _onde(_acesso(("tjrj-1g-eproc", "2025-02-01")), _mov(INICIO, ("2025-03-01", SUBIU)))
    assert _vai(subiu, "movimentos", ["tjrj-1g-eproc"]) == "tjrj-2g-eproc"
    assert _vai(subiu, "peticao_inicial", ["tjrj-1g-eproc"]) == "tjrj-1g-eproc"  # fica na origem
    # O DCP que o Jus.br mostra vira o portal, que é onde o robô entra.
    dcp = _onde(_acesso(("tjrj-1g-dcp", "2025-02-01")))
    assert _vai(dcp, "capa", ["tjrj-1g-dcp"]) == "tjrj-1g-portal"


def test_pedido_aberto_muda_de_sistema_quando_o_processo_migra(cliente: Cliente) -> None:
    """Da captura até a fila: o Jus.br ainda chama o PJe de atual, e o pedido vai ao eproc."""
    captura = fixture_texto("captura_jusbr_json/caso_migrado_sem_andar.json")
    numero = json.loads(captura)[0]["numeroProcesso"]
    pedido = {"itens": [{"entidade": numero, "peca": "documentos"}]}
    [pid] = cliente.post("/v1/pedidos:lote", "ia", json=pedido).json()["ids"]

    def destino() -> str:
        [p] = cliente.get(f"/v1/pedidos?depois_de={pid - 1}&limite=1").json()["pedidos"]
        return str(p["sistema"])

    assert destino() == "tjrj-1g-pje"
    cliente.enviar(f"jusbr:{numero}:captura", captura)
    cliente.processar()
    assert destino() == "tjrj-1g-eproc"

    simples = cliente.get(f"/v1/entidades/{numero}?formato=simples").json()["tramitacao"]
    assert (simples["codigo"], simples["certeza"]) == ("tjrj-1g-eproc", "confirmada")
    assert simples["outros"][0] | {"ate": ""} == {
        "sistema": "pje",
        "grau": "G1",
        "situacao": "migrado",
        "ate": "",
    }
    [item] = cliente.get("/v1/entidades").json()["itens"]
    assert item["tramitacao"].startswith("eproc, 1º grau; saiu do PJe em ")
    contagem = cliente.get("/v1/analises/contagem?por=sistema,instancia").json()
    assert "eproc" in json.dumps(contagem, ensure_ascii=False)
