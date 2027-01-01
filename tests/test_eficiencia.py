"""Seis sinais e uma frase (D-113): os limites, o que fica sem opinião e o que a rota publica."""

from __future__ import annotations

from typing import Any

import pytest

from datalake import eficiencia
from datalake.telemetria import Medidor

from .conftest import Cliente, cabecalho
from .test_esteira import CNJ
from .test_mcp import _base, _ferramenta


def _retrato(**mudar: Any) -> dict[str, Any]:
    t: dict[str, Any] = {
        "http": {"recentes": {"n": 100, "p50_ms": 10, "p95_ms": 80, "erros_pct": 0.0}},
        "esteira": {
            "sem_intervencao_pct": 99.0,
            "latencia_p95_seconds": 3.0,
            "latencia_de": 100,
            "mais_antigo_seconds": 0,
            "na_fila": 0,
        },
        "motores": [{"processados": 100, "sem_mudanca": 30}],
        "pedidos": {
            "filas": [],
            "atendidos": {"fechados": 20, "taxa": 0.95, "mediana_seconds": 600.0},
        },
        "fichas": {"atualidade": {"total": 10, "em_dia": 9}},
    }
    for caminho, valor in mudar.items():
        parte, campo = caminho.split("__")
        t[parte] = {**t[parte], campo: valor}
    return t


def _sinal(t: dict[str, Any], codigo: str) -> dict[str, Any]:
    s: dict[str, Any] = next(s for s in eficiencia.avaliar(t)["sinais"] if s["codigo"] == codigo)
    return s


def test_tudo_certo_e_verde() -> None:
    e = eficiencia.avaliar(_retrato())
    assert e["situacao"] == "verde" and e["frase"].startswith("Serviço eficiente: ")
    assert [s["situacao"] for s in e["sinais"]] == ["verde"] * 6


@pytest.mark.parametrize(
    "mudar,codigo,cor",
    [
        ({"http__recentes": {"n": 50, "p95_ms": 900, "erros_pct": 0}}, "api", "amarelo"),
        ({"http__recentes": {"n": 50, "p95_ms": 20, "erros_pct": 4.0}}, "api", "vermelho"),
        ({"esteira__sem_intervencao_pct": 85.0}, "autonomia", "amarelo"),
        ({"esteira__sem_intervencao_pct": 40.0}, "autonomia", "vermelho"),
        ({"esteira__latencia_p95_seconds": 244.0}, "prontidao", "amarelo"),
        ({"esteira__latencia_p95_seconds": 5000.0}, "prontidao", "vermelho"),
        ({"pedidos__filas": [{"mais_antigo_seconds": 200_000}]}, "pedidos", "amarelo"),
        ({"fichas__atualidade": {"total": 10, "em_dia": 3}}, "atualidade", "vermelho"),
    ],
)
def test_o_pior_sinal_da_a_cor_e_entra_na_frase(
    mudar: dict[str, Any], codigo: str, cor: str
) -> None:
    t = _retrato(**mudar)
    s = _sinal(t, codigo)
    assert s["situacao"] == cor
    e = eficiencia.avaliar(t)
    assert e["situacao"] == cor and s["texto"] in e["frase"]
    assert any("Meta:" in linha for linha in eficiencia.linhas(e))


def test_fila_parada_agora_pesa_mesmo_com_historico_bom() -> None:
    t = _retrato()
    t["esteira"] |= {"na_fila": 5, "mais_antigo_seconds": 3600}
    assert _sinal(t, "prontidao")["situacao"] == "vermelho"


def test_recaptura_a_toa_nao_passa_de_amarelo() -> None:
    t = _retrato()
    t["motores"] = [{"processados": 100, "sem_mudanca": 99}]
    assert _sinal(t, "aproveitamento")["situacao"] == "amarelo"


def test_sem_volume_nao_opina() -> None:
    t = _retrato(
        http__recentes={"n": 2, "p95_ms": 9000, "erros_pct": 50},
        esteira__sem_intervencao_pct=0.0,
        esteira__latencia_p95_seconds=72_000.0,
        esteira__latencia_de=1,
        fichas__atualidade={"total": 0, "em_dia": 0},
        pedidos__atendidos={"fechados": 1, "taxa": 0.0, "mediana_seconds": None},
    )
    t["motores"] = [{"processados": 1, "sem_mudanca": 0}]
    e = eficiencia.avaliar(t)
    assert e["situacao"] == "sem_dados" and "sem volume" in e["frase"]


def test_medidor_ignora_o_que_demora_por_natureza() -> None:
    m = Medidor()
    for _ in range(9):
        m.registrar("GET", "/v1/entidades", 200, 10.0)
    m.registrar("GET", "/v1/entidades", 500, 40.0)
    m.registrar("POST", "/v1/pedidos:reservar", 200, 30_000.0)
    m.registrar("GET", "/ready", 503, 5.0)
    r = m.recentes()
    assert r["n"] == 10 and r["erros_pct"] == 10.0 and r["p95_ms"] == 40.0


def test_rota_publica_e_mcp_resumido(cliente: Cliente) -> None:
    _base(cliente)
    regra = {"etiqueta": "cliente_a", "dias": 30, "pecas": ["dados"]}
    cliente.http.put(
        "/v1/acompanhamentos", headers=cabecalho("curador"), json=regra
    ).raise_for_status()
    r = cliente.http.get("/v1/eficiencia")
    assert r.status_code == 200
    corpo = r.json()
    assert len(corpo["sinais"]) == 6 and corpo["frase"] and corpo["quando"]
    atualidade = next(s for s in corpo["sinais"] if s["codigo"] == "atualidade")
    assert atualidade["numeros"] == {"em_dia_pct": 100.0, "fichas": 1}  # só a etiqueta com regra
    assert CNJ not in r.text and "cliente_a" not in r.text  # só agregados (D-41)
    md = cliente.http.get("/v1/telemetria.md").text
    assert "## Eficiência" in md and "A API responde rápido?" in md
    curto = _ferramenta(cliente, "ia", "ver_operacao", visao="situacao", resumida=True)
    assert "A API responde rápido?" in curto and len(curto) < len(md) / 2
    # O cliente também pode perguntar se o serviço está bem.
    assert "A esteira anda sozinha?" in _ferramenta(
        cliente, "leitor_a", "ver_operacao", visao="situacao", resumida=True
    )


def test_eficiencia_fechada_quando_a_telemetria_e_fechada(cliente: Cliente) -> None:
    cliente.servicos.settings.telemetria_publica = False
    assert cliente.http.get("/v1/eficiencia").status_code == 401
    assert cliente.get("/v1/eficiencia", "ia").status_code == 200
