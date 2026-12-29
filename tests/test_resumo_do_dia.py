"""O dia numa chamada: um processo por linha, no grupo da novidade mais importante (D-156)."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import update

from datalake import eventos
from datalake.schema import eventos as tabela

from .carteira_sintetica import andamentos, carteira, gravar, numero, publicacoes
from .conftest import Cliente
from .test_esteira import CNJ
from .test_mcp import _base, _ferramenta


def resumo(cliente: Cliente, papel: str = "curador", **params: Any) -> dict[str, Any]:
    r = cliente.get("/v1/eventos/resumo", papel, params=params)
    assert r.status_code == 200, r.text
    saida: dict[str, Any] = r.json()
    return saida


def envelhecer(cliente: Cliente, horas: float) -> None:
    async def mudar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(update(tabela).values(quando=time.time() - horas * 3600))

    cliente.http.portal.call(mudar)  # type: ignore[union-attr]


def test_um_processo_por_linha_no_grupo_mais_importante(cliente: Cliente) -> None:
    from datetime import date

    processos = carteira(4)
    gravar(cliente, [i for itens in processos.values() for i in itens])
    (g,) = resumo(cliente)["grupos"]
    assert g["grupo"] == "processos_novos" and g["total"] == 4
    assert all(len(i["o_que"]) == 1 for i in g["itens"])  # a primeira captura é uma novidade só

    envelhecer(cliente, 48)
    assert resumo(cliente)["total"] == 0
    a, b, *_ = processos
    movs = andamentos(103, date(2023, 1, 10), {102: "Transitado em julgado"})
    gravar(cliente, [("jusbr", a, "movimentacao", {"movimentos": movs})])
    novas = publicacoes([("2024-11-01", "Vista às partes para alegações finais.")], "Vara Única")
    gravar(cliente, [("djen", b, "publicacao", {"publicacoes": novas})])
    dia = resumo(cliente)
    assert {g["grupo"]: [i["alvo"] for i in g["itens"]] for g in dia["grupos"]} == {
        "decisoes": [a],
        "publicacoes": [b],
    }
    ditos = {i["alvo"]: " | ".join(i["o_que"]) for g in dia["grupos"] for i in g["itens"]}
    assert "trânsito em julgado" in ditos[a] and "alegações finais" in ditos[b]
    # O cursor continua no feed completo.
    assert cliente.get(f"/v1/eventos?depois_de={dia['proximo']}").json()["itens"] == []


def test_mudou_e_voltou_nao_e_novidade() -> None:
    def e(antes: str, depois: str) -> dict[str, Any]:
        detalhes = {"campo": "classe", "antes": antes, "depois": depois}
        return {"tipo": "campo_mudou", "detalhes": detalhes, "quando": 1.0}

    assert eventos.em_frases([e("A", "B"), e("B", "A")]) == []
    assert eventos.em_frases([e("A", "B"), e("B", "C")]) == ["classe: A -> C"]


def test_cliente_ve_so_a_carteira(cliente: Cliente) -> None:
    _base(cliente)
    alvos = [i["alvo"] for g in resumo(cliente, "leitor_a")["grupos"] for i in g["itens"]]
    assert alvos == [CNJ]
    assert resumo(cliente, "curador")["total"] == 2
    r = cliente.get("/v1/eventos/resumo?etiqueta=cliente_b", "leitor_a")
    assert r.status_code == 422


def test_periodo_limite_e_corte(cliente: Cliente, monkeypatch: Any) -> None:
    gravar(cliente, [i for itens in carteira(4).values() for i in itens])
    dia = resumo(cliente, limite=1)
    assert dia["grupos"][0]["total"] == 4 and len(dia["grupos"][0]["itens"]) == 1
    assert cliente.get("/v1/eventos/resumo?desde_data=2099-01-01").status_code == 422
    monkeypatch.setattr(eventos, "LIDOS_NO_RESUMO", 3)
    assert resumo(cliente)["cortado"] is True


def test_pelo_mcp(cliente: Cliente) -> None:
    gravar(cliente, [("pje", numero(9), "capa", {"numero": numero(9), "classe": "Execução"})])
    texto = _ferramenta(cliente, "ia", "o_que_mudou", resumo=True)
    assert "## Entraram na base (1)" in texto and f"{numero(9)}: entrou na base: Execução" in texto
    # Com número, a pergunta é o que mudou nele: vem a lista, e não um erro (D-248).
    um = _ferramenta(cliente, "ia", "o_que_mudou", resumo=True, numero=numero(9))
    assert "processo_novo" in um and "Entraram na base" not in um
    envelhecer(cliente, 48)
    assert _ferramenta(cliente, "ia", "o_que_mudou", resumo=True).startswith("Nada mudou")
