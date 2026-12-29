"""A correção que o software manda, a decisão do curador e os exemplos de treino (D-311, D-312)."""

from __future__ import annotations

import gzip
import json
from typing import Any

import pytest

from datalake import treino
from datalake.schema import correcoes

from .conftest import Cliente
from .test_autonomia import _cnj
from .test_consumo_cliente import headers
from .test_contribuir import contar, em_segredo, publicacao, software
from .test_esteira import CNJ
from .test_publicacoes_do_dia import SENTENCA, mandar_pubs, pub

ROTA = "/v1/correcoes"


def corrigir(c: Cliente, a: dict[str, Any], **campos: Any) -> dict[str, Any]:
    r = c.http.post(ROTA, headers=headers(a), json={"correcoes": [{"numero": CNJ, **campos}]})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()["itens"][0]
    return dados


def decidir(c: Cliente, acao: str, *ids: int) -> dict[str, Any]:
    r = c.post(f"{ROTA}:decidir", json={"ids": list(ids), "acao": acao})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def baixar(c: Cliente, alvo: str, **filtro: Any) -> list[dict[str, Any]]:
    r = c.get("/v1/treino", "ia", params={"alvo": alvo, **filtro})
    assert r.status_code == 200, r.text
    return [json.loads(x) for x in gzip.decompress(r.content).decode().splitlines()]


def _com_uma(c: Cliente) -> tuple[dict[str, Any], str]:
    a = software(c)
    return a, mandar_pubs(c, a, pub())["publicacoes"][0]["id"]


def test_aceita_muda_a_ficha_e_desfazer_volta(cliente: Cliente) -> None:
    a, pid = _com_uma(cliente)
    dito = corrigir(cliente, a, publicacao=pid, campo="ato", certo="decisao")
    assert (dito["situacao"], dito["dito"]) == ("aberta", "sentenca")
    f = f"/v1/entidades/{CNJ}?formato=simples"
    assert cliente.get(f).json()["publicacoes"][0]["ato"]["tipo"] == "sentenca", "só sugeriu"

    hoje = cliente.get("/v1/curadoria/hoje").json()["itens"]
    [item] = [i for i in hoje if i["tipo"] == "correcoes"]
    assert item["total"] == 1 and item["para"] == "curador"
    fila = cliente.get(f"{ROTA}?estado=aberta").json()["itens"]
    assert fila[0]["cliente"] and "JULGO PROCEDENTE" in fila[0]["texto"]

    assert decidir(cliente, "aceitar", dito["id"]) == {"decididas": [dito["id"]], "erros": []}
    assert cliente.get(f).json()["publicacoes"][0]["ato"] == {"tipo": "decisao", "de": "curador"}
    [minha] = cliente.http.get(ROTA, headers=headers(a)).json()["itens"]
    assert minha["estado"] == "aceita" and "cliente" not in minha
    # A mesma publicação, mandada de novo, já volta corrigida.
    de_novo = mandar_pubs(cliente, a, pub())["publicacoes"][0]
    assert de_novo["ato"]["tipo"] == "decisao" and de_novo["ato"]["de"] == "curador"
    assert corrigir(cliente, a, publicacao=pid, campo="ato", certo="decisao")["id"] is None

    r = cliente.http.delete(
        f"/v1/entidades/{CNJ}/resolucoes/publicacao:{pid}:ato", headers=_curador()
    )
    assert r.status_code == 200, r.text
    assert cliente.get(f).json()["publicacoes"][0]["ato"]["tipo"] == "sentenca"
    assert cliente.get(f"{ROTA}?estado=aberta").json()["itens"], "voltou a esperar decisão"


def _curador() -> dict[str, str]:
    from .conftest import cabecalho

    return cabecalho("curador")


