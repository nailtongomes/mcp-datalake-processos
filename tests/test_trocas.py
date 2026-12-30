"""Aprovação automática da correção segura (D-182) e o vigia depois da troca (D-183)."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from sqlalchemy import update

from datalake import trocas
from datalake.isolamento import AvaliacaoInterrompida
from datalake.pipeline import Conflito
from datalake.reanalise import trocou_valor
from datalake.schema import brutos
from datalake.schema import propostas as tabela

from .conftest import Cliente
from .test_agentes_ia import agente, chamada
from .test_autonomia import _cnj
from .test_entrega import executar
from .test_esteira import CNJ, HTML
from .test_mcp import _ferramenta

NOME = "pje_capa_html"
AUTOMATICAS = "/v1/trocas/automaticas/"
SEM_VALOR = HTML.replace("Valor da Causa", "Valor da Ação")
CAMPO = '"valor_causa": _valor(campos.get("Valor da Causa")),'
MELHOR = CAMPO.replace('Causa")', 'Causa") or campos.get("Valor da Ação")')
# Só mostra o defeito num layout que ainda não chegou.
ARMADILHA = MELHOR.replace("_valor(", 'None if "layout alternativo" in item else _valor(', 1)


def capturar(c: Cliente, n: int, html: str = SEM_VALOR, inicio: int = 100) -> list[str]:
    numeros = [_cnj(i) for i in range(inicio, inicio + n)]
    for numero in numeros:
        c.enviar(f"tjrn-pje-1g:{numero}:capa", html.replace(CNJ, numero))
    c.processar()
    return numeros


def codigo(c: Cliente, troca: str, versao: int = 2) -> str:
    s = c.servicos.biblioteca.scripts[NOME]
    atual = next(x for x in (CAMPO, MELHOR, ARMADILHA) if x in s.codigo)
    return s.codigo.replace(f"VERSAO = {s.versao}", f"VERSAO = {versao}").replace(atual, troca)


def propor(c: Cliente, troca: str = MELHOR, versao: int = 2, **extra: Any) -> dict[str, Any]:
    corpo = {"nome": NOME, "codigo": codigo(c, troca, versao), **extra}
    r = c.post("/v1/propostas", "ia", json=corpo)
    assert r.status_code == 201, r.text
    dados: dict[str, Any] = r.json()
    return dados


def ligar(c: Cliente, ligada: bool = True, nome: str = NOME) -> None:
    r = c.http.put(AUTOMATICAS + nome, headers=_curador(), json={"ligada": ligada})
    assert r.status_code == 200, r.text


def _curador() -> dict[str, str]:
    from .conftest import cabecalho

    return cabecalho("curador")


def versao(c: Cliente) -> int:
    return int(c.servicos.biblioteca.scripts[NOME].versao)


def vigiar(c: Cliente, agora: float | None = None) -> list[dict[str, Any]]:
    feito: list[dict[str, Any]] = c.http.portal.call(  # type: ignore[union-attr]
        trocas.vigiar, c.servicos, agora
    )
    return feito


def situacao(c: Cliente) -> dict[str, Any]:
    r = c.get("/v1/trocas")
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def hoje(c: Cliente) -> dict[str, dict[str, Any]]:
    return {i["tipo"]: i for i in c.get("/v1/curadoria/hoje").json()["itens"]}


def valor(c: Cliente, numero: str) -> Any:
    campos = c.get(f"/v1/entidades/{numero}").json()["consolidado"]["campos"]
    return campos.get("valor_causa", {}).get("valor")


# --- Aprovação automática -------------------------------------------------------------------


def test_nasce_desligada(cliente: Cliente) -> None:
    capturar(cliente, 6)
    r = propor(cliente)
    assert r["aprovavel"] and r["estado"] == "avaliada" and "precisa_do_curador" not in r
    assert versao(cliente) == 1 and situacao(cliente) == {"trocas": [], "automaticas": []}


def test_correcao_que_so_acrescenta_vale_na_hora(cliente: Cliente) -> None:
    capturar(cliente, 6)
    ligar(cliente)
    r = propor(cliente)
    assert r["estado"] == "aprovada", r
    assert versao(cliente) == 2
    s = situacao(cliente)
    (t,) = s["trocas"]
    assert t["automatica"] and t["em_uso"] and t["situacao"] == "observando" and t["anterior"] == 1
    assert s["automaticas"][0]["script"] == NOME
    assert hoje(cliente)["trocas_automaticas"]["total"] == 1
    # Fica na auditoria quem aprovou: o sistema, não o agente.
    p = cliente.get(f"/v1/propostas/{r['id']}").json()
    assert p["decidido_por"] == "aprovação automática"
    # Um clique desfaz.
    motivo = {"motivo": "não gostei"}
    assert cliente.post(f"/v1/propostas/{r['id']}/reverter", json=motivo).status_code == 200
    assert versao(cliente) == 1 and "trocas_automaticas" not in hoje(cliente)


def test_agente_tambem_e_so_no_parser_ligado(cliente: Cliente) -> None:
    capturar(cliente, 6)
    a = agente(cliente, "conserta", "propor")
    corpo = {"nome": NOME, "codigo": codigo(cliente, MELHOR)}
    assert chamada(cliente, a, "/v1/propostas", **corpo).json()["estado"] == "avaliada"
    ligar(cliente, nome="djen_publicacao_json")
    assert chamada(cliente, a, "/v1/propostas", **corpo).json()["estado"] == "avaliada"
    ligar(cliente)
    assert chamada(cliente, a, "/v1/propostas", **corpo).json()["estado"] == "aprovada"


def test_so_o_curador_liga(cliente: Cliente) -> None:
    from .conftest import cabecalho

    for papel in ("ia", "robo"):
        r = cliente.http.put(AUTOMATICAS + NOME, headers=cabecalho(papel), json={"ligada": True})
        assert r.status_code == 403
    a = agente(cliente, "x", "propor", "capturar", "ler")
    h = {"Authorization": f"Bearer {a['token']}"}
    assert cliente.http.put(AUTOMATICAS + NOME, headers=h, json={"ligada": True}).status_code == 403
    r = cliente.http.put(AUTOMATICAS + "nao_existe", headers=_curador(), json={"ligada": True})
    assert r.status_code == 404
    ligar(cliente)
    ligar(cliente, False)
    assert situacao(cliente)["automaticas"] == []


@pytest.mark.parametrize(
    ("troca", "capturas", "motivo"),
    [
        (MELHOR, 2, "guardada(s) para comparar"),
        (CAMPO, 6, "não lê nada além"),
        ('"valor_causa": 7.5,', 6, "fixture"),
        (MELHOR.replace('"valor_causa"', '"classe": "OUTRA", "valor_causa"'), 6, "fixture"),
    ],
)
def test_o_resto_espera_o_curador(cliente: Cliente, troca: str, capturas: int, motivo: str) -> None:
    capturar(cliente, capturas)
    ligar(cliente)
    r = propor(cliente, troca)
    assert r["estado"] == "avaliada" and motivo in r["precisa_do_curador"], r
    assert versao(cliente) == 1


def test_valor_que_muda_fora_dos_casos_espera_o_curador(cliente: Cliente) -> None:
    capturar(cliente, 6)
    capturar(cliente, 1, HTML + "<!-- raro -->", 300)
    ligar(cliente)
    r = propor(cliente, MELHOR.replace("_valor(", '1.0 if "raro" in item else _valor(', 1))
    assert r["aprovavel"] and r["estado"] == "avaliada"
    assert "muda o valor de algum campo em 1 captura" in r["precisa_do_curador"]


def test_parser_novo_e_perda_nao_passam_sozinhos() -> None:
    boa = {
        "aprovavel": True,
        "backtest": {"capturas": 9, "contagem": {"igual": 8, "mudou": 1}, "valores_trocados": 0},
    }
    assert trocas.por_que_nao(boa, True) is None
    assert "parser novo" in str(trocas.por_que_nao(boa, False))
    ruim = {**boa, "aprovavel": False, "so_perda": True, "bloqueios": ["2 captura(s) perderam"]}
    assert "perderam" in str(trocas.por_que_nao(ruim, True))
    so_ignora = {**boa, "backtest": {"capturas": 50, "contagem": {"ignorado": 48, "mudou": 2}}}
    assert "só 2 captura" in str(trocas.por_que_nao(so_ignora, True))


def test_uma_troca_por_vez(cliente: Cliente) -> None:
    capturar(cliente, 6)
    ligar(cliente)
    assert propor(cliente)["estado"] == "aprovada"
    capturar(cliente, 1, HTML.replace("Valor da Causa", "Montante"), 400)
    r = propor(cliente, MELHOR.replace('Ação")', 'Ação") or campos.get("Montante")'), 3)
    assert r["estado"] == "avaliada" and "observação" in r["precisa_do_curador"]


@pytest.mark.parametrize(
    ("antes", "depois", "trocou"),
    [
        ({"a": 1}, {"a": 1, "b": 2}, False),
        ({"a": None}, {"a": 1}, False),
        ({"a": []}, {"a": [1]}, False),
        ({"a": [1]}, {"a": [1, 2]}, False),
        ({"a": 1}, {"a": 2}, True),
        ({"a": 1}, {}, True),
        ({"a": [1, 2]}, {"a": [2]}, True),
        ({"a": [{"b": 1}]}, {"a": [{"b": 1, "c": 2}]}, False),
        ({"a": [{"b": 1}, {"c": 2}]}, {"a": [{"b": 1}, {"n": 9}, {"c": 2}]}, False),  # no meio
        ({"a": [{"b": 1}, {"c": 2}]}, {"a": [{"c": 2}, {"b": 1}]}, True),
        ({"a": [{"b": 1}, {"c": 2}]}, {"a": [{"b": 1}, {"c": 3}, {"n": 9}]}, True),
        ({"a": 1}, {"a": "1"}, True),
        ({"a": 1}, {"a": True}, True),
    ],
)
def test_trocou_valor(antes: Any, depois: Any, trocou: bool) -> None:
    assert trocou_valor(antes, depois) is trocou


# --- O vigia ---------------------------------------------------------------------------------


def aprovada(c: Cliente, troca: str = MELHOR, automatica: bool = True) -> int:
    capturar(c, 6)
    ligar(c, automatica)
    r = propor(c, troca)
    if not automatica:
        assert c.post(f"/v1/propostas/{r['id']}/aprovar").status_code == 200
    assert versao(c) == 2
    return int(r["id"])


def test_sem_captura_nova_nao_ha_o_que_conferir(cliente: Cliente) -> None:
    aprovada(cliente)
    assert vigiar(cliente) == []
    capturar(cliente, 2, inicio=500)
    assert vigiar(cliente) == []  # poucas: espera juntar


def test_vinte_capturas_boas_encerram(cliente: Cliente) -> None:
    aprovada(cliente)
    capturar(cliente, 6, inicio=500)
    (r,) = vigiar(cliente)
    assert r["situacao"] == "observando" and r["capturas"] == 6
    assert vigiar(cliente) == []
    capturar(cliente, 14, inicio=520)
    (r,) = vigiar(cliente)
    assert r["situacao"] == "ok" and r["capturas"] == 20
    assert vigiar(cliente) == [] and versao(cliente) == 2


def test_a_que_entrou_sozinha_e_piorou_volta_sozinha(cliente: Cliente) -> None:
    pid = aprovada(cliente, ARMADILHA)
    ruins = capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    assert valor(cliente, ruins[0]) is None
    (r,) = vigiar(cliente)
    assert r["situacao"] == "desfeita" and "valor_causa" in r["piora"]
    assert versao(cliente) == 1
    s = situacao(cliente)
    assert s["trocas"][0]["desfeita"] and s["trocas"][0]["situacao"] == "desfeita"
    assert "valor_causa" in s["automaticas"][0]["parada_por"]
    assert "trocas_desfeitas" in hoje(cliente)
    # Desligou: a próxima deste parser espera o curador, até ele religar.
    assert propor(cliente, MELHOR, 3)["estado"] == "avaliada"
    ligar(cliente)
    assert situacao(cliente)["automaticas"][0]["parada_em"] is None
    motivo = {"motivo": "de novo"}
    assert cliente.post(f"/v1/propostas/{pid}/reverter", json=motivo).status_code == 409


def test_o_dado_perdido_volta_com_o_parser_anterior(cliente: Cliente) -> None:
    aprovada(cliente, ARMADILHA)
    ruins = capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    cliente.servicos.settings.reler_fichas = True
    vigiar(cliente)

    async def esperar() -> None:
        if cliente.servicos._relendo:
            await cliente.servicos._relendo

    cliente.http.portal.call(esperar)  # type: ignore[union-attr]
    assert all(valor(cliente, n) for n in ruins)


def test_captura_que_deixou_de_ser_lida_sai_da_pendencia(cliente: Cliente) -> None:
    falha = MELHOR.replace("_valor(", '1 / 0 if "layout alternativo" in item else _valor(', 1)
    aprovada(cliente, falha)
    ruins = capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    assert cliente.get(f"/v1/entidades/{ruins[0]}").status_code == 404
    (r,) = vigiar(cliente)
    assert r["situacao"] == "desfeita" and "não lê" in r["piora"]
    cliente.processar()
    assert valor(cliente, ruins[0])


def test_a_que_o_curador_aprovou_so_avisa(cliente: Cliente) -> None:
    pid = aprovada(cliente, ARMADILHA, automatica=False)
    capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    (r,) = vigiar(cliente)
    assert r["situacao"] == "piorou" and versao(cliente) == 2
    item = hoje(cliente)["troca_piorou"]
    assert item["prioridade"] == 1 and item["quem_decide"] == "curador"
    assert item["argumentos"]["proposta_id"] == pid
    assert vigiar(cliente) == []  # já avisou
    cliente.post(f"/v1/propostas/{pid}/reverter", json={"motivo": "lê pior"})
    assert "troca_piorou" not in hoje(cliente)


def test_perda_que_o_curador_aceitou_nao_e_piora(cliente: Cliente) -> None:
    capturar(cliente, 6, HTML + "<!-- layout alternativo -->")
    r = propor(cliente, ARMADILHA)
    assert r["so_perda"]
    corpo = {"aceitar_perdas": True, "motivo": "valor de teste"}
    assert cliente.post(f"/v1/propostas/{r['id']}/aprovar", json=corpo).status_code == 200
    capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    (v,) = vigiar(cliente)
    assert v["situacao"] == "observando"


def test_site_que_mudou_nao_e_culpa_da_troca(cliente: Cliente) -> None:
    aprovada(cliente)
    # Nenhum dos dois entende: o problema é do site.
    capturar(cliente, 8, HTML.replace("Órgão Julgador", "Unidade"), 500)
    (r,) = vigiar(cliente)
    assert r["situacao"] == "observando" and r["capturas"] == 0
    assert versao(cliente) == 2


def test_uma_semana_encerra_a_observacao(cliente: Cliente) -> None:
    aprovada(cliente)
    capturar(cliente, 1, inicio=500)
    (r,) = vigiar(cliente, time.time() + trocas.PRAZO + 60)
    assert r["situacao"] == "ok" and r["capturas"] == 1


def test_versao_que_ja_saiu_nao_e_vigiada(cliente: Cliente) -> None:
    aprovada(cliente)
    ligar(cliente, False)
    r = propor(cliente, MELHOR, 3)
    assert cliente.post(f"/v1/propostas/{r['id']}/aprovar").status_code == 200
    capturar(cliente, 6, inicio=500)
    assert [v["script"] for v in vigiar(cliente)] == [f"{NOME}@3"]
    por_versao = {t["versao"]: t for t in situacao(cliente)["trocas"]}
    assert por_versao[2]["situacao"] is None and not por_versao[2]["em_uso"]


def test_se_nao_da_para_desfazer_o_curador_decide(cliente: Cliente, monkeypatch: Any) -> None:
    aprovada(cliente, ARMADILHA)
    capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)

    async def recusa(*_: Any, **__: Any) -> None:
        raise Conflito("biblioteca alterada em disco")

    monkeypatch.setattr(cliente.servicos, "publicar", recusa)
    (r,) = vigiar(cliente)
    assert r["situacao"] == "piorou" and versao(cliente) == 2
    assert "troca_piorou" in hoje(cliente)


def test_avaliacao_interrompida_tenta_na_proxima(cliente: Cliente, monkeypatch: Any) -> None:
    aprovada(cliente)
    capturar(cliente, 6, inicio=500)

    async def cai(*_: Any, **__: Any) -> None:
        raise AvaliacaoInterrompida

    with monkeypatch.context() as m:
        m.setattr(trocas, "backtest", cai)
        assert vigiar(cliente) == []
    assert vigiar(cliente)[0]["situacao"] == "observando"


def test_so_conta_o_que_chegou_depois(cliente: Cliente) -> None:
    aprovada(cliente, ARMADILHA)
    capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    executar(cliente, update(brutos).values(recebido_em=time.time() - 10 * 86_400))
    assert vigiar(cliente) == [] and versao(cliente) == 2
    executar(cliente, update(tabela).values(decidido_em=time.time() - 20 * 86_400))
    assert vigiar(cliente) == []


# --- Pelo MCP (D-184) -----------------------------------------------------------------------


def test_liga_acompanha_e_desfaz_pelo_mcp(cliente: Cliente) -> None:
    capturar(cliente, 6)
    args: dict[str, Any] = {"script": NOME, "acao": "aprovar_sozinho"}
    r = _ferramenta(cliente, "curador", "decidir_proposta", **args)
    assert "vale na hora" in r or "valer na hora" in r
    corpo = {"nome": NOME, "codigo": codigo(cliente, MELHOR)}
    r = _ferramenta(cliente, "ia", "propor_script", **corpo)
    assert "APROVADA, já vale" in r and versao(cliente) == 2
    s = json.loads(_ferramenta(cliente, "ia", "propostas_de_script", estado="trocas"))
    (t,) = s["trocas"]
    assert t["automatica"] and s["automaticas"][0]["script"] == NOME
    desfaz = {"id": t["id"], "acao": "reverter", "motivo": "teste"}
    assert "Sem permissão" in _ferramenta(cliente, "ia", "decidir_proposta", **desfaz)
    json.loads(_ferramenta(cliente, "curador", "decidir_proposta", **desfaz))
    assert versao(cliente) == 1
    args["acao"] = "parar_de_aprovar"
    assert "espera a sua" in _ferramenta(cliente, "curador", "decidir_proposta", **args)
    assert situacao(cliente)["automaticas"] == []


def test_propor_diz_por_que_ainda_espera(cliente: Cliente) -> None:
    capturar(cliente, 1)
    ligar(cliente)
    corpo = {"nome": NOME, "codigo": codigo(cliente, MELHOR)}
    r = _ferramenta(cliente, "ia", "propor_script", **corpo)
    assert "APROVÁVEL" in r and "espera o curador:" in r and versao(cliente) == 1
