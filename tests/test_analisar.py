"""Análise sem gravar, com um acesso que só faz isso (D-232 e D-233)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from datalake import ensaio
from datalake.api import capacidades
from datalake.api.app import create_app
from datalake.api.rotas.analisar import Analise
from datalake.config import Settings
from datalake.schema import metadata
from datalake.servicos import Servicos

from .conftest import Cliente, cabecalho, fixture_texto
from .test_agentes_ia import agente, chamada
from .test_autonomia import _cnj, ferramentas
from .test_compartilhamentos import headers
from .test_esteira import CNJ, HTML

ROTA = "/v1/analises/ficha"
PJE = "tjrn-pje-1g"
# O que mexe a cada chamada de qualquer acesso: o contador do dia e o último uso do token.
DE_USO = {"agentes_dia", "compartilhamentos"}
PAGINAS = {
    PJE: "pje_autos_html/caso_detalhes.html",
    "tjsc-eproc-1g": "eproc_captura_html/caso_capa_completa.html",
    "djen": "djen_captura_json/caso_varias_publicacoes.json",
    "tjrn-pje-2g": "pje_capa_html/caso_basico.html",
}


def analista(c: Cliente, **extra: Any) -> dict[str, Any]:
    return agente(c, "software", "analisar", **extra)


def analisar(c: Cliente, a: dict[str, Any], conteudo: Any, **extra: Any) -> dict[str, Any]:
    r = chamada(c, a, ROTA, **{"fonte": PJE, "conteudo": conteudo, **extra})
    assert r.status_code == 200, r.text
    Analise.model_validate(r.json())  # o contrato publicado em /openapi.json
    dados: dict[str, Any] = r.json()
    return dados


def linhas(c: Cliente) -> dict[str, int]:
    async def contar() -> dict[str, int]:
        async with c.servicos.db.leitura() as conn:
            return {
                nome: int(await conn.scalar(select(func.count()).select_from(t)) or 0)
                for nome, t in metadata.tables.items()
                if nome not in DE_USO
            }

    return c.http.portal.call(contar)  # type: ignore[union-attr]


@pytest.fixture
def ajustado(settings: Settings) -> Iterator[Cliente]:
    """Limites pequenos, para passar deles sem demora."""
    novas = settings.model_copy(
        update={"analise_max_bytes": 20_000, "analise_por_minuto": 3, "analise_contar": False}
    )
    servicos = Servicos(novas)
    with TestClient(create_app(novas, servicos, tarefas=False)) as http:
        yield Cliente(http, servicos)


# --- A ficha ----------------------------------------------------------------------------------


@pytest.mark.parametrize("fonte", PAGINAS)
def test_devolve_a_ficha_e_nao_grava_linha_nenhuma(cliente: Cliente, fonte: str) -> None:
    a = analista(cliente)
    antes = linhas(cliente)
    r = analisar(cliente, a, fixture_texto(PAGINAS[fonte]), fonte=fonte)
    assert r["situacao"] in ("completa", "parcial")
    d, ficha = r["diagnostico"], r["ficha"]
    assert d["parser"].startswith(PAGINAS[fonte].split("/")[0]) and d["motivo"] is None
    assert re.fullmatch(r"\d{7}-\d\d\.\d{4}\.\d\.\d\d\.\d{4}", ficha["numero"])
    assert ficha["dados"] or ficha["publicacoes"]
    assert d["traz"] and d["falta"] == [f["o_que"] for f in ficha["falta"]]
    assert (r["situacao"] == "parcial") == bool(d["falta"])
    assert linhas(cliente) == antes


def test_a_ficha_e_a_mesma_que_a_captura_produziria(cliente: Cliente) -> None:
    """O motor é o mesmo: analisar e capturar não podem divergir."""
    a, html = analista(cliente), fixture_texto(PAGINAS["tjsc-eproc-1g"])
    ficha = analisar(cliente, a, html, fonte="tjsc-eproc-1g")["ficha"]
    n = ficha["numero"]
    cliente.enviar(f"tjsc-eproc-1g:{n}:captura", html)
    cliente.processar()
    real = cliente.get(f"/v1/entidades/{n}?formato=simples").json()
    for x in real["ligados"]:
        for campo in ("na_base", "classe", "orgao", "fase", "ultimo"):
            x.pop(campo, None)
    # O que depende da base: a data da captura e o que a equipe pôs.
    for campo in ("confianca", "etiquetas"):
        real.pop(campo), ficha.pop(campo)
    assert ficha == real


def test_nao_mistura_nem_revela_o_que_esta_na_base(cliente: Cliente) -> None:
    a = analista(cliente)
    antes = analisar(cliente, a, HTML)
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML.replace("Procedimento", "Outro Procedimento"))
    cliente.processar()
    nota = {"entidade": CNJ, "chave": "segredo_da_equipe", "valor": "sim", "fonte": "equipe"}
    cliente.post("/v1/anotacoes:lote", json={"itens": [nota]})
    assert cliente.get(f"/v1/entidades/{CNJ}").status_code == 200
    depois = analisar(cliente, a, HTML)
    assert depois == antes
    assert "segredo_da_equipe" not in json.dumps(depois)


def test_o_numero_vem_de_quem_manda_ou_do_conteudo(cliente: Cliente) -> None:
    a = analista(cliente)
    assert analisar(cliente, a, HTML)["ficha"]["numero"] == CNJ
    assert analisar(cliente, a, HTML, numero=CNJ)["situacao"] != "nao_lida"
    r = analisar(cliente, a, HTML, numero=_cnj(77))
    assert (r["situacao"], r["ficha"]) == ("nao_lida", None)
    assert r["diagnostico"]["motivo"] == "entidade_divergente"
    assert "não é o que você informou" in r["diagnostico"]["dica"]
    r = analisar(cliente, a, HTML, numero="0000001-00.2024.8.20.0001")
    assert r["diagnostico"]["motivo"] == "cnj_invalido"


# --- O que não deu para ler -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("conteudo", "formato", "parser"),
    [
        ("<html><body><div class='novo-layout'>Processo</div></body></html>", "html", "pje_"),
        ({"sistema": "novo", "numero": CNJ, "campos": [1, 2]}, "json", "djen_"),
        ("Certidão de objeto e pé em texto corrido, com mais de cinquenta letras.", "texto", ""),
    ],
)
def test_formato_novo_diz_o_que_faltou(
    cliente: Cliente, conteudo: Any, formato: str, parser: str
) -> None:
    a = analista(cliente)
    antes = linhas(cliente)
    r = analisar(cliente, a, conteudo)
    d = r["diagnostico"]
    assert (r["situacao"], r["ficha"]) == ("nao_reconhecida", None)
    assert (d["motivo"], d["formato"], d["parser"]) == ("sem_script", formato, None)
    assert len(d["assinatura"]) == 12 and "nenhum parser" in d["dica"]
    assert not parser or any(p.startswith(parser) for p in d["conhecidos"])
    assert linhas(cliente) == antes  # nem pendência


def test_pagina_parcial_diz_o_que_a_ficha_nao_tem(cliente: Cliente) -> None:
    r = analisar(cliente, analista(cliente), fixture_texto("pje_autos_html/caso_parcial.html"))
    assert r["situacao"] == "parcial" and r["ficha"]
    assert r["diagnostico"]["falta"] and r["diagnostico"]["traz"]


def test_resposta_vazia_da_fonte_nao_vira_ficha(cliente: Cliente) -> None:
    vazia = fixture_texto("djen_captura_json/caso_sem_publicacao.json")
    r = analisar(cliente, analista(cliente), vazia, fonte="djen")
    assert (r["situacao"], r["ficha"]) == ("nao_lida", None)
    assert r["diagnostico"]["motivo"] == "sem_dados"
    assert r["diagnostico"]["parser"].startswith("djen_captura_json@")


def test_sem_numero_em_lugar_nenhum_a_ficha_sai_e_diz_isso(cliente: Cliente) -> None:
    a = analista(cliente)
    texto = "Requer a citação do réu e a procedência do pedido, com custas e honorários."
    r = analisar(cliente, a, texto)
    assert r["situacao"] == "nao_reconhecida"  # não se adivinha
    assert "tipo peticao-inicial" in r["diagnostico"]["dica"]
    r = analisar(cliente, a, texto, tipo="peticao-inicial")
    assert r["situacao"] == "parcial" and r["ficha"]["numero"] is None
    assert r["diagnostico"]["falta"][0] == "o número do processo"
    assert all("baixar" not in x for x in r["ficha"]["arquivos"])


def test_parser_que_quebra_ou_trava_e_dito(cliente: Cliente, pacote: Any) -> None:
    script = (
        'TIPO = "captura"\nVERSAO = 1\nFORMATOS = ("html",)\n\n\n'
        'def reconhece(item):\n    return "quebra-aqui" in item\n\n\n'
        "def extrai(item):\n    return {}['classe']\n"
    )
    (pacote / "scripts" / "quebra.py").write_text(script, encoding="utf-8")
    cliente.http.portal.call(cliente.servicos.recarregar_biblioteca)  # type: ignore[union-attr]
    r = analisar(cliente, analista(cliente), "<p>quebra-aqui</p>")
    assert (r["situacao"], r["diagnostico"]["parser"]) == ("nao_lida", "quebra@1")
    assert "falhou ao ler" in r["diagnostico"]["dica"]


def test_pedido_errado_e_422(cliente: Cliente) -> None:
    a = analista(cliente)
    for extra in (
        {"conteudo": "   "},
        {"fonte": "tem espaço"},
        {"tipo": "nao-existe"},
        {"capturado_em": "2999-01-01T00:00:00Z"},
        {"campo_a_mais": 1},
    ):
        corpo = {"fonte": PJE, "conteudo": HTML, **extra}
        assert chamada(cliente, a, ROTA, **corpo).status_code == 422, extra


# --- O acesso ---------------------------------------------------------------------------------


def test_quem_so_analisa_nao_alcanca_mais_nada(cliente: Cliente) -> None:
    a = analista(cliente)
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    com_acesso = capacidades.indexar(cliente.http.app)  # type: ignore[arg-type]
    abertas = set()
    for rota in cliente.http.app.routes:  # type: ignore[attr-defined]
        if getattr(rota, "name", None) not in com_acesso:  # pública: não olha o token
            continue
        for metodo in rota.methods - {"HEAD"}:
            caminho = re.sub(r"\{[^}]+\}", "1", rota.path)
            r = cliente.http.request(metodo, caminho, headers=headers(a), json={})
            if r.status_code != 403:
                abertas.add(rota.name)
    assert abertas == {"analisar_ficha", "quem_sou", "minhas_capacidades"}
    assert ferramentas(cliente, a["token"]) == {"minhas_capacidades"}
    c = cliente.http.get("/v1/capacidades", headers=headers(a)).json()
    assert c["analise"] == {"rota": f"POST {ROTA}", "max_bytes": 2 * 1024**2, "por_minuto": 30}


def test_analisar_vai_sozinha_e_os_outros_acessos_nao_a_tem(cliente: Cliente) -> None:
    corpo = {"agente": "x", "permissoes": ["analisar", "ler"]}
    r = cliente.post("/v1/compartilhamentos", json=corpo)
    assert r.status_code == 422 and "vai sozinha" in r.text
    a = analista(cliente)
    assert a["conexao"]["rota"] == f"POST {ROTA}" and "mcp" not in a["conexao"]
    mudar = f"/v1/compartilhamentos/{a['id']}"
    r = cliente.http.patch(
        mudar, json={"permissoes": ["ler", "analisar"]}, headers=cabecalho("curador")
    )
    assert r.status_code == 422
    corpo = {"fonte": PJE, "conteudo": HTML}
    assert chamada(cliente, agente(cliente, "outro", "ler"), ROTA, **corpo).status_code == 403
    assert cliente.post(ROTA, "leitor_a", json=corpo).status_code == 403
    assert cliente.http.post(ROTA, json=corpo).status_code == 401
    assert cliente.post(ROTA, "ia", json=corpo).status_code == 200


def test_fontes_e_limite_do_dia(cliente: Cliente) -> None:
    a = analista(cliente, fontes=["tjrn-*"], por_dia=2)
    assert chamada(cliente, a, ROTA, fonte="djen", conteudo=HTML).status_code == 403
    for _ in range(2):
        analisar(cliente, a, HTML)
    r = chamada(cliente, a, ROTA, fonte=PJE, conteudo=HTML)
    assert r.status_code == 429 and "2 por dia" in r.text
    [visto] = cliente.get("/v1/compartilhamentos").json()["agentes"]
    assert visto["hoje"] == {"analises": 2}


# --- Os limites -------------------------------------------------------------------------------


def _em_partes(tamanho: int) -> Iterator[bytes]:
    yield b'{"fonte": "djen", "conteudo": "'
    for _ in range(tamanho // 1000):
        yield b"x" * 1000
    yield b'"}'


def test_corpo_grande_demais(ajustado: Cliente) -> None:
    a = analista(ajustado)
    corpo = {"fonte": PJE, "conteudo": "x" * 25_000}
    r = chamada(ajustado, a, ROTA, **corpo)
    assert r.status_code == 413 and "20000 bytes" in r.text
    # Sem dizer o tamanho antes, para enganar o limite.
    cab = {**headers(a), "content-type": "application/json"}
    r = ajustado.http.post(ROTA, content=_em_partes(25_000), headers=cab)
    assert r.status_code == 413
    # O limite é só desta rota.
    itens = {"itens": [{"chave": f"{PJE}:{CNJ}:capa", "conteudo": "x" * 25_000}]}
    assert ajustado.post("/v1/testes/captura", "ia", json=itens).status_code == 200


def test_chamadas_demais_no_minuto(ajustado: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("datalake.telemetria.time.time", lambda: 1_800_000_000.0)
    a = analista(ajustado)
    respostas: list[httpx.Response] = [
        chamada(ajustado, a, ROTA, fonte=PJE, conteudo=HTML) for _ in range(4)
    ]
    assert [r.status_code for r in respostas] == [200, 200, 200, 429]
    assert int(respostas[-1].headers["retry-after"]) >= 1
    assert ajustado.get("/v1/quem-sou").status_code == 200  # o teto é só deste acesso


# --- O que fica contado -----------------------------------------------------------------------


def test_conta_o_que_nenhum_parser_leu_sem_guardar_conteudo(
    cliente: Cliente, caplog: pytest.LogCaptureFixture
) -> None:
    a = analista(cliente)
    with caplog.at_level(logging.DEBUG):
        for fonte in (PJE, PJE, f"cliente-{CNJ}"):
            analisar(cliente, a, "<html><p>Maria Sigilosa</p></html>", fonte=fonte)
        analisar(cliente, a, HTML)
    assert "Sigilosa" not in caplog.text
    http = cliente.get("/v1/telemetria").json()["http"]
    assert http["nao_reconhecidas"] == {PJE: 2, "outro sistema": 1}
    assert "Sigilosa" not in json.dumps(http) and CNJ not in json.dumps(http)


def test_a_contagem_pode_ser_desligada(ajustado: Cliente) -> None:
    analisar(ajustado, analista(ajustado), "<html><p>novo</p></html>")
    assert ajustado.get("/v1/telemetria").json()["http"]["nao_reconhecidas"] == {}


def test_paginas_tentadas_existem_na_biblioteca(cliente: Cliente) -> None:
    tipos = {s.tipo for s in cliente.servicos.biblioteca.scripts.values()}
    assert set(ensaio.PAGINAS) <= tipos
