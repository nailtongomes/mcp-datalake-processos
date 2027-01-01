"""O formato padrão: o software manda o dado estruturado, e a ficha muda na hora (D-361)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import Cliente, fixture_texto
from .test_consumo_cliente import emitir
from .test_esteira import CNJ, HTML

COMPLETO: dict[str, Any] = json.loads(fixture_texto("padrao_json/caso_completo.json"))


def _mandar(c: Cliente, *conteudos: Any, acesso: dict[str, Any] | None = None) -> dict[str, Any]:
    acesso = acesso or emitir(c, "gestor", contribuir=True)
    itens = [{"numero": CNJ, "fonte": "meu-software", "conteudo": x} for x in conteudos]
    r = c.http.post(
        "/v1/contribuicoes",
        headers={"Authorization": f"Bearer {acesso['token']}"},
        json={"usuario": "u-1", "itens": itens},
    )
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


@pytest.mark.parametrize("como", [dict, json.dumps])
def test_entra_na_ficha_na_hora(cliente: Cliente, como: Any) -> None:
    r = _mandar(cliente, como(COMPLETO))
    [item] = r["itens"]
    assert item["situacao"] == "na_ficha" and item["parser"].startswith("padrao_json@")
    [p] = r["processos"]
    assert p["na_carteira"] and "Execução de Título Extrajudicial" in json.dumps(
        p["ficha"], ensure_ascii=False
    )
    assert p["ficha"]["totais"]["andamentos"] == 3 and p["ficha"]["totais"]["publicacoes"] == 1
    assert p["ficha"]["totais"]["documentos"] == 2 and len(p["ficha"]["partes"]) == 2


def test_so_um_bloco_tambem_serve_e_repetir_nao_duplica(cliente: Cliente) -> None:
    acesso = emitir(cliente, "gestor", contribuir=True)
    so = {"formato": "padrao/1", "numero": CNJ, "andamentos": COMPLETO["andamentos"][:1]}
    for _ in range(2):
        r = _mandar(cliente, so, acesso=acesso)
        assert r["itens"][0]["situacao"] == "na_ficha"
    ficha = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()
    assert len(ficha["consolidado"]["listas"]["movimentos"]) == 1


def test_o_tribunal_vale_mais_e_a_divergencia_aparece(cliente: Cliente) -> None:
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    antes = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]["campos"]
    orgao = antes["orgao_julgador"]["valor"]
    _mandar(cliente, {**COMPLETO, "orgao_julgador": "9ª Vara Que Não É"})
    c = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]
    agora = c["campos"]["orgao_julgador"]
    assert agora["valor"] == orgao and agora["conflito"]
    assert agora["alternativas"][0]["valor"] == "9ª Vara Que Não É"


@pytest.mark.parametrize(
    ("muda", "dica"),
    [
        ({"clase": "Monitória"}, "clase: não existe neste formato"),
        ({"partes": [{"polo": "autor", "nome": "X Y"}]}, "partes[0].polo: use 'ativo'"),
        ({"partes": [{"polo": "ativo"}]}, "partes[0].nome: é obrigatório"),
        ({"andamentos": [{"data": "01/12/2026", "descricao": "Juntada"}]}, "andamentos[0].data"),
        ({"andamentos": [{"data": "2026-02-31", "descricao": "Juntada"}]}, "andamentos[0].data"),
        ({"valor_causa": -1}, "valor_causa"),
        ({"classe": None, "orgao_julgador": None, "assuntos": []}, "a capa precisa da classe"),
        (
            dict.fromkeys(set(COMPLETO) - {"formato", "numero"}, None)
            | {k: [] for k in ("assuntos", "partes", "andamentos", "publicacoes", "documentos")},
            "só veio o número",
        ),
    ],
)
def test_campo_errado_volta_com_a_explicacao(
    cliente: Cliente, muda: dict[str, Any], dica: str
) -> None:
    # O item ruim não derruba o bom, e nada dele é gravado.
    bom = {"formato": "padrao/1", "numero": CNJ, "classe": "Monitória"}
    r = _mandar(cliente, {**COMPLETO, **muda}, bom)
    ruim, certo = r["itens"]
    assert ruim["situacao"] == "recusada" and dica in ruim["dica"], ruim
    assert certo["situacao"] == "na_ficha"


def test_o_numero_de_dentro_e_o_do_pedido(cliente: Cliente) -> None:
    r = _mandar(cliente, {**COMPLETO, "numero": "0000050-54.2024.8.20.0001"})
    assert r["itens"][0]["motivo"] == "entidade_divergente"


def test_o_robo_manda_o_mesmo_json_pela_rota_dele(cliente: Cliente) -> None:
    cliente.enviar(f"robo-proprio:{CNJ}:captura", COMPLETO)
    cliente.processar()
    campos = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]["campos"]
    assert campos["valor_causa"]["valor"] == 15000.5


def test_sem_o_formato_a_resposta_ensina(cliente: Cliente) -> None:
    solto = {k: v for k, v in COMPLETO.items() if k != "formato"}
    [item] = _mandar(cliente, solto)["itens"]
    assert item["situacao"] == "guardada" and "formato-padrao" in item["dica"]
