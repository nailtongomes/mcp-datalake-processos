"""Teste em produção: envio simples do robô, telemetria pública, sinais e backup (D-40..D-43)."""

from __future__ import annotations

import contextlib
import sqlite3
import time
from datetime import UTC, datetime
from typing import Any

import pytest

from datalake import backup, telemetria
from datalake.api.rotas import apoio
from datalake.config import Settings
from datalake.db import head_revision

from .conftest import Cliente, cabecalho, fixture_texto

CNJ = "0801234-12.2024.8.20.0001"
HTML = fixture_texto("pje_capa_html/caso_basico.html")
HTML_NOVO = """<html><body><section class="capa">
<p class="campo"><b>Processo</b> <span>0809999-69.2024.8.20.0001</span></p>
<p class="campo"><b>Autor</b> <span>MARIA DE TESTE</span></p>
</section></body></html>"""


@pytest.fixture(autouse=True)
def _sem_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apoio, "CACHE_TELEMETRIA", 0)


def _telemetria(cliente: Cliente, **params: Any) -> Any:
    return cliente.http.get("/v1/telemetria", params=params)  # sem token: rota pública


def _codigos(t: dict[str, Any]) -> list[str]:
    return [m["codigo"] for m in t["melhorias"]]


# --- Envio simples (D-40) ---------------------------------------------------------------------


def test_robo_envia_com_fonte_entidade_tipo(cliente: Cliente) -> None:
    r = cliente.http.post(
        "/v1/brutos",
        headers=cabecalho("robo"),
        json={
            "fonte": "TJRN-PJE-1G",
            "entidade": "08012341220248200001",
            "tipo": "capa",
            "conteudo": HTML,
        },
    )
    assert r.status_code == 202, r.text
    assert r.json()["chave"] == f"tjrn-pje-1g:{CNJ}:capa"  # CNJ sem máscara normalizado
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{CNJ}", "ia").status_code == 200


@pytest.mark.parametrize(
    "corpo",
    [
        {"conteudo": "x"},
        {"fonte": "a", "entidade": CNJ, "conteudo": "x"},
        {"chave": f"a:{CNJ}:capa", "fonte": "a", "entidade": CNJ, "tipo": "capa", "conteudo": "x"},
    ],
)
def test_envio_sem_chave_completa_e_recusado(cliente: Cliente, corpo: dict[str, Any]) -> None:
    r = cliente.http.post("/v1/brutos", headers=cabecalho("robo"), json=corpo)
    assert r.status_code == 422


def test_recusas_do_robo_viram_melhoria_sem_vazar_dado(cliente: Cliente) -> None:
    for _ in range(5):
        r = cliente.http.post(
            "/v1/brutos",
            headers=cabecalho("robo"),
            json={"chave": "fonte:0801234-12.2024.8.20.0001", "conteudo": "x"},
        )
        assert r.status_code == 422
    t = _telemetria(cliente).json()
    recusas = [m for m in t["melhorias"] if m["codigo"] == "robo_enviando_invalido"]
    assert recusas and recusas[0]["gravidade"] == "alta"
    assert recusas[0]["evidencia"]["n"] == 5
    assert "0801234" not in str(t)  # dígitos mascarados na mensagem


# --- Telemetria pública (D-41) ----------------------------------------------------------------


def test_telemetria_publica_agrega_sem_conteudo(cliente: Cliente) -> None:
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML, motor="robo-pje")
    for i in range(3):
        cliente.enviar(f"tjrn-pje-2g:080999{i}-56.2024.8.20.0001:capa", HTML_NOVO, motor="robo-2g")
    cliente.processar()

    r = _telemetria(cliente)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    t = r.json()
    assert t["volume_24h"]["recebidos"] == 4
    assert sum(t["volume_24h"]["por_hora"]) == 4
    assert t["fichas"]["total"] >= 1
    motores = {m["motor"]: m for m in t["motores"]}
    assert motores["robo-pje"]["limpos"] == 1
    assert motores["robo-2g"]["pendentes"] == 3
    assert t["esteira"]["latencia_p50_seconds"] is not None

    [grupo] = t["pendencias"]["grupos"]
    assert (grupo["motivo"], grupo["itens"], grupo["fonte"]) == ("sem_script", 3, "tjrn-pje-2g")
    melhoria = next(m for m in t["melhorias"] if m["codigo"] == "formato_sem_script")
    assert melhoria["onde"] == f"/v1/grupos/{grupo['grupo']}/reservar"

    texto = r.text
    for proibido in (CNJ, "0809990", "MARIA DE TESTE", "<html"):
        assert proibido not in texto
    assert any(rota["rota"].startswith("POST /v1/brutos") for rota in t["http"]["rotas"])


