"""Nota por fonte (D-162) numa carteira sintética: a que piora aparece, com o porquê."""

from __future__ import annotations

import time
from typing import Any

import pytest
from sqlalchemy import update

from datalake import notas
from datalake.schema import brutos, limpos

from .carteira_sintetica import carteira, gravar, numero
from .conftest import Cliente
from .test_mcp import _ferramenta

DIA = 86_400
URL = "/v1/qualidade/fontes"


def _mudar(cliente: Cliente, *comandos: Any) -> None:
    async def executar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            for c in comandos:
                await conn.execute(c)

    cliente.http.portal.call(executar)  # type: ignore[union-attr]


def _mes_passado(cliente: Cliente) -> None:
    antes = time.time() - 40 * DIA
    _mudar(
        cliente,
        update(brutos).values(recebido_em=antes),
        update(limpos).values(publicado_em=antes),
    )


def _capas(inicio: int, n: int, fonte: str = "eproc", **mudou: Any) -> list[Any]:
    """Capas completas; ``mudou`` troca campos de todas (``None`` tira)."""
    capa = {
        "tribunal": "TJRJ",
        "classe": "Procedimento Comum Cível",
        "orgao_julgador": "3ª Vara Cível",
        "data_distribuicao": "2024-01-10",
        "valor_causa": 15940.0,
        "partes": [{"polo": "ativo", "nome": "CLARA MENDES SILVA", "documento": "00000000191"}],
    } | mudou
    capa = {k: v for k, v in capa.items() if v is not None}
    return [
        (fonte, cnj := numero(i), "capa", capa | {"numero": cnj}) for i in range(inicio, inicio + n)
    ]


def _notas(cliente: Cliente, **params: Any) -> dict[str, Any]:
    r = cliente.get(URL, "ia", params=params)
    assert r.status_code == 200, r.text
    return {i["fonte"]: i for i in r.json()["itens"]}


def test_carteira_como_a_de_verdade(cliente: Cliente) -> None:
    gravar(cliente, [i for itens in carteira(16).values() for i in itens])
    itens = _notas(cliente)
    assert {"eproc", "djen"} <= itens.keys()
    for i in itens.values():
        assert 0 <= i["nota"] <= 10 and i["capturas"] > 0
        assert i["antes"] is None and not i["piorou"]  # sem mês anterior não há comparação
        for t in i["tipos"]:
            assert all(0 <= c["pct"] <= 100 for c in t["campos"])
            assert not {c["campo"] for c in t["campos"]} & set(t["nunca_traz"])


def test_site_que_mudou_derruba_a_nota_e_vai_para_a_fila_do_dia(cliente: Cliente) -> None:
    gravar(cliente, _capas(1, 20) + _capas(1, 20, "projudi"))
    _mes_passado(cliente)
    # O site do eproc mudou: o valor sumiu e as partes vieram sem documento.
    sem_documento = [{"polo": "ativo", "nome": "CLARA MENDES SILVA"}]
    gravar(
        cliente,
        _capas(101, 20, valor_causa=None, partes=sem_documento) + _capas(101, 20, "projudi"),
    )
    r = cliente.get(URL, "ia").json()
    assert [i["fonte"] for i in r["itens"]] == ["eproc", "projudi"] and r["piorou"] == 1
    pior, igual = r["itens"]
    assert pior["piorou"] and pior["antes"] == 10 and pior["nota"] == 6.7
    assert {"valor da causa: 0%, eram 100%", "CPF ou CNPJ de parte: 0%, eram 100%"} == set(
        pior["por_que"]
    )
    assert igual["nota"] == igual["antes"] == 10 and igual["por_que"] == []

    hoje = cliente.get("/v1/curadoria/hoje", "ia").json()["itens"]
    [item] = [i for i in hoje if i["tipo"] == "fontes_piorando"]
    assert item["total"] == 1 and item["exemplos"][0]["fonte"] == "eproc"
    assert (item["ferramenta"], item["argumentos"]) == ("ver_operacao", {"visao": "notas"})
    texto = _ferramenta(cliente, "ia", "ver_operacao", **item["argumentos"])
    assert "- eproc: 6,7 (antes 10,0) PIOROU: valor da causa: 0%, eram 100%" in texto
    assert "- projudi: 10,0 (antes 10,0)\n" in texto + "\n"


