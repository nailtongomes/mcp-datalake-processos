"""Corrigir a ligação à mão, ver o caso inteiro, pedir o que falta e anotar a consulta lenta
(D-226 a D-229)."""

from __future__ import annotations

import time
from datetime import date
from itertools import pairwise
from typing import Any

import httpx
import pytest

from datalake import telemetria
from datalake.ligacoes import MAX_CASO

from . import carteira_sintetica as base
from .conftest import Cliente
from .test_agentes_ia import agente, chamada
from .test_autonomia import chamar
from .test_compartilhamentos import headers
from .test_consumo_cliente import emitir, visao
from .test_mcp import _ferramenta
from .test_textos import AGRAVO, CNJ, _ligar, _semear

SOLTO = base.numero(601)  # sem ligação nenhuma
FORA = base.numero(602)  # nunca entra na base


def _capa(cliente: Cliente, cnj: str, *relacionados: tuple[str, str], voz: str = "Capa") -> None:
    """Uma ficha que informa ``(número, tipo da relação)``."""
    base.gravar(
        cliente,
        [
            (
                "eproc",
                cnj,
                "capa",
                {
                    "classe": "Procedimento Comum Cível",
                    "orgao_julgador": voz,
                    "processos_relacionados": [
                        {"numero": n, "tipo_relacao": t} for n, t in relacionados
                    ],
                },
            )
        ],
    )


def corrigir(
    cliente: Cliente, numero: str, ligado: str, relacao: str, papel: str = "curador", **extra: Any
) -> httpx.Response:
    itens = [{"numero": numero, "ligado": ligado, "relacao": relacao, **extra}]
    return cliente.post("/v1/ligacoes", papel, json={"itens": itens})


def ligados(cliente: Cliente, cnj: str) -> list[tuple[str, str, str]]:
    itens = base.ficha(cliente, cnj)["ligados"]
    return [(x["numero"], x["relacao"], x["certeza"]) for x in itens]


# --- A correção (D-226) -----------------------------------------------------------------------


def test_separar_vale_nos_dois_sentidos_e_sobrevive_a_nova_captura(cliente: Cliente) -> None:
    _semear(cliente)
    r = corrigir(cliente, CNJ, AGRAVO, "separado", motivo="é de outra parte")
    assert r.json() == {"ligados": 0, "separados": 1, "automaticos": 0, "sem_mudanca": 0}
    assert ligados(cliente, CNJ) == [] == ligados(cliente, AGRAVO)
    # Nova captura refaz as ligações dos dois lados.
    hoje = date.today()
    novos = {"movimentos": base.andamentos(12, hoje)}
    base.gravar(cliente, [("eproc", n, "movimentacao", novos) for n in (CNJ, AGRAVO)])
    base.gravar(cliente, base.com_agravo(CNJ, AGRAVO, dias_atras=1))
    assert ligados(cliente, CNJ) == [] == ligados(cliente, AGRAVO)
    for visto in (CNJ, AGRAVO):
        [separado] = base.ficha(cliente, visto)["separados"]
        assert separado["motivo"] == "é de outra parte"
        assert {separado["numero"], visto} == {CNJ, AGRAVO}
    # Desfazer, por qualquer um dos lados, volta ao que as fichas dizem.
    assert corrigir(cliente, AGRAVO, CNJ, "automatico").json()["automaticos"] == 1
    assert ligados(cliente, CNJ) == [(AGRAVO, "recurso", "texto")]
    assert "separados" not in base.ficha(cliente, CNJ)


