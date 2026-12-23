"""Menos ferramentas, mesmo alcance (D-161)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from datalake.api.declaracao import FERRAMENTAS, SUBSTITUIDAS
from datalake.api.ferramentas_operacao import VISOES

from .conftest import Cliente
from .test_esteira import CNJ
from .test_mcp import OUTRO, _base, _ferramenta, _rpc


def _ferramentas(cliente: Cliente, papel: str = "curador") -> dict[str, dict[str, Any]]:
    lista = _rpc(cliente, papel, "tools/list", {}, "completo").json()["result"]["tools"]
    return {t["name"]: t for t in lista}


def test_nome_antigo_ensina_o_novo(cliente: Cliente) -> None:
    esquemas = _ferramentas(cliente) | _ferramentas(cliente, "ia")
    assert not SUBSTITUIDAS.keys() & FERRAMENTAS.keys()
    for antigo, novo in SUBSTITUIDAS.items():
        nome, argumentos = re.match(r"(\w+)\(([^)]*)\)", novo).groups()  # type: ignore[union-attr]
        aceitos = esquemas[nome]["inputSchema"]["properties"]
        for argumento in re.findall(r"(\w+)=", argumentos):
            assert argumento in aceitos, (antigo, novo)
        for visao in re.findall(r'visao="(\w+)"', argumentos):
            assert visao in VISOES
        r = _rpc(cliente, "ia", "tools/call", {"name": antigo, "arguments": {"horas": 1}})
        r = r.json()["result"]
        assert r["isError"] and novo in r["content"][0]["text"], antigo


def test_a_equipe_ve_menos_ferramentas(cliente: Cliente) -> None:
    """Eram 100. Passar daqui pede juntar com alguma que já existe, não aumentar o número."""
    assert len(FERRAMENTAS) <= 70
    assert len(_ferramentas(cliente, "ia")) <= 59


def test_o_que_a_equipe_carrega_por_conversa(cliente: Cliente) -> None:
    """Sem perfil vem a curadoria (D-167). Passou do teto? Encurte ou mude de perfil, não o teto."""
    lista = _rpc(cliente, "curador", "tools/list", {}).json()["result"]["tools"]
    assert len(json.dumps(lista, ensure_ascii=False)) // 4 <= 9_800


def test_visoes_batem_com_a_ferramenta(cliente: Cliente) -> None:
    esquema = _ferramentas(cliente, "ia")["ver_operacao"]["inputSchema"]["properties"]
    assert set(esquema["visao"]["enum"]) == VISOES.keys()
    valores = {"horas": 24, "dias": 7, "fonte": "x", "script": "x", "motivo": "x"}
    valores |= {"minimo": 1, "queda_pp": 5, "limite": 5}
    assert valores.keys() == esquema.keys() - {"visao"}
    for visao, (_, aceitos) in VISOES.items():
        certos = {k: v for k, v in valores.items() if k in aceitos}
        for args in ({}, certos):
            r = _ferramenta(cliente, "supervisor", "ver_operacao", visao=visao, **args)
            assert "next_action" not in r, (visao, r)
        for sobra in valores.keys() - aceitos.keys():
            r = _ferramenta(cliente, "ia", "ver_operacao", visao=visao, **{sobra: valores[sobra]})
            assert f"não usa {sobra}" in r, (visao, sobra)


def test_ficha_de_um_ou_de_varios(cliente: Cliente) -> None:
    _base(cliente)
    assert _ferramenta(cliente, "ia", "ficha_processo", numero=CNJ).startswith("#")
    linha = _ferramenta(cliente, "ia", "ficha_processo", numero=CNJ, formato="resumo")
    assert linha.startswith(f"- {CNJ}") and "\n" not in linha.strip()
    duas = _ferramenta(cliente, "ia", "ficha_processo", numero=[CNJ, OUTRO])
    assert duas.count("\n- ") == 1 and OUTRO in duas
    dados = json.loads(_ferramenta(cliente, "ia", "ficha_processo", numero=[CNJ], formato="json"))
    assert dados["itens"][0]["numero"] == CNJ
    recusa = _ferramenta(cliente, "ia", "ficha_processo", numero=[CNJ], formato="simples")
    assert "um processo por vez" in recusa
    # O cliente continua vendo só o que é dele, na lista também.
    dele = _ferramenta(cliente, "leitor_a", "ficha_processo", numero=[CNJ, OUTRO])
    assert f"{OUTRO}: sem ficha para este token" in dele


def test_revogar_vai_sozinho(cliente: Cliente) -> None:
    r = json.loads(_ferramenta(cliente, "curador", "criar_compartilhamento", cliente="acme"))
    args = {"codigo": r["id"], "revogar": True}
    misturado = _ferramenta(cliente, "curador", "alterar_compartilhamento", dias=90, **args)
    assert "Nada mudou" in misturado
    ativos = _ferramenta(cliente, "curador", "listar_compartilhamentos")
    assert "acme" in ativos
    _ferramenta(cliente, "curador", "alterar_compartilhamento", **args)
    assert cliente.get("/v1/auditoria?acao=revogar_compartilhamento").json()


@pytest.mark.parametrize("args", [{}, {"numero": CNJ, "defasadas": True}, {"fonte": "eproc"}])
def test_reanalisar_nunca_adivinha_o_alcance(cliente: Cliente, args: dict[str, Any]) -> None:
    r = _ferramenta(cliente, "curador", "reanalisar", aplicar=True, **args)
    assert "Nada foi lido de novo" in r


def test_valor_que_nenhuma_fonte_informou_e_decisao_de_um_so(cliente: Cliente) -> None:
    item = {"entidade": CNJ, "campo": "classe", "valor": "X"}
    for itens, aplicar, aviso in (
        ([item, item], True, "um item por vez"),
        ([item], False, "não tem simulação"),
        ([item | {"valor": None, "fonte": "pje"}], True, "um item por vez"),
    ):
        args = {"itens": itens, "motivo": "conferido", "aplicar": aplicar, "valor_novo": True}
        r = _ferramenta(cliente, "curador", "resolver_conflitos", **args)
        assert aviso in r and "gravad" in r, r


def test_avisos_e_historico_na_mesma_ferramenta(cliente: Cliente) -> None:
    cliente.post("/v1/sinais", "leitor_a", json={"categoria": "erro", "texto": "vara errada"})
    [s] = json.loads(_ferramenta(cliente, "ia", "listar_sinais"))["sinais"]
    assert "fase" in _ferramenta(cliente, "leitor_a", "listar_sinais", sinal_id=s["id"])
    assert "Sem permissão" in _ferramenta(cliente, "leitor_a", "listar_sinais")


def test_scripts_e_reparo_dizem_o_que_falta(cliente: Cliente) -> None:
    assert "Falta o nome" in _ferramenta(cliente, "ia", "consultar_script", versoes=True)
    ambos = _ferramenta(cliente, "ia", "preparar_reparo", grupo_id=1, script="x")
    assert "grupo_id ou script" in ambos
    assert "locais vai sozinho" in _ferramenta(
        cliente, "ia", "consultar_script", nome="x", locais=True
    )
    com_id = _ferramenta(cliente, "ia", "listar_referencias", id=1, fonte="x")
    assert "filtros não valem" in com_id


@pytest.mark.parametrize(
    ("args", "falta"),
    [
        ({"acao": "reprocessar"}, "por grupo"),
        ({"acao": "reprocessar", "bruto_id": 1}, "por grupo"),
        ({"acao": "reprocessar", "grupo_id": 1, "motivo": "x"}, "por grupo"),
        ({"acao": "descartar", "motivo": "x"}, "Alvo ambíguo"),
        ({"acao": "descartar", "grupo_id": 1}, "pede motivo"),
        ({"acao": "descartar", "grupo_id": 1, "motivo": "x", "limite": 2}, "alvo inteiro"),
    ],
)
def test_decidir_pendencia_nunca_adivinha(
    cliente: Cliente, args: dict[str, Any], falta: str
) -> None:
    """Descartar é definitivo: um argumento que sobra não pode virar descarte de mais."""
    assert falta in _ferramenta(cliente, "curador", "decidir_pendencia", **args)


@pytest.mark.parametrize("acao", ["aprovar_sozinho", "parar_de_aprovar", "arquivar"])
def test_acao_por_parser_pede_o_parser(cliente: Cliente, acao: str) -> None:
    for args in ({}, {"id": 1, "script": "pje_capa_html"}):
        r = _ferramenta(cliente, "curador", "decidir_proposta", acao=acao, **args)
        assert "é por parser" in r
    args = {"acao": acao, "script": "pje_capa_html"}
    assert "Sem permissão" in _ferramenta(cliente, "ia", "decidir_proposta", **args)


def test_versao_so_falta_na_regra(cliente: Cliente) -> None:
    for args in ({"acao": "usar"}, {"acao": "voltar_ao_pacote", "versao": 1}):
        r = _ferramenta(cliente, "curador", "decidir_versao", tipo="coletor", nome="djen", **args)
        assert "Falta a versão" in r


def test_ninguem_cita_o_nome_antigo() -> None:
    """A fila do dia e os guias dizem que ferramenta usar: um nome antigo faria a IA dar voltas."""
    raiz = Path(__file__).parents[1]
    historico = {"versoes.md", "decisoes.md", "declaracao.py"}
    textos = [*(raiz / "docs").glob("*.md"), raiz / "README.md", raiz / "src/datalake/receitas.md"]
    codigo = [*(raiz / "src").rglob("instrucoes.py"), raiz / "src/datalake/curadoria.py"]
    # "roteiros" é palavra comum; e a rota de arquivar tem o nome da ferramenta que saiu.
    antigos = "|".join(n for n in SUBSTITUIDAS if "_" in n)
    for arquivo in [t for t in [*textos, *codigo] if t.name not in historico]:
        achados = re.findall(rf"\b(?:{antigos})\b", arquivo.read_text(encoding="utf-8"))
        assert not achados, (arquivo.name, achados)
