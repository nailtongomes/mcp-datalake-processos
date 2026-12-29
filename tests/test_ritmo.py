"""Faixa lenta e fila de trabalho (D-299), aviso de má configuração (D-300), último acesso de cada
ficha (D-301) e previsão de crescimento (D-302)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import date, timedelta
from functools import wraps
from typing import Any

import pytest
from sqlalchemy import insert, select

from datalake import crescimento, ritmo, telemetria
from datalake.api.fila import CLIENTE, FUNDO, PAINEL, FilaDeTrabalho
from datalake.ritmo import Ritmo
from datalake.schema import leituras, tamanhos
from datalake.travas import NUMERO

from .conftest import Cliente, cabecalho, fixture_texto
from .test_travas import _mcp_todo

HTML = fixture_texto("pje_capa_html/caso_basico.html")
CNJ = NUMERO.findall(HTML.encode())[0].decode()
GB = 1024**3


def em_laco(teste: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    @wraps(teste)
    def rodar(*args: Any, **kwargs: Any) -> None:
        asyncio.run(teste(*args, **kwargs))

    return rodar


@pytest.fixture
def relogio(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """O tempo que o teste manda: some segundos em ``[0]``."""
    agora = [1_800_000_000.0]
    monkeypatch.setattr(ritmo.time, "time", lambda: agora[0])
    return agora


# --- Faixa lenta ----------------------------------------------------------------------------------


def test_passar_do_limite_atrasa_cada_vez_mais_e_volta_sozinho(relogio: list[float]) -> None:
    r = Ritmo(10)
    esperas = [r.chamou("a", "a") for _ in range(31)]
    assert esperas[:10] == [0.0] * 10
    atrasos = [e for e in esperas[10:30] if e is not None]
    assert len(atrasos) == 20 and atrasos == sorted(atrasos) and 0.25 < atrasos[0] < 1
    assert atrasos[-1] == ritmo.MAIOR and esperas[30] is None, "três vezes o limite: recusa"
    assert r.lento("a") and "próximo minuto" in r.avisos("a")[0] and r.a_ver() == []
    assert not r.lento("b") and r.avisos("b") == [], "o vizinho não sente"
    relogio[0] += 60
    assert not r.lento("a") and r.chamou("a", "a") == 0.0
    [x] = r.listar()
    assert (x["chamadas"], x["pico_minuto"], x["atrasadas"], x["recusadas"]) == (32, 31, 20, 1)


def test_quem_passa_sempre_fica_lento_ate_sossegar(relogio: list[float]) -> None:
    r = Ritmo(5)
    for _ in range(ritmo.REINCIDE):
        relogio[0] += 60
        for _ in range(6):
            r.chamou("a", "a")
    relogio[0] += 60
    assert r.chamou("a", "a") == ritmo.CASTIGO, "mesmo dentro do limite"
    assert "10 minutos dentro do limite" in r.avisos("a")[0]
    assert [x["conta"] for x in r.a_ver()] == ["a"]
    relogio[0] += 60 * ritmo.SOSSEGO
    assert r.chamou("a", "a") == 0.0 and r.a_ver() == []
    # Volta a passar: a hora ainda lembra. O curador libera na hora.
    for _ in range(6):
        r.chamou("a", "a")
    assert r.lento("a")
    r.liberar("a")
    r.liberar("ninguém")
    assert not r.lento("a") and r.chamou("a", "a") == 0.0


def test_sem_limite_ninguem_fica_lento() -> None:
    r = Ritmo(0)
    assert {r.chamou("a", "a") for _ in range(100)} == {0.0} and not r.lento("a")


# --- Fila de trabalho -----------------------------------------------------------------------------


async def _ordem(chamadas: list[tuple[int, str]], fila: FilaDeTrabalho) -> list[str]:
    """A ordem em que trabalham as que chegaram com a fila cheia."""
    ordem: list[str] = []
    solta = asyncio.Event()

    async def ocupar() -> None:
        async with fila.vez(PAINEL, "x"):
            await solta.wait()

    async def chamar(grupo: int, quem: str) -> None:
        async with fila.vez(grupo, quem):
            ordem.append(quem)

    presas = [asyncio.create_task(ocupar()) for _ in range(fila.JUNTAS)]
    await asyncio.sleep(0)
    espera = [asyncio.create_task(chamar(*c)) for c in chamadas]
    await asyncio.sleep(0)
    assert ordem == []
    solta.set()
    await asyncio.gather(*presas, *espera)
    assert fila._livres == fila.JUNTAS and not any(fila._grupos)
    return ordem


@em_laco
async def test_o_painel_passa_na_frente_e_cada_cliente_tem_a_sua_vez(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(FilaDeTrabalho, "CURTA", 60)
    chegaram = [(FUNDO, "robo"), *[(CLIENTE, "a")] * 3, (CLIENTE, "b"), (PAINEL, "curador")]
    ordem = await _ordem(chegaram, FilaDeTrabalho())
    assert ordem == ["curador", "a", "b", "a", "robo", "a"], "quatro seguidas, e entra o do fundo"


@em_laco
async def test_chamada_demorada_devolve_a_vez(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FilaDeTrabalho, "CURTA", 0.01)
    fila = FilaDeTrabalho()
    fim = asyncio.Event()

    async def demorada() -> None:
        async with fila.vez(CLIENTE, "a"):
            await fim.wait()

    longas = [asyncio.create_task(demorada()) for _ in range(5)]
    await asyncio.sleep(0)
    async with asyncio.timeout(5), fila.vez(CLIENTE, "b"):
        assert not any(t.done() for t in longas)
    fim.set()
    await asyncio.gather(*longas)
    assert fila._livres == fila.JUNTAS


@em_laco
async def test_quem_desiste_nao_leva_a_vez_embora(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FilaDeTrabalho, "CURTA", 60)
    monkeypatch.setattr(FilaDeTrabalho, "JUNTAS", 1)
    fila = FilaDeTrabalho()

    async def chamar() -> str:
        async with fila.vez(CLIENTE, "a"):
            return "feita"

    async with fila.vez(CLIENTE, "x"):
        desiste, recebe, fica = (asyncio.create_task(chamar()) for _ in range(3))
        await asyncio.sleep(0)
        desiste.cancel()  # antes de a vez chegar
        await asyncio.sleep(0)
    recebe.cancel()  # a vez já é dela, mas ela ainda não acordou
    assert await fica == "feita"
    assert fila._livres == 1 and not any(fila._grupos)


# --- Cliente mal configurado ----------------------------------------------------------------------


def test_mesmo_erro_em_laco_e_mesma_pergunta_sem_mudanca(relogio: list[float]) -> None:
    r = Ritmo(0)
    r.respondeu("ninguém", "GET /x", "/x", 422, None)
    r.chamou("a", "a")
    envio, ficha = "POST /v1/processos", "GET /v1/entidades/{entidade:path}"
    for _ in range(ritmo.MESMO_ERRO - 1):
        r.respondeu("a", envio, "/v1/processos?", 422, None)
    assert r.avisos("a") == []
    r.respondeu("a", envio, "/v1/processos?", 422, None)
    assert "deu erro 422 30 vezes seguidas" in r.avisos("a")[0]
    r.respondeu("a", envio, "/v1/processos?", 201, None)
    assert r.avisos("a") == [], "acertou: não é laço"
    # Perguntar por muitos números que a base não tem é uso normal; pelo mesmo, não.
    for i in range(100):
        r.respondeu("a", ficha, f"/v1/entidades/{i}", 404, "9")
    assert r.avisos("a") == []
    for _ in range(ritmo.MESMO_ERRO):
        r.respondeu("a", ficha, "/v1/entidades/7", 404, "9")
    assert "erro 404" in r.avisos("a")[0]
    r.liberar("a")
    for n in range(ritmo.MESMA_PERGUNTA * 3):
        r.respondeu("a", ficha, "/v1/entidades/1", 200, f"versao-{n // 150}")
        r.respondeu("a", ficha, "/v1/entidades/1", 304, None)
    assert r.avisos("a") == [], "a resposta mudou no caminho, e o 304 é o jeito certo"
    for _ in range(ritmo.MESMA_PERGUNTA):
        r.respondeu("a", ficha, "/v1/entidades/1", 200, "igual")
    [aviso] = r.avisos("a")
    assert "200 vezes" in aviso and "/v1/eventos" in aviso
    assert r.a_ver() == [{"conta": "a", "quem": "a", "motivos": [aviso]}]
    relogio[0] += ritmo.VALE + 1
    assert r.avisos("a") == [], "parou: o aviso some"


def test_quem_pergunta_devagar_nao_e_avisado(relogio: list[float]) -> None:
    r = Ritmo(0)
    r.chamou("a", "a")
    for _ in range(ritmo.MESMA_PERGUNTA * 2):  # a cada minuto, por horas: um painel aberto
        relogio[0] += 60
        r.respondeu("a", "GET /v1/entidades", "/v1/entidades", 200, "igual")
    assert r.avisos("a") == []


def test_o_que_se_lembra_tem_teto() -> None:
    r = Ritmo(0)
    r.chamou("a", "a")
    for i in range(ritmo.PERGUNTAS + 50):
        r.respondeu("a", "GET /x", f"/x/{i}", 200, "igual")
        r.respondeu("a", "GET /x", f"/y/{i}", 404, None)
    q = r._quem["a"]
    assert len(q.perguntas) == ritmo.PERGUNTAS and len(q.erros) == ritmo.ERROS


def test_o_aviso_chega_ao_cliente_e_ao_curador(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ritmo, "MESMO_ERRO", 3)
    errado = "/v1/eventos?limite=0"
    for _ in range(4):
        r = cliente.get(errado, "leitor_a")
        assert r.status_code == 422
    aviso = r.headers["x-datalake-aviso"]
    assert aviso.isascii() and "deu erro 422 3 vezes seguidas" in aviso
    eu = cliente.get("/v1/quem-sou", "leitor_a").json()
    assert "leia o motivo em detail" in eu["avisos"][0]
    assert "Aviso do Datalake: GET /v1/eventos" in _mcp_todo(
        cliente, cabecalho("leitor_a"), "buscar_processos"
    )
    assert "x-datalake-aviso" not in cliente.get("/v1/quem-sou", "leitor_b").headers

    def em_hoje(papel: str) -> list[dict[str, Any]]:
        itens = cliente.get("/v1/curadoria/hoje", papel).json()["itens"]
        return [i for i in itens if i["tipo"] == "clientes_fora_do_ritmo"]

    [i] = em_hoje("curador")
    assert (i["para"], i["total"]) == ("curador", 1) and "422" in i["exemplos"][0]["o_que"]
    assert em_hoje("ia")[0]["exemplos"] == [], "a IA não vê de quem é"
    clientes = cliente.get("/v1/telemetria/consumo").json()["clientes"]
    [a] = [x for x in clientes if x["conta"] == "a"]
    assert a["situacao"] == "normal" and len(a["avisos"]) == 1
    # O curador fecha o aviso; o acesso da equipe é pelo token.
    h = cabecalho("curador")
    [robo] = [x["conta"] for x in clientes if x["conta"].startswith("token:")][:1]
    for conta in ("a", robo):
        r = cliente.http.put(f"/v1/travas/{conta}", headers=h, json={"acao": "liberar"})
        assert r.status_code == 200, r.text
    assert em_hoje("curador") == []


# --- Último acesso de cada ficha ------------------------------------------------------------------


def _lidas(c: Cliente) -> dict[str, str]:
    async def ler() -> dict[str, str]:
        await c.servicos.leituras.gravar(c.servicos.db)
        async with c.servicos.db.leitura() as conn:
            return {r.entidade: r.dia for r in await conn.execute(select(leituras))}

    lidas: dict[str, str] = c.http.portal.call(ler)  # type: ignore[union-attr]
    return lidas


def test_abrir_a_ficha_marca_o_dia_e_a_lista_nao(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    cliente.get("/v1/entidades")
    cliente.get("/v1/entidades/0800009-10.2026.8.20.0001")
    assert _lidas(cliente) == {}, "listar e não achar não é abrir"
    monkeypatch.setattr(crescimento, "hoje", lambda: "2026-01-02")
    assert cliente.get(f"/v1/entidades/{CNJ.replace('-', '').replace('.', '')}").status_code == 200
    assert _lidas(cliente) == {CNJ: "2026-01-02"}
    cliente.get(f"/v1/entidades/{CNJ}/andamentos")
    assert not cliente.servicos.leituras._novas, "uma gravação por ficha e por dia"
    monkeypatch.setattr(crescimento, "hoje", lambda: "2026-01-03")
    cliente.get(f"/v1/fichas?numeros={CNJ}")
    assert _lidas(cliente) == {CNJ: "2026-01-03"}


# --- Crescimento ----------------------------------------------------------------------------------


def _medidas(dias: int, por_dia: int, comeco: int = GB) -> list[tuple[str, int, int]]:
    d0 = date(2026, 1, 1)
    return [((d0 + timedelta(i)).isoformat(), comeco + i * por_dia, i * 10) for i in range(dias)]


def test_previsao_conta_as_copias() -> None:
    assert crescimento.prever([], 10 * GB, 0, 0) == {}
    pouco = crescimento.prever(_medidas(5, GB), 10 * GB, 0, 0)
    assert pouco == {"em_uso_bytes": 5 * GB, "medindo_ha_dias": 4}, "é cedo para prever"
    p = crescimento.prever(_medidas(11, GB // 10), 12 * GB, 0, 0)
    assert p["por_mes_bytes"] == pytest.approx(3 * GB, rel=0.01) and p["processos_por_mes"] == 300
    assert p["dias_ate_encher"] == 120
    # Sete cópias com metade do tamanho: cresce 4,5 vezes mais rápido.
    p = crescimento.prever(_medidas(11, GB // 10), 12 * GB, GB, 7)
    assert p["dias_ate_encher"] == 27
    for parada in (_medidas(11, 0), _medidas(11, -GB // 100)):
        assert "dias_ate_encher" not in crescimento.prever(parada, 12 * GB, 0, 0)
    assert "dias_ate_encher" not in crescimento.prever(_medidas(11, GB), None, 0, 0)


@pytest.mark.parametrize(("dias", "gravidade"), [(91, None), (90, "media"), (15, "alta")])
def test_disco_que_vai_encher_avisa_antes(dias: int, gravidade: str | None) -> None:
    aviso = telemetria._disco_enche({"crescimento": {"dias_ate_encher": dias, "por_mes_bytes": GB}})
    assert (aviso and aviso["gravidade"]) == gravidade
    assert telemetria._disco_enche({}) is None


def test_o_tamanho_do_dia_fica_guardado(cliente: Cliente) -> None:
    db = cliente.servicos.db
    chamar = cliente.http.portal.call  # type: ignore[union-attr]
    for _ in range(2):  # repetir no dia não duplica
        medida = chamar(crescimento.medir, db)
    assert medida["banco"] > 100_000

    async def ontem() -> None:
        inicio = date.fromisoformat(crescimento.hoje()) - timedelta(20)
        async with db.escrita() as conn:
            antes = {"dia": inicio.isoformat(), "banco": 50_000, "processos": 0}
            await conn.execute(insert(tamanhos), antes)

    chamar(ontem)
    cliente.servicos.leituras.abriu([CNJ])
    chamar(cliente.servicos.leituras.gravar, db)
    infra = cliente.get("/v1/telemetria").json()["infra"]
    assert infra["crescimento"]["medindo_ha_dias"] == 20
    assert infra["crescimento"]["por_mes_bytes"] == round((medida["banco"] - 50_000) / 20 * 30)
    assert infra["leituras"]["abertas_30d"] == infra["leituras"]["abertas_180d"] == 1
    assert infra["leituras"]["desde"] is not None