def test_ligar_o_que_nenhuma_ficha_diz(cliente: Cliente) -> None:
    _semear(cliente)
    _capa(cliente, SOLTO)
    assert ligados(cliente, SOLTO) == []
    # O maior número primeiro: o par é gravado uma vez só, e a relação acompanha.
    assert corrigir(cliente, SOLTO, CNJ, "origem").json()["ligados"] == 1
    assert ligados(cliente, SOLTO) == [(CNJ, "origem", "equipe")]
    assert (SOLTO, "recurso", "equipe") in ligados(cliente, CNJ)
    assert corrigir(cliente, CNJ, SOLTO, "recurso").json()["sem_mudanca"] == 1
    _capa(cliente, SOLTO, voz="2ª Vara")
    assert ligados(cliente, SOLTO) == [(CNJ, "origem", "equipe")]
    # Mudar o que a ficha diz: vale a equipe, e o trecho que levou ao engano continua à vista.
    corrigir(cliente, CNJ, AGRAVO, "apenso")
    [x] = [x for x in base.ficha(cliente, CNJ)["ligados"] if x["numero"] == AGRAVO]
    assert (x["relacao"], x["certeza"], x["tipo"]) == ("apenso", "equipe", None) and x["trecho"]
    texto = cliente.get(f"/v1/entidades/{CNJ}?formato=md", "ia").text
    assert f"- {AGRAVO}: apenso ou por dependência; conferido pela equipe." in texto
    auditoria = cliente.get("/v1/auditoria?acao=corrigir_ligacoes", "curador").text
    assert SOLTO in auditoria


@pytest.mark.parametrize(
    ("numero", "ligado", "relacao", "diz"),
    [
        (CNJ, CNJ, "recurso", "ele mesmo"),
        (CNJ, "0000042-00.2024.8.19.0001", "recurso", "não é um CNJ válido"),
        (FORA, base.numero(603), "recurso", "um dos dois precisa ter"),
        (CNJ, AGRAVO, "primo", "relacao"),
    ],
)
def test_correcao_errada_nao_grava_nada(
    cliente: Cliente, numero: str, ligado: str, relacao: str, diz: str
) -> None:
    _semear(cliente)
    certa = {"numero": CNJ, "ligado": AGRAVO, "relacao": "separado"}
    itens = [certa, {"numero": numero, "ligado": ligado, "relacao": relacao}]
    r = cliente.post("/v1/ligacoes", "curador", json={"itens": itens})
    assert r.status_code == 422 and diz in r.text, r.text
    assert ligados(cliente, CNJ) == [(AGRAVO, "recurso", "texto")]


def test_quem_corrige(cliente: Cliente) -> None:
    _semear(cliente)
    _ligar(cliente, CNJ)
    for papel in ("leitor_a", "robo"):
        assert corrigir(cliente, CNJ, AGRAVO, "separado", papel).status_code == 403, papel
    corpo = {"itens": [{"numero": CNJ, "ligado": AGRAVO, "relacao": "separado"}]}
    a = emitir(cliente)
    assert cliente.http.post("/v1/ligacoes", headers=headers(a), json=corpo).status_code == 403
    leitor = agente(cliente, "leitor", "ler")
    assert chamada(cliente, leitor, "/v1/ligacoes", **corpo).status_code == 403
    operador = agente(cliente, "operador", "operar")
    disse = chamar(cliente, operador, "anotar_processos", ligacoes=corpo["itens"])
    assert "1 separado(s)" in disse
    assert ligados(cliente, CNJ) == []
    assert "Duas chamadas" in _ferramenta(
        cliente,
        "ia",
        "anotar_processos",
        fonte="x",
        itens=[{"numero": CNJ, "campo": "risco", "valor": 1}],
        ligacoes=corpo["itens"],
    ).replace("Faça duas", "Duas")
    assert "pede fonte e itens" in _ferramenta(cliente, "ia", "anotar_processos")


