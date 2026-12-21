"""Cenário caótico: capturas em pedaços, repetidas, de fontes que discordam (D-18 a D-21)."""

from __future__ import annotations

import json
from typing import Any

from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar

from .conftest import PACOTE, Cliente, fixture_texto

CNJ = "1000001-52.2026.8.19.0001"
CONSOLIDADO = json.loads(fixture_texto("captura_jusbr_json/caso_consolidado.json"))
SOLTAS = json.loads(fixture_texto("captura_jusbr_json/caso_publicacoes_soltas.json"))
PROCESSO = json.loads(fixture_texto("captura_jusbr_json/caso_processo_solto.json"))
CNJ_SOLTO = PROCESSO["numero_processo"]


def _nota(cliente: Cliente, entidade: str = CNJ, papel: str = "curador") -> dict[str, Any]:
    r = cliente.get(f"/v1/entidades/{entidade}", papel)
    assert r.status_code == 200, r.text
    nota: dict[str, Any] = r.json()
    return nota


def _peticao(valor: str) -> str:
    return (
        "EXCELENTÍSSIMO SENHOR DOUTOR JUIZ DE DIREITO DA VARA DE EXEMPLO\n"
        f"CICLANO DE EXEMPLO propõe ação. Dá-se à causa o valor de R$ {valor}. OAB/MG 123.456"
    )


def test_consolidado_vira_fragmentos_e_visao_unica(cliente: Cliente) -> None:
    r = cliente.enviar(f"n8n:{CNJ}:captura", CONSOLIDADO, clientes=["a"])
    assert r["status"] == "novo"
    cliente.processar()

    nota = _nota(cliente)
    chaves = {x["chave"] for x in nota["registros"]}
    assert chaves == {
        f"jusbr:{CNJ}:capa",
        f"jusbr:{CNJ}:movimentacao",
        f"djen:{CNJ}:publicacao",
        f"autos:{CNJ}:peticao-inicial",
    }
    c = nota["consolidado"]
    # Capa (jusbr) e petição (autos) concordam no valor da causa: confirmação, não conflito.
    assert c["campos"]["valor_causa"] == {
        "valor": 12345.67,
        "fonte": "jusbr",
        "fontes": ["jusbr", "autos"],
        "conflito": False,
        "alternativas": [],
    }
    assert c["conflitos"] == []
    assert len(c["listas"]["publicacoes"]) == 2  # 3 na captura, uma repetida
    assert len(c["listas"]["movimentos"]) == 3  # repetido no mesmo segundo conta duas vezes
    assert {p["documento"] for p in c["listas"]["partes"]} == {"00000000191", "00000000000191"}
    assert "comarca" not in c["campos"]  # "JurisdicaoLocal#0001" não é comarca

    # O leitor do envelope lê os fragmentos (acesso herdado), com o consolidado do que vê.
    assert _nota(cliente, papel="leitor_a")["consolidado"]["campos"]["valor_causa"]["valor"]
    assert cliente.get(f"/v1/entidades/{CNJ}", "leitor_b").status_code == 404

    # Mesma captura de novo, com bytes diferentes (outra ordem de chaves): nada muda.
    cliente.enviar(f"n8n:{CNJ}:captura", dict(reversed(list(CONSOLIDADO.items()))))
    cliente.processar()
    assert all(x["versao"] == 1 for x in _nota(cliente)["registros"])