def test_indicador_corrigido_so_naquela_publicacao(cliente: Cliente) -> None:
    """A regra leu "procedente" numa publicação; a outra continua valendo."""
    a = software(cliente)
    outra = "SENTENÇA. Ante o exposto, JULGO IMPROCEDENTE o pedido. Publique-se."
    r = mandar_pubs(cliente, a, pub(data="2026-05-04"), pub(texto=outra))
    errada, certa = (p["id"] for p in r["publicacoes"])
    assert r["processos"][0]["ficha"]["situacao"]["desfecho"] == "procedente"
    dito = corrigir(cliente, a, publicacao=errada, campo="desfecho", certo=False)
    assert dito["dito"] == "procedente"
    decidir(cliente, "aceitar", dito["id"])
    f = f"/v1/entidades/{CNJ}?formato=objetiva"
    assert cliente.get(f).json()["situacao"]["desfecho"] == "improcedente"
    # E o contrário: a regra não leu, o software aponta o trecho e ele vira a evidência.
    trecho = "Publique-se."
    campos = {"publicacao": certa, "campo": "desfecho", "trecho": trecho}
    dito = corrigir(cliente, a, **campos, certo="procedente em parte")
    decidir(cliente, "aceitar", dito["id"])
    ficha = cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"]["indicadores"]["desfecho"]
    assert ficha["evidencia"] == trecho and ficha["data"] == "2026-03-02"


def test_recusada_nao_muda_e_pode_ser_mandada_de_novo(cliente: Cliente) -> None:
    a, pid = _com_uma(cliente)
    um = corrigir(cliente, a, publicacao=pid, campo="ato", certo="despacho")
    assert decidir(cliente, "recusar", um["id"], 999)["decididas"] == [um["id"]]
    [minha] = cliente.http.get(f"{ROTA}?estado=recusada", headers=headers(a)).json()["itens"]
    assert minha["id"] == um["id"]
    assert corrigir(cliente, a, publicacao=pid, campo="ato", certo="despacho")["id"] == um["id"]
    assert contar(cliente, correcoes) == 1


@pytest.mark.parametrize(
    ("campos", "dica"),
    [
        ({"campo": "ato", "certo": "boleto"}, "valores aceitos"),
        ({"campo": "prazo", "certo": "5 dias"}, "não se corrige"),
        ({"campo": "contestacao", "certo": True}, "não se corrige"),
        ({"campo": "ato", "certo": "despacho", "trecho": "isto não está lá"}, "trecho"),
        ({"campo": "ato", "certo": "despacho", "publicacao": "t0"}, "não está na ficha"),
    ],
)
def test_correcao_que_nao_serve_diz_por_que(
    cliente: Cliente, campos: dict[str, Any], dica: str
) -> None:
    a, pid = _com_uma(cliente)
    r = corrigir(cliente, a, **{"publicacao": pid, **campos})
    assert r["situacao"] == "invalida" and dica in r["dica"]
    assert contar(cliente, correcoes) == 0


def test_so_do_que_o_software_ve(cliente: Cliente) -> None:
    a, pid = _com_uma(cliente)
    outro = software(cliente, "outro")
    r = corrigir(cliente, outro, publicacao=pid, campo="ato", certo="despacho")
    assert r["situacao"] == "invalida" and "carteira" in r["dica"]
    corrigir(cliente, a, publicacao=pid, campo="ato", certo="despacho")
    assert cliente.http.get(ROTA, headers=headers(outro)).json()["itens"] == []
    assert cliente.http.post(f"{ROTA}:decidir", headers=headers(a), json={}).status_code == 403
    r = cliente.post(f"{ROTA}:decidir", "ia", json={"ids": [1], "acao": "aceitar"})
    assert r.status_code == 403, "a IA mostra; quem decide é o curador"


def test_retirar_o_processo_leva_as_correcoes(cliente: Cliente) -> None:
    a, pid = _com_uma(cliente)
    corrigir(cliente, a, publicacao=pid, campo="ato", certo="despacho")
    corpo = {"motivo": "pedido do titular", "aplicar": True}
    r = cliente.post(f"/v1/entidades/{CNJ}/retirar", json=corpo)
    assert r.status_code == 200, r.text
    assert contar(cliente, correcoes) == 0


# --- Treino ------------------------------------------------------------------------------------