def test_o_cliente_so_ve_a_correcao_do_que_e_dele(cliente: Cliente) -> None:
    """A ligação feita à mão não está na ficha que ele lê: contar a ele que ela existe revelaria
    um processo de outra pessoa."""
    _semear(cliente)
    _capa(cliente, SOLTO)
    _ligar(cliente, CNJ)
    corrigir(cliente, CNJ, SOLTO, "apenso", motivo="mesma cobrança")
    corrigir(cliente, CNJ, FORA, "apenso")
    a = emitir(cliente)

    def ver(rota: str) -> dict[str, Any]:
        r = cliente.http.get(f"/v1/entidades/{CNJ}{rota}", headers=headers(a))
        assert r.status_code == 200, r.text
        dados: dict[str, Any] = r.json()
        assert SOLTO not in r.text and FORA not in r.text and "mesma cobrança" not in r.text
        return dados

    assert [x["numero"] for x in ver("?formato=json")["ligados"]] == [AGRAVO]
    assert [x["numero"] for x in ver("?formato=simples")["ligados"]] == [AGRAVO]
    assert [x["numero"] for x in ver("/caso")["itens"]] == [CNJ, AGRAVO]
    # Separado some também para ele, e ele não fica sabendo que alguém mexeu.
    corrigir(cliente, CNJ, AGRAVO, "separado")
    nota = ver("?formato=json")
    assert nota["ligados"] == [] and "separados" not in nota
    _ligar(cliente, SOLTO)
    r = cliente.http.get(f"/v1/entidades/{CNJ}?formato=simples", headers=headers(a)).json()
    assert [(x["numero"], x["certeza"]) for x in r["ligados"]] == [(SOLTO, "equipe")]


# --- O caso inteiro (D-227) -------------------------------------------------------------------


def _caso(cliente: Cliente, cnj: str, papel: str = "ia", **filtros: Any) -> dict[str, Any]:
    r = cliente.get(f"/v1/entidades/{cnj}/caso", papel, params=filtros)
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def _corrente(cliente: Cliente, quantos: int) -> list[str]:
    """Cada um informa o seguinte como recurso."""
    nomes = [base.numero(700 + i) for i in range(quantos + 1)]
    for a, b in pairwise(nomes):
        _capa(cliente, a, (b, "Recurso"))
    return nomes


def test_o_caso_vai_ate_tres_niveis_e_nao_repete(cliente: Cliente) -> None:
    n = _corrente(cliente, 5)
    _capa(cliente, n[2], (n[3], "Recurso"), (n[0], "Recurso"))  # volta ao começo
    c = _caso(cliente, n[0])
    assert [(x["numero"], x["nivel"], x["de"]) for x in c["itens"]] == [
        (n[0], 0, None),
        (n[1], 1, n[0]),
        (n[2], 1, n[0]),
        (n[3], 2, n[2]),
        (n[4], 3, n[3]),
    ]
    assert c["itens"][3]["classe"] == "Procedimento Comum Cível" and not c["cortado"]
    assert [x["numero"] for x in _caso(cliente, n[0], niveis=1)["itens"]] == n[:3]
    assert cliente.get(f"/v1/entidades/{n[0]}/caso?niveis=4", "ia").status_code == 422
    # Do último, que nem ficha tem, não há caso; do penúltimo, sobe pelos mesmos passos.
    assert cliente.get(f"/v1/entidades/{n[5]}/caso", "ia").status_code == 404
    fim = _caso(cliente, n[4])
    assert [x["numero"] for x in fim["itens"]] == [n[i] for i in (4, 5, 3, 2, 0, 1)]
    assert fim["fora_da_base"] == 1


def test_prevencao_citada_no_texto_nao_puxa_outro_caso(cliente: Cliente) -> None:
    outro, recurso_do_outro = base.numero(620), base.agravo_de(921)
    _capa(cliente, outro, (recurso_do_outro, "Recurso"))
    texto = {"movimentos": [{"id": "1", "data_hora": "2024-06-01T00:00:00", "descricao": ""}]}
    texto["movimentos"][0]["descricao"] = f"distribuído por dependência ao processo {outro}"
    _capa(cliente, SOLTO)
    base.gravar(cliente, [("eproc", SOLTO, "movimentacao", texto)])
    assert [x["numero"] for x in _caso(cliente, SOLTO)["itens"]] == [SOLTO, outro]
    corrigir(cliente, SOLTO, outro, "apenso")  # alguém conferiu: agora segue
    assert [x["numero"] for x in _caso(cliente, SOLTO)["itens"]] == [SOLTO, outro, recurso_do_outro]