def test_captura_antiga_relida_nao_conta_como_demora(cliente: Cliente) -> None:
    """O formato ganha parser no dia seguinte: a releitura é notícia boa, não 20 h de atraso."""
    ontem = time.time() - 72_000

    def no_banco(sql: str) -> None:
        with contextlib.closing(sqlite3.connect(cliente.servicos.settings.arquivo_banco)) as conn:
            conn.execute(sql)
            conn.commit()

    def esteira() -> dict[str, Any]:
        return _telemetria(cliente).json()["esteira"]

    cliente.enviar(f"tjrn-pje-2g:{CNJ}:capa", HTML_NOVO)
    cliente.processar()
    no_banco(f"UPDATE brutos SET recebido_em = {ontem}, processado_em = {ontem + 2}")
    assert cliente.post("/v1/grupos/1/reprocessar").status_code == 200
    na_fila = esteira()
    assert (na_fila["na_fila"], na_fila["mais_antigo_seconds"]) == (1, 0)
    cliente.processar()
    assert esteira()["latencia_de"] == 0

    # A primeira leitura que demorou de verdade continua contando, na fila e depois dela.
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    no_banco(f"UPDATE brutos SET recebido_em = {ontem} WHERE processado_em IS NULL")
    assert esteira()["mais_antigo_seconds"] >= 72_000
    cliente.processar()
    depois = esteira()
    assert depois["latencia_de"] == 1 and depois["latencia_p95_seconds"] >= 72_000


def test_telemetria_em_markdown(cliente: Cliente) -> None:
    r = cliente.http.get("/v1/telemetria.md")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    assert "## Melhorias sugeridas" in r.text


def test_telemetria_fechada_exige_ia(cliente: Cliente, settings: Settings) -> None:
    settings.telemetria_publica = False
    assert _telemetria(cliente).status_code == 401
    assert cliente.get("/v1/telemetria", "robo").status_code == 403
    assert cliente.get("/v1/telemetria", "ia").status_code == 200


def test_monitor_recebe_503_no_critico_e_backup_resolve(
    cliente: Cliente, settings: Settings
) -> None:
    t = _telemetria(cliente, falhar="true")
    assert t.status_code == 503  # sem backup ainda: crítico
    assert "backup_atrasado" in _codigos(t.json())
    backup.fazer(settings)
    t = _telemetria(cliente, falhar="true")
    assert t.status_code == 200, t.json()["melhorias"]
    assert "backup_atrasado" not in _codigos(t.json())
    assert t.json()["infra"]["backup"]["ultimo"]["bytes"] > 0


# --- Sinais (D-42) ----------------------------------------------------------------------------


def test_sinal_do_consumidor_vira_melhoria_e_e_resolvido(cliente: Cliente) -> None:
    r = cliente.post(
        "/v1/sinais",
        "leitor_a",
        json={
            "categoria": "dado_errado",
            "texto": "A ficha diz autor MARIA DE TESTE, no tribunal é outra pessoa",
            "entidade": "08012341220248200001",
            "contexto": {"ferramenta": "ficha_processo"},
        },
    )
    assert r.status_code == 201, r.text
    sinal_id = r.json()["id"]

    t = _telemetria(cliente).json()
    assert t["sinais_abertos"] == {"dado_errado": 1}
    assert "sinal_dado_errado" in _codigos(t)
    assert "MARIA" not in str(t)  # o texto do sinal não é público

    assert cliente.get("/v1/sinais", "leitor_a").status_code == 403
    [sinal] = cliente.get("/v1/sinais", "ia").json()["sinais"]
    assert (sinal["entidade"], sinal["papel"]) == (CNJ, "leitor")

    r = cliente.post(f"/v1/sinais/{sinal_id}/resolver", "ia", json={"resolucao": "script v4"})
    assert r.status_code == 200
    assert _telemetria(cliente).json()["sinais_abertos"] == {}
    r = cliente.post(f"/v1/sinais/{sinal_id}/resolver", "ia", json={"resolucao": "de novo"})
    assert r.status_code == 404


