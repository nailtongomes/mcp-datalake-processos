"""Indicadores declarativos (D-27), resumo materializado (D-28), listas de casos e etiquetas em
bloco (D-29) e a tabela de análise (D-30)."""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from datalake.analises import Colunas, contar, ler_lista
from datalake.biblioteca import BibliotecaInvalida, carregar
from datalake.consolidacao import Registro, consolidar, resumo

from .conftest import PACOTE, Cliente, cabecalho, fixture_texto

CNJ = "1000004-41.2025.8.19.0001"
CNJ_V2 = "1000003-05.2020.8.20.0001"
CNJ_NOVO = "1000005-89.2026.8.19.0001"
PDPJ = json.loads(fixture_texto("captura_jusbr_json/caso_pdpj.json"))
JUSBR = json.loads(fixture_texto("captura_jusbr_json/caso_jusbr_v2.json"))
BIB = carregar([PACOTE])


def _registros() -> list[Registro]:
    esperado = json.loads(fixture_texto("captura_jusbr_json/caso_pdpj.esperado.json"))
    registros = []
    for f in esperado["fragmentos"]:
        fonte = f.get("fonte") or f["fonte_sugerida"]  # como chega pelo n8n (D-50)
        registros.append(Registro(f"{fonte}:{CNJ}:{f['tipo']}", fonte, f["tipo"], f["dados"], 1.0))
    return registros


def _mov(*itens: tuple[str, str]) -> Registro:
    movimentos = [
        {"id": f"m{i:016x}", "data_hora": d, "descricao": t} for i, (d, t) in enumerate(itens)
    ]
    return Registro("jusbr:x:movimentacao", "jusbr", "movimentacao", {"movimentos": movimentos}, 1)


def _pub(data: str, texto: str) -> Registro:
    pub = {"id": "t1", "data_disponibilizacao": data, "texto": texto}
    return Registro("djen:x:publicacao", "djen", "publicacao", {"publicacoes": [pub]}, 1)


def test_indicadores_do_pdpj_com_evidencia_e_alvo() -> None:
    c = consolidar(_registros(), BIB)
    ind = c["indicadores"]
    assert ind["citacao"]["valor"] == "deduzida"
    assert ind["citacao"]["data"] == "2025-04-02T11:00:00"
    assert "Juntada de Petição de contestação" in ind["citacao"]["evidencia"]
    assert ind["prazo_decorrido"]["alvos"] == ["BANCO EXEMPLO S.A"]
    assert ind["peticao_de"]["alvos"] == ["FINANCEIRA FICTICIA S A"]
    assert ind["contestacao"]["valor"] is True
    assert "revelia_decretada" not in ind and "desfecho" not in ind

    res = resumo(c, BIB)
    assert res["campos"]["classe"] == "Procedimento Comum Cível"  # mojibake desfeito
    assert res["ultimos"]["movimentos"]["data"] == "2025-06-10T09:00:00"
    assert res["contagens"] == {"documentos": 2, "movimentos": 8, "partes": 3}
    assert len(json.dumps(res)) < len(json.dumps(c))


def test_regras_de_indicador_ignorar_lista_e_escolha() -> None:
    c = consolidar(
        [
            _mov(
                ("2025-01-10T10:00:00", "Intimação: contestar sob pena de revelia"),
                ("2025-03-01T10:00:00", "Julgado improcedente o pedido"),
                ("2025-05-01T10:00:00", "Julgado procedente em parte o pedido"),
                ("2025-06-01T10:00:00", "Decretada a revelia do réu"),
            ),
            # Publicação que cita outro processo: "julgado procedente" ali não é o desfecho.
            _pub("2025-07-01", "Conforme precedente, o pedido foi julgado procedente no TJXX."),
        ],
        BIB,
    )
    ind = c["indicadores"]
    assert ind["revelia_decretada"]["data"] == "2025-06-01T10:00:00"
    assert ind["revelia_decretada"]["ocorrencias"] == 1  # "sob pena de revelia" é ignorado
    # escolha "ordem": procedente em parte vem antes de improcedente nas regras
    assert ind["desfecho"]["valor"] == "procedente em parte"
    assert ind["desfecho"]["ocorrencias"] == 2