def test_o_caso_tem_teto(cliente: Cliente) -> None:
    pai, filhos = base.numero(800), [base.numero(810 + i) for i in range(MAX_CASO + 5)]
    base.gravar(
        cliente,
        [
            (
                "eproc",
                n,
                "capa",
                {
                    "classe": "Apelação",
                    "processos_relacionados": [{"numero": pai, "tipo_relacao": "Originário"}],
                },
            )
            for n in filhos
        ],
    )
    _capa(cliente, pai)
    c = _caso(cliente, pai)
    assert c["total"] == len(c["itens"]) == MAX_CASO and c["cortado"]
    assert "Há mais" in _ferramenta(cliente, "ia", "obter_processos", numeros=pai, formato="caso")


def test_o_cliente_so_passa_pelos_processos_dele(cliente: Cliente) -> None:
    n = _corrente(cliente, 4)
    _ligar(cliente, n[0])
    a = emitir(cliente)

    def ver(cnj: str) -> httpx.Response:
        return cliente.http.get(f"/v1/entidades/{cnj}/caso", headers=headers(a))

    r = ver(n[0]).json()
    # O número que a ficha dele cita aparece; o que está depois, na ficha de outro, não.
    assert [x["numero"] for x in r["itens"]] == n[:2]
    assert r["itens"][1]["na_base"] is False and "classe" not in r["itens"][1]
    assert ver(n[1]).status_code == 404
    _ligar(cliente, n[1])
    assert [x["numero"] for x in ver(n[0]).json()["itens"]] == n[:3]
    visao(cliente, "b", "cliente_b")
    assert cliente.get(f"/v1/entidades/{n[0]}/caso", "leitor_b").status_code == 404


# --- Pedir o que falta (D-228) ----------------------------------------------------------------


def test_o_caso_no_mcp_diz_como_pedir_o_que_falta(cliente: Cliente) -> None:
    n = _corrente(cliente, 2)
    corrigir(cliente, n[0], FORA, "apenso")
    texto = _ferramenta(cliente, "ia", "obter_processos", numeros=[n[0]], formato="caso")
    linhas = texto.splitlines()
    assert linhas[0] == f"Caso de {n[0]}: 4 processo(s), 2 fora da base."
    assert f"- {n[0]}: este processo. Procedimento Comum Cível" in texto
    assert any(x.startswith(f"    - {n[2]}: recurso de {n[1]}") for x in linhas)
    assert f'pedir_capturas(numeros=["{n[2]}", "{FORA}"], aplicar=true)' in texto
    # Ver não pede nada nem cria ficha.
    assert cliente.get("/v1/pedidos", "ia").json()["pedidos"] == []
    assert cliente.get(f"/v1/entidades/{FORA}", "ia").status_code == 404
    assert "um processo por vez" in _ferramenta(
        cliente, "ia", "obter_processos", numeros=n, formato="caso"
    )
    _ligar(cliente, n[0])
    com, sem = emitir(cliente, pedidos="revisar"), emitir(cliente, "a", pedidos="nao")
    visto = chamar(cliente, com, "obter_processos", numeros=n[0], formato="caso")
    assert f'solicitar_captura(numeros=["{n[1]}"])' in visto and FORA not in visto
    visto = chamar(cliente, sem, "obter_processos", numeros=n[0], formato="caso")
    assert n[1] in visto and "Para capturar" not in visto


