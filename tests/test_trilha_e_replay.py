"""Trilha de eventos, varreduras, arquivo frio, poda, frescor, filtros e pedido do leitor
(D-66 a D-71). Dados sintéticos: CPF/CNPJ de teste e OABs inventadas."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .conftest import Cliente, cabecalho
from .test_descoberta import CPF, A, B, C, _capa
from .test_mcp import _ferramenta

FIXTURES = Path(__file__).parents[1] / "pacotes/juridico/fixtures/captura_jusbr_json"
CNJ_V2 = "1000003-05.2020.8.20.0001"


def _eventos(cliente: Cliente, papel: str = "ia", **params: Any) -> list[dict[str, Any]]:
    r = cliente.get("/v1/eventos", papel, params=params)
    assert r.status_code == 200, r.text
    itens: list[dict[str, Any]] = r.json()["itens"]
    return itens


def _visao(cliente: Cliente, nome: str, etiqueta: str) -> None:
    r = cliente.http.put(
        "/v1/visoes",
        json={"cliente": nome, "etiqueta": etiqueta, "ativa": True},
        headers=cabecalho("curador"),
    )
    assert r.status_code == 200, r.text


def test_oab_em_texto_e_no_pdpj_vira_chave_da_advogada(cliente: Cliente) -> None:
    texto = (FIXTURES / "caso_oab_jusbr_v2.json").read_text(encoding="utf-8")
    cliente.enviar(f"jusbr:{CNJ_V2}:captura", texto)
    cliente.processar()
    nota = cliente.get(f"/v1/entidades/{CNJ_V2}").json()
    advogados = {
        a["nome"]: a["oab"]
        for p in nota["consolidado"]["listas"]["partes"]
        for a in p.get("advogados", [])
    }
    assert advogados["Dra. Beltrana Advogada"] == "RN12345"
    assert advogados["ERICA ADVOGADA"] == "CE5432"
    # A advogada vira pessoa pela OAB, escrita de qualquer jeito.
    assert cliente.get("/v1/pessoas/oab:RN12345/perfil", "ia").status_code == 200
    r = cliente.get("/v1/pessoas/12.345-RN/processos", "ia").json()
    assert [i["entidade"] for i in r["itens"]] == [CNJ_V2]
    assert CNJ_V2 in _ferramenta(cliente, "ia", "processos_da_pessoa", documento_ou_oab="12.345/RN")


def test_contrato_404(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    # Pessoa que a base não conhece: 404 nas três rotas, não lista vazia.
    for url in ("", "/processos", "/perfil"):
        assert cliente.get(f"/v1/pessoas/oab:SP999{url}", "ia").status_code == 404
    # Conhecida, com filtro que não acha nada: 200 e lista vazia.
    r = cliente.get(f"/v1/pessoas/{CPF}/processos", "ia", params={"polo": "passivo"})
    assert r.status_code == 200 and r.json()["itens"] == []
    assert cliente.get(f"/v1/entidades/{B}").status_code == 404


def test_trilha_conta_o_que_mudou_sem_baixar_a_ficha(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A), etiquetas="cliente_a")
    cliente.processar()
    tipos = [(e["tipo"], e["pessoa"]) for e in _eventos(cliente, entidade=A)]
    assert ("processo_novo", None) in tipos
    assert ("pessoa_entrou", f"cpf:{CPF}") in tipos
    assert ("pessoa_entrou", "oab:RN12345") in tipos
    cursor = max(e["id"] for e in _eventos(cliente))

    # Nova captura: valor mudou, andamento novo, novo advogado informado, sem baixa explícita.
    nova = _capa(A, oab="RN 777")
    nova["valor_acao"] = 2500
    nova["movimentos"].append({"dataHora": "2024-05-02T10:00:00", "descricao": "Conclusos"})
    cliente.enviar(f"jusbr:{A}:captura", nova)
    cliente.processar()
    novos = _eventos(cliente, desde=cursor)
    por_tipo = {e["tipo"]: e for e in novos}
    assert por_tipo["campo_mudou"]["detalhes"] == {
        "campo": "valor_causa",
        "antes": 1000.0,
        "depois": 2500.0,
    }
    itens = por_tipo["itens_novos"]["detalhes"]
    assert itens["novos"] == 1 and itens["ultimo"] == "Conclusos"
    assert {(e["tipo"], e["pessoa"]) for e in novos if "pessoa" in e["tipo"]} == {
        ("pessoa_entrou", "oab:RN777"),
    }
    # Reenvio idêntico não gera evento.
    cliente.enviar(f"jusbr:{A}:captura", nova)
    cliente.processar()
    assert _eventos(cliente, desde=max(e["id"] for e in novos)) == []
    # Filtros: tipo, pessoa, etiqueta e data.
    assert {e["tipo"] for e in _eventos(cliente, tipo="campo_mudou,marco_novo")} <= {
        "campo_mudou",
        "marco_novo",
    }
    assert [e["entidade"] for e in _eventos(cliente, pessoa="oab:RN777")] == [A]
    assert _eventos(cliente, etiqueta="cliente_a") and not _eventos(cliente, etiqueta="outra")
    assert _eventos(cliente, desde_data="2099-01-01") == []
    assert cliente.get("/v1/eventos", "ia", params={"tipo": "xyz"}).status_code == 422

    # Leitor: só o que está na carteira dele.
    assert _eventos(cliente, "leitor_a") == []
    _visao(cliente, "a", "cliente_a")
    assert {e["entidade"] for e in _eventos(cliente, "leitor_a")} == {A}
    texto = _ferramenta(cliente, "leitor_a", "o_que_mudou", numero=A)
    assert "campo_mudou" in texto and "valor_causa" in texto


def test_varredura_registra_contagem_novos_e_variacao(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    r = cliente.post(
        "/v1/descobertas:lote",
        "robo",
        json={
            "itens": [{"numero": A}, {"numero": B}],
            "busca": f"cpf:{CPF}",
            "varredura": {"tribunal": "tjrn", "total": 2, "consultado_em": "2026-12-01"},
        },
    )
    assert r.status_code == 200, r.text
    v = r.json()["varredura"]
    assert (v["tribunal"], v["achados"], v["novos_para_pessoa"], v["novos_na_base"]) == (
        "TJRN",
        2,
        1,
        1,
    )
    assert v["exemplos_novos"] == [B] and v["variacao"] is None
    cliente.processar()
    # Segunda varredura, sem nada a listar (só a contagem): variação contra a anterior.
    r = cliente.post(
        "/v1/descobertas:lote",
        "robo",
        json={"busca": CPF, "varredura": {"tribunal": "TJRN", "total": 5}},
    )
    assert r.status_code == 200, r.text
    assert (r.json()["varredura"]["anterior"], r.json()["varredura"]["variacao"]) == (2, 3)
    historico = cliente.get(f"/v1/pessoas/{CPF}/varreduras", "ia").json()["varreduras"]
    assert [h["total"] for h in historico] == [5, 2]
    assert cliente.get(f"/v1/pessoas/{CPF}/perfil", "ia").json()["varreduras"][0]["total"] == 5
    # Sem busca ou sem itens e sem varredura: recusa.
    assert (
        cliente.post("/v1/descobertas:lote", "robo", json={"varredura": {"total": 1}}).status_code
        == 422
    )
    assert cliente.post("/v1/descobertas:lote", "robo", json={"itens": []}).status_code == 422


def test_contato_novo_vira_evento_sem_o_valor(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    item = {"pessoa": CPF, "tipo": "telefone", "valor": "84999990000", "fonte": "planilha"}
    cliente.post("/v1/contatos:lote", "robo", json={"itens": [item]})
    cliente.post("/v1/contatos:lote", "robo", json={"itens": [{**item, "fonte": "outra"}]})
    [ev] = _eventos(cliente, tipo="contato_novo")
    assert ev["pessoa"] == f"cpf:{CPF}"
    assert ev["detalhes"] == {"tipos": ["telefone"], "fontes": ["planilha"]}
    assert "84999990000" not in json.dumps(ev)


def test_arquivo_frio_mantem_o_replay_depois_do_descarte(cliente: Cliente, tmp_path: Path) -> None:
    settings = cliente.servicos.settings
    settings.arquivo_frio = tmp_path / "frio"
    settings.retencao_bruto_seconds = 0
    enviado = cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    r = cliente.post("/v1/manutencao").json()
    assert (r["corpos_apagados"], r["corpos_arquivados"]) == (1, 1)
    assert len(list((tmp_path / "frio").glob("*/*.zlib"))) == 1
    # O corpo saiu do banco mas continua legível e a reanálise refaz tudo.
    b = cliente.get(f"/v1/brutos/{enviado['id']}?conteudo=true", "ia").json()
    assert json.loads(b["conteudo"])["numero_processo"] == A
    sim = cliente.post(f"/v1/entidades/{A}/reanalisar", "ia").json()
    assert sim["capturas"]["sem_corpo"] == 0 and sim["capturas"]["reexecutadas"] == 1


def test_poda_de_versoes_so_com_arquivo_frio(cliente: Cliente, tmp_path: Path) -> None:
    settings = cliente.servicos.settings
    settings.versoes_por_chave = 1
    chave = f"jusbr:{A}:capa"
    for valor in (1000, 2000, 3000):
        cliente.enviar(f"jusbr:{A}:captura", {**_capa(A), "valor_acao": valor})
        cliente.processar()
    assert len(cliente.get(f"/v1/chaves/{chave}/versoes").json()["versoes"]) == 3
    assert cliente.post("/v1/manutencao").json()["versoes_podadas"] == 0  # sem frio, não poda
    settings.arquivo_frio = tmp_path / "frio"
    assert cliente.post("/v1/manutencao").json()["versoes_podadas"] >= 2
    [atual] = cliente.get(f"/v1/chaves/{chave}/versoes").json()["versoes"]
    assert atual["dados"]["valor_causa"] == 3000
    # A trilha guarda o que mudou entre as versões que saíram.
    mudancas = [e["detalhes"]["depois"] for e in _eventos(cliente, tipo="campo_mudou")]
    assert mudancas == [2000.0, 3000.0]


def test_frescor_em_lote(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.post("/v1/descobertas:lote", "robo", json={"itens": [{"numero": B}]})
    cliente.processar()
    cliente.post("/v1/pedidos:lote", "ia", json={"itens": [{"entidade": B, "peca": "capa"}]})
    lote = [A, B, C, "0801111-00.2024.8.20.0001"]
    r = cliente.post("/v1/entidades:frescor", "robo", json={"entidades": lote})
    assert r.status_code == 200, r.text
    estados = {i["entidade"]: i for i in r.json()["itens"]}
    assert estados[A]["estado"] == "fresca" and estados[A]["ultima_captura"]
    assert estados[B]["estado"] == "minima" and estados[B]["pedidos_abertos"] == ["capa"]
    assert estados[C]["estado"] == "inexistente"
    assert r.json()["contagem"]["invalido"] == 1
    pergunta = {"entidades": [A], "dias": 0}
    velhas = cliente.post("/v1/entidades:frescor", "ia", json=pergunta)
    assert velhas.json()["itens"][0]["estado"] == "velha"
    # Fora da carteira, o leitor recebe o mesmo que para um processo que ninguém tem (D-197).
    alheia = cliente.post("/v1/entidades:frescor", "leitor_a", json=pergunta)
    assert alheia.json()["itens"][0]["estado"] == "inexistente"


def test_filtros_novos_no_http_e_no_mcp(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    caro = {**_capa(B), "valor_acao": 90_000, "tribunal": "TJPB", "classe": "Execução Fiscal"}
    caro["data_ajuizamento"] = "2025-06-01T10:00:00"
    cliente.enviar(f"jusbr:{B}:captura", caro)
    cliente.processar()

    def nomes(**params: Any) -> list[str]:
        r = cliente.get("/v1/entidades", "ia", params=params)
        assert r.status_code == 200, r.text
        return sorted(i["entidade"] for i in r.json()["itens"])

    assert nomes(tribunal="tjpb") == [B]
    assert nomes(classe="fiscal") == [B]
    assert nomes(valor_min=50_000) == [B]
    assert nomes(valor_max=50_000) == [A]
    assert nomes(distribuido_desde="2025-01-01") == [B]
    assert nomes(parado_ha_dias=30) == [A, B]  # último andamento em 2024
    assert nomes(sem_atualizacao_dias=1) == []
    assert (
        cliente.get("/v1/entidades", "ia", params={"distribuido_desde": "ontem"}).status_code == 422
    )
    texto = _ferramenta(cliente, "ia", "buscar_processos", tribunal="TJPB", valor_min=1000)
    assert B in texto and A not in texto


def test_leitor_pede_captura_para_a_propria_carteira(cliente: Cliente) -> None:
    _visao(cliente, "a", "cliente_a")

    def pedir(papel: str, **corpo: Any) -> Any:
        return cliente.post("/v1/pedidos:lote", papel, json=corpo)

    r = pedir("leitor_a", itens=[{"entidade": C, "peca": "capa", "prioridade": 9}])
    assert r.status_code == 200, r.text
    assert r.json()["criados"] == 1
    [p] = cliente.get("/v1/pedidos", "robo").json()["pedidos"]
    assert p["prioridade"] == 5  # teto do leitor
    # O processo já está na carteira: capturado, o leitor vê.
    cliente.enviar(f"jusbr:{C}:captura", _capa(C, cpf="39053344705", oab=None))
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{C}", "leitor_a").status_code == 200
    # Dois softwares do mesmo cliente pedindo o mesmo processo: um pedido só.
    assert pedir("leitor_a", itens=[{"entidade": A, "peca": "capa"}]).json()["criados"] == 1
    assert pedir("leitor_a", itens=[{"entidade": A, "peca": "capa"}]).json()["criados"] == 0
    # Só para carteira e etiqueta dele; sem visão, sem carteira; com teto por chamada.
    assert (
        pedir("leitor_a", itens=[{"entidade": C, "peca": "capa"}], carteira="outra").status_code
        == 422
    )
    assert pedir("leitor_b", itens=[{"entidade": C, "peca": "capa"}]).status_code == 422
    assert pedir("leitor_a", etiqueta="cliente_b", peca="capa").status_code == 422
    muitos = [{"entidade": A, "peca": "capa"}] * 501
    assert pedir("leitor_a", itens=muitos).status_code == 422
