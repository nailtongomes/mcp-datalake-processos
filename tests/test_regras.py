"""Regras de indicador trocadas em produção (D-125) e script local superado (D-133)."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from datalake import regras
from datalake.api.app import create_app
from datalake.config import Settings
from datalake.servicos import Servicos

from .conftest import PACOTE, Cliente
from .test_mcp import _ferramenta

CNJ = "0801234-12.2024.8.20.0001"
OUTRO = "0801235-94.2024.8.20.0001"
CONCERTO = "Isto posto, homologo o concerto firmado entre as partes para que produza efeitos."
REGRA = {"padrao": r"\bhomologo o concerto", "valor": "acordo", "trecho": "dispositivo"}
RAIZ = "/v1/indicadores/regras"


def _publicar(cliente: Cliente, cnj: str, texto: str) -> None:
    item = {
        "id": 1,
        "numeroprocessocommascara": cnj,
        "siglaTribunal": "TJRN",
        "data_disponibilizacao": "2026-03-10",
        "texto": texto,
    }
    cliente.enviar(f"djen:{cnj}:publicacao", {"items": [item], "count": 1})
    cliente.processar()


def _desfecho(cliente: Cliente, cnj: str = CNJ) -> Any:
    ficha = cliente.get(f"/v1/entidades/{cnj}", "ia").json()["consolidado"]
    return (ficha["indicadores"].get("desfecho") or {}).get("valor")


def _novas(cliente: Cliente, *extra: dict[str, Any]) -> dict[str, Any]:
    atual = cliente.get(f"{RAIZ}/desfecho", "ia").json()["em_uso"]
    return {**atual, "regras": [*extra, *atual["regras"]]}


def _propor(cliente: Cliente, *extra: dict[str, Any], papel: str = "ia") -> dict[str, Any]:
    corpo = {**_novas(cliente, *extra), "motivo": "o TJRN escreve concerto"}
    r = cliente.post(f"{RAIZ}/desfecho", papel, json=corpo)
    assert r.status_code == 201, r.text
    saida: dict[str, Any] = r.json()
    return saida


def test_do_teste_a_ficha_e_de_volta(cliente: Cliente) -> None:
    _publicar(cliente, CNJ, CONCERTO)
    _publicar(cliente, OUTRO, "Isto posto, julgo procedente o pedido.")
    assert (_desfecho(cliente), _desfecho(cliente, OUTRO)) == (None, "procedente")

    corpo = {**_novas(cliente, REGRA), "texto": CONCERTO}
    t = cliente.post(f"{RAIZ}/desfecho/testar", "ia", json=corpo).json()
    assert t["texto"]["antes"] is None and t["texto"]["depois"]["valor"] == "acordo"
    b = t["base"]
    assert (b["fichas"], b["ganham"], b["perdem"], b["mudam"]) == (2, 1, 0, 0)
    assert b["exemplos"]["ganham"][0]["entidade"] == CNJ
    assert "concerto" in b["exemplos"]["ganham"][0]["depois"]["evidencia"]
    assert _desfecho(cliente) is None  # testar não grava
    assert cliente.get(f"{RAIZ}/desfecho", "ia").json()["versoes"] == []

    p = _propor(cliente, REGRA)
    assert p["avaliacao"]["ganham"] == 1 and _desfecho(cliente) is None
    rota = f"/v1/indicadores/propostas/{p['id']}/decidir"
    assert cliente.post(rota, "ia", json={"acao": "aprovar"}).status_code == 403
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert "regras_de_indicador" in {i["tipo"] for i in fila}

    r = cliente.post(rota, json={"acao": "aprovar"}).json()
    assert r["estado"] == "ativa" and r["fichas_refeitas"] == 2
    assert (_desfecho(cliente), _desfecho(cliente, OUTRO)) == ("acordo", "procedente")
    item = next(
        i for i in cliente.get(RAIZ, "ia").json()["indicadores"] if i["indicador"] == "desfecho"
    )
    assert (item["origem"], item["versao"], item["avisos"]) == ("producao", 1, [])
    # Captura nova já usa a regra nova.
    _publicar(cliente, "0801236-79.2024.8.20.0001", CONCERTO)
    assert _desfecho(cliente, "0801236-79.2024.8.20.0001") == "acordo"

    assert cliente.post(f"{RAIZ}/desfecho/voltar-ao-pacote", "ia").status_code == 403
    r = cliente.post(f"{RAIZ}/desfecho/voltar-ao-pacote").json()
    assert r["fichas_refeitas"] == 3 and _desfecho(cliente) is None
    assert cliente.post(f"{RAIZ}/desfecho/voltar-ao-pacote").status_code == 409
    # Aprovar de novo a antiga é o caminho de volta.
    assert cliente.post(rota, json={"acao": "aprovar"}).status_code == 200
    assert _desfecho(cliente) == "acordo"
    acoes = {i["acao"] for i in cliente.get("/v1/auditoria").json()["itens"]}
    assert {"propor_regra", "aprovar_regra", "voltar_regra_ao_pacote"} <= acoes


def test_vale_depois_de_reiniciar_e_nao_atrapalha_publicar(cliente: Cliente) -> None:
    _publicar(cliente, CNJ, CONCERTO)
    p = _propor(cliente, REGRA)
    cliente.post(f"/v1/indicadores/propostas/{p['id']}/decidir", json={"acao": "aprovar"})
    r = cliente.post("/v1/biblioteca/recarregar").json()
    assert r["reconsolidadas"] == 0 and _desfecho(cliente) == "acordo"
    assert cliente.servicos.biblioteca.trocas.keys() == {"desfecho"}


def test_proposta_sobre_regra_que_ja_mudou(cliente: Cliente) -> None:
    a = _propor(cliente, REGRA)
    b = _propor(cliente, {**REGRA, "padrao": r"\bhomologo o ajuste"})
    decidir = "/v1/indicadores/propostas/{}/decidir"
    assert cliente.post(decidir.format(a["id"]), json={"acao": "aprovar"}).status_code == 200
    r = cliente.post(decidir.format(b["id"]), json={"acao": "aprovar"})
    assert r.status_code == 409 and "proponha" in r.json()["detail"]
    assert cliente.post(decidir.format(b["id"]), json={"acao": "recusar"}).status_code == 200
    assert cliente.post(decidir.format(b["id"]), json={"acao": "aprovar"}).status_code == 409
    assert cliente.post(decidir.format(999), json={"acao": "aprovar"}).status_code == 404
    estados = {v["versao"]: v["estado"] for v in _versoes(cliente)}
    assert estados == {1: "ativa", 2: "recusada"}
    igual = cliente.get(f"{RAIZ}/desfecho", "ia").json()["em_uso"]
    r = cliente.post(f"{RAIZ}/desfecho", "ia", json={**igual, "motivo": "nada mudou"})
    assert r.status_code == 409


def _versoes(cliente: Cliente) -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = cliente.get(f"{RAIZ}/desfecho", "ia").json()["versoes"]
    return itens


def test_indicador_novo(cliente: Cliente) -> None:
    _publicar(cliente, CNJ, "Isto posto, determino a perícia contábil.")
    corpo = {"regras": [{"padrao": "determino a pericia", "em": ["publicacoes"]}], "motivo": "novo"}
    assert cliente.post(f"{RAIZ}/pericia", "ia", json=corpo).status_code == 422  # motivo curto
    p = cliente.post(f"{RAIZ}/pericia", "ia", json={**corpo, "motivo": "saber da perícia"}).json()
    cliente.post(f"/v1/indicadores/propostas/{p['id']}/decidir", json={"acao": "aprovar"})
    ficha = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]
    assert ficha["indicadores"]["pericia"]["valor"] is True
    assert cliente.get(f"{RAIZ}/nao_existe", "ia").status_code == 404


def test_tipo_novo_so_com_definicao_e_com_o_aval_do_curador(cliente: Cliente) -> None:
    """A lista é fechada, e cresce: quem propõe diz o que o valor significa (D-333)."""
    _publicar(cliente, CNJ, "Isto posto, julgo prejudicado o pedido.")
    regra = {"padrao": r"\bjulgo prejudicado", "valor": "prejudicado", "trecho": "dispositivo"}
    corpo = {**_novas(cliente, regra), "motivo": "o TJRN escreve prejudicado"}
    r = cliente.post(f"{RAIZ}/desfecho", "ia", json=corpo)
    assert r.status_code == 422 and "extinto sem mérito" in r.text and "definicao" in r.text
    dito = "o pedido perdeu a razão de ser antes do julgamento"
    p = _propor(cliente, {**regra, "definicao": dito})
    assert _desfecho(cliente) is None

    def tipos() -> dict[str, str]:
        r = cliente.get("/v1/analises/colunas").json()["tipos"]["desfecho"]
        assert isinstance(r, dict)
        return r

    assert "prejudicado" not in tipos()
    cliente.post(f"/v1/indicadores/propostas/{p['id']}/decidir", json={"acao": "aprovar"})
    assert _desfecho(cliente) == "prejudicado" and tipos()["prejudicado"] == dito
    # Depois de aprovado, vale como os outros: a próxima regra não repete a definição.
    outra = {"padrao": r"\bjulgo sem objeto", "valor": "prejudicado", "trecho": "dispositivo"}
    _propor(cliente, outra)
    # E sai junto com a regra que o trouxe.
    cliente.post(f"{RAIZ}/desfecho/voltar-ao-pacote", json={"motivo": "não gostei do nome"})
    assert "prejudicado" not in tipos() and _desfecho(cliente) is None


@pytest.mark.parametrize(
    ("regra", "pista"),
    [
        ({"padrao": "(a+)+b"}, "repetição de grupo"),
        ({"padrao": "(?:x{0,80}){0,80}b"}, "repetição de grupo"),
        ({"padrao": "acordo.*homologado"}, "sem limite"),
        ({"padrao": "acordo[^;]+homologado"}, "sem limite"),
        ({"padrao": "a.{0,9000}b"}, "6000"),
        ({"padrao": "(a"}, "inválida"),
        ({"padrao": "  "}, "vazio"),
        ({"padrao": "x", "em": ["inexistente"]}, "listas"),
        ({"padrao": "x", "ignorar": "(b|bb)*c"}, "ignorar"),
        ({"padrao": "(?P<outro>x)"}, "grupos"),
    ],
)
def test_regra_ruim_e_recusada(cliente: Cliente, regra: dict[str, Any], pista: str) -> None:
    r = cliente.post(f"{RAIZ}/desfecho/testar", "ia", json={"regras": [regra]})
    assert r.status_code == 422 and pista in r.json()["detail"], r.text
    assert cliente.get(f"{RAIZ}/desfecho", "robo").status_code == 403


def test_as_regras_do_pacote_passam_na_propria_conferencia() -> None:
    dados = json.loads((PACOTE / "pacote.json").read_text(encoding="utf-8"))["indicadores"]
    # A única repetição aberta é de antes da conferência; reenviá-la como está é aceito.
    abertas = [r["indicador"] for r in dados["regras"] if regras.repeticao_perigosa(r["padrao"])]
    assert abertas == ["prazo_decorrido"]


def test_reenviar_a_regra_do_pacote_e_aceito(cliente: Cliente) -> None:
    atual = cliente.get(f"{RAIZ}/prazo_decorrido", "ia").json()["em_uso"]
    r = cliente.post(f"{RAIZ}/prazo_decorrido/testar", "ia", json=atual)
    assert r.status_code == 200, r.text


def test_expressao_lenta_nao_prende_o_servico(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Se algo escapar da conferência, o processo filho é morto e a API segue de pé."""
    _publicar(cliente, CNJ, "Isto posto, " + "a" * 40 + "!")
    monkeypatch.setattr(regras, "repeticao_perigosa", lambda _: None)
    cliente.servicos.executor.timeout = 1.5
    corpo = {"regras": [{"padrao": "(a+)+$x", "trecho": "dispositivo"}]}
    r = cliente.post(f"{RAIZ}/desfecho/testar", "ia", json=corpo)
    assert r.status_code == 422 and "a tempo" in r.json()["detail"]
    cliente.servicos.executor.timeout = 5
    _publicar(cliente, OUTRO, "Isto posto, julgo procedente o pedido.")
    assert _desfecho(cliente, OUTRO) == "procedente"