def test_sinal_com_categoria_invalida(cliente: Cliente) -> None:
    r = cliente.post("/v1/sinais", "robo", json={"categoria": "xingamento", "texto": "abc"})
    assert r.status_code == 422


# --- Melhorias: regras puras ------------------------------------------------------------------


def _retrato(**sobre: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "servico": {"robos_dias_uteis": False},
        "esteira": {"na_fila": 0, "mais_antigo_seconds": 0},
        "pendencias": {"grupos": []},
        "motores": [],
        "http": None,
        "acoes_24h": {},
        "fichas": {"com_conflito": 0},
        "sinais_abertos": {},
        "infra": {"backup": {"ativo": False, "ultimo": None}, "disco": {"livre_pct": 50.0}},
    }
    base.update(sobre)
    return base


def _motor(nome: str, recebidos: int, media: float, **extra: int) -> dict[str, Any]:
    return {
        "motor": nome,
        "recebidos_24h": recebidos,
        "media_diaria_7d": media,
        "processados": extra.get("processados", recebidos),
        "sem_mudanca": extra.get("sem_mudanca", 0),
    }


def test_melhorias_robo_parado_queda_e_sem_novidade() -> None:
    quarta = datetime(2026, 12, 16, 12, tzinfo=UTC).timestamp()
    t = _retrato(
        motores=[
            _motor("parado", 0, 40),
            _motor("caindo", 5, 100),
            _motor("repetitivo", 100, 100, processados=100, sem_mudanca=95),
            _motor("ok", 100, 100),
        ],
        pedidos={"por_estado": {"aberto": 1}},  # sem pedido esperando, não é urgente (D-355)
    )
    lista = telemetria.melhorias(t, quarta)
    assert [(m["codigo"], m["evidencia"]["motor"]) for m in lista] == [
        ("robo_parado", "parado"),
        ("queda_de_volume", "caindo"),
        ("captura_sem_novidade", "repetitivo"),
    ]
    assert telemetria.estado_geral(lista) == "critico"


def test_robo_de_dias_uteis_nao_acusa_no_fim_de_semana() -> None:
    sabado = datetime(2026, 12, 19, 12, tzinfo=UTC).timestamp()
    t = _retrato(servico={"robos_dias_uteis": True}, motores=[_motor("parado", 0, 40)])
    assert telemetria.melhorias(t, sabado) == []
    t["servico"]["robos_dias_uteis"] = False
    assert _codigos({"melhorias": telemetria.melhorias(t, sabado)}) == ["robo_parado"]


def test_melhorias_infra() -> None:
    agora = time.time()
    t = _retrato(
        esteira={"na_fila": 10, "mais_antigo_seconds": 3600},
        infra={
            "backup": {"ativo": True, "ultimo": {"idade_seconds": 30 * 3600}},
            "disco": {"livre_pct": 10.0},
        },
    )
    lista = telemetria.melhorias(t, agora)
    assert {m["codigo"]: m["gravidade"] for m in lista} == {
        "worker_atrasado": "alta",
        "backup_atrasado": "alta",
        "disco": "media",
    }
    assert telemetria.estado_geral([]) == "ok"


def test_mascarar_tira_digitos() -> None:
    assert (
        telemetria.mascarar("entidade 0801234-56.2024 inválida")
        == "entidade 9999999-99.9999 inválida"
    )


# --- Backup e restauração (D-43) --------------------------------------------------------------


