"""Duas fontes do mesmo processo não se apagam (D-50, D-51).

Cenário do teste externo: a mesma captura chega como ``jusbr`` (com CPF, OAB e dois
advogados) e depois como ``pdpj`` (sem CPF, sem OAB, um advogado só, valor da causa
diferente). Antes, as duas caíam na chave ``jusbr`` e a segunda apagava a primeira.
"""

from __future__ import annotations

from typing import Any

from .conftest import Cliente

CNJ = "0801234-12.2024.8.20.0001"


def _processo(
    valor: int, cpf: str | None, advogados: list[dict[str, Any]], movimento: str
) -> dict[str, Any]:
    return {
        "numero_processo": CNJ,
        "tribunal": "TJRN",
        "classe": "Procedimento Comum Cível",
        "valor_acao": valor,
        "orgao_julgador": "1ª Vara Cível de Natal",
        "partes": [
            {
                "polo": "ATIVO",
                "nome": "JOÃO DA SILVA",
                "documento": f"CPF {cpf}" if cpf else "",
                "advogados": advogados,
            },
            {"polo": "PASSIVO", "nome": "BANCO FICTICIO S.A.", "documento": "00000000000191"},
        ],
        "movimentos": [{"dataHora": "2024-03-15T10:00:00", "descricao": movimento}],
    }


JUSBR = _processo(
    50000,
    "52998224725",
    [
        {"nome": "MARIA OLIVEIRA", "oab": "RN 12345"},
        {"nome": "CARLOS SOUZA", "oab": "RN6789"},
    ],
    "Distribuído por sorteio",
)
PDPJ = _processo(75000, None, [{"nome": "Maria Oliveira"}], "Distribuido por sorteio.")


def _ficha(cliente: Cliente) -> dict[str, Any]:
    nota: dict[str, Any] = cliente.get(f"/v1/entidades/{CNJ}").json()
    return nota


def test_duas_fontes_nao_se_sobrescrevem(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{CNJ}:captura", JUSBR)
    cliente.enviar(f"pdpj:{CNJ}:captura", PDPJ)
    cliente.processar()
    nota = _ficha(cliente)
    assert {"jusbr", "pdpj"} <= set(nota["fontes"])
    c = nota["consolidado"]

    # Escalar divergente vira conflito, não troca silenciosa.
    [conflito] = [x for x in c["conflitos"] if x["campo"] == "valor_causa"]
    assert {float(v["valor"]) for v in conflito["valores"]} == {50000.0, 75000.0}

    # A parte é uma só: o CPF de uma fonte completa a outra.
    ativas = [p for p in c["listas"]["partes"] if p["polo"] == "ativo"]
    assert len(ativas) == 1, ativas
    [joao] = ativas
    assert joao["documento"] == "52998224725"
    assert set(joao["fontes"]) == {"jusbr", "pdpj"}
    # Advogados somados: a OAB da Maria fica, o Carlos não some.
    advogados = {a["nome"].upper(): a for a in joao["advogados"]}
    assert set(advogados) == {"MARIA OLIVEIRA", "CARLOS SOUZA"}
    assert advogados["MARIA OLIVEIRA"]["oab"] == "RN12345"

    # Mesmo andamento escrito de dois jeitos: um só.
    distribuicao = [m for m in c["listas"]["movimentos"] if m["data_hora"].startswith("2024-03-15")]
    assert len(distribuicao) == 1, distribuicao
    assert set(distribuicao[0]["fontes"]) == {"jusbr", "pdpj"}


def test_homonimo_com_documento_diferente_nao_se_junta(cliente: Cliente) -> None:
    outro = _processo(50000, "11144477735", [], "Distribuído por sorteio")
    cliente.enviar(f"jusbr:{CNJ}:captura", JUSBR)
    cliente.enviar(f"pdpj:{CNJ}:captura", outro)
    cliente.processar()
    ativas = [p for p in _ficha(cliente)["consolidado"]["listas"]["partes"] if p["polo"] == "ativo"]
    assert sorted(p["documento"] for p in ativas) == ["11144477735", "52998224725"]


def test_pelo_n8n_vale_a_fonte_do_formato(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", JUSBR)
    cliente.processar()
    assert "jusbr" in _ficha(cliente)["fontes"] and "n8n" not in _ficha(cliente)["fontes"]


def test_mesma_fonte_mesmo_andamento_reescrito_nao_duplica(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{CNJ}:captura", JUSBR)
    cliente.processar()
    segunda = {
        **JUSBR,
        "movimentos": [
            {"dataHora": "2024-03-15T10:00:00", "descricao": "DISTRIBUIDO POR SORTEIO."},
            {"dataHora": "2024-03-16T09:00:00", "descricao": "Conclusos para despacho"},
        ],
    }
    cliente.enviar(f"jusbr:{CNJ}:captura", segunda)
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/jusbr:{CNJ}:movimentacao/versoes").json()
    movimentos = versoes["versoes"][0]["dados"]["movimentos"]
    assert [m["data_hora"][:10] for m in movimentos] == ["2024-03-15", "2024-03-16"]
    # O id que já circulou continua o mesmo.
    assert movimentos[0]["descricao"] == "DISTRIBUIDO POR SORTEIO."


def test_cnj_com_digito_errado_vira_pendencia(cliente: Cliente) -> None:
    errado = "0801234-00.2024.8.20.0001"
    cliente.enviar(f"jusbr:{errado}:captura", {**JUSBR, "numero_processo": errado})
    cliente.processar()
    # Não vira ficha: nada publicado e fora da listagem; a pendência diz por quê.
    r = cliente.get(f"/v1/entidades/{errado}")
    assert r.status_code == 404 and r.json()["pendentes"]
    assert cliente.get("/v1/entidades", "ia", params={"q": errado}).json()["itens"] == []
    [grupo] = cliente.get("/v1/grupos", "ia").json()["grupos"]
    assert grupo["motivo"] == "cnj_invalido"
    assert "seria 12" in grupo["exemplo"]["erro"]

    r = cliente.post(
        "/v1/pedidos:lote",
        "ia",
        json={
            "itens": [
                {"entidade": CNJ, "peca": "capa"},
                {"entidade": errado, "peca": "capa"},
                {"entidade": "52998224725", "peca": "capa"},
            ]
        },
    ).json()
    assert r["criados"] == 1
    assert [x["entidade"] for x in r["recusados"]] == [errado, "52998224725"]