def test_imagem_que_mudou_a_regra_avisa_e_a_que_nao_serve_nao_derruba(settings: Settings) -> None:
    from fastapi.testclient import TestClient

    servicos = Servicos(settings)
    with TestClient(create_app(settings, servicos, tarefas=False)) as http:
        c = Cliente(http, servicos)
        p = _propor(c, REGRA)
        c.post(f"/v1/indicadores/propostas/{p['id']}/decidir", json={"acao": "aprovar"})
    caminho = settings.pacotes[0] / "pacote.json"
    pacote = json.loads(caminho.read_text(encoding="utf-8"))
    for r in pacote["indicadores"]["regras"]:
        if r["indicador"] == "desfecho":
            r["padrao"] += "|decisao nova"
    caminho.write_text(json.dumps(pacote), encoding="utf-8")
    servicos = Servicos(settings)
    with TestClient(create_app(settings, servicos, tarefas=False)) as http:
        c = Cliente(http, servicos)
        d = c.get(f"{RAIZ}/desfecho", "ia").json()
        assert d["origem"] == "producao" and "o pacote mudou" in d["avisos"][0]
    # Uma versão do pacote sem a lista que a regra lê: sobe, e avisa.
    del pacote["indicadores"]["listas"]["publicacoes"]
    pacote["indicadores"]["regras"] = [
        r for r in pacote["indicadores"]["regras"] if "publicacoes" not in r.get("em", [])
    ]
    caminho.write_text(json.dumps(pacote), encoding="utf-8")
    servicos = Servicos(settings)
    with TestClient(create_app(settings, servicos, tarefas=False)) as http:
        c = Cliente(http, servicos)
        d = c.get(f"{RAIZ}/desfecho", "ia").json()
        assert d["origem"] == "pacote" and "não vale mais" in d["avisos"][0]