def test_colecao_acumula_entre_capturas(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", CONSOLIDADO)
    cliente.processar()
    # A mesma publicação, solta e mais completa (com espaços diferentes): enriquece o item.
    cliente.enviar(f"n8n:{CNJ}:captura", SOLTAS)
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/djen:{CNJ}:publicacao/versoes").json()["versoes"]
    assert len(versoes) == 2
    item = versoes[0]["dados"]["publicacoes"][-1]
    assert item["tipo_documento"] == "Despacho" and item["orgao"]
    assert len(versoes[0]["dados"]["publicacoes"]) == 2

    # O consolidado pobre chega de novo: vazio não apaga o que se sabia, nada de versão nova.
    cliente.enviar(f"n8n:{CNJ}:captura", {**CONSOLIDADO, "_meta": {}})
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/djen:{CNJ}:publicacao/versoes").json()["versoes"]
    assert len(versoes) == 2

    # Uma publicação nova, sozinha: a coleção ganha um item, não perde os anteriores.
    nova = {**SOLTAS[0], "data_disponibilizacao": "2026-12-01", "texto": "Designada audiência."}
    cliente.enviar(f"n8n:{CNJ}:captura", nova)
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/djen:{CNJ}:publicacao/versoes").json()["versoes"]
    assert [v["versao"] for v in versoes] == [3, 2, 1]
    publicacoes = versoes[0]["dados"]["publicacoes"]
    assert len(publicacoes) == 3
    assert publicacoes[-1]["texto"] == "Designada audiência."  # ordem por data
    assert versoes[0]["dados"]["numero_processo"] == CNJ  # a solta não apaga o que já se sabia


def test_conflito_entre_fontes_e_resolucao(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{CNJ_SOLTO}:captura", PROCESSO)  # valor 5000
    cliente.enviar(f"autos:{CNJ_SOLTO}:peticao-inicial", _peticao("6.000,00"))
    cliente.processar()

    c = _nota(cliente, CNJ_SOLTO)["consolidado"]
    assert c["campos"]["valor_causa"]["conflito"] is True
    assert c["campos"]["valor_causa"]["valor"] == 5000.0  # jusbr vem antes de autos
    [conflito] = c["conflitos"]
    assert conflito["campo"] == "valor_causa"
    assert [v["fontes"] for v in conflito["valores"]] == [["jusbr"], ["autos"]]

    fila = cliente.get("/v1/entidades?conflitos=true", "ia").json()["itens"]
    assert [e["entidade"] for e in fila] == [CNJ_SOLTO]

    r = cliente.post(
        f"/v1/entidades/{CNJ_SOLTO}/resolucoes",
        "curador",
        json={"campo": "valor_causa", "valor": 6000.0, "motivo": "petição corrigida"},
    )
    assert r.status_code == 200, r.text
    c = _nota(cliente, CNJ_SOLTO)["consolidado"]
    assert c["conflitos"] == []
    assert c["campos"]["valor_causa"]["valor"] == 6000.0
    assert c["campos"]["valor_causa"]["fonte"] == "curador"
    assert c["campos"]["valor_causa"]["fontes"] == ["autos"]
    assert cliente.get("/v1/entidades?conflitos=true", "ia").json()["itens"] == []

    # Uma fonte traz um terceiro valor: a resolução não esconde a novidade.
    cliente.enviar(f"autos:{CNJ_SOLTO}:peticao-inicial", _peticao("7.000,00"))
    cliente.processar()
    c = _nota(cliente, CNJ_SOLTO)["consolidado"]
    assert c["campos"]["valor_causa"]["conflito"] is True
    assert c["conflitos"][0]["criterio"] == "resolução desatualizada"

    # Desfazer volta para a prioridade das fontes.
    assert (
        cliente.http.delete(
            f"/v1/entidades/{CNJ_SOLTO}/resolucoes/valor_causa",
            headers={"Authorization": "Bearer curador-token-0123456789abcd"},
        ).status_code
        == 200
    )
    assert _nota(cliente, CNJ_SOLTO)["consolidado"]["campos"]["valor_causa"]["fonte"] == "jusbr"

    campo_inexistente = cliente.post(
        f"/v1/entidades/{CNJ_SOLTO}/resolucoes", "curador", json={"campo": "xyz", "valor": 1}
    )
    assert campo_inexistente.status_code == 422


def test_dados_de_outro_processo_param(cliente: Cliente) -> None:
    """Captura colada na chave errada não mistura dois processos na mesma nota."""
    cliente.enviar(f"n8n:{CNJ_SOLTO}:captura", CONSOLIDADO)
    cliente.processar()
    [grupo] = cliente.get("/v1/grupos", "ia").json()["grupos"]
    assert grupo["motivo"] == "entidade_divergente"
    # Sem ficha publicada é 404 (D-67); o corpo conta o que espera tratamento.
    r = cliente.get(f"/v1/entidades/{CNJ_SOLTO}")
    assert r.status_code == 404
    assert r.json()["pendentes"] == {f"n8n:{CNJ_SOLTO}:captura": 1}


def test_etiquetas_em_bloco_e_visao_de_cliente(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", CONSOLIDADO, etiquetas=["Campanha-X"])
    cliente.enviar(f"jusbr:{CNJ_SOLTO}:captura", PROCESSO)
    cliente.processar()

    lista = cliente.get("/v1/entidades?etiqueta=campanha-x", "ia").json()["itens"]
    assert [e["entidade"] for e in lista] == [CNJ]

    r = cliente.post(
        "/v1/etiquetas", "ia", json={"etiquetas": ["cliente-b"], "entidades": [CNJ, CNJ_SOLTO]}
    )
    assert r.json() == {"alteradas": 2}
    etiquetas = {e["etiqueta"]: e for e in cliente.get("/v1/etiquetas", "ia").json()["etiquetas"]}
    assert etiquetas["cliente-b"]["entidades"] == 2

    # Busca por parte, sem acento e sem caixa.
    achados = cliente.get("/v1/entidades?q=ciclano de exemplo", "ia").json()["itens"]
    assert [e["entidade"] for e in achados] == [CNJ_SOLTO]

    # Cliente b ainda não vê nada; a visão por etiqueta libera as duas entidades de uma vez.
    assert cliente.get("/v1/entidades", "leitor_b").json()["itens"] == []
    assert cliente.post("/v1/etiquetas", "leitor_b", json={}).status_code == 403
    r = cliente.http.put(
        "/v1/visoes",
        json={"cliente": "b", "etiqueta": "cliente-b"},
        headers={"Authorization": "Bearer curador-token-0123456789abcd"},
    )
    assert r.status_code == 200, r.text
    vistas = cliente.get("/v1/entidades", "leitor_b").json()["itens"]
    assert [e["entidade"] for e in vistas] == [CNJ, CNJ_SOLTO]
    # Leitor vê a ficha inteira (D-64); das etiquetas, só as das visões dele.
    assert vistas[0]["etiquetas"] == ["cliente-b"]  # campanha-x é organização interna
    nota = _nota(cliente, CNJ, "leitor_b")
    assert nota["etiquetas"] == ["cliente-b"] and "pendentes" not in nota
    assert nota["consolidado"]["campos"]["valor_causa"]["valor"] == 12345.67

    # Remover em bloco tira o acesso que vinha da etiqueta.
    cliente.post(
        "/v1/etiquetas",
        "ia",
        json={"etiquetas": ["cliente-b"], "entidades": [CNJ], "remover": True},
    )
    assert [e["entidade"] for e in cliente.get("/v1/entidades", "leitor_b").json()["itens"]] == [
        CNJ_SOLTO
    ]


def test_reconsolidar_e_ui(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", CONSOLIDADO)
    cliente.processar()
    assert cliente.post("/v1/entidades:reconsolidar").json() == {"reconsolidadas": 0}
    ui = cliente.http.get("/ui")
    assert ui.status_code == 200 and "datalake" in ui.text


# --- Consolidação (função pura) ---------------------------------------------------------------


def test_comparacao_tolerante_e_partes_juntadas() -> None:
    bib = carregar([PACOTE])

    def capa(nome: str, doc: str, polo: str = "passivo") -> dict[str, Any]:
        return {
            "numero": CNJ,
            "classe": "Procedimento Comum Cível",
            "orgao_julgador": "1ª Vara Cível",
            "partes": [{"polo": polo, "nome": nome, "documento": doc}],
        }

    registros = [
        Registro(
            "djen:x:capa", "djen", "capa", capa("Banco Ficticio S.A.", "00.000.000/0001-91"), 2
        ),
        Registro("jusbr:x:capa", "jusbr", "capa", capa("BANCO FICTICIO S/A", "00000000000191"), 1),
        Registro(
            "pje:x:capa",
            "pje",
            "capa",
            {
                **capa("BANCO FICTICIO - EM LIQUIDAÇÃO", "00000000000191"),
                "classe": "PROCEDIMENTO COMUM CIVEL",
            },
            3,
        ),
    ]
    c = consolidar(registros, bib)
    assert c["conflitos"] == []  # mesma classe sem acento e sem caixa
    assert c["campos"]["classe"]["fontes"] == ["jusbr", "djen", "pje"]  # ordem de prioridade
    [parte] = c["listas"]["partes"]
    assert parte["nome"] == "BANCO FICTICIO S/A"  # da fonte prioritária
    assert parte["fontes"] == ["jusbr", "djen", "pje"]
    assert parte["divergencias"] == {"nome": ["BANCO FICTICIO - EM LIQUIDAÇÃO"]}
