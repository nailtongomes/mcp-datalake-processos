"""Toda lista tem continuação (D-221): andar pelas páginas dá o mesmo que pedir tudo de uma vez."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from .carteira_sintetica import numero
from .conftest import Cliente
from .test_mcp import _rpc


def _sql(cliente: Cliente, sql: str, linhas: list[Any]) -> None:
    async def gravar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.exec_driver_sql(sql, linhas)

    cliente.http.portal.call(gravar)  # type: ignore[union-attr]


def _andar(
    cliente: Cliente,
    rota: str,
    lista: str,
    *,
    limite: int = 2,
    **filtros: Any,
) -> list[Any]:
    """Todas as páginas, da primeira até a que diz que acabou."""
    saida: list[Any] = []
    params = {"limite": limite, **filtros}
    for _ in range(50):
        r = cliente.get(rota, "curador", params=params)
        assert r.status_code == 200, r.text
        pagina = r.json()
        assert len(pagina[lista]) <= limite
        saida += pagina[lista]
        if pagina["proximo"] is None:
            return saida
        params["depois_de"] = pagina["proximo"]
    raise AssertionError("a lista não termina")


# --- Eventos: de trás para a frente -----------------------------------------------------------


@pytest.fixture
def com_eventos(cliente: Cliente) -> Cliente:
    agora = time.time()
    _sql(
        cliente,
        "INSERT INTO eventos (id, quando, tipo, entidade, detalhes) VALUES (?, ?, ?, ?, '{}')",
        [
            (i, agora - 100 + i, "campo_mudou" if i % 2 else "processo_novo", numero(1 + i % 3))
            for i in range(1, 12)
        ],
    )
    return cliente


def _voltar(cliente: Cliente, **filtros: Any) -> list[int]:
    return [i["id"] for i in _andar(cliente, "/v1/eventos", "itens", recentes=True, **filtros)]


def test_eventos_voltam_no_tempo_sem_repetir(com_eventos: Cliente) -> None:
    assert _voltar(com_eventos) == list(range(11, 0, -1))
    assert _voltar(com_eventos, limite=11) == list(range(11, 0, -1))  # página cheia e última
    assert _voltar(com_eventos, tipo="campo_mudou") == [11, 9, 7, 5, 3, 1]
    assert _voltar(com_eventos, entidade=numero(1)) == [9, 6, 3]


def test_evento_novo_no_meio_da_leitura_nao_desloca(com_eventos: Cliente) -> None:
    um = com_eventos.get("/v1/eventos", "curador", params={"recentes": True, "limite": 3}).json()
    _sql(
        com_eventos,
        "INSERT INTO eventos (id, quando, tipo, detalhes) VALUES (?, ?, 'varredura', '{}')",
        [(12, time.time())],
    )
    mais = {"recentes": True, "depois_de": 9, "limite": 3}
    dois = com_eventos.get("/v1/eventos", "curador", params=mais).json()
    assert [i["id"] for i in um["itens"]] == [11, 10, 9] and um["proximo"] == 9
    assert [i["id"] for i in dois["itens"]] == [8, 7, 6] and dois["proximo"] == 6


def test_o_feed_de_sempre_nao_mudou(com_eventos: Cliente) -> None:
    for nome in ("depois_de", "desde"):  # desde: o nome antigo, de quem já integrou (D-239)
        r = com_eventos.get("/v1/eventos", "curador", params={nome: 9}).json()
        assert [i["id"] for i in r["itens"]] == [10, 11] and r["proximo"] == 11
        assert set(r) == {"itens", "proximo"}
    # Em dia: o cursor fica onde está, para a próxima volta.
    r = com_eventos.get("/v1/eventos", "curador", params={"depois_de": 11}).json()
    assert r == {"itens": [], "proximo": 11}


def test_nome_antigo_do_cursor_e_recusado_com_o_certo(cliente: Cliente) -> None:
    # Ignorado, o robô releria a primeira página para sempre, também o da equipe.
    for rota in ("/v1/pessoas?nome=ana&inicio=20", "/v1/sinais?antes_de=9"):
        r = cliente.get(rota, "ia")
        assert r.status_code == 422 and "depois_de" in r.json()["detail"], r.text


def test_toda_lista_continua_do_mesmo_jeito(cliente: Cliente) -> None:
    """Uma lista nova com outro nome para a mesma coisa reprova aqui (D-239)."""
    texto_longo = ("/texto", "/reparo")  # onde ``inicio`` é a posição dentro de um texto
    for caminho, metodos in cliente.http.get("/openapi.json").json()["paths"].items():
        nomes = {p["name"] for p in metodos.get("get", {}).get("parameters", [])}
        outros = nomes & {"inicio", "antes_de", "cursor", "pagina", "offset"}
        assert not outros or caminho.endswith(texto_longo), (caminho, outros)
    for ferramenta in _rpc(cliente, "curador", "tools/list", {}).json()["result"]["tools"]:
        nomes = set(ferramenta["inputSchema"]["properties"])
        assert not nomes & {"antes_de", "cursor", "pagina", "offset"}, ferramenta["name"]


# --- As listas que vinham inteiras ou cortadas ------------------------------------------------


def _entidades(cliente: Cliente, resumos: list[dict[str, Any]]) -> None:
    _sql(
        cliente,
        "INSERT INTO entidades (entidade, registros, conflitos, regras_sha, atualizado_em, fontes,"
        " tipos, resumo, busca, consolidado) VALUES (?, 1, 0, 'r', 1, '[]', '[]', ?, '', '{}')",
        [(numero(i), json.dumps(r)) for i, r in enumerate(resumos, 1)],
    )


def test_etiquetas(cliente: Cliente) -> None:
    _sql(
        cliente,
        "INSERT INTO etiquetas (entidade, etiqueta, autor, criado_em) VALUES (?, ?, 'a', 1)",
        [(numero(i), f"cliente_{i % 5}") for i in range(12)],
    )
    todas = cliente.get("/v1/etiquetas").json()
    assert todas["proximo"] is None and len(todas["etiquetas"]) == 5
    paginas = _andar(cliente, "/v1/etiquetas", "etiquetas", manda="depois_de")
    assert paginas == todas["etiquetas"]


def test_grupos_do_que_mais_segura_para_o_que_menos(cliente: Cliente) -> None:
    for i, vezes in enumerate((1, 3, 2, 1, 1)):
        for v in range(vezes):
            cliente.enviar(f"site{i}:{numero(10 * i + v + 1)}:capa", f"<html><p>{i} {v}</p></html>")
    cliente.processar()
    tudo = cliente.get("/v1/grupos").json()
    assert [g["itens"] for g in tudo["grupos"]] == [3, 2, 1, 1, 1] and tudo["proximo"] is None
    ids = [g["id"] for g in _andar(cliente, "/v1/grupos", "grupos")]
    assert ids == [g["id"] for g in tudo["grupos"]]
    assert all(g["exemplo"] for g in _andar(cliente, "/v1/grupos", "grupos"))


def test_pessoas_com_o_mesmo_nome(cliente: Cliente) -> None:
    _sql(
        cliente,
        "INSERT INTO vinculos (entidade, chave, papel, nome, nome_norm, polo)"
        " VALUES (?, ?, 'parte', 'JOSE DA SILVA', 'jose da silva', 'ativo')",
        [(numero(i), f"cpf:{i % 7:011d}") for i in range(20)],
    )
    tudo = cliente.get("/v1/pessoas", params={"nome": "José da Silva"}).json()
    assert len(tudo["itens"]) == 7 and tudo["proximo"] is None
    assert _andar(cliente, "/v1/pessoas", "itens", nome="José da Silva") == tudo["itens"]


def test_capturas_cortadas(cliente: Cliente) -> None:
    corte = {
        "fonte": "pje",
        "onde": "no_fim",
        "faltam": 3,
        "comparada_com": "djen",
        "de": "2026-01-01",
        "ate": "2026-01-31",
    }
    _entidades(
        cliente, [{"conferencia": {"incompletas": [corte | {"faltam": i}]}} for i in range(5)]
    )
    tudo = cliente.get("/v1/qualidade/conferencia").json()
    assert tudo["total"] == 5 and tudo["proximo"] is None
    assert _andar(cliente, "/v1/qualidade/conferencia", "itens") == tudo["itens"]


def test_fichas_em_espera_andam_as_duas_listas(cliente: Cliente) -> None:
    _sql(
        cliente,
        "INSERT INTO releituras (entidade, leitura, estado, perdas, total, pecas, criado_em)"
        " VALUES (?, 's', ?, '[\"campo: x\"]', 1, '[\"capa\"]', 1)",
        [(numero(i), "espera") for i in range(1, 4)]
        + [(numero(i), "sem_captura") for i in range(4, 9)],
    )
    tudo = cliente.get("/v1/reanalises/em-espera").json()
    assert tudo["total"] == 3 and tudo["proximo"] is None
    esperam, sem, inicio = [], [], 0
    while inicio is not None:
        r = cliente.get(
            "/v1/reanalises/em-espera", params={"limite": 2, "depois_de": inicio}
        ).json()
        esperam += r["itens"]
        sem += r["sem_captura"]["entidades"]
        inicio = r["proximo"]
    assert esperam == tudo["itens"] and sem == tudo["sem_captura"]["entidades"]


def test_audiencias_e_intimacoes(cliente: Cliente) -> None:
    dia = time.strftime("%Y-%m-%d", time.localtime(time.time() + 5 * 86_400))
    aud = {"data": dia, "hora": None, "situacao": "marcada", "tipo": "una"}
    _entidades(cliente, [{"campos": {}, "audiencias": [aud]} for _ in range(5)])
    tudo = cliente.get("/v1/audiencias").json()
    assert tudo["total"] == 5 and tudo["proximo"] is None
    assert _andar(cliente, "/v1/audiencias", "itens") == tudo["itens"]


# --- Conflitos: a lista não espera pelos padrões ----------------------------------------------


def test_padroes_de_conflito_a_parte(cliente: Cliente) -> None:
    r = cliente.get("/v1/conflitos").json()
    assert r == {"itens": [], "proximo": None, "processos_com_conflito": 0}
    assert cliente.get("/v1/conflitos/padroes").json() == {"padroes": []}
    assert cliente.get("/v1/conflitos/padroes", "robo").status_code == 403