def test_treino_diz_quem_respondeu_e_deixa_a_regra_de_fora(cliente: Cliente) -> None:
    a = software(cliente)
    r = mandar_pubs(
        cliente,
        a,
        pub(texto="Vistos. Defiro o pedido de fls. 20.", tipo="Decisão"),
        pub(_cnj(1), texto="DESPACHO. Cite-se a parte ré."),
        pub(_cnj(2), texto="DESPACHO. Cite-se a parte ré."),
        pub(_cnj(3)),
    )
    pid = r["publicacoes"][3]["id"]
    dito = corrigir(cliente, a, numero=_cnj(3), publicacao=pid, campo="ato", certo="decisao")
    decidir(cliente, "aceitar", dito["id"])
    linhas = {x["numero"]: x for x in baixar(cliente, "ato")}
    assert {n: (x["resposta"], x["quem"]) for n, x in linhas.items()} == {
        CNJ: ("decisao", "tribunal"),
        _cnj(3): ("decisao", "curador"),
    }
    assert linhas[_cnj(3)]["texto"].startswith("SENTENÇA")
    todas = baixar(cliente, "ato", quem=["curador", "tribunal", "regra"])
    assert len(todas) == 3, "o texto repetido em dois processos sai uma vez só"
    assert {x["conjunto"] for x in todas} <= {"treino", "teste"}


def test_treino_do_indicador_usa_o_curador_e_o_falso(cliente: Cliente) -> None:
    a, pid = _com_uma(cliente)
    assert baixar(cliente, "desfecho") == []
    [da_regra] = baixar(cliente, "desfecho", quem="regra")
    assert da_regra["resposta"] == "procedente"
    dito = corrigir(cliente, a, publicacao=pid, campo="desfecho", certo=False)
    decidir(cliente, "aceitar", dito["id"])
    [x] = baixar(cliente, "desfecho")
    assert (x["resposta"], x["quem"], x["publicacao"]) == (False, "curador", pid)


def test_treino_sem_segredo_e_com_alvo_que_existe(cliente: Cliente) -> None:
    pagina = json.dumps(publicacao(1, SENTENCA))  # o DJEN diz o tipo: quem responde é o tribunal
    cliente.enviar(f"djen:{CNJ}:publicacao", pagina, formato="json")
    cliente.processar()
    assert baixar(cliente, "ato")
    em_segredo(cliente)
    assert baixar(cliente, "ato") == []
    assert cliente.get("/v1/treino?alvo=nada", "ia").status_code == 422
    assert cliente.get("/v1/treino?alvo=ato", "leitor_a").status_code == 403


def test_o_andamento_do_tribunal_responde_pela_decisao_publicada_depois(cliente: Cliente) -> None:
    """O tribunal lançou "julgado procedente" e uma só decisão saiu em até 20 dias."""
    bib = cliente.servicos.biblioteca
    texto = "SENTENÇA. Acolho em parte o que foi pedido, nos termos da fundamentação."
    decisao = {"id": "t1", "texto": texto, "data_disponibilizacao": "2026-03-10"}
    movimentos = [{"data_hora": "2026-03-05T10:00:00", "descricao": "Julgado procedente o pedido"}]
    ficha = {"publicacoes": [decisao], "movimentos": movimentos}
    [x] = treino.do_processo(bib, "desfecho", CNJ, ficha)
    assert (x["resposta"], x["quem"]) == ("procedente", "tribunal")
    # Com duas decisões perto, não se sabe de qual o andamento fala.
    ficha["publicacoes"] = [decisao, {**decisao, "id": "t2", "texto": texto + " Outra."}]
    assert {x["quem"] for x in treino.do_processo(bib, "desfecho", CNJ, ficha)} == {"regra"}
    ficha["publicacoes"] = [{**decisao, "data_disponibilizacao": "2026-06-10"}]
    assert treino.do_processo(bib, "desfecho", CNJ, ficha)[0]["quem"] == "regra"


def test_o_processo_cai_sempre_no_mesmo_lado() -> None:
    lados = [treino.conjunto(_cnj(i)) for i in range(500)]
    assert lados == [treino.conjunto(_cnj(i)) for i in range(500)]
    assert 0.12 < lados.count("teste") / 500 < 0.28