def _brutos(arquivo: Any) -> int:
    conn = sqlite3.connect(arquivo)
    try:
        return int(conn.execute("SELECT count(*) FROM brutos").fetchone()[0])
    finally:
        conn.close()


def test_backup_e_restauracao(cliente: Cliente, settings: Settings) -> None:
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    settings.backup_manter = 2
    primeiro = backup.fazer(settings)
    assert primeiro["brutos"] == 1 and primeiro["revisao"] == head_revision(settings)
    cliente.enviar(f"djen:{CNJ}:publicacao", "texto qualquer de publicação")
    time.sleep(1.1)  # nome do arquivo tem segundos
    backup.fazer(settings)
    time.sleep(1.1)
    terceiro = backup.fazer(settings)
    assert len(backup.listar(settings)) == 2  # guarda só as últimas N
    assert primeiro["arquivo"].rsplit("/", 1)[-1] in terceiro["apagados"]
    cliente.enviar(f"djen:{CNJ}:publicacao", "outra publicação, depois do backup")

    banco = settings.arquivo_banco
    assert banco is not None
    cliente.http.portal.call(cliente.servicos.fechar)  # type: ignore[union-attr]
    assert _brutos(banco) == 3
    resultado = backup.restaurar(settings, backup.listar(settings)[-1])
    assert resultado["brutos"] == 2
    assert _brutos(banco) == 2
    assert len([*banco.parent.glob(f"{banco.name}.antes-*")]) == 1


def test_restaurar_recusa_arquivo_corrompido(settings: Settings, tmp_path: Any) -> None:
    ruim = tmp_path / "ruim.db"
    ruim.write_bytes(b"isto nao e sqlite" * 100)
    with pytest.raises(backup.BackupInvalido):
        backup.restaurar(settings, ruim)
    with pytest.raises(backup.BackupInvalido):
        backup.restaurar(settings, tmp_path / "nao-existe.db")


# --- Etiquetas na captura e bases por etiquetas (D-45) ----------------------------------------


def test_robo_etiqueta_com_texto_separado_por_ponto_e_virgula(cliente: Cliente) -> None:
    r = cliente.http.post(
        "/v1/brutos",
        headers=cabecalho("robo"),
        json={
            "fonte": "tjrn-pje-1g",
            "entidade": CNJ,
            "tipo": "capa",
            "conteudo": HTML,
            "etiquetas": "novo_processo; Cliente_KJE;adv fulano;serviço_arquivamento;não vale!",
        },
    )
    assert r.status_code == 202, r.text
    assert r.json()["etiquetas_ignoradas"] == ["não vale!"]  # a captura entrou mesmo assim
    cliente.processar()
    ficha = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()
    assert sorted(ficha["etiquetas"]) == [
        "adv-fulano",
        "cliente_kje",
        "novo_processo",
        "servico_arquivamento",
    ]
    t = _telemetria(cliente).json()
    [m] = [m for m in t["melhorias"] if m["codigo"] == "robo_enviando_invalido"] or [None]
    assert m is None  # uma só não basta para virar melhoria (mínimo 5)
    assert t["http"]["recusas"][0]["motivo"].startswith("etiqueta inválida ignorada")


def test_base_por_varias_etiquetas_e_exclusao(cliente: Cliente) -> None:
    outro = "0809999-69.2024.8.20.0001"
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML, etiquetas=["cliente_kje", "servico_x"])
    cliente.enviar(
        f"tjrn-pje-1g:{outro}:capa",
        HTML.replace(CNJ, outro),
        etiquetas="cliente_kje;arquivado",
    )
    cliente.processar()

    def entidades(etiqueta: str) -> list[str]:
        r = cliente.get("/v1/entidades", "ia", params={"etiqueta": etiqueta})
        assert r.status_code == 200, r.text
        return sorted(e["entidade"] for e in r.json()["itens"])

    assert entidades("cliente_kje") == [CNJ, outro]
    assert entidades("cliente_kje;servico_x") == [CNJ]
    assert entidades("cliente_kje;!arquivado") == [CNJ]
    assert entidades("Cliente_KJE, arquivado") == [outro]
