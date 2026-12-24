"""Remessa: prévia, destino de cada item e desfazer (D-185, D-187 e D-188)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from .conftest import Cliente, cabecalho, fixture_texto
from .test_autonomia import _cnj
from .test_esteira import CNJ, HTML
from .test_mcp import _ferramenta

FONTE = "tjrn-pje-1g"
CAPA = {"classe": "Procedimento Comum", "orgao_julgador": "3ª Vara Cível de Natal"}


def _agente(c: Cliente, nome: str = "claude-pc", *pode: str, **extra: Any) -> dict[str, str]:
    corpo = {"agente": nome, "permissoes": list(pode or ("enviar",)), **extra}
    r = c.post("/v1/compartilhamentos", json=corpo)
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _abrir(c: Cliente, quem: dict[str, str]) -> str:
    r = c.http.post("/v1/envios", json={"nome": "pasta"}, headers=quem)
    assert r.status_code == 201, r.text
    return str(r.json()["codigo"])


def _mandar(c: Cliente, quem: dict[str, str], envio: str | None, *itens: Any, **k: Any) -> Any:
    corpo = {"envio": envio, "itens": list(itens)}
    r = c.http.post(k.get("rota", "/v1/brutos:lote"), json=corpo, headers=quem)
    assert r.status_code == 200, r.text
    c.processar()
    return r.json()


def _pagina(n: str, html: str = HTML, **extra: Any) -> dict[str, Any]:
    return {
        "fonte": FONTE,
        "entidade": n,
        "tipo": "capa",
        "conteudo": html.replace(CNJ, n),
        **extra,
    }


def _desfazer(c: Cliente, quem: dict[str, str], envio: str, aplicar: bool = True) -> Any:
    return c.http.post(f"/v1/envios/{envio}/desfazer", json={"aplicar": aplicar}, headers=quem)


def _ficha(c: Cliente, n: str) -> dict[str, Any]:
    r = c.get(f"/v1/entidades/{n}")
    return dict(r.json()) if r.status_code == 200 else {}


# --- Prévia ------------------------------------------------------------------------------------


def test_previa_e_igual_ao_que_a_publicacao_faz(cliente: Cliente) -> None:
    item = _pagina(CNJ)
    corpo = {"itens": [item], "ficha": True}
    r = cliente.post("/v1/testes/captura", "ia", json=corpo).json()
    [p] = r["fichas"]
    assert p["ja_existia"] is False and p["ficha"]["dados"]["classe"]
    assert _ficha(cliente, CNJ) == {}, "a prévia não grava"
    _mandar(cliente, cabecalho("robo"), None, item)
    campos = _ficha(cliente, CNJ)["consolidado"]["campos"]
    assert p["ficha"]["dados"] == {k: v["valor"] for k, v in campos.items() if k != "numero"}
    falta = cliente.get(f"/v1/entidades/{CNJ}").json().get("falta")
    if falta is not None:
        assert p["falta"] == [f["o_que"] for f in falta]


def test_previa_mostra_o_que_ganha_e_o_que_muda(cliente: Cliente) -> None:
    _mandar(cliente, cabecalho("robo"), None, _pagina(CNJ))
    dados = {"competencia": "Cível", "partes": [{"polo": "ativo", "nome": "ACME LTDA"}]}
    item = {"fonte": "planilha", "entidade": CNJ, "tipo": "capa"}
    corpo = {"itens": [item | {"dados": CAPA | dados}], "ficha": True}
    r = cliente.post("/v1/testes/captura", "ia", json=corpo).json()
    assert r["entendidas"] == 1, r
    [p] = r["fichas"]
    assert p["ja_existia"] is True and p["ganha"] == ["competencia"]
    velho = _pagina(CNJ, HTML.replace("PROCEDIMENTO COMUM CÍVEL (7)", "MONITÓRIA (40)"))
    corpo = {"itens": [velho | {"capturado_em": "2020-01-01T00:00:00Z"}], "ficha": True}
    [p] = cliente.post("/v1/testes/captura", "ia", json=corpo).json()["fichas"]
    assert p["muda"] == {} and p["ganha"] == [], "captura velha não muda a ficha"


def test_dado_convertido_errado_diz_onde(cliente: Cliente) -> None:
    item = {"fonte": "planilha", "entidade": CNJ, "tipo": "capa", "dados": {"valor_causa": "mil"}}
    r = cliente.post("/v1/testes/captura", "ia", json={"itens": [item], "ficha": True}).json()
    assert r["fichas"] == [] and r["itens"][0]["motivo"] == "schema_invalido"
    assert "valor_causa" in r["itens"][0]["erro"]


def test_quem_nao_le_a_base_nao_a_ve_pela_previa(cliente: Cliente) -> None:
    _mandar(cliente, cabecalho("robo"), None, _pagina(CNJ))
    item = {"fonte": "planilha", "entidade": CNJ, "tipo": "capa", "dados": CAPA}
    corpo = {"itens": [item], "ficha": True}
    so_envia = _agente(cliente)
    r = cliente.http.post("/v1/testes/captura", json=corpo, headers=so_envia)
    [p] = r.json()["fichas"]
    assert p["ja_existia"] is None and set(p["ficha"]["dados"]) == set(CAPA)
    le = _agente(cliente, "leitor", "enviar", "ler")
    [p] = cliente.http.post("/v1/testes/captura", json=corpo, headers=le).json()["fichas"]
    assert p["ja_existia"] and len(p["ficha"]["dados"]) > len(CAPA)


def test_previa_no_mcp(cliente: Cliente) -> None:
    chave = f"{FONTE}:{CNJ}:capa"
    r = _ferramenta(cliente, "curador", "ingerir_bruto", chave=chave, conteudo=HTML, simular=True)
    assert "Como ficaria" in r and "Ainda falta" in r and '"classe"' in r
    assert _ficha(cliente, CNJ) == {}
    item = {"fonte": "planilha", "entidade": CNJ, "tipo": "capa", "dados": CAPA}
    r = _ferramenta(cliente, "ia", "testar_captura", itens=[item])
    assert "já no formato" in r and "3ª Vara" in r


# --- Destino e desfazer ------------------------------------------------------------------------


def test_destino_de_cada_item(cliente: Cliente) -> None:
    quem = _agente(cliente)
    e = _abrir(cliente, quem)
    ruim = {"fonte": FONTE, "entidade": _cnj(2), "tipo": "capa", "conteudo": "<p>outra coisa</p>"}
    _mandar(cliente, quem, e, _pagina(CNJ), ruim)
    d = cliente.http.get(f"/v1/envios/{e}", headers=quem).json()
    assert [i["destino"] for i in d["itens"]] == ["ficha", "pendente"]
    assert d["itens"][0]["falta"] and d["itens"][1]["motivo"] and d["itens"][1]["grupo_id"]
    assert d["contagem"]["na_ficha"] == d["contagem"]["pendentes"] == 1
    p1 = cliente.http.get(f"/v1/envios/{e}?limite=1", headers=quem).json()
    p2 = cliente.http.get(f"/v1/envios/{e}?depois_de={p1['proximo']}", headers=quem).json()
    assert p2["itens"] == d["itens"][1:] and p2["proximo"] is None
    pelo_mcp = json.loads(_ferramenta(cliente, "curador", "acompanhar_lote", envio=e))
    assert pelo_mcp["codigo"] == e
    assert json.loads(_ferramenta(cliente, "curador", "acompanhar_lote"))["envios"]


def test_desfazer_deixa_a_base_como_era(cliente: Cliente) -> None:
    _mandar(cliente, cabecalho("robo"), None, _pagina(CNJ))
    cliente.post("/v1/etiquetas/minha", json={"entidades": [CNJ]})
    antes = _ficha(cliente, CNJ)
    quem = _agente(cliente)
    e = _abrir(cliente, quem)
    novo = _pagina(_cnj(5), etiquetas="lote_x")
    mudou = _pagina(
        CNJ, HTML.replace("PROCEDIMENTO COMUM CÍVEL (7)", "MONITÓRIA (40)"), etiquetas="lote_x"
    )
    _mandar(cliente, quem, e, novo, mudou)
    rel = {"dados": [{"numero": _cnj(6), "cnpj": "11.222.333/0001-81"}], "envio": e}
    r = cliente.http.post("/v1/relacoes", json=rel | {"etiquetas": "lote_x"}, headers=quem)
    assert r.status_code == 200, r.text
    cliente.processar()
    assert _ficha(cliente, _cnj(5)) and _ficha(cliente, _cnj(6))
    r = _desfazer(cliente, quem, e, aplicar=False).json()
    assert (r["somem"], r["ficam"], r["contagem"]["capturas"]) == (2, 1, 3)
    assert _ficha(cliente, _cnj(5)), "simular não tira nada"
    r = _desfazer(cliente, quem, e).json()
    assert r["restam"] == 0 and r["parciais"] == []
    assert not _ficha(cliente, _cnj(5)) and not _ficha(cliente, _cnj(6))
    depois = _ficha(cliente, CNJ)
    assert depois["consolidado"] == antes["consolidado"]
    assert depois["etiquetas"] == antes["etiquetas"]
    # Mandar para a remessa desfeita é recusado; desfazer de novo não faz mal; abrir outra vale.
    corpo = {"envio": e, "itens": [novo]}
    assert cliente.http.post("/v1/brutos:lote", json=corpo, headers=quem).status_code == 409
    assert _desfazer(cliente, quem, e).json()["restam"] == 0
    r = _mandar(cliente, quem, _abrir(cliente, quem), novo)
    assert r["contagem"] == {"novo": 1} and _ficha(cliente, _cnj(5))


def test_desfazer_nao_tira_o_que_outro_tambem_trouxe(cliente: Cliente) -> None:
    quem = _agente(cliente)
    e = _abrir(cliente, quem)
    _mandar(cliente, quem, e, _pagina(CNJ), _pagina(_cnj(7)))
    _mandar(cliente, cabecalho("robo"), None, _pagina(CNJ))  # o robô trouxe o mesmo
    # E outro mandou, depois, o que a remessa já tinha dito: a ficha fica com o dele.
    outro = _pagina(_cnj(7), HTML + "<!-- outra captura -->")
    _mandar(cliente, cabecalho("robo"), None, outro)
    antes = {n: _ficha(cliente, n)["consolidado"]["campos"] for n in (CNJ, _cnj(7))}
    assert _desfazer(cliente, quem, e).json()["restam"] == 0
    for n, campos in antes.items():
        agora = _ficha(cliente, n)["consolidado"]["campos"]
        assert {k: v["valor"] for k, v in agora.items()} == {
            k: v["valor"] for k, v in campos.items()
        }


def test_desfazer_tira_da_lista_so_os_itens_da_remessa(cliente: Cliente) -> None:
    """Movimentos acumulam: a versão de depois carrega os da remessa e precisa ser refeita."""

    def movimentos(*dias: int) -> dict[str, Any]:
        d = json.loads(fixture_texto("datajud_json/caso_dois_graus.json"))
        hit = d["hits"][0]
        hit["_source"] |= {
            "numeroProcesso": re.sub(r"\D", "", CNJ),
            "dataHoraUltimaAtualizacao": f"2026-01-{max(dias):02d}T10:00:00.000Z",
            "movimentos": [
                {"codigo": 100 + n, "nome": f"Andamento {n}", "dataHora": f"2026-01-{n:02d}T10:00Z"}
                for n in dias
            ],
        }
        d |= {"hits": [hit], "total": {"value": 1, "relation": "eq"}}
        return {"fonte": "datajud", "entidade": CNJ, "tipo": "captura", "conteudo": d}

    def dias() -> list[str]:
        lista = _ficha(cliente, CNJ)["consolidado"]["listas"]["movimentos"]
        return [m["data_hora"][8:10] for m in lista]

    robo, quem = cabecalho("robo"), _agente(cliente)
    _mandar(cliente, robo, None, movimentos(1))
    e = _abrir(cliente, quem)
    _mandar(cliente, quem, e, movimentos(2))
    _mandar(cliente, robo, None, movimentos(3))
    assert dias() == ["01", "02", "03"]
    assert _desfazer(cliente, quem, e).json()["parciais"] == []
    assert dias() == ["01", "03"]


def test_pedido_atendido_pela_remessa_volta_a_fila(cliente: Cliente) -> None:
    cliente.post("/v1/pedidos:lote", json={"itens": [{"entidade": CNJ, "peca": "capa"}]})
    quem = _agente(cliente)
    e = _abrir(cliente, quem)
    _mandar(cliente, quem, e, _pagina(CNJ))
    assert cliente.get("/v1/pedidos?estado=aberto").json()["pedidos"] == []
    _desfazer(cliente, quem, e)
    [p] = cliente.get("/v1/pedidos?estado=aberto").json()["pedidos"]
    assert p["entidade"] == CNJ and p["peca"] == "capa"


def test_captura_na_fila_nao_e_desfeita_pela_metade(cliente: Cliente) -> None:
    quem = _agente(cliente)
    e = _abrir(cliente, quem)
    corpo = {"envio": e, "itens": [_pagina(CNJ)]}
    assert cliente.http.post("/v1/brutos:lote", json=corpo, headers=quem).status_code == 200
    r = _desfazer(cliente, quem, e)
    assert r.status_code == 409 and "ainda sendo lida" in r.json()["detail"]
    cliente.processar()
    assert _desfazer(cliente, quem, e).json()["restam"] == 0


# --- Permissão ---------------------------------------------------------------------------------


def test_cada_um_so_ve_e_desfaz_a_propria(cliente: Cliente) -> None:
    ana, bia = _agente(cliente, "ana"), _agente(cliente, "bia")
    e = _abrir(cliente, ana)
    _mandar(cliente, ana, e, _pagina(CNJ))
    assert cliente.http.get("/v1/envios", headers=bia).json() == {"envios": []}
    assert cliente.http.get(f"/v1/envios/{e}", headers=bia).status_code == 404
    assert _desfazer(cliente, bia, e).status_code == 404
    corpo = {"envio": e, "itens": [_pagina(_cnj(9))]}
    assert cliente.http.post("/v1/brutos:lote", json=corpo, headers=bia).status_code == 404
    args = {"envio": e, "desfazer": True}
    assert "Nada mudou" in _ferramenta(cliente, "curador", "acompanhar_lote", envio=e, aplicar=True)
    assert json.loads(_ferramenta(cliente, "curador", "acompanhar_lote", **args))["somem"] == 1
    r = _ferramenta(cliente, "curador", "acompanhar_lote", aplicar=True, **args)
    assert json.loads(r)["restam"] == 0


@pytest.mark.parametrize(
    ("metodo", "rota"),
    [
        ("GET", f"/v1/entidades/{CNJ}"),
        ("POST", "/v1/pedidos:reservar"),
        ("POST", "/v1/propostas"),
        ("GET", "/v1/auditoria"),
    ],
)
def test_quem_so_envia_nao_faz_mais_nada(cliente: Cliente, metodo: str, rota: str) -> None:
    quem = _agente(cliente)
    assert cliente.http.request(metodo, rota, json={}, headers=quem).status_code in (403, 405)


def test_dado_convertido_nao_se_passa_por_tribunal(cliente: Cliente) -> None:
    quem = _agente(cliente)
    item = {"entidade": CNJ, "tipo": "capa", "dados": CAPA}
    for fonte in (FONTE, "djen", "curador", "tjsp-pje-2g"):
        corpo = {"itens": [item | {"fonte": fonte}]}
        r = cliente.http.post("/v1/classificados:lote", json=corpo, headers=quem)
        assert r.status_code == 422 and "nome seu" in r.json()["detail"], fonte
    # Fonte fora da lista de prioridade, mas que um parser já leu, também é oficial.
    html = _pagina(CNJ) | {"fonte": "tjxx-novo"}
    _mandar(cliente, cabecalho("robo"), None, html)
    corpo = {"itens": [item | {"fonte": "tjxx-novo"}]}
    assert cliente.http.post("/v1/classificados:lote", json=corpo, headers=quem).status_code == 422
    r = _mandar(
        cliente, quem, None, item | {"fonte": "planilha-acme"}, rota="/v1/classificados:lote"
    )
    assert r["contagem"] == {"limpo": 1}


def test_limites_do_agente_valem_para_planilha_e_convertido(cliente: Cliente) -> None:
    quem = _agente(cliente, "pouco", por_dia=2)
    itens = [
        {"fonte": "planilha", "entidade": _cnj(i), "tipo": "capa", "dados": CAPA} for i in range(3)
    ]
    r = cliente.http.post("/v1/classificados:lote", json={"itens": itens}, headers=quem)
    assert r.status_code == 429
    rel = {"dados": [{"numero": _cnj(i)} for i in range(3)]}
    assert cliente.http.post("/v1/relacoes", json=rel, headers=quem).status_code == 429
    r = cliente.http.post("/v1/relacoes", json=rel | {"simular": True}, headers=quem)
    assert r.status_code == 200, "simular não gasta"
    so_rn = _agente(cliente, "so-rn", fontes=["tjrn-*"])
    assert cliente.http.post("/v1/relacoes", json=rel, headers=so_rn).status_code == 403


def test_kit_so_com_o_tipo(cliente: Cliente) -> None:
    quem = _agente(cliente, "conserta", "enviar", "propor")
    r = cliente.http.get("/v1/operacao/kit?tipo=capa", headers=quem).json()
    assert r["schema"] and r["limpeza"] and r["codigo"] is None and r["casos"] == []
    assert cliente.http.get("/v1/operacao/kit?tipo=nada", headers=quem).status_code == 404
    assert cliente.http.get("/v1/operacao/kit", headers=quem).status_code == 422


def test_dado_incompleto_da_pessoa_ajuda_e_nao_encerra_o_pedido(cliente: Cliente) -> None:
    cliente.post("/v1/pedidos:lote", json={"itens": [{"entidade": CNJ, "peca": "capa"}]})
    quem = _agente(cliente)
    rota = "/v1/classificados:lote"
    item = {"fonte": "planilha", "entidade": CNJ, "tipo": "capa"}
    r = _mandar(cliente, quem, None, item | {"dados": {"orgao_julgador": "1ª Vara"}}, rota=rota)
    assert r["contagem"] == {"limpo": 1}
    ficha = cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"]
    assert ficha["campos"]["orgao_julgador"]["valor"] == "1ª Vara"
    assert ficha["parciais"] == ["capa"]
    assert len(cliente.get("/v1/pedidos?estado=aberto").json()["pedidos"]) == 1
    r = _mandar(cliente, quem, None, item | {"dados": {"numero": CNJ}}, rota=rota)
    assert r["contagem"] == {"recusado": 1}
    # Quem diz ser o tribunal precisa trazer a capa inteira.
    oficial = item | {"fonte": FONTE, "dados": {"orgao_julgador": "1ª Vara"}}
    r = _mandar(cliente, cabecalho("curador"), None, oficial, rota=rota)
    assert "falta o mínimo: classe, ou" in r["recusados"][0]["erro"]
    _mandar(cliente, quem, None, _pagina(CNJ))
    assert cliente.get("/v1/pedidos?estado=aberto").json()["pedidos"] == []


def test_agente_que_so_envia_ve_no_mcp_o_que_precisa(cliente: Cliente) -> None:
    corpo = {"agente": "so-envia", "permissoes": ["enviar"]}
    token = cliente.post("/v1/compartilhamentos", json=corpo).json()["token"]
    r = cliente.http.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    nomes = {t["name"] for t in r.json()["result"]["tools"]}
    precisa = {"testar_captura", "ingerir_bruto", "enviar_relacao", "acompanhar_lote"}
    assert precisa <= nomes and "ficha_processo" not in nomes
    assert not {n for n in nomes if n.startswith(("decidir", "criar_compart"))}