def test_andamentos_que_nenhuma_regra_entende(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .test_descoberta import _capa

    comuns = ["Distribuído por sorteio", "Declarada incompetência", "Juntada da guia nº 123/2024"]
    for n, (cnj, textos) in enumerate({CNJ: comuns, OUTRO: comuns[1:]}.items()):
        movs = [
            {"dataHora": f"2024-03-1{i}T10:00:00", "descricao": t} for i, t in enumerate(textos)
        ]
        movs[-1]["descricao"] = f"Juntada da guia nº {n}23/2024"
        cliente.enviar(f"jusbr:{cnj}:captura", {**_capa(cnj), "movimentos": movs})
    cliente.processar()
    d = cliente.get("/v1/indicadores/sem-regra", "ia").json()
    assert (d["fichas"], d["na_base"], d["andamentos"], d["sem_regra"]) == (2, 2, 5, 4)
    # O número da guia muda, a forma é a mesma: um item só, visto em dois processos.
    assert d["formas"] == 2 and [i["processos"] for i in d["itens"]] == [2, 2]
    assert {i["exemplo"][:10] for i in d["itens"]} == {"Declarada ", "Juntada da"}
    assert "- 2: Declarada" in _ferramenta(cliente, "ia", "regras_de_indicador", sem_regra=True)
    assert cliente.get("/v1/indicadores/sem-regra", "leitor_a").status_code == 403
    # Sem tempo para tudo, a resposta diz quanto leu.
    monkeypatch.setattr(regras, "SEGUNDOS", -1.0)
    d = cliente.get("/v1/indicadores/sem-regra", "ia").json()
    assert (d["fichas"], d["na_base"]) == (0, 2)
    p = _propor(cliente, REGRA)
    assert (p["avaliacao"]["fichas"], p["avaliacao"]["na_base"]) == (0, 2)


def test_regras_pelo_mcp(cliente: Cliente) -> None:
    _publicar(cliente, CNJ, CONCERTO)
    assert "- desfecho:" in _ferramenta(cliente, "ia", "regras_de_indicador")
    atual = json.loads(_ferramenta(cliente, "ia", "regras_de_indicador", indicador="desfecho"))
    args = {"indicador": "desfecho", "regras": [REGRA, *atual["em_uso"]["regras"]]}
    args["escolha"] = atual["em_uso"].get("escolha")
    t = _ferramenta(cliente, "ia", "propor_regra_de_indicador", texto=CONCERTO, **args)
    assert "nada foi gravado" in t and "Ganham 1, perdem 0" in t and "acordo em" in t
    p = _ferramenta(
        cliente, "ia", "propor_regra_de_indicador", gravar=True, motivo="concerto no TJRN", **args
    )
    assert "Proposta 1" in p
    r = _ferramenta(cliente, "curador", "decidir_versao", tipo="regra", nome="desfecho", versao=9)
    assert "Versão desconhecida" in r
    r = _ferramenta(cliente, "curador", "decidir_versao", tipo="regra", nome="desfecho", versao=1)
    assert "1 ficha(s) refeita(s)" in r and _desfecho(cliente) == "acordo"
    r = _ferramenta(
        cliente,
        "curador",
        "decidir_versao",
        tipo="regra",
        nome="desfecho",
        acao="voltar_ao_pacote",
    )
    assert "do pacote" in r


# --- Script local superado (D-133) ----------------------------------------------------------


def _local(cliente: Cliente, nome: str, versao: int, original: str | None = None) -> None:
    fonte = PACOTE / "scripts" / f"{original or nome}.py"
    codigo = fonte.read_text(encoding="utf-8")
    linha = next(x for x in codigo.splitlines() if x.startswith("VERSAO = "))
    pasta = cliente.servicos.settings.pacote_local / "scripts"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"{nome}.py").write_text(
        codigo.replace(linha, f"VERSAO = {versao}") + "\n# local\n", encoding="utf-8"
    )
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200


