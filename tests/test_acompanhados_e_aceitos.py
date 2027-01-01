"""O que se acompanha (D-354), o robô sem serviço (D-355) e o aviso com que se convive (D-356)."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import select

from datalake import aceitos, telemetria
from datalake.schema import auditoria

from .conftest import Cliente, cabecalho, fixture_texto
from .test_autonomia import _cnj
from .test_em_dia import BAIXA, _atualidade, _ficha
from .test_esteira import CNJ
from .test_mcp import _ferramenta
from .test_telemetria import _motor, _retrato

REGRA = "/v1/acompanhamentos"
ACEITOS = "/v1/curadoria/aceitos"


def _etiquetar(c: Cliente, etiqueta: str, *numeros: str) -> None:
    corpo = {"entidades": list(numeros), "etiquetas": [etiqueta]}
    c.post("/v1/etiquetas", json=corpo).raise_for_status()


def _regra(c: Cliente, **corpo: Any) -> None:
    c.http.put(
        REGRA, headers=cabecalho("curador"), json={"pecas": ["dados"], **corpo}
    ).raise_for_status()


def _sinal(c: Cliente) -> dict[str, Any]:
    c.servicos.settings.telemetria_publica = True
    r = c.http.get("/v1/eficiencia").json()
    s: dict[str, Any] = next(s for s in r["sinais"] if s["codigo"] == "atualidade")
    return s


# --- Só o que se acompanha --------------------------------------------------------------------


def test_servico_entregue_nao_e_cobrado(cliente: Cliente) -> None:
    for i in range(1, 4):
        _ficha(cliente, _cnj(i), 400, ("2024-05-01", "Conclusos para despacho"))
    cliente.processar()
    assert _atualidade(cliente) == {"total": 0, "em_dia": 0}
    s = _sinal(cliente)
    assert s["situacao"] == "sem_dados" and "Manter atualizado" in s["texto"]
    # A ficha continua dizendo que está velha: quem lê precisa saber.
    ficha = cliente.get(f"/v1/entidades/{_cnj(1)}").json()["confianca"]
    assert ficha["situacao"] == "recapturar"


def test_cada_um_no_prazo_da_sua_regra(cliente: Cliente) -> None:
    semanal, mensal, arquivado, fora = (_cnj(i) for i in range(1, 5))
    andou = ("2024-05-01", "Conclusos para despacho")
    _ficha(cliente, semanal, 20, andou)
    _ficha(cliente, mensal, 20, andou)
    _ficha(cliente, arquivado, 100, ("2024-05-01", BAIXA))
    _ficha(cliente, fora, 400, andou)
    cliente.processar()
    _etiquetar(cliente, "projeto_mensal", semanal, mensal, arquivado)
    _regra(cliente, etiqueta="projeto_mensal", dias=30)
    assert _atualidade(cliente) == {"total": 3, "em_dia": 3}  # o arquivado espera 180 dias
    # Duas regras no mesmo processo: conta uma vez, no prazo menor.
    _etiquetar(cliente, "projeto_semanal", semanal)
    _regra(cliente, etiqueta="projeto_semanal", dias=7)
    assert _atualidade(cliente) == {"total": 3, "em_dia": 2}
    s = _sinal(cliente)
    assert s["situacao"] == "amarelo" and "3 processos" in s["texto"]
    # Tirar a etiqueta para de acompanhar.
    corpo = {"entidades": [semanal], "etiquetas": ["projeto_semanal"], "remover": True}
    cliente.post("/v1/etiquetas", json=corpo).raise_for_status()
    assert _atualidade(cliente) == {"total": 3, "em_dia": 3}


def test_regra_de_um_processo_nunca_capturado_nao_esta_em_dia(cliente: Cliente) -> None:
    _regra(cliente, numero=_cnj(9), dias=15)
    assert _atualidade(cliente) == {"total": 1, "em_dia": 0}


# --- Robô sem serviço -------------------------------------------------------------------------


def test_robo_parado_sem_pedido_nao_e_urgente() -> None:
    motores = [_motor("parado", 0, 40), _motor("caindo", 5, 100)]
    for por_estado, gravidades, estado in (
        ({}, ["baixa", "baixa"], False),
        ({"fechado": 9}, ["baixa", "baixa"], False),
        ({"aberto": 1}, ["alta", "media"], True),
        ({"reservado": 1}, ["alta", "media"], True),
    ):
        t = _retrato(motores=motores, pedidos={"por_estado": por_estado})
        lista = telemetria.melhorias(t, time.time())
        assert [m["gravidade"] for m in lista] == gravidades, por_estado
        assert (telemetria.estado_geral(lista) == "critico") is estado


# --- Convivo com isso -------------------------------------------------------------------------


def _hoje(c: Cliente, papel: str = "curador") -> dict[str, Any]:
    r: dict[str, Any] = c.get("/v1/curadoria/hoje", papel).json()
    return r


def _tipos(c: Cliente) -> set[str]:
    return {i["tipo"] for i in _hoje(c)["itens"]}


def _decidir(c: Cliente, tipo: str, acao: str = "aceitar", papel: str = "curador", **x: Any) -> Any:
    return c.http.put(ACEITOS, headers=cabecalho(papel), json={"tipo": tipo, "acao": acao, **x})


def test_cresceu_so_quando_passa_bem_do_aceito() -> None:
    assert [aceitos.cresceu(n, 1) for n in (1, 5, 6)] == [False, False, True]
    assert [aceitos.cresceu(n, 100) for n in (40, 150, 151)] == [False, False, True]


def test_aceito_sai_da_fila_volta_com_clique_e_quando_cresce(cliente: Cliente) -> None:
    pagina = fixture_texto("pje_autos_html/caso_parcial.html")

    def parciais(ate: int) -> None:
        for i in range(1, ate + 1):
            cliente.enviar(f"pje:{_cnj(i)}:captura", pagina.replace(CNJ, _cnj(i)))
        cliente.processar()

    parciais(2)
    item = next(i for i in _hoje(cliente)["itens"] if i["tipo"] == "parciais")
    assert item["aceitavel"] and item["total"] == 2
    assert _decidir(cliente, "parciais", total=2).json() == {"mudou": True}
    d = _hoje(cliente)
    assert "parciais" not in {i["tipo"] for i in d["itens"]}
    [aceito] = d["aceitos"]
    assert (aceito["tipo"], aceito["aceito"], aceito["agora"]) == ("parciais", 2, 2)
    texto = _ferramenta(cliente, "ia", "o_que_fazer_hoje")
    assert "aceita conviver" in texto and "captura parcial (2)" in texto

    parciais(6)  # dentro da folga: dois aceitos, até seis
    assert "parciais" not in _tipos(cliente)
    parciais(7)
    d = _hoje(cliente)
    assert "parciais" in {i["tipo"] for i in d["itens"]} and d["aceitos"] == []

    _decidir(cliente, "parciais", total=7)
    assert "parciais" not in _tipos(cliente)
    assert _decidir(cliente, "parciais", "voltar").json() == {"mudou": True}
    assert _decidir(cliente, "parciais", "voltar").json() == {"mudou": False}
    assert "parciais" in _tipos(cliente)

    async def acoes() -> list[str]:
        async with cliente.servicos.db.leitura() as conn:
            q = select(auditoria.c.acao).where(auditoria.c.acao.like("%_aviso"))
            return list(await conn.scalars(q.order_by(auditoria.c.id)))

    feitas = cliente.http.portal.call(acoes)  # type: ignore[union-attr]
    assert feitas == ["aceitar_aviso", "aceitar_aviso", "voltar_aviso"]


def test_o_que_pede_acao_nao_se_aceita(cliente: Cliente) -> None:
    for tipo in ("solicitacoes", "pedidos_parados", "backup_atrasado", "login_vencido"):
        r = _decidir(cliente, tipo)
        assert r.status_code == 422 and "pede ação" in r.text, tipo
    assert _decidir(cliente, "configuracao.inventado").status_code == 422
    for papel in ("ia", "leitor_a", "robo"):  # a IA não decide com o que o dono convive
        assert _decidir(cliente, "conflitos", papel=papel).status_code == 403


def test_alerta_de_configuracao_se_aceita_um_a_um(cliente: Cliente) -> None:
    cliente.servicos.settings.backup_diario = False

    def codigos() -> dict[str, bool]:
        itens = [i for i in _hoje(cliente)["itens"] if i["tipo"] == "configuracao"]
        return {e["codigo"]: e["aceitavel"] for i in itens for e in i["exemplos"]}

    antes = codigos()
    alvo = next(c for c, pode in antes.items() if pode)
    assert _decidir(cliente, f"configuracao.{alvo}").status_code == 200
    assert codigos().keys() == antes.keys() - {alvo}
    for erro in (c for c, pode in antes.items() if not pode):
        assert _decidir(cliente, f"configuracao.{erro}").status_code == 422
    assert _decidir(cliente, f"configuracao.{alvo}", "voltar").json()["mudou"]
    assert codigos() == antes
