"""Quick wins de Go Live (D-77) e carteira do cliente por etiqueta (D-78).

Token fraco não sobe; teto por minuto ligado por padrão; cabeçalhos de segurança e CSP com
nonce no painel; versão no /health; cota de SQL por token; checagem de configuração; smoke
sem gravar; consultas lentas; carteira do leitor e "ver como" do curador.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from datalake.api.app import create_app
from datalake.config import Settings, problema_token, validar_tokens
from datalake.servicos import Servicos
from datalake.verificacao import a_avisar, smoke, verificar_config

from .conftest import TOKENS, Cliente, cabecalho
from .test_esteira import CAPA, CNJ, HTML
from .test_mcp import _ferramenta

OUTRO = "0807777-31.2024.8.20.0001"


@pytest.mark.parametrize(
    "entrada",
    [
        "robo:TROQUE",
        "ia:curto-demais",
        "curador:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "leitor@x:troque-troque-troque-troque",
    ],
)
def test_token_fraco_nao_sobe(entrada: str) -> None:
    with pytest.raises(ValueError) as erro:
        validar_tokens([entrada])
    # A mensagem nunca repete o token.
    assert entrada.partition(":")[2] not in str(erro.value)


def test_token_bom_e_padroes(settings: Settings) -> None:
    assert problema_token("k3Jx9-pQ_2vLm8RtZ0aYwE4sN7bC1dHf") is None
    validar_tokens([f"ia:{TOKENS['ia']}"])
    assert Settings.model_fields["limite_por_minuto"].default == 1200
    avisos = {a.codigo for a in verificar_config(settings)}
    assert "sem_teto" not in avisos
    zerado = settings.model_copy(update={"limite_por_minuto": 0, "consulta_sql": ["leitor@*"]})
    avisos = {a.codigo for a in verificar_config(zerado)}
    assert {"sem_teto", "sql_todo_leitor"} <= avisos


def test_configuracao_arriscada_aparece_em_hoje_com_a_correcao(cliente: Cliente) -> None:
    s = cliente.servicos.settings
    s.limite_por_minuto, s.consulta_sql = 0, ["ia", "leitor@*"]

    def item() -> dict[str, Any] | None:
        fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
        return next((i for i in fila if i["tipo"] == "configuracao"), None)

    achado = item()
    assert achado and achado["prioridade"] == 3 and achado["quem_decide"] == "curador"
    correcoes = {e["codigo"]: e["correcao"] for e in achado["exemplos"]}
    assert correcoes == {
        "sem_teto": "DATALAKE_LIMITE_POR_MINUTO=1200",
        "sql_todo_leitor": "DATALAKE_CONSULTA_SQL=ia",
    }
    texto = _ferramenta(cliente, "ia", "o_que_fazer_hoje")
    assert "DATALAKE_LIMITE_POR_MINUTO=1200" in texto and "DATALAKE_AVISOS_ACEITOS" in texto
    # Risco aceito sai da fila; a conferência completa continua mostrando.
    s.avisos_aceitos = [*s.avisos_aceitos, *correcoes]
    assert item() is None
    assert "sem_teto" in {a.codigo for a in verificar_config(s)}


def test_erro_de_configuracao_nao_se_aceita(settings: Settings) -> None:
    pela_metade = settings.model_copy(
        update={"backup_s3_bucket": "b", "avisos_aceitos": ["backup_remoto"]}
    )
    assert [a.codigo for a in a_avisar(pela_metade)] == ["backup_remoto"]


def test_curador_no_arquivo_de_tokens_nao_e_alerta(settings: Settings, tmp_path: Path) -> None:
    sem = settings.model_copy(update={"tokens": [f"ia:{TOKENS['ia']}"]})
    assert "sem_curador" in {a.codigo for a in a_avisar(sem)}
    arquivo = tmp_path / "tokens.txt"
    arquivo.write_text("")
    com = sem.model_copy(update={"tokens_arquivo": arquivo})
    assert "sem_curador" not in {a.codigo for a in a_avisar(com)}


def test_cabecalhos_csp_e_versao(cliente: Cliente) -> None:
    saude = cliente.http.get("/health")
    assert saude.headers["x-content-type-options"] == "nosniff"
    assert saude.headers["x-frame-options"] == "DENY"
    assert {"versao", "imagem", "commit"} <= set(saude.json())
    ui = cliente.http.get("/ui")
    csp = ui.headers["content-security-policy"]
    nonce = csp.split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in ui.text and "<script>" not in ui.text
    assert "frame-ancestors 'none'" in csp and ui.headers["cache-control"] == "no-store"
    assert "__VERSAO__" not in ui.text
    # Token só na aba: sessionStorage, e o localStorage antigo é limpo.
    assert 'sessionStorage.getItem("datalake-token")' in ui.text
    assert 'localStorage.setItem("datalake-token"' not in ui.text
    # Outra carga, outro nonce.
    assert cliente.http.get("/ui").headers["content-security-policy"] != csp


@pytest.fixture
def base(settings: Settings) -> Iterator[Cliente]:
    ajustado = settings.model_copy(
        update={"consulta_sql": ["ia", "leitor@a"], "consulta_sql_por_dia": 2}
    )
    servicos = Servicos(ajustado)
    with TestClient(create_app(ajustado, servicos, tarefas=False)) as client:
        c = Cliente(client, servicos)
        c.enviar(CAPA, HTML, etiquetas="cliente_a;compartilhada;interno_x")
        c.enviar(f"tjrn-pje-1g:{OUTRO}:capa", HTML.replace(CNJ, OUTRO), etiquetas="cliente_b")
        c.processar()
        for cliente, etiqueta in [
            ("a", "cliente_a"),
            ("a", "compartilhada"),
            ("b", "compartilhada"),
        ]:
            r = c.http.put(
                "/v1/visoes",
                json={"cliente": cliente, "etiqueta": etiqueta, "ativa": True},
                headers=cabecalho("curador"),
            )
            assert r.status_code == 200, r.text
        yield c


def test_cota_de_sql_por_token(base: Cliente) -> None:
    sql = {"sql": "SELECT count(*) FROM processos"}
    assert base.post("/v1/consultas:sql", "ia", json=sql).status_code == 200
    assert base.post("/v1/consultas:sql", "ia", json=sql).status_code == 200
    terceira = base.post("/v1/consultas:sql", "ia", json=sql)
    assert terceira.status_code == 429 and "por dia" in terceira.json()["detail"]
    # Cota é por token: o leitor ainda pode; o curador não tem cota.
    assert base.post("/v1/consultas:sql", "leitor_a", json=sql).status_code == 200
    for _ in range(3):
        assert base.post("/v1/consultas:sql", json=sql).status_code == 200
    lentas = base.get("/v1/consultas/lentas").json()
    assert lentas["total"] >= 5 and lentas["itens"][0]["ms"] >= lentas["itens"][-1]["ms"]
    assert base.get("/v1/consultas/lentas", "ia").status_code == 403


def test_carteira_do_cliente_e_ver_como(base: Cliente) -> None:
    propria = base.get("/v1/carteira", "leitor_a").json()
    assert propria["cliente"] == "a" and propria["processos"] == 1
    assert propria["consulta_sql"] is True
    rotulos = {e["etiqueta"]: e for e in propria["etiquetas"]}
    assert set(rotulos) == {"cliente_a", "compartilhada"}
    # Leitor sabe que é compartilhada, não com quem.
    assert rotulos["compartilhada"]["compartilhada"] is True
    assert rotulos["cliente_a"]["compartilhada"] is False
    # Leitor não consegue olhar a carteira de outro: o parâmetro é ignorado.
    assert base.get("/v1/carteira?cliente=b", "leitor_a").json()["cliente"] == "a"
    # Curador e ia: "ver como", com os nomes de quem compartilha.
    como = base.get("/v1/carteira?cliente=a", "ia").json()
    assert {e["etiqueta"]: e["compartilhada"] for e in como["etiquetas"]}["compartilhada"] == ["b"]
    assert base.get("/v1/carteira", "ia").status_code == 422
    b = base.get("/v1/carteira", "leitor_b").json()
    assert b["consulta_sql"] is False and b["processos"] == 1


def test_leitor_filtra_so_pelas_etiquetas_dele(base: Cliente) -> None:
    ok = base.get("/v1/entidades", "leitor_a", params={"etiqueta": "compartilhada"})
    assert ok.status_code == 200 and [e["entidade"] for e in ok.json()["itens"]] == [CNJ]
    for params in ({"etiqueta": "interno_x"}, {"etiqueta": "!interno_x"}, {"sem_etiqueta": "true"}):
        r = base.get("/v1/entidades", "leitor_a", params=params)
        assert r.status_code == 422, (params, r.text)
    assert base.get("/v1/eventos", "leitor_a", params={"etiqueta": "interno_x"}).status_code == 422
    assert base.get("/v1/eventos", "leitor_a", params={"etiqueta": "cliente_a"}).status_code == 200
    # Admin continua filtrando por qualquer uma.
    assert base.get("/v1/entidades", "ia", params={"etiqueta": "interno_x"}).status_code == 200


def test_configuracao_smoke_e_manutencao(base: Cliente) -> None:
    config = base.get("/v1/configuracao").json()
    assert config["versao"] and isinstance(config["avisos"], list)
    assert TOKENS["curador"] not in str(config)
    assert base.get("/v1/configuracao", "ia").status_code == 403
    passos = smoke("http://testserver", TOKENS["curador"], cliente=base.http)
    assert all(p.ok for p in passos), [(p.passo, p.detalhe) for p in passos]
    assert {p.passo for p in passos} >= {"painel", "consulta_sql", "mcp"}
    # Token errado: o smoke acusa (e o atualizar.sh volta a versão).
    ruim = smoke("http://testserver", "x" * 30, cliente=base.http)
    assert not all(p.ok for p in ruim)
    assert base.post("/v1/manutencao").status_code == 200  # roda o PRAGMA optimize junto