def test_arquivar_o_que_a_imagem_superou(cliente: Cliente) -> None:
    vigente = cliente.servicos.biblioteca.scripts["djen_publicacao_json"]
    _local(cliente, "djen_publicacao_json", 1)
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    item = next(i for i in fila if i["tipo"] == "scripts_locais_superados")
    assert item["argumentos"] == {"script": "djen_publicacao_json", "acao": "arquivar"}
    [s] = cliente.get("/v1/biblioteca/locais", "ia").json()["scripts"]
    assert s["situacao"] == "ignorado" and s["passa_a_valer"] == f"{vigente.nome}@{vigente.versao}"
    rota = "/v1/biblioteca/locais/djen_publicacao_json/arquivar"
    assert cliente.post(rota, "ia", json={"aplicar": True}).status_code == 403
    assert cliente.post(rota, json={}).json()["aplicado"] is False
    caminho = cliente.servicos.settings.pacote_local / "scripts/djen_publicacao_json.py"
    assert caminho.exists()
    r = cliente.post(rota, json={"aplicar": True}).json()
    assert not caminho.exists() and r["arquivo"].endswith("arquivados/djen_publicacao_json@1.py")
    assert cliente.servicos.biblioteca.locais == []
    assert cliente.post(rota, json={"aplicar": True}).status_code == 404
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert "scripts_locais_superados" not in {i["tipo"] for i in fila}
    acoes = {i["acao"] for i in cliente.get("/v1/auditoria").json()["itens"]}
    assert "arquivar_script_local" in acoes