def test_o_botao_pede_o_ligado_pelo_caminho_de_quem_pede(cliente: Cliente) -> None:
    """O que o painel manda ao clicar em "pedir captura"."""
    _semear(cliente)
    _capa(cliente, SOLTO, (FORA, "Recurso"))
    corpo = {"numeros": [FORA], "formato": "nenhum", "atualizar": True}
    [item] = cliente.post("/v1/processos", "curador", json=corpo).json()["itens"]
    assert item["situacao"] == "capturando"
    _ligar(cliente, SOLTO)
    a = emitir(cliente, pedidos="revisar")
    r = cliente.http.post("/v1/processos", headers=headers(a), json=corpo)
    [item] = r.json()["itens"]
    assert item["situacao"] in ("em_analise", "capturando"), r.text  # o curador decide, como sempre


# --- Consulta lenta (D-229) -------------------------------------------------------------------

ROTA = "/v1/entidades/{entidade:path}"


def _vezes(m: telemetria.Medidor, n: int, em: float, ms: float = 1_500, **k: Any) -> list[Any]:
    dados = {"metodo": "GET", "rota": ROTA, "status": 200} | k
    return [m.lenta(ms=ms + i, agora=em + i, **dados) for i in range(n)]


def test_cinco_vezes_em_uma_hora_e_uma_nota_por_dia() -> None:
    m = telemetria.Medidor()
    *antes, quinta = _vezes(m, 5, 10_000_000)
    assert antes == [None] * 4
    assert quinta == {
        "rota": f"GET {ROTA}",
        "vezes": 5,
        "em_minutos": 0,
        "media_ms": 1502,
        "pior_ms": 1504,
    }
    assert not any(_vezes(m, 20, 10_000_100))  # no mesmo dia, não repete
    assert sum(x is not None for x in _vezes(m, 9, 10_000_100 + 86_400)) == 1


@pytest.mark.parametrize(
    "caso",
    [
        {"ms": 900},
        {"metodo": "POST"},  # gravar em lote demora por natureza
        {"status": 503},  # erro interno já tem o aviso dele
        {"rota": "/v1/telemetria"},
        {"rota": "/v1/operacao/kit"},
        {"rota": "/ui"},
    ],
)
def test_o_que_nao_e_consulta_lenta(caso: dict[str, Any]) -> None:
    m = telemetria.Medidor()
    assert not any(_vezes(m, 9, 10_000_000, **caso))


def test_devagar_e_sempre_nao_conta_como_varias_vezes() -> None:
    m = telemetria.Medidor()
    dados = {"metodo": "GET", "rota": ROTA, "status": 200, "ms": 2_000.0}
    assert not any(m.lenta(agora=10_000_000 + i * 1_000, **dados) for i in range(9))


def test_a_consulta_lenta_vira_problema_sem_dado_do_processo(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    _semear(cliente)
    monkeypatch.setattr(telemetria, "LENTA_MS", -1)
    for _ in range(6):
        cliente.get(f"/v1/entidades/{CNJ}", "ia")

    def lentos() -> list[dict[str, Any]]:
        r = cliente.get("/v1/sinais?categoria=lento", "ia").json()
        itens: list[dict[str, Any]] = [s for s in r["sinais"] if ROTA + " " in s["texto"]]
        return itens

    limite = time.time() + 5
    while not (achados := lentos()) and time.time() < limite:
        time.sleep(0.02)
    [s] = achados
    assert s["texto"] == f"GET {ROTA} passou de 1 segundo várias vezes"
    assert (s["papel"], s["quem"], s["vezes"]) == ("sistema", "sistema", 1)
    assert s["entidade"] is None and CNJ not in str(s) and s["contexto"]["vezes"] == 5
    # No dia seguinte, ainda lenta: soma no mesmo problema em vez de abrir outro.
    cliente.http.app.state.medidor.rotas[f"GET {ROTA}"].anotada_em = 0  # type: ignore[attr-defined]
    cliente.get(f"/v1/entidades/{CNJ}", "ia")
    while lentos()[0]["vezes"] < 2 and time.time() < limite:
        time.sleep(0.02)
    [s] = lentos()
    assert s["vezes"] == 2
    visto = _ferramenta(cliente, "ia", "listar_sinais")
    assert "passou de 1 segundo" in visto and CNJ not in visto
