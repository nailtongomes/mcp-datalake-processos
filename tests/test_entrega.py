"""Pedir e receber numa chamada (D-115), o que falta e a ficha simples (D-116), manter atualizado
(D-117) e o robô modelo."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, update

from datalake import acompanhar, entrega, faltas
from datalake.api import contrato, obter
from datalake.api.auth import (
    CONTRIBUIR_COMPARTILHADO,
    ESCRITAS_COMPARTILHADAS,
    LEITURAS_COMPARTILHADAS,
)
from datalake.api.consumir import Datalake
from datalake.api.robo import (
    Inexistente,
    NaoEncontrado,
    Pagina,
    Pdf,
    Robo,
    SemAcesso,
    capturar,
)
from datalake.api.robo import main as robo_main
from datalake.atendimento import Presenca
from datalake.config import Settings
from datalake.db import migrate
from datalake.schema import brutos
from datalake.schema import pedidos as fila
from datalake.servicos import Servicos
from datalake.simples import ficha_simples

from .conftest import TOKENS, Cliente, cabecalho, desfazer_ate_0027
from .test_agentes import _conflito
from .test_autonomia import _cnj, chamar, responder
from .test_compartilhamentos import FILA, headers
from .test_consumo_cliente import abertos, emitir, pedir, visao
from .test_esteira import CNJ, HTML
from .test_mcp import OUTRO, _base, _ferramenta

URL = "/v1/processos"
REGRAS = "/v1/acompanhamentos"
FORA = _cnj(1)
DIA = 86_400


def obter_(c: Cliente, h: dict[str, str], *numeros: str, **extra: Any) -> dict[str, Any]:
    r = c.http.post(URL, headers=h, json={"numeros": list(numeros), **extra})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def um(c: Cliente, h: dict[str, str], numero: str, **extra: Any) -> dict[str, Any]:
    (item,) = obter_(c, h, numero, **extra)["itens"]
    return dict(item)


def todos_pedidos(c: Cliente) -> int:
    async def contar() -> int:
        async with c.servicos.db.leitura() as conn:
            return int(await conn.scalar(select(func.count()).select_from(fila)) or 0)

    n: int = c.http.portal.call(contar)  # type: ignore[union-attr]
    return n


def executar(c: Cliente, comando: Any) -> None:
    async def rodar() -> None:
        async with c.servicos.db.escrita() as conn:
            await conn.execute(comando)

    c.http.portal.call(rodar)  # type: ignore[union-attr]


def envelhecer(c: Cliente, dias: float) -> None:
    """Como se tudo o que a base tem tivesse chegado há ``dias``."""
    quando = time.time() - dias * DIA
    executar(c, update(brutos).values(ultimo_recebimento=quando, recebido_em=quando))
    executar(
        c,
        update(fila)
        .where(fila.c.estado.not_in(("aberto", "reservado")))
        .values(atualizado_em=quando, atendido_em=quando),
    )


def capturar_capa(c: Cliente, numero: str) -> None:
    c.enviar(f"tjrn-pje-1g:{numero}:capa", HTML.replace(CNJ, numero))
    c.processar()


# --- Pedir e receber numa chamada -------------------------------------------------------------


def test_do_pedido_a_ficha_com_a_mesma_chamada(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    r = um(cliente, h, FORA, pecas=["capa"])
    assert r["situacao"] == "capturando" and "ficha" not in r
    assert r["pedidos"] == [
        {
            "peca": "capa",
            "situacao": "capturando",
            "previsao": None,
            "parada": True,
            "motivo": "na fila, mas nenhum robô está atendendo este tribunal agora",
        }
    ]
    assert abertos(cliente) == [(FORA, "capa")]
    # Repetir acompanha: nem pedido novo, nem protocolo novo.
    assert um(cliente, h, FORA, pecas=["capa"]) == r
    assert todos_pedidos(cliente) == 1
    capturar_capa(cliente, FORA)
    pronto = um(cliente, h, FORA, pecas=["capa"])
    assert pronto["situacao"] == "pronto" and pronto["ficha"]["numero"] == FORA
    assert todos_pedidos(cliente) == 1


def test_ficha_velha_vem_junto_enquanto_a_nova_nao_chega(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    assert um(cliente, h, CNJ, pecas=["capa"])["situacao"] == "pronto"
    envelhecer(cliente, 10)
    assert um(cliente, h, CNJ, pecas=["capa"], max_dias=30)["situacao"] == "pronto"
    assert not abertos(cliente)
    r = um(cliente, h, CNJ, pecas=["capa"])
    assert r["situacao"] == "capturando" and r["ficha"]["dados"]["classe"]
    # A captura idêntica à anterior também conta como nova: o tribunal foi conferido.
    capturar_capa(cliente, CNJ)
    assert um(cliente, h, CNJ, pecas=["capa"])["situacao"] == "pronto"


def test_prazo_menor_que_o_padrao_chega_ao_robo(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    envelhecer(cliente, 3)
    assert um(cliente, h, CNJ, pecas=["capa"], max_dias=1)["situacao"] == "capturando"
    assert abertos(cliente) == [(CNJ, "capa")]


def test_acervo_antigo_e_reanalise_nao_deixam_em_dia(cliente: Cliente) -> None:
    _base(cliente)
    h = cabecalho("ia")
    capa = HTML.replace(CNJ, FORA)
    antiga = {"historico": True, "capturado_em": "2020-01-02T00:00:00Z"}
    cliente.enviar(f"tjrn-pje-1g:{FORA}:capa", capa, **antiga)
    cliente.processar()
    r = um(cliente, h, FORA, pecas=["capa"])
    assert r["situacao"] == "capturando" and r["ficha"]["numero"] == FORA
    envelhecer(cliente, 10)
    r = cliente.post(f"/v1/entidades/{CNJ}/reanalisar", json={"aplicar": True})
    assert r.status_code == 200, r.text
    cliente.processar()
    assert um(cliente, h, CNJ, pecas=["capa"])["situacao"] == "capturando"


def test_falha_recente_nao_vira_pedido_a_cada_consulta(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    um(cliente, h, FORA, pecas=["peticao_inicial"])
    responder(cliente, FORA, "sem_acesso")
    for _ in range(3):
        r = um(cliente, h, FORA, pecas=["peticao_inicial"])
        assert r["situacao"] == "nao_deu" and "sem acesso" in r["pedidos"][0]["motivo"]
    assert todos_pedidos(cliente) == 1
    insiste = um(cliente, h, FORA, pecas=["peticao_inicial"], atualizar=True)
    assert insiste["situacao"] == "capturando" and todos_pedidos(cliente) == 2
    # Insistir com o robô já trabalhando não empilha.
    um(cliente, h, FORA, pecas=["peticao_inicial"], atualizar=True)
    assert todos_pedidos(cliente) == 2
    responder(cliente, FORA, "sem_acesso")
    envelhecer(cliente, 8)
    assert um(cliente, h, FORA, pecas=["peticao_inicial"])["situacao"] == "capturando"


def test_processo_de_outro_entra_na_carteira_ao_pedir(cliente: Cliente) -> None:
    """A base tem e está em dia, mas não era dele: vem na mesma chamada, sem captura nova."""
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    r = um(cliente, h, OUTRO, pecas=["capa"])
    assert r["situacao"] == "pronto" and r["ficha"]["numero"] == OUTRO
    assert not abertos(cliente)


def test_cliente_que_nao_pede_recebe_o_que_ha(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente))
    r = obter_(cliente, h, CNJ, OUTRO, FORA, pecas=["capa"])
    do_a, de_outro, inexistente = r["itens"]
    assert do_a["situacao"] == "pronto" and do_a["ficha"]
    # Existir na carteira de outro e não existir são a mesma resposta (D-107).
    assert {**de_outro, "numero": ""} == {**inexistente, "numero": ""}
    assert de_outro["situacao"] == "nao_deu" and "não pede captura" in str(de_outro)
    assert todos_pedidos(cliente) == 0 and not cliente.get(FILA, "ia").json()["itens"]


def test_revisao_passa_pela_equipe(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, solicitar=True))
    r = um(cliente, h, FORA, pecas=["copia_integral"])
    assert r["situacao"] == "em_analise" and not abertos(cliente)
    um(cliente, h, FORA, pecas=["copia_integral"])
    (item,) = cliente.get(FILA, "ia").json()["itens"]
    cliente.post(f"{FILA}/{item['id']}/decidir", "ia", json={"acao": "recusar"}).raise_for_status()
    r = um(cliente, h, FORA, pecas=["copia_integral"])
    assert r["situacao"] == "nao_deu" and "recusado" in r["pedidos"][0]["motivo"]


def test_varios_com_erro_no_meio(cliente: Cliente) -> None:
    _base(cliente)
    visao(cliente, "a", "extra")
    h = headers(emitir(cliente, pedidos="direto"))
    errado = "0801234-99.2024.8.20.0001"
    r = obter_(cliente, h, CNJ, errado, FORA, pecas=["capa"], formato="resumo")
    assert r["contagem"] == {"pronto": 1, "invalido": 1, "nao_deu": 1}
    assert "dígito" in r["itens"][1]["motivo"]
    # Duas etiquetas: só o que precisava ser pedido fica esperando a escolha.
    assert "etiqueta" in r["itens"][2]["pedidos"][0]["motivo"] and not abertos(cliente)
    assert um(cliente, h, FORA, pecas=["capa"], etiqueta="extra")["situacao"] == "capturando"
    assert cliente.http.post(URL, headers=h, json={"numeros": []}).status_code == 422
    corpo = {"numeros": [CNJ], "pecas": ["inventada"]}
    assert cliente.http.post(URL, headers=h, json=corpo).status_code == 422
    assert cliente.http.post(URL, headers=cabecalho("robo"), json=corpo).status_code == 403


def test_formatos_e_teto(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(cliente)
    h = cabecalho("ia")
    assert um(cliente, h, CNJ, pecas=["capa"], formato="md")["ficha"].startswith("# ")
    assert "confianca" in um(cliente, h, CNJ, pecas=["capa"], formato="resumo")["ficha"]
    assert "ficha" not in um(cliente, h, CNJ, pecas=["capa"], formato="nenhum")
    monkeypatch.setattr(obter, "TETO", 100)
    r = obter_(cliente, h, CNJ, OUTRO, pecas=["capa"])
    assert r["faltam"] == [OUTRO] and "ficha" in r["itens"][0]


def test_equipe_pede_sem_solicitacao(cliente: Cliente) -> None:
    _base(cliente)
    r = um(cliente, cabecalho("ia"), FORA)
    assert [p["peca"] for p in r["pedidos"]] == ["capa", "movimentos"]
    assert r["situacao"] == "capturando" and len(abertos(cliente)) == 2
    assert not cliente.get(FILA, "ia").json()["itens"]
    corpo = {"numeros": [FORA], "etiqueta": "x"}
    assert cliente.post(URL, "ia", json=corpo).status_code == 422


def test_segredo_sem_captura_nao_gasta_robo(cliente: Cliente) -> None:
    linha = {"processo": FORA, "fonte": "certidão", "segredo de justiça": "Sim"}
    corpo = {"dados": [linha], "etiquetas": ["cliente_a"], "avisar_clientes": False}
    cliente.post("/v1/relacoes", "ia", json=corpo).raise_for_status()
    cliente.processar()
    r = um(cliente, cabecalho("ia"), FORA)
    assert r["situacao"] == "nao_deu" and "segredo" in r["pedidos"][0]["motivo"]
    assert r["ficha"]["falta"] == [] and todos_pedidos(cliente) == 0


def test_previsao_so_com_amostra() -> None:
    com_robo = Presenca([("pje", 2 * DIA, frozenset())], 2 * DIA)
    f = entrega.Fila(presenca=com_robo)
    d = entrega.descrever("capa", "encaminhada", "aberto", 0, f, sistema="pje", agora=2 * DIA)
    assert d["previsao"] is None and "mais tempo que o normal" in d["motivo"]
    assert "parada" not in d
    f = entrega.Fila({("pje", "capa"): {"tipico_minutos": 4, "ate_minutos": 30}})
    d = entrega.descrever("capa", "encaminhada", "reservado", 0, f, sistema="pje", agora=20 * 60)
    assert d["previsao"]["tipico_minutos"] == 4 and "normal" not in d["motivo"]
    # O tempo de um tribunal não vale para outro.
    d = entrega.descrever("capa", "encaminhada", "reservado", 0, f, sistema="eproc", agora=60)
    assert d["previsao"] is None
    d = entrega.descrever("capa", "encaminhada", "atendido", 0, f, liberado=False)
    assert d["situacao"] == "em_analise" and "previsao" not in d
    assert entrega.do_conjunto(["pronto", "nao_deu", "capturando"]) == "capturando"
    assert entrega.do_conjunto([]) == "pronto"


def test_previsao_vem_das_entregas(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    numeros = [_cnj(n) for n in range(10, 15)]
    obter_(cliente, h, *numeros, pecas=["capa"])
    for n in numeros:
        capturar_capa(cliente, n)
    executar(cliente, update(fila).values(criado_em=fila.c.atendido_em - 600))
    r = um(cliente, h, FORA, pecas=["capa"])
    assert r["pedidos"][0]["previsao"] == {"tipico_minutos": 10, "ate_minutos": 10}
    (item, *_) = cliente.http.get(FILA + "?recentes=true", headers=h).json()["itens"]
    assert item["previsao"]["tipico_minutos"] == 10
    assert "estado" not in item and "captura" not in item  # interno: só a equipe vê
    assert "captura" in cliente.get(FILA, "ia").json()["itens"][0]


# --- A ficha que não existe -------------------------------------------------------------------


def test_404_sabe_que_ja_foi_pedido(cliente: Cliente) -> None:
    _base(cliente)
    a = headers(emitir(cliente, pedidos="direto"))
    b = headers(emitir(cliente, "b", pedidos="direto"))
    ficha = f"/v1/entidades/{FORA}"
    assert "/v1/processos" in cliente.http.get(ficha, headers=a).json()["proximo_passo"]
    pedir(cliente, a, FORA, "capa")
    r = cliente.http.get(ficha, headers=a)
    assert r.status_code == 404 and r.json()["situacao"] == "capturando"
    assert "já foi pedido" in r.json()["proximo_passo"]
    # Quem pediu não é assunto de outro cliente.
    assert "situacao" not in cliente.http.get(ficha, headers=b).json()
    fichas = "/v1/fichas?numeros=" + FORA
    assert cliente.http.get(fichas, headers=a).json()["itens"][0]["situacao"] == "capturando"
    assert "situacao" not in cliente.http.get(fichas, headers=b).json()["itens"][0]


@pytest.mark.parametrize("numero", ["0801234-99.2024.8.20.0001", "123", "0801234"])
def test_numero_errado_e_avisado(cliente: Cliente, numero: str) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    r = cliente.http.get(f"/v1/entidades/{numero}", headers=h)
    assert r.status_code == 422 and "CNJ" in r.text
    assert cliente.get(f"/v1/entidades/{numero}", "ia").status_code == 422
    # Nome com letras não é número errado.
    assert cliente.get("/v1/entidades/oab:RN123", "ia").status_code == 404


# --- O que falta e a ficha simples ------------------------------------------------------------


def test_faltas_da_ficha_e_da_carteira_concordam(cliente: Cliente) -> None:
    """O que a ficha diz, o que a carteira conta e o que a migração calcula dão na mesma."""
    _base(cliente)
    cliente.enviar(f"tjrn-pje-1g:{FORA}:capa", "<html>nada aqui</html>")
    linhas = [
        {"processo": _cnj(40), "fonte": "certidão", "segredo de justiça": "Sim"},
        {"processo": _cnj(41), "fonte": "busca", "classe": "Execução", "valor da causa": "10,00"},
        {"processo": _cnj(42), "fonte": "busca", "partes": "FULANO DE TAL"},
    ]
    cliente.post("/v1/relacoes", "ia", json={"dados": linhas}).raise_for_status()
    sem_cpf = {
        "numero": _cnj(43),
        "classe": "Execução",
        "orgao_julgador": "1ª Vara",
        "partes": [{"nome": "BELTRANA DE TAL", "polo": "ativo"}],
    }
    item = {"fonte": "certidao", "entidade": _cnj(43), "tipo": "capa", "dados": sem_cpf}
    r = cliente.post("/v1/classificados:lote", "ia", json={"itens": [item]}).json()
    assert not r["recusados"], r
    cliente.processar()
    nomes = [i["entidade"] for i in cliente.get("/v1/entidades?limite=100", "ia").json()["itens"]]
    assert len(nomes) == 6
    das_fichas: dict[str, set[str]] = {c: set() for c in faltas.FALTAS}
    pediveis = dict.fromkeys(faltas.FALTAS, 0)
    for nome in nomes:
        for f in cliente.get(f"/v1/entidades/{nome}", "ia").json()["falta"]:
            das_fichas[f["codigo"]].add(nome)
            pediveis[f["codigo"]] += f["peca"] is not None
    total = cliente.get("/v1/faltas", "ia").json()
    assert total["processos"] == 6 and any(das_fichas.values())
    for item in total["itens"]:
        codigo = item["codigo"]
        r = cliente.get(f"/v1/entidades?falta={codigo}&limite=100", "ia").json()["itens"]
        assert {i["entidade"] for i in r} == das_fichas[codigo], codigo
        assert item["processos"] == len(das_fichas[codigo]), codigo
        assert item["da_para_pedir"] == pediveis[codigo], codigo
    # A migração 0026 enche a tabela com SQL próprio: igual ao que a consolidação grava.
    banco = cliente.servicos.settings.arquivo_banco
    assert banco
    guardadas = "SELECT codigo, entidade, peca FROM lacunas ORDER BY 1, 2"
    with sqlite3.connect(banco) as conn:
        antes = conn.execute(guardadas).fetchall()
        conn.execute("DROP TABLE lacunas")
        conn.execute("DROP TABLE webhooks")
        conn.execute("ALTER TABLE eventos DROP COLUMN silencioso")
        conn.execute("UPDATE alembic_version SET version_num = '0025'")
        desfazer_ate_0027(conn)
    migrate(cliente.servicos.settings)
    with sqlite3.connect(banco) as conn:
        assert conn.execute(guardadas).fetchall() == antes
    assert {c for c, _, _ in antes} == {*faltas.FALTAS, "minima"}
    assert {p for _, _, p in antes} == {None, "capa", "movimentos", "peticao_inicial"}


def test_faltas_respeitam_a_carteira(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente))
    assert cliente.http.get("/v1/faltas", headers=h).json()["processos"] == 1
    alheia = cliente.http.get("/v1/faltas?etiqueta=cliente_b", headers=h).json()
    assert alheia["processos"] == 0 and all(i["processos"] == 0 for i in alheia["itens"])
    r = cliente.http.get("/v1/entidades?falta=movimentos", headers=h).json()
    assert [i["entidade"] for i in r["itens"]] == [CNJ]
    assert cliente.http.get("/v1/entidades?falta=nada", headers=h).status_code == 422


def test_ficha_simples_traz_valor_direto_e_as_fontes(cliente: Cliente) -> None:
    _base(cliente)
    completa = cliente.get(f"/v1/entidades/{CNJ}", "ia")
    r = cliente.get(f"/v1/entidades/{CNJ}?formato=simples", "ia")
    s, c = r.json(), completa.json()["consolidado"]
    assert s["dados"]["classe"] == c["campos"]["classe"]["valor"]
    assert s["fontes"]["classe"] == ["tjrn-pje-1g"] and s["dados"].keys() == s["fontes"].keys()
    assert len(s["partes"]) == len(c["listas"]["partes"])
    assert "registros" not in s and len(r.content) < len(completa.content) / 2
    # Cada formato tem o ETag dele, e o de sempre continua valendo.
    assert r.headers["ETag"] != completa.headers["ETag"]
    igual = {**cabecalho("ia"), "If-None-Match": r.headers["ETag"]}
    url = f"/v1/entidades/{CNJ}?formato=simples"
    assert cliente.http.get(url, headers=igual).status_code == 304
    varias = cliente.get(f"/v1/fichas?numeros={CNJ}&formato=simples", "ia").json()["itens"]
    assert varias[0]["ficha"]["dados"] == s["dados"]


def test_ficha_simples_mostra_quem_discorda(cliente: Cliente) -> None:
    _conflito(cliente)
    s = cliente.get(f"/v1/entidades/{CNJ}?formato=simples", "ia").json()
    (orgao,) = [d for d in s["discordam"] if d["campo"] == "orgao_julgador"]
    assert {f for v in orgao["valores"] for f in v["fontes"]} == {"tjrn-pje-1g", "jusbr"}


def test_ficha_simples_do_minimo() -> None:
    nota = {
        "entidade": CNJ,
        "consolidado": {"campos": {}, "conflitos": []},
        "tipos": [],
    }
    s = ficha_simples(nota)
    assert s["dados"] == {} and s["partes"] == [] and s["totais"]["andamentos"] == 0
    assert [f["peca"] for f in faltas.da_ficha(nota)][:1] == ["capa"]
    assert faltas.da_ficha({**nota, "entidade": "oab:RN123"}) == []


# --- Manter atualizado ------------------------------------------------------------------------


def manter(c: Cliente, papel: str = "ia", **corpo: Any) -> Any:
    return c.http.put(REGRAS, headers=cabecalho(papel), json=corpo)


def varrer(c: Cliente, agora: float | None = None) -> dict[str, int]:
    async def rodar() -> dict[str, int]:
        return await acompanhar.varrer(c.servicos.db, c.servicos.biblioteca, agora=agora)

    r: dict[str, int] = c.http.portal.call(rodar)  # type: ignore[union-attr]
    return r


def test_manter_etiqueta_atualizada(cliente: Cliente) -> None:
    _base(cliente)
    ensaio = manter(cliente, etiqueta="cliente_a", dias=30, pecas=["capa"], simular=True).json()
    assert ensaio["processos"] == 1 and ensaio["simulado"] and "id" not in ensaio
    assert cliente.get(REGRAS, "ia").json()["itens"] == []
    r = manter(cliente, etiqueta="cliente_a", dias=30, pecas=["capa"]).json()
    assert r["pedidos_agora"] == 0  # capturado agora há pouco
    assert varrer(cliente) == {"etiqueta:cliente_a": 0}
    envelhecer(cliente, 31)
    # Quem ganhou a etiqueta depois também entra.
    capturar_capa(cliente, FORA)
    envelhecer(cliente, 31)
    cliente.post("/v1/etiquetas:lote", "ia", json={"entidades": [FORA], "adicionar": ["cliente_a"]})
    assert varrer(cliente)["etiqueta:cliente_a"] in (1, 2)
    assert (CNJ, "capa") in abertos(cliente)
    antes = todos_pedidos(cliente)
    assert varrer(cliente) == {"etiqueta:cliente_a": 0} and todos_pedidos(cliente) == antes
    # O que alguém pediu passa na frente.
    assert {p["prioridade"] for p in cliente.get("/v1/pedidos", "ia").json()["pedidos"]} == {
        acompanhar.PRIORIDADE
    }
    regra = cliente.get(REGRAS, "ia").json()["itens"][0]
    assert regra["etiqueta"] == "cliente_a" and regra["ultimos_pedidos"] == 0


def test_o_que_falhou_espera_o_prazo_da_regra(cliente: Cliente) -> None:
    _base(cliente)
    r = manter(cliente, numero=FORA, dias=5, pecas=["capa"]).json()
    assert r["pedidos_agora"] == 1 and r["processos"] == 1
    responder(cliente, FORA, "sem_acesso")
    assert varrer(cliente) == {f"processo:{FORA}": 0}
    assert varrer(cliente, time.time() + 6 * DIA) == {f"processo:{FORA}": 1}


def test_regra_por_alvo_e_quem_pode(cliente: Cliente) -> None:
    _base(cliente)
    primeira = manter(cliente, numero=CNJ, dias=5).json()
    segunda = manter(cliente, numero=CNJ, dias=9).json()
    assert primeira["id"] == segunda["id"] and segunda["pecas"] == ["capa", "movimentos"]
    (regra,) = cliente.get(REGRAS, "ia").json()["itens"]
    assert regra["dias"] == 9
    assert manter(cliente, dias=5).status_code == 422
    assert manter(cliente, dias=5, numero=CNJ, etiqueta="x").status_code == 422
    assert manter(cliente, dias=5, numero="123").status_code == 422
    assert manter(cliente, dias=5, etiqueta="x", pecas=["inventada"]).status_code == 422
    for papel in ("leitor_a", "robo"):
        assert manter(cliente, papel, dias=5, numero=CNJ).status_code == 403
    url = f"{REGRAS}/{regra['id']}"
    assert cliente.http.delete(url, headers=cabecalho("ia")).json()["alvo"] == f"processo:{CNJ}"
    assert cliente.http.delete(url, headers=cabecalho("ia")).status_code == 404


def test_varredura_ignora_segredo_e_respeita_o_teto(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    linhas = [{"processo": _cnj(n), "fonte": "busca"} for n in range(60, 65)]
    linhas[0]["segredo de justiça"] = "Sim"
    corpo = {"dados": linhas, "etiquetas": ["lote"]}
    cliente.post("/v1/relacoes", "ia", json=corpo).raise_for_status()
    cliente.processar()
    monkeypatch.setattr(acompanhar, "MAX_POR_VEZ", 3)
    r = manter(cliente, etiqueta="lote", dias=30, pecas=["capa"]).json()
    assert r["processos"] == 5 and r["pedidos_agora"] == 3
    assert varrer(cliente) == {"etiqueta:lote": 1}  # o resto; o de segredo não entra
    assert _cnj(60) not in {n for n, _ in abertos(cliente)}


def test_laco_varre_e_para(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    voltas: list[int] = []

    async def falhar(*_: Any, **__: Any) -> dict[str, int]:
        voltas.append(1)
        if len(voltas) == 1:
            raise RuntimeError("banco ocupado")
        return {}

    monkeypatch.setattr(acompanhar, "varrer", falhar)
    monkeypatch.setattr(obter, "VARRER_A_CADA", 0.01)
    servicos = Servicos(settings)

    async def rodar() -> None:
        parar = asyncio.Event()
        tarefa = asyncio.create_task(obter.laco(servicos, parar))
        for _ in range(200):
            if len(voltas) >= 2:
                break
            await asyncio.sleep(0.01)
        parar.set()
        await asyncio.wait_for(tarefa, 5)

    asyncio.run(rodar())
    assert len(voltas) >= 2  # o erro da primeira não derrubou a segunda


# --- MCP --------------------------------------------------------------------------------------


def test_mcp_obter_acompanha_ate_a_ficha(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    texto = chamar(cliente, a, "obter_processos", numeros=FORA, pecas=["capa"])
    assert texto.startswith(f"{FORA}: falta capturar") and "solicitar_captura" in texto
    chamar(cliente, a, "solicitar_captura", numeros=[FORA], pecas=["capa"])
    texto = chamar(cliente, a, "obter_processos", numeros=FORA, pecas=["capa"])
    assert texto.startswith(f"{FORA}: captura pedida") and "não consulte em laço" in texto
    capturar_capa(cliente, FORA)
    texto = chamar(cliente, a, "obter_processos", numeros=[FORA], pecas=["capa"])
    assert "em dia" in texto and "Posso confiar" in texto and "Falta:" in texto
    varios = chamar(cliente, a, "obter_processos", numeros=[FORA, CNJ, "123"], pecas=["capa"])
    assert varios.count("em dia") >= 2 and "123: " in varios
    cru = json.loads(chamar(cliente, a, "obter_processos", numeros=[CNJ], formato="json"))
    assert cru["itens"][0]["ficha"]["dados"]["classe"]
    simples = json.loads(chamar(cliente, a, "ficha_processo", numero=CNJ, formato="simples"))
    assert simples["numero"] == CNJ


def test_mcp_faltas_e_manter(cliente: Cliente) -> None:
    _base(cliente)
    texto = _ferramenta(cliente, "ia", "o_que_falta")
    assert "2 processo(s)" in texto and "falta=movimentos" in texto
    assert CNJ in _ferramenta(cliente, "ia", "buscar_processos", falta="movimentos")
    ensaio = _ferramenta(cliente, "ia", "manter_atualizado", etiqueta="cliente_a", dias=10)
    assert ensaio.startswith("Simulação") and cliente.get(REGRAS, "ia").json()["itens"] == []
    feito = _ferramenta(
        cliente, "ia", "manter_atualizado", etiqueta="cliente_a", dias=10, aplicar=True
    )
    assert feito.startswith("Gravado")
    assert "cliente_a" in _ferramenta(cliente, "ia", "manter_atualizado")
    codigo = cliente.get(REGRAS, "ia").json()["itens"][0]["id"]
    assert "removida" in _ferramenta(cliente, "ia", "manter_atualizado", parar=codigo)
    # Pelo token do cliente a ferramenta nem aparece.
    a = emitir(cliente)
    assert "Gravado" not in chamar(
        cliente, a, "manter_atualizado", etiqueta="cliente_a", aplicar=True
    )


# --- Contrato do cliente ----------------------------------------------------------------------


def _fora_do_contrato(valor: Any, esquema: dict[str, Any], defs: dict[str, Any]) -> list[str]:
    """Campos que a resposta tem e o contrato não descreve."""
    if ref := esquema.get("$ref"):
        esquema = defs[ref.rsplit("/", 1)[1]]
    if opcoes := esquema.get("anyOf"):
        return min((_fora_do_contrato(valor, o, defs) for o in opcoes), key=len)
    if isinstance(valor, list):
        return [x for v in valor for x in _fora_do_contrato(v, esquema.get("items", {}), defs)]
    if isinstance(valor, dict) and (campos := esquema.get("properties")):
        return [
            x
            for k, v in valor.items()
            for x in (
                [f"{k}.{y}" for y in _fora_do_contrato(v, campos[k], defs)] if k in campos else [k]
            )
        ]
    return []


def test_contrato_bate_com_as_respostas(cliente: Cliente) -> None:
    _base(cliente)
    _conflito(cliente)
    h = headers(emitir(cliente, pedidos="direto", contribuir=True))
    pdf = {"link": "https://exemplo.test/a.pdf", "peca": "copia_integral", "paginas": 3}
    cliente.post(f"/v1/entidades/{CNJ}/arquivos", "robo", json=pdf).raise_for_status()
    inicial = {"texto": "Vem propor a presente ação.", "peca": "peticao_inicial"}
    cliente.post(f"/v1/entidades/{CNJ}/arquivos", "robo", json=inicial).raise_for_status()
    cliente.processar()
    f = f"/v1/entidades/{CNJ}"
    mandado = {"numero": CNJ, "fonte": "tjrn-pje-1g", "conteudo": HTML + "<!-- outra -->"}
    feita = cliente.http.post(
        "/v1/contribuicoes", headers=h, json={"usuario": "u-1", "itens": [mandado]}
    )
    respostas = {
        "contribuir": feita,
        "listar_contribuicoes": cliente.http.get("/v1/contribuicoes", headers=h),
        "desfazer_contribuicao": cliente.http.post(
            f"/v1/contribuicoes/{feita.json()['contribuicao']}/desfazer", headers=h, json={}
        ),
        "obter_processos": cliente.http.post(URL, headers=h, json={"numeros": [CNJ, FORA, "1"]}),
        "solicitar_captura": cliente.http.post(
            FILA, headers=h, json={"numero": FORA, "pecas": ["copia_integral"]}
        ),
        "quem_sou": cliente.http.get("/v1/quem-sou", headers=h),
        "entidade": cliente.http.get(f + "?formato=simples", headers=h),
        "listar_entidades": cliente.http.get("/v1/entidades?limite=1", headers=h),
        "varias_fichas": cliente.http.get(f"/v1/fichas?numeros={CNJ},{FORA}", headers=h),
        "andamentos": cliente.http.get(f + "/andamentos", headers=h),
        "listar_arquivos": cliente.http.get(f + "/arquivos", headers=h),
        "ver_eventos": cliente.http.get("/v1/eventos", headers=h),
        "resumo_do_dia": cliente.http.get("/v1/eventos/resumo", headers=h),
        "buscar_nos_textos": cliente.http.get("/v1/textos?q=embargos", headers=h),
        "intimacoes": cliente.http.get("/v1/intimacoes?dias=365", headers=h),
        "audiencias": cliente.http.get("/v1/audiencias?dias=365", headers=h),
        "ler_arquivo": cliente.http.get(f + "/arquivos/peticao_inicial/texto", headers=h),
        "listar_solicitacoes": cliente.http.get(FILA, headers=h),
        "vigiar": cliente.http.put("/v1/vigias", headers=h, json={"alvo": "RN1234"}),
        "listar_vigias": cliente.http.get("/v1/vigias", headers=h),
        "parar_de_vigiar": cliente.http.delete("/v1/vigias/1", headers=h),
        "o_que_falta": cliente.http.get("/v1/faltas", headers=h),
    }
    doc = cliente.http.get("/openapi-cliente.json").json()
    assert respostas.keys() == {n for n, m in contrato.ROTAS.items() if m is not None}
    for nome, r in respostas.items():
        assert r.status_code in (200, 202), (nome, r.text)
        modelo = contrato.ROTAS[nome]
        assert modelo is not None
        modelo.model_validate(r.json())
        esquema = {"$ref": "#/" + modelo.__name__}
        assert not _fora_do_contrato(r.json(), esquema, doc["components"]["schemas"]), nome
    assert 3 in [a.get("paginas") for a in respostas["entidade"].json()["arquivos"]]
    sem = cliente.http.get(f"/v1/entidades/{FORA}", headers=h)
    contrato.SemFicha.model_validate(sem.json())
    assert not _fora_do_contrato(sem.json(), {"$ref": "#/SemFicha"}, doc["components"]["schemas"])


def test_contrato_so_tem_o_que_o_cliente_pode(cliente: Cliente) -> None:
    doc = cliente.http.get("/openapi-cliente.json").json()
    operacoes = [o for rotas in doc["paths"].values() for o in rotas.values()]
    nomes = {o["operationId"] for o in operacoes}
    assert nomes == set(contrato.ROTAS)
    assert nomes <= LEITURAS_COMPARTILHADAS | ESCRITAS_COMPARTILHADAS | {
        "solicitar_captura",
        "quem_sou",
        "vigiar",
        "parar_de_vigiar",
        *CONTRIBUIR_COMPARTILHADO,
    }
    # Todo modelo citado existe, e nada sobra.
    texto = json.dumps(doc)
    assert set(re.findall(r"#/components/schemas/(\w+)", texto)) == set(
        doc["components"]["schemas"]
    )
    assert "/openapi-cliente.json" in cliente.http.get("/docs/cliente").text
    assert "/docs/cliente" in cliente.http.get("/llms.txt").text
    assert cliente.http.get("/robo.py").text.startswith("# /// script")


def test_consumir_obtem(cliente: Cliente) -> None:
    _base(cliente)
    with Datalake("", emitir(cliente, pedidos="direto")["token"], http=cliente.http) as d:
        r = d.obter([CNJ, FORA], ["capa"], max_dias=30)
    assert r["contagem"] == {"pronto": 1, "capturando": 1}


# --- Robô modelo ------------------------------------------------------------------------------


@pytest.fixture
def robo(cliente: Cliente) -> Callable[..., Robo]:
    _base(cliente)

    def criar(captura: Any) -> Robo:
        return Robo("", TOKENS["robo"], "tjrn-1g-pje", captura, http=cliente.http)

    return criar


def test_robo_modelo_do_pedido_a_ficha(cliente: Cliente, robo: Callable[..., Robo]) -> None:
    h = headers(emitir(cliente, pedidos="direto"))
    obter_(cliente, h, FORA, pecas=["dados", "copia_integral"])
    chamadas = []

    def captura(numero: str, pecas: list[str], acessos: list[Any]) -> list[Pagina | Pdf]:
        chamadas.append((numero, sorted(pecas)))
        return [
            Pagina("capa", HTML.replace(CNJ, numero), origem="https://exemplo.test/p"),
            Pdf("copia_integral", "https://exemplo.test/copia.pdf", paginas=12),
        ]

    r = robo(captura)
    assert r.uma_volta()
    # Uma visita por processo, com todas as peças dele.
    assert chamadas == [(FORA, ["capa", "copia_integral", "movimentos"])]
    cliente.processar()
    item = um(cliente, h, FORA, pecas=["capa", "copia_integral"])
    assert item["situacao"] == "pronto" and item["ficha"]["arquivos"][0]["paginas"] == 12


@pytest.mark.parametrize(
    ("erro", "dito"),
    [(SemAcesso("segredo"), "sem acesso"), (Inexistente(), "não existe")],
)
def test_robo_modelo_diz_por_que_nao_deu(
    cliente: Cliente, robo: Callable[..., Robo], erro: Exception, dito: str
) -> None:
    h = headers(emitir(cliente, pedidos="direto"))
    um(cliente, h, FORA, pecas=["peticao_inicial"])

    def captura(*_: Any) -> list[Any]:
        raise erro

    assert robo(captura).uma_volta()
    assert dito in um(cliente, h, FORA, pecas=["peticao_inicial"])["pedidos"][0]["motivo"]


def test_robo_modelo_erro_devolve_a_fila(cliente: Cliente, robo: Callable[..., Robo]) -> None:
    h = headers(emitir(cliente, pedidos="direto"))
    um(cliente, h, FORA, pecas=["capa"])

    def cai(*_: Any) -> list[Any]:
        raise TimeoutError("o tribunal não respondeu")

    assert not robo(cai).uma_volta()  # False: o laço faz uma pausa antes de insistir
    assert um(cliente, h, FORA, pecas=["capa"])["situacao"] == "capturando"

    def some(*_: Any) -> list[Any]:
        raise NaoEncontrado

    assert robo(some).uma_volta()


def test_robo_modelo_por_pasta(cliente: Cliente, robo: Callable[..., Robo], tmp_path: Path) -> None:
    h = headers(emitir(cliente, pedidos="direto"))
    um(cliente, h, FORA, pecas=["capa"])
    pasta = tmp_path / "capturas"
    pasta.mkdir()
    (pasta / f"{FORA}.capa.html").write_text(HTML.replace(CNJ, FORA), "utf-8")
    (pasta / "leia-me.txt").write_text("não é captura", "utf-8")
    r = robo(capturar)
    assert r.da_pasta(pasta) == 1 and r.da_pasta(pasta) == 0
    assert (pasta / "leia-me.txt").exists() and (pasta / "enviados").is_dir()
    cliente.processar()
    assert um(cliente, h, FORA, pecas=["capa"])["situacao"] == "pronto"


def test_robo_modelo_nao_prende_pedidos_sem_captura(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argumentos = ["https://exemplo.test", "--sistema", "tjrn-1g-pje"]
    monkeypatch.delenv("DATALAKE_TOKEN", raising=False)
    assert robo_main(argumentos) == 1 and "DATALAKE_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("DATALAKE_TOKEN", TOKENS["robo"])
    assert robo_main(argumentos) == 1 and "capturar" in capsys.readouterr().err


# --- Pedir só o que falta, e o painel ----------------------------------------------------------


def test_pedir_so_o_que_falta(cliente: Cliente) -> None:
    lote = "/v1/pedidos:lote"
    robo, curador = cabecalho("robo"), cabecalho("curador")
    minima, completa = _cnj(71), CNJ
    cliente.enviar(f"tjrn-pje-1g:{completa}:capa", HTML, etiquetas="cliente_a")
    r = cliente.http.post(
        "/v1/relacoes", headers=robo, json={"dados": [minima], "etiquetas": "cliente_b"}
    )
    assert r.status_code == 200, r.text
    cliente.processar()

    def pedir_falta(**corpo: Any) -> dict[str, Any]:
        r = cliente.http.post(lote, headers=curador, json=corpo)
        assert r.status_code == 200, r.text
        dados: dict[str, Any] = r.json()
        return dados

    # A ficha completa não entra; simular não grava.
    previa = pedir_falta(falta="classe", simular=True)
    assert previa["criados"] >= 1 and todos_pedidos(cliente) == 0
    # A etiqueta limita, e o que não falta não vira pedido.
    assert pedir_falta(falta="classe", etiqueta="cliente_a")["criados"] == 0
    feito = pedir_falta(falta="classe", etiqueta="cliente_b")
    assert feito["criados"] == previa["criados"] == todos_pedidos(cliente)
    assert pedir_falta(falta="classe", etiqueta="cliente_b")["criados"] == 0
    # Só vale sozinho ou com etiqueta, e com código conhecido.
    for errado in (
        {"falta": "classe", "itens": [{"entidade": minima, "peca": "capa"}]},
        {"falta": "cor_da_capa"},
    ):
        assert cliente.http.post(lote, headers=curador, json=errado).status_code == 422, errado


def test_mcp_pede_so_o_que_falta(cliente: Cliente) -> None:
    r = cliente.http.post(
        "/v1/relacoes",
        headers=cabecalho("robo"),
        json={"dados": [_cnj(72)], "etiquetas": "cliente_b"},
    )
    assert r.status_code == 200, r.text
    cliente.processar()
    erro = _ferramenta(cliente, "ia", "pedir_capturas", falta="classe", numeros=[_cnj(72)])
    assert "não os dois" in erro
    _ferramenta(cliente, "ia", "pedir_capturas", falta="classe", etiqueta="cliente_b")
    assert todos_pedidos(cliente) == 0  # sem aplicar=true só conta
    _ferramenta(cliente, "ia", "pedir_capturas", falta="classe", etiqueta="cliente_b", aplicar=True)
    assert todos_pedidos(cliente) == 1


def test_painel_toda_aba_tem_area_e_tela(cliente: Cliente) -> None:
    """Aba sem área some do painel sem erro nenhum; área sem aba quebra o clique."""
    html = cliente.http.get("/ui").text
    abas = re.findall(r'<button data-aba="(\w+)" data-area="([\w ]+)"', html)
    areas = set(re.findall(r'<button data-area="(\w+)"', html))
    assert areas == {"hoje", "processos", "clientes", "scripts", "operacao"}
    assert {a for _, onde in abas for a in onde.split()} == areas | {"cliente"}
    assert len(abas) == len({nome for nome, _ in abas}) == html.count('<button data-aba="')
    telas = set(re.findall(r"^  async (\w+)\(", html, re.M)) | {"base", "pendencias"}
    assert {nome for nome, _ in abas} <= telas
    # Quem administra vê até 12 abas; cada tela mora em uma só, na mesma área das vizinhas (D-173).
    bloco = re.search(r"const CONJUNTOS = \{(.*?)\n\};", html, re.S)
    assert bloco
    conjuntos = [re.findall(r'"(\w+)"', c) for c in re.findall(r"\[(.*?)\]", bloco[1])]
    area = {
        nome: next(a for a in onde.split() if a != "cliente")
        for nome, onde in abas
        if onde != "cliente"
    }
    assert sorted(n for c in conjuntos for n in c) == sorted(area) and len(conjuntos) <= 12
    assert all(len({area[n] for n in c}) == 1 for c in conjuntos)
    # O filtro "sem este dado" usa os mesmos códigos da API.
    filtro = re.search(r'<select id="falta".*?</select>', html, re.S)
    assert filtro
    codigos = {
        i["codigo"]
        for i in cliente.http.get("/v1/faltas", headers=cabecalho("curador")).json()["itens"]
    }
    assert set(re.findall(r'value="(\w+)"', filtro[0])) == codigos