def test_o_parado_se_arquiva_sozinho_um_dia_depois(cliente: Cliente) -> None:
    """A imagem nova traz o parser, e o local que ela superou não fica avisando para sempre. No
    primeiro dia ele espera: quem volta à versão anterior ainda precisa dele."""
    _local(cliente, "djen_publicacao_json", 1)
    _local(cliente, "captura_jusbr_json", 99)  # mais novo que o da imagem: continua valendo
    pasta = cliente.servicos.settings.pacote_local

    def passar(dias: float) -> list[str]:
        portal = cliente.http.portal
        assert portal is not None
        feitos: list[str] = portal.call(
            cliente.servicos.arquivar_parados, time.time() + dias * 86_400
        )
        return feitos

    assert passar(0.9) == [] and (pasta / "scripts/djen_publicacao_json.py").exists()
    assert passar(1.1) == ["djen_publicacao_json"] and passar(1.1) == []
    locais = cliente.get("/v1/biblioteca/locais", "ia").json()["scripts"]
    assert [(s["script"], s["situacao"]) for s in locais] == [("captura_jusbr_json", "substitui")]
    assert (pasta / "arquivados" / "djen_publicacao_json@1.py").exists()
    trilha = cliente.get("/v1/auditoria?acao=arquivar_script_local").json()["itens"]
    assert [(i["quem"], i["alvo"]) for i in trilha] == [("sistema", "djen_publicacao_json@1")]
    # O que resta no disco é o que a biblioteca diz: recarregar não muda nada.
    cliente.post("/v1/biblioteca/recarregar")
    assert [s["script"] for s in cliente.get("/v1/biblioteca/locais", "ia").json()["scripts"]] == [
        "captura_jusbr_json"
    ]


