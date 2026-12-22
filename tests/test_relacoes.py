"""Relação de processos sem padrão (D-114): planilha, CSV, array e dataframe viram fichas mínimas.

Cenários do uso real: worker que pesquisa um CNPJ, CPF, OAB ou nome todo dia; planilha com o
número, o que foi pesquisado e a fonte; processo em segredo, de que só se sabe o número e de que
certidão ele saiu. Dados sintéticos.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from datalake import relacoes

from .conftest import Cliente, cabecalho
from .test_agentes import _ferramenta
from .test_descoberta import CNPJ, CPF, A, B, C, _capa

SECO = A.replace("-", "").replace(".", "")
CERTIDAO = "Certidão negativa do TJRN"


def _enviar(cliente: Cliente, dados: Any, papel: str = "robo", **extra: Any) -> dict[str, Any]:
    r = cliente.post("/v1/relacoes", papel, json={"dados": dados, **extra})
    assert r.status_code == 200, r.text
    corpo: dict[str, Any] = r.json()
    cliente.processar()
    return corpo


def _listas(cliente: Cliente, numero: str) -> dict[str, Any]:
    r = cliente.get(f"/v1/entidades/{numero}", "ia")
    assert r.status_code == 200, r.text
    listas: dict[str, Any] = r.json()["consolidado"]["listas"]
    return listas


def _versoes(cliente: Cliente, numero: str) -> int:
    registros = cliente.get(f"/v1/entidades/{numero}", "ia").json()["registros"]
    versao: int = next(r["versao"] for r in registros if r["tipo"] == "descoberta")
    return versao


# --- Leitura: o mesmo conteúdo, do jeito que cada um manda ----------------------------------

_LINHA = {"Nº do Processo": A, "CPF/CNPJ": "11.222.333/0001-81", "Fonte": CERTIDAO}


@pytest.mark.parametrize(
    "dados",
    [
        [_LINHA],
        {"total": 1, "processos": [_LINHA]},
        {k: {"0": v} for k, v in _LINHA.items()},  # DataFrame.to_dict()
        {k: [v] for k, v in _LINHA.items()},  # to_dict("list")
        {"columns": list(_LINHA), "data": [list(_LINHA.values())]},  # orient="split"
        [list(_LINHA), list(_LINHA.values())],
        "\t".join(_LINHA) + "\n" + "\t".join(_LINHA.values()),  # colado do Excel
        "\ufeff" + ";".join(_LINHA) + "\r\n" + ";".join(_LINHA.values()) + "\r\n",
        f'"Nº do Processo","CPF/CNPJ","Fonte"\n"{A}","{CNPJ}","{CERTIDAO}"',
        "Relatório de buscas\nEmitido em 20/12/2026\n\n"
        + ";".join(_LINHA)
        + "\n"
        + ";".join(_LINHA.values()),
        json.dumps([_LINHA]),
    ],
)
def test_qualquer_formato_da_o_mesmo_item(dados: Any) -> None:
    r = relacoes.ler(dados)
    assert r.recusados == [] and r.avisos == [] and r.ignoradas == []
    assert r.itens == {
        A: {
            "numero": A,
            "buscas": [{"por": "cnpj", "valor": CNPJ}],
            "origens": [{"fonte": CERTIDAO, "pesquisa": f"cnpj:{CNPJ}"}],
        }
    }


def test_so_numeros_e_colunas_sem_nome() -> None:
    assert list(relacoes.ler(f"{A}\n{B}\n").itens) == [A, B]
    assert list(relacoes.ler([A, SECO, B]).itens) == [A, B]
    r = relacoes.ler([[A, CPF, "e-SAJ"]])
    assert r.colunas == {"coluna_1": "numero", "coluna_2": "pesquisa"}
    assert r.ignoradas == ["coluna_3"]
    r = relacoes.ler([[A, CPF, "e-SAJ"]], colunas={"coluna_3": "fonte"})
    assert r.itens[A]["origens"] == [{"fonte": "e-SAJ", "pesquisa": f"cpf:{CPF}"}]


@pytest.mark.parametrize(
    ("valor", "campo", "esperado"),
    [
        ("529.982.247-25", "pesquisa", f"cpf:{CPF}"),
        ("11.222.333/0001-81", "pesquisa", f"cnpj:{CNPJ}"),
        ("12.345/RN", "pesquisa", "oab:RN12345"),
        ("Maria  Exemplo", "pesquisa", "nome:MARIA EXEMPLO"),
        (191, "cnpj", None),  # curto demais para adivinhar
        ("nome: Zé", "pesquisa", "nome:ZÉ"),
        ("529.982.247-26", "pesquisa", None),  # dígito errado não vira outra pessoa
        ("529.982.247-25", "cnpj", None),
        ("", "pesquisa", None),
    ],
)
def test_o_que_foi_pesquisado(valor: Any, campo: str, esperado: str | None) -> None:
    assert relacoes.pesquisa(valor, campo) == esperado


def test_o_que_o_excel_estraga() -> None:
    """Zero à esquerda se recupera (o dígito verificador confirma); dígito perdido, não."""
    r = relacoes.ler([{"processo": int(SECO)}, {"processo": 8.01111142024820e17}])
    assert list(r.itens) == [A]
    assert r.recusados[0]["linha"] == 2 and "Excel" in r.recusados[0]["motivo"]
    for perdido in ("8,01111E+17", SECO[1:-4] + "0000", "80111114202482" + "00000"):
        r = relacoes.ler([{"processo": B}, {"processo": perdido}])
        assert list(r.itens) == [B] and len(r.recusados) == 1, perdido


def test_linha_ruim_nao_some_nem_derruba_as_outras() -> None:
    r = relacoes.ler(
        f"processo;cpf;obs\n{A};52998224726;x\n10480.720123/2019-11;;y\n;;\n{B[:8]}99{B[10:]};;z\n",
        fonte="planilha",
    )
    assert list(r.itens) == [A] and r.linhas == 3
    assert [x["linha"] for x in r.recusados] == [3, 5]
    assert "numeração antiga" in r.recusados[0]["motivo"]
    assert "dígito verificador" in r.recusados[1]["motivo"]
    assert "linha 2" in r.avisos[0] and "buscas" not in r.itens[A]
    assert r.itens[A]["outras_colunas"] == [{"obs": "x"}]


def test_erros_dizem_o_que_fazer() -> None:
    with pytest.raises(ValueError, match="Feito"):
        relacoes.ler([{"Feito": A}])
    assert list(relacoes.ler([{"Feito": A}], colunas={"feito": "numero"}).itens) == [A]
    with pytest.raises(ValueError, match="campo desconhecido"):
        relacoes.ler([{"Feito": A}], colunas={"Feito": "processo"})
    with pytest.raises(ValueError, match="busca"):
        relacoes.ler([A], busca="cpf:52998224726")


# --- A base --------------------------------------------------------------------------------


def test_busca_nova_nao_apaga_a_anterior(cliente: Cliente) -> None:
    """O erro de antes: achado pelo CPF e depois pela OAB, o processo sumia do CPF."""
    for busca, item in (
        (f"cpf:{CPF}", {"numero": A, "classe": "Procedimento Comum", "polo_ativo": ["MARIA"]}),
        ("oab:RN12345", {"numero": A}),
    ):
        r = cliente.post("/v1/descobertas:lote", "robo", json={"busca": busca, "itens": [item]})
        assert r.status_code == 200
        cliente.processar()
    c = cliente.get(f"/v1/entidades/{A}", "ia").json()["consolidado"]
    assert c["campos"]["classe"]["valor"] == "Procedimento Comum"
    assert [p["nome"] for p in c["listas"]["partes"]] == ["MARIA"]
    for chave in (f"cpf:{CPF}", "oab:RN12345"):
        assert cliente.get(f"/v1/pessoas/{chave}/processos", "ia").status_code == 200

    # Reanalisar o histórico dá a mesma ficha: é o caminho de quem perdeu dado antes.
    r = cliente.post(f"/v1/entidades/{A}/reanalisar", "curador", json={"aplicar": False}).json()
    assert [x["situacao"] for x in r["chaves"]] == ["igual"]


def test_reanalise_recupera_o_que_a_versao_antiga_apagou(cliente: Cliente) -> None:
    from sqlalchemy import update

    from datalake.schema import limpos

    for busca in (f"cpf:{CPF}", "oab:RN12345"):
        cliente.post(
            "/v1/descobertas:lote", "robo", json={"busca": busca, "itens": [{"numero": A}]}
        )
        cliente.processar()

    async def como_na_versao_antiga() -> None:
        dados = {"numero": A, "buscas": [{"id": "oab:RN12345", "por": "oab", "valor": "RN12345"}]}
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(
                update(limpos)
                .where(limpos.c.entidade == A, limpos.c.versao == 2)
                .values(dados=dados, hash_limpo="antigo", script_versao=1)
            )

    cliente.http.portal.call(como_na_versao_antiga)  # type: ignore[union-attr]
    corpo = {"defasadas": True, "script": "descoberta_json", "aplicar": True}
    r = cliente.post("/v1/reanalises:lote", "curador", json=corpo)
    assert r.status_code == 200, r.text
    assert {b["id"] for b in _listas(cliente, A)["buscas"]} == {f"cpf:{CPF}", "oab:RN12345"}


def test_worker_diario_recebe_so_o_que_e_novo(cliente: Cliente) -> None:
    por_nome = {"busca": "nome:Maria Exemplo", "fonte": "e-SAJ"}
    r = _enviar(cliente, [A, B], **por_nome)
    assert r["novos"] == [A, B] and r["novas_buscas"] == []
    for _ in range(2):  # amanhã, tudo igual: nada entra na fila
        r = _enviar(cliente, [A, B], **por_nome, etiquetas="nome_maria")
        assert r["contagem"]["repetido"] == 2 and r["novos"] == []
    assert cliente.get("/v1/resumo", "ia").json()["recebidos"] == 2
    r = _enviar(cliente, [A, B, C], **por_nome)
    assert r["novos"] == [C]
    # Outra pesquisa que acha o mesmo processo é novidade, mas não processo novo.
    r = _enviar(cliente, [A], busca=f"cpf:{CPF}", fonte="e-SAJ")
    assert r["novos"] == [] and r["novas_buscas"] == [A]
    versao = _versoes(cliente, A)
    for busca in ("nome:MARIA EXEMPLO", f"cpf:{CPF}", "nome:maria exemplo"):
        _enviar(cliente, [{"numero": A, "classe": "Execução"}], busca=busca, fonte="e-SAJ")
    assert _versoes(cliente, A) == versao + 1  # a classe; alternar as buscas não cria versão
    # A etiqueta do reenvio vale mesmo sem captura nova.
    r2 = cliente.get("/v1/entidades?etiqueta=nome_maria", "ia").json()
    assert sorted(i["entidade"] for i in r2["itens"]) == [A, B]


def test_segredo_de_justica_so_com_numero_e_origem(cliente: Cliente) -> None:
    _enviar(
        cliente,
        [{"processo": A, "cnpj": CNPJ, "fonte": CERTIDAO, "segredo de justiça": "Sim"}],
    )
    nota = cliente.get(f"/v1/entidades/{A}", "ia").json()
    assert nota["confianca"]["situacao"] == "restrito"
    assert nota["confianca"]["proximo_passo"] is None  # pedir captura não resolve
    md = cliente.get(f"/v1/entidades/{A}?formato=md", "ia").text
    assert f"De onde veio: {CERTIDAO} (cnpj:{CNPJ})." in md
    assert "segredo de justiça" in md and "peça nova captura" not in md
    assert "Achado pela busca" not in md  # já dito na origem
    assert cliente.get(f"/v1/pessoas/cnpj:{CNPJ}/processos", "ia").status_code == 200
    resumo = cliente.get(f"/v1/fichas?numeros={A}", "ia").json()["itens"][0]
    assert resumo["confianca"]["situacao"] == "restrito"
    # Se um dia a capa vier, ela toma o lugar e a origem continua registrada.
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    nota = cliente.get(f"/v1/entidades/{A}", "ia").json()
    assert nota["confianca"]["situacao"] != "restrito"
    assert nota["consolidado"]["listas"]["origens"][0]["fonte"] == CERTIDAO


def test_uma_linha_por_parte_vira_um_processo(cliente: Cliente) -> None:
    r = _enviar(
        cliente,
        "Processo\tAutor\tRéu\tClasse\tEtiqueta\n"
        f"{A}\tMARIA\t\tExecução\tlote 1\n{A}\t\tBANCO Y\t\t",
        etiquetas="acervo",
    )
    assert r["contagem"]["linhas"] == 2 and r["contagem"]["processos"] == 1
    assert {(p["polo"], p["nome"]) for p in _listas(cliente, A)["partes"]} == {
        ("ativo", "MARIA"),
        ("passivo", "BANCO Y"),
    }
    assert cliente.get(f"/v1/entidades/{A}", "ia").json()["etiquetas"] == ["acervo", "lote-1"]


def test_nao_enriquece_e_o_job_puxa_pela_etiqueta(cliente: Cliente) -> None:
    _enviar(cliente, [A, B], busca=f"cnpj:{CNPJ}", etiquetas=f"cnpj:{CNPJ}")
    assert cliente.get("/v1/pedidos/resumo", "ia").json()["por_estado"].get("aberto", 0) == 0
    corpo = {"etiqueta": f"cnpj:{CNPJ}", "peca": "capa"}
    assert cliente.post("/v1/pedidos:lote", "ia", json=corpo).json()["criados"] == 2


def test_simular_nao_grava(cliente: Cliente) -> None:
    r = _enviar(cliente, [A], simular=True, etiquetas="acervo")
    assert r["simulado"] and r["novos"] == [A] and r["exemplos"][0]["numero"] == A
    assert cliente.get(f"/v1/entidades/{A}", "ia").status_code == 404
    assert cliente.get("/v1/resumo", "ia").json()["recebidos"] == 0


def test_recusas_da_rota(cliente: Cliente) -> None:
    def codigo(corpo: dict[str, Any], papel: str = "robo") -> int:
        status: int = cliente.post("/v1/relacoes", papel, json=corpo).status_code
        return status

    assert codigo({"dados": [A]}, "leitor_a") == 403
    assert codigo({"dados": []}) == 422
    assert codigo({"dados": ["123"]}) == 422
    assert codigo({"dados": [A], "etiquetas": "a/b"}) == 422
    assert codigo({"dados": [A], "desconhecido": 1}) == 422
    assert codigo({"dados": [None, [None], []]}) == 422


def test_mcp_simula_grava_e_avisa_do_cliente(cliente: Cliente) -> None:
    args: dict[str, Any] = {
        "dados": f"Feito;CNPJ;Vara\n{A};{CNPJ};1ª\n123;;",
        "fonte": CERTIDAO,
        "etiquetas": ["cliente_a"],
        "colunas": {"Feito": "numero"},
    }
    visao = {"cliente": "a", "etiqueta": "cliente_a", "ativa": True}
    r = cliente.http.put("/v1/visoes", headers=cabecalho("curador"), json=visao)
    assert r.status_code == 200, r.text
    texto = _ferramenta(cliente, "ia", "enviar_relacao", **args)
    assert texto.startswith("Simulação, nada gravado: 1 processo(s) em 2 linha(s). Novos: 1")
    assert "Feito = numero" in texto and "Vara" in texto and "linha 3" in texto
    assert "abre os processos a cliente (cliente_a: a)" in texto and "aplicar=true" in texto
    texto = _ferramenta(cliente, "ia", "enviar_relacao", **args, aplicar=True)
    assert "Nada gravado" in texto and "liberar_cliente=true" in texto
    assert cliente.get(f"/v1/entidades/{A}", "ia").status_code == 404
    texto = _ferramenta(cliente, "ia", "enviar_relacao", **args, aplicar=True, liberar_cliente=True)
    assert texto.startswith("Gravado: 1 processo(s)")
    cliente.processar()
    assert _listas(cliente, A)["origens"][0]["fonte"] == CERTIDAO