def test_um_campo_que_some_nao_se_esconde_na_media(cliente: Cliente) -> None:
    gravar(cliente, _capas(1, 12))
    _mes_passado(cliente)
    gravar(cliente, _capas(101, 8) + _capas(201, 4, orgao_julgador=None))
    [i] = _notas(cliente).values()
    assert i["antes"] - i["nota"] < notas.QUEDA and i["piorou"]
    assert i["por_que"][0] == "órgão julgador: 67%, eram 100%"


def test_parser_novo_entra_no_porque(cliente: Cliente) -> None:
    gravar(cliente, _capas(1, 12))
    _mes_passado(cliente)
    gravar(cliente, _capas(101, 12, classe=None))
    _mudar(
        cliente,
        update(limpos).where(limpos.c.publicado_em > time.time() - DIA).values(script_versao=99),
    )
    [i] = _notas(cliente).values()
    assert "o parser mudou no período: " in i["por_que"][-1] and "@99" in i["por_que"][-1]


def test_o_que_a_fonte_nunca_trouxe_nao_tira_ponto(cliente: Cliente) -> None:
    gravar(cliente, _capas(1, 12, "datajud", valor_causa=None))
    [i] = _notas(cliente).values()
    assert i["nota"] == 10 and i["tipos"][0]["nunca_traz"] == ["valor da causa"]
    assert "nunca traz: valor da causa" in _ferramenta(
        cliente, "ia", "ver_operacao", visao="notas", fonte="datajud"
    )


def test_segredo_e_poucas_leituras_nao_viram_alarme(cliente: Cliente) -> None:
    gravar(cliente, _capas(1, 12))
    _mes_passado(cliente)
    segredo = {"segredo_justica": True, "partes": None, "valor_causa": None}
    gravar(cliente, _capas(101, 12) + _capas(201, 12, **segredo))
    [i] = _notas(cliente).values()
    assert i["nota"] == 10 and not i["piorou"] and i["tipos"][0]["leituras"] == 12
    # Três leituras não provam que piorou: a nota sai, sem comparação.
    gravar(cliente, _capas(301, 3, "pouca"))
    _mudar(cliente, update(brutos).where(brutos.c.fonte == "pouca").values(recebido_em=time.time()))
    assert _notas(cliente, fonte="pouca")["pouca"]["antes"] is None


def test_captura_que_ninguem_entende_conta(cliente: Cliente) -> None:
    gravar(cliente, _capas(1, 6))
    for i in range(6):
        cliente.enviar(f"eproc:{numero(500 + i)}:capa", f"<html><b>formato novo {i}</b></html>")
        cliente.enviar(f"nova:{numero(500 + i)}:capa", f"<html><i>outro {i}</i></html>")
    cliente.processar()
    itens = _notas(cliente)
    assert itens["eproc"]["nota"] == 5
    assert itens["eproc"]["por_que"] == ["6 de 12 capturas nenhum parser entendeu"]
    assert itens["nova"]["nota"] == 0 and itens["nova"]["tipos"] == []


def test_quem_pode_ver(cliente: Cliente) -> None:
    assert cliente.get(URL, "supervisor").status_code == 200
    for papel in ("leitor_a", "robo"):
        assert cliente.get(URL, papel).status_code == 403
    assert cliente.get(URL, "ia", params={"dias": 0}).status_code == 422
    assert "Nenhuma captura" in _ferramenta(cliente, "ia", "ver_operacao", visao="notas")


def test_le_so_a_amostra_e_conta_tudo(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notas, "AMOSTRA", 15)
    gravar(cliente, _capas(1, 40) + _capas(1, 5, "pequena"))
    itens = _notas(cliente)
    assert itens["eproc"]["tipos"][0]["leituras"] == 15 and itens["eproc"]["capturas"] == 40
    assert itens["pequena"]["tipos"][0]["leituras"] == 5