def test_indicadores_invalidos_sao_recusados(tmp_path: Path) -> None:
    for regra, erro in (
        ({"indicador": "x", "padrao": "(?P<quem>a)"}, "alvo"),
        ({"indicador": "X-1", "padrao": "a"}, "indicador deve"),
        ({"indicador": "x", "padrao": "a", "em": ["nada"]}, "em deve"),
    ):
        pasta = tmp_path / regra["indicador"].lower().replace("-", "")
        pasta.mkdir(exist_ok=True)
        (pasta / "pacote.json").write_text(
            json.dumps(
                {
                    "prioridade_fontes": ["jusbr"],
                    "indicadores": {
                        "listas": {"movimentos": {"texto": "descricao", "data": "data_hora"}},
                        "regras": [regra],
                    },
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(BibliotecaInvalida, match=erro):
            carregar([pasta])


def test_colunas_com_parte_e_contagem() -> None:
    res = resumo(consolidar(_registros(), BIB), BIB)
    cols = Colunas(BIB, None, "banco exemplo", hoje=date(2025, 6, 20))
    linha = cols.linha(CNJ, res, ["lote-1"])
    assert linha["parte_polo"] == "passivo"
    assert linha["prazo_decorrido_parte"] is True
    assert linha["peticao_de_parte"] is False
    assert linha["revelia_decretada"] is False
    assert linha["dias_parado"] == 10
    assert linha["valor_causa"] == 15000.5
    assert linha["etiquetas"] == "lote-1"
    with pytest.raises(ValueError, match="coluna desconhecida"):
        Colunas(BIB, ["citacao_parte"], "x")
    with pytest.raises(ValueError, match="exigem o parâmetro parte"):
        Colunas(BIB, ["parte_polo"], None)
    grupos = contar([{"a": "x", "valor_causa": 1.0}, {"a": "x"}, {"a": None}], ["a"])
    assert grupos == [{"a": "x", "entidades": 2, "valor_causa": 1.0}, {"a": "", "entidades": 1}]


def test_ler_lista() -> None:
    nomes, invalidos = ler_lista(
        ["10000044120258190001", "??"],
        f"{CNJ}; {CNJ_NOVO}\n1000003-05.2020.8.20.0001 lixo 123",
    )
    assert nomes == [CNJ, CNJ_NOVO, CNJ_V2]
    assert invalidos == ["??"]


def _csv(texto: str) -> list[dict[str, str]]:
    assert texto.startswith("\ufeff")
    return list(csv.DictReader(io.StringIO(texto[1:]), delimiter=";"))


def test_relacao_de_casos_tabela_e_etiquetas_em_bloco(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", PDPJ)
    cliente.enviar(f"n8n:{CNJ_V2}:captura", JUSBR)
    cliente.processar()

    # A relação do cliente: dois já na base, um nunca visto, um lixo.
    r = cliente.post(
        "/v1/listas",
        "ia",
        json={"etiqueta": "Cliente-X-2026-12", "texto": f"{CNJ}\n{CNJ_V2}\n{CNJ_NOVO}\nabc"},
    )
    assert r.status_code == 200, r.text
    lista: dict[str, Any] = r.json()
    assert (lista["unicos"], lista["atual"], lista["sem_dados"]) == (3, 2, 1)
    assert lista["a_consultar"] == 1 and lista["amostras"]["sem_dados"] == [CNJ_NOVO]
    faltam = cliente.get("/v1/listas/cliente-x-2026-12/consultar", "ia").text
    assert faltam == f"{CNJ_NOVO}\n"
    # Quem só captura pergunta o mesmo, sem poder ler a base (D-318).
    assert cliente.get("/v1/listas/cliente-x-2026-12/consultar", "robo").text == faltam
    assert cliente.get("/v1/listas/cliente-x-2026-12/consultar", "leitor_a").status_code == 403
    tudo = cliente.get("/v1/listas/cliente-x-2026-12/consultar?dias=0&formato=json", "ia").json()
    assert tudo["a_consultar"] == 3

    # Tabela para o Excel: ; e vírgula decimal; quem é o cliente vem na consulta.
    r = cliente.get(
        "/v1/analises/tabela?etiqueta=cliente-x-2026-12&parte=banco exemplo|outra parte", "ia"
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    linhas = {x["entidade"]: x for x in _csv(r.text)}
    assert set(linhas) == {CNJ, CNJ_V2}  # sem dados não vira linha
    pdpj = linhas[CNJ]
    assert pdpj["valor_causa"] == "15000,50"
    assert (pdpj["parte_polo"], pdpj["prazo_decorrido_parte"]) == ("passivo", "sim")
    assert pdpj["citacao"] == "deduzida" and pdpj["revelia_decretada"] == "nao"
    assert pdpj["etiquetas"] == "cliente-x-2026-12"
    assert linhas[CNJ_V2]["transito_em_julgado"] == "sim"

    r = cliente.get(
        "/v1/analises/tabela?campos=entidade,citacao_evidencia,qtd_movimentos&formato=jsonl"
        "&tem=citacao",
        "ia",
    )
    assert [json.loads(x) for x in r.text.splitlines()] == [
        # Sem andamento de citação, quem prova é o que só acontece depois dela (D-314).
        {
            "entidade": CNJ_V2,
            "citacao_evidencia": "Julgado procedente o pedido",
            "qtd_movimentos": 8,
        },
        {
            "entidade": CNJ,
            "citacao_evidencia": "PETIÇÃO PROTOCOLADA JUNTADA - Juntada de Petição de contestação "
            "- FINANCEIRA FICTICIA S A (XX0000 - CICLANO ADVOGADO)",
            "qtd_movimentos": 8,
        },
    ]
    assert cliente.get("/v1/analises/tabela?campos=nada_parte", "ia").status_code == 422
    # Leitor tira a tabela da carteira dele (D-64): aqui nada foi liberado a ele.
    sem_carteira = cliente.get("/v1/analises/tabela", "leitor_a")
    assert sem_carteira.status_code == 200 and CNJ not in sem_carteira.text

    cont = cliente.get("/v1/analises/contagem?por=tribunal,citacao", "ia").json()
    assert cont["total"] == 2
    assert {(g["tribunal"], g["citacao"]) for g in cont["grupos"]} == {
        ("TJXX", "deduzida"),
        ("TJRN", "deduzida"),
    }
    assert cont["valor_causa"] == 25000.5

    # Filtro por novidade e por indicador; etiqueta em bloco pelo filtro inteiro.
    novos = cliente.get("/v1/entidades?novidades_desde=2026-01-01", "ia").json()["itens"]
    assert [e["entidade"] for e in novos] == [CNJ_V2]
    com_prazo = cliente.get("/v1/entidades?tem=prazo_decorrido", "ia").json()["itens"]
    assert [e["entidade"] for e in com_prazo] == [CNJ]
    assert "prazo_decorrido" in com_prazo[0]["indicadores"]
    corpo = {"filtro": {"tem": ["prazo_decorrido"]}, "etiquetas": ["revisar"]}
    assert cliente.post("/v1/etiquetas:filtro", "ia", json=corpo).json() == {"alteradas": 1}
    assert cliente.post("/v1/etiquetas:filtro", "ia", json=corpo).json() == {"alteradas": 0}
    revisar = cliente.get("/v1/entidades?etiqueta=revisar", "ia").json()["itens"]
    assert [e["entidade"] for e in revisar] == [CNJ]
    corpo["remover"] = True
    assert cliente.post("/v1/etiquetas:filtro", "ia", json=corpo).json() == {"alteradas": 1}

    # Fim da campanha: a etiqueta sai de tudo, mas não derruba visão de cliente sem querer.
    assert cliente.http.put(
        "/v1/visoes",
        json={"cliente": "a", "etiqueta": "cliente-x-2026-12", "ativa": True},
        headers=cabecalho("curador"),
    ).is_success
    apagar = "/v1/etiquetas/cliente-x-2026-12"
    r = cliente.http.delete(apagar, headers=cabecalho("ia"))
    assert r.status_code == 422 and "visão de a" in r.text
    r = cliente.http.delete(f"{apagar}?forcar=true", headers=cabecalho("ia"))
    assert r.status_code == 422 and "só o curador" in r.text  # D-252
    r = cliente.http.delete(f"{apagar}?forcar=true", headers=cabecalho("curador"))
    assert r.json() == {
        "etiqueta": "cliente-x-2026-12",
        "removidas": 3,
        "visoes_afetadas": ["a"],
    }

    # Ficha para agentes traz os indicadores com a evidência.
    md = cliente.get(f"/v1/entidades/{CNJ}?formato=md").text
    assert "## Indicadores" in md
    assert "| Prazo decorrido | sim | 2025-05-20 | BANCO EXEMPLO S.A |" in md