def test_arquivar_o_que_substitui_volta_ao_da_imagem(cliente: Cliente) -> None:
    vigente = cliente.servicos.biblioteca.scripts["djen_publicacao_json"].versao
    _local(cliente, "djen_publicacao_json", 99)
    assert cliente.servicos.biblioteca.scripts["djen_publicacao_json"].versao == 99
    texto = _ferramenta(cliente, "ia", "consultar_script", locais=True)
    assert "em uso no lugar de" in texto
    args = {"script": "djen_publicacao_json", "acao": "arquivar"}
    texto = _ferramenta(cliente, "curador", "decidir_proposta", **args)
    assert "Nada mudou" in texto and "em uso no lugar de" in texto
    texto = _ferramenta(cliente, "curador", "decidir_proposta", aplicar=True, **args)
    assert "Arquivado" in texto
    assert cliente.servicos.biblioteca.scripts["djen_publicacao_json"].versao == vigente


def test_arquivar_quem_disputa_o_layout(cliente: Cliente) -> None:
    _local(cliente, "djen_antigo", 1, original="djen_publicacao_json")
    [s] = cliente.get("/v1/biblioteca/locais", "ia").json()["scripts"]
    assert s["situacao"] == "so_local" and s["passa_a_valer"] is None
    r = cliente.post("/v1/biblioteca/locais/djen_antigo/arquivar", json={"aplicar": True})
    assert r.status_code == 200 and "djen_antigo" not in cliente.servicos.biblioteca.scripts
    for ruim in ("..%2Fpacote", "djen_antigo"):
        rota = f"/v1/biblioteca/locais/{ruim}/arquivar"
        assert cliente.post(rota, json={}).status_code in (404, 422)
