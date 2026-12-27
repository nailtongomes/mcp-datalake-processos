"""O que uma pessoa ou um agente tenta primeiro, numa tabela só: o que perguntou e o que tem de vir.

Consulta comum que voltou vazia ou com erro sem saída entra aqui, com o esperado (D-250)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from datalake.api.app import create_app
from datalake.chaves import normalizar_entidade
from datalake.config import Settings
from datalake.servicos import Servicos

from . import carteira_sintetica as cs
from .conftest import PACOTE, TOKENS, Cliente, cabecalho

LOJA, BANCO, FORA = cs.numero(3003), cs.numero(3009), cs.numero(8123)
CURTO = LOJA.lstrip("0")
ERRO = "ERRO"  # o primeiro item do esperado, quando a resposta certa é dizer o que está errado


def _capa(n: str, orgao: str, autor: str, reu: str, documento: str, **m: Any) -> dict[str, Any]:
    advogado = {"nome": "RUI PRADO", "oab": "RJ123456"}
    partes = [
        {"polo": "ativo", "nome": autor, "documento": "52998224725", "advogados": [advogado]},
        {"polo": "passivo", "nome": reu, "documento": documento},
    ]
    return cs._capa(n, orgao, partes=partes, **m)


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cliente]:
    pasta = tmp_path_factory.mktemp("obvias")
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{pasta / 'datalake.db'}",
        data_dir=pasta,
        pacotes=[PACOTE],
        tokens=[
            f"leitor@a:{TOKENS['leitor_a']}",
            f"ia:{TOKENS['ia']}",
            f"curador:{TOKENS['curador']}",
        ],
        executor_processos=1,
        reler_fichas=False,
        limite_por_minuto=0,
        avisos_aceitos=["sem_backup_remoto"],
    )
    servicos = Servicos(settings)
    with TestClient(create_app(settings, servicos, tarefas=False)) as http:
        c = Cliente(http, servicos)
        capas = (
            _capa(
                LOJA,
                "4ª Vara Cível da Comarca da Capital",
                "HELENA DUARTE ROCHA",
                "LOJAS PONTE ALTA LTDA",
                "11222333000181",
                valor_causa=50000.0,
                data_distribuicao="2026-10-20",
            ),
            _capa(
                BANCO,
                "5ª Vara Cível da Comarca da Capital",
                "OTAVIO LEAL PRATES",
                "BANCO AURORA S.A.",
                "60701190000104",
                valor_causa=8700.0,
                data_distribuicao="2021-03-10",
            ),
        )
        comum = {"fonte": "pdpj", "tipo": "capa", "etiquetas": ["cliente_a"]}
        itens = [
            {**comum, "entidade": n, "dados": d} for n, d in zip((LOJA, BANCO), capas, strict=True)
        ]
        r = c.post("/v1/classificados:lote", "ia", json={"itens": itens})
        assert r.status_code == 200 and not r.json()["recusados"], r.text
        visao = {"cliente": "a", "etiqueta": "cliente_a", "ativa": True}
        assert http.put("/v1/visoes", headers=cabecalho("curador"), json=visao).status_code == 200
        c.processar()
        yield c


def busca(esperado: list[str], **args: Any) -> tuple[str, dict[str, Any], list[str]]:
    return "buscar_processos", args, esperado


# (ferramenta, argumentos, o que a resposta precisa trazer). "-texto": não pode trazer.
MCP = [
    # Do jeito que advogado escreve.
    busca([LOJA, f"-{BANCO}"], q="Helena x Ponte Alta"),
    busca([LOJA, f"-{BANCO}"], q="Helena contra Lojas Ponte Alta"),
    busca([LOJA], q="HELENA DUARTE vs. LOJAS PONTE ALTA"),
    busca([LOJA], q="processos da Helena"),
    busca([BANCO, f"-{LOJA}"], q="Banco Aurora Ltda"),
    busca([BANCO], q="banco aurora s/a"),
    busca([LOJA, f"-{BANCO}"], q=f"processo {LOJA}"),
    busca([LOJA, f"-{BANCO}"], q=f"proc. nº {LOJA}"),
    busca([LOJA, f"-{BANCO}"], q=CURTO),
    busca([LOJA], q=LOJA[:15]),
    busca([LOJA], q=CURTO[:12]),
    busca([LOJA, f"-{BANCO}"], q="11.222.333/0001-81"),
    busca([LOJA, BANCO], q="OAB RJ123456"),
    busca([LOJA, BANCO], q="RJ123456"),
    busca([LOJA, BANCO], oab="OAB/RJ 123.456"),
    busca([LOJA, BANCO], q="vara civel da capital"),
    # Data e valor do Brasil.
    busca([LOJA, f"-{BANCO}"], distribuido_desde="01/10/2026"),
    busca([BANCO, f"-{LOJA}"], distribuido_ate="31/12/2021"),
    busca([LOJA, f"-{BANCO}", "R$ 50.000,00"], valor_min="R$ 40.000,00"),
    busca([LOJA, f"-{BANCO}"], valor_min="40.000,00"),
    busca([LOJA, f"-{BANCO}"], valor_min="40 mil"),
    busca([BANCO, f"-{LOJA}"], valor_max="10.000"),
    busca([LOJA, f"-{BANCO}"], valor_min=40000),
    ("o_que_mudou", {"desde_data": "01/12/2026"}, [LOJA]),
    # Tribunal por extenso ou pelo estado.
    busca([LOJA], q="helena", tribunal="tjrj"),
    busca([LOJA, "como TJRJ"], q="helena", tribunal="RJ"),
    busca([LOJA, "-Entendi"], q="helena", tribunal="Tribunal de Justiça do Rio de Janeiro"),
    # Recorte impossível é dito, em vez de "nada encontrado".
    busca([ERRO, "valor_min é maior que valor_max"], valor_min=100, valor_max=10),
    busca([ERRO, "é maior que"], distribuido_desde="2026-12-01", distribuido_ate="2026-01-01"),
    busca([ERRO, "DD/MM/AAAA"], distribuido_desde="outubro de 2026"),
    busca([ERRO, "DD/MM/AAAA"], distribuido_desde="31/02/2026"),
    ("o_que_mudou", {"desde_data": "2090-01-01"}, [ERRO, "ainda não chegou"]),
    busca([ERRO, "cliente_a", "-/v1/"], etiqueta="nao_existe"),
    # Nomes comuns do que se pede.
    ("obter_processos", {"numeros": LOJA}, ["HELENA"]),
    ("obter_processos", {"numeros": [f"processo {LOJA}"]}, ["HELENA", "-inválido"]),
    ("obter_processos", {"numeros": CURTO}, ["HELENA"]),
    ("solicitar_captura", {"numeros": FORA, "pecas": "inicial"}, ["peticao_inicial"]),
    ("solicitar_captura", {"numeros": FORA, "pecas": ["petição inicial"]}, ["peticao_inicial"]),
    ("solicitar_captura", {"numeros": FORA, "pecas": ["pdf completo"]}, ["copia_integral"]),
    ("solicitar_captura", {"numeros": FORA, "pecas": ["foto"]}, [ERRO, "peça desconhecida"]),
    ("agenda", {"ver": "audiencia"}, ["audiência"]),
    ("agenda", {"ver": "intimações"}, ["prazo"]),
    ("agenda", {"ver": "reunioes"}, [ERRO, "'audiencias' ou 'prazos'"]),
    ("andamentos_processo", {"numero": LOJA, "depois_de": "01/12/2026"}, [ERRO, "desde"]),
    # Pessoa e dinheiro.
    ("processos_da_pessoa", {"documento_ou_oab": "123456/RJ"}, [LOJA, "-?"]),
    ("processos_da_pessoa", {"nome": "banco aurora"}, ["60701190000104"]),
    ("contar_processos", {"por": "tribunal"}, ["R$ 58.700,00", "-58700.0"]),
]


@pytest.mark.parametrize(
    "nome,args,esperado", MCP, ids=lambda v: json.dumps(v, ensure_ascii=False)[:60]
)
def test_pelo_mcp(base: Cliente, nome: str, args: dict[str, Any], esperado: list[str]) -> None:
    r = base.http.post(
        "/mcp",
        headers={**cabecalho("leitor_a"), "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": nome, "arguments": args},
        },
    ).json()["result"]
    texto = "\n".join(c["text"] for c in r["content"])
    assert bool(r.get("isError")) == (esperado[0] == ERRO), texto
    for trecho in esperado:
        if trecho.startswith("-"):
            assert trecho[1:] not in texto, texto
        elif trecho != ERRO:
            assert trecho in texto, texto


# (método e endereço, corpo, código, o que a resposta precisa trazer)
API: list[tuple[str, Any, int, str]] = [
    ("GET /v1/entidades?q=Helena x Ponte Alta", None, 200, LOJA),
    (f"GET /v1/entidades?q={CURTO}", None, 200, LOJA),
    ("GET /v1/entidades?q=11.222.333/0001-81", None, 200, LOJA),
    ("GET /v1/entidades?tribunal=RJ&valor_min=R$ 40.000,00", None, 200, LOJA),
    ("GET /v1/entidades?valor_min=quarenta", None, 422, "precisa ser um número"),
    ("GET /v1/entidades?limite=abc", None, 422, "precisa ser um número inteiro"),
    ("GET /v1/entidades?polo=meio", None, 422, "'passivo' ou 'outros'"),
    ("GET /v1/eventos?desde_data=2090-01-01", None, 422, "ainda não chegou"),
    (f"GET /v1/entidades/{LOJA}/andamentos?desde=01/12/2026", None, 200, "itens"),
    (f"GET /v1/entidades/{CURTO}", None, 200, "HELENA"),
    ("GET /v1/pessoas/11.222.333%2F0001-81", None, 200, "PONTE ALTA"),
    ("GET /v1/pessoas/11.222.333%2F0001-81/processos", None, 200, LOJA),
    ("POST /v1/processos", {"numeros": LOJA}, 200, "HELENA"),
    ("POST /v1/processos", {}, 422, "é obrigatório"),
    ("POST /v1/processos", "{torto", 422, "não é um JSON válido"),
    # Endereço quase certo diz qual é o certo.
    ("GET /v1/processos?q=helena", None, 405, "GET /v1/entidades?q="),
    (f"GET /v1/processos/{LOJA}", None, 404, "GET /v1/entidades/{numero}"),
    ("GET /v1/processo", None, 404, "GET /v1/entidades/{numero}"),
    ("GET /v1/v1/entidades", None, 404, "use GET /v1/entidades"),
    ("GET /v1/entidade", None, 404, "/v1/entidades"),
    ("GET /v1/entidades/", None, 422, "sem barra no fim"),
    ("GET /v1/nada_parecido", None, 404, "/docs"),
    ("DELETE /v1/entidades", None, 405, "aceita GET"),
]


@pytest.mark.parametrize("pedido,corpo,codigo,trecho", API, ids=[a[0][:60] for a in API])
def test_pela_api(base: Cliente, pedido: str, corpo: Any, codigo: int, trecho: str) -> None:
    metodo, url = pedido.split(" ", 1)
    h = {**cabecalho("leitor_a"), "Content-Type": "application/json"}
    texto = corpo if isinstance(corpo, str) or corpo is None else json.dumps(corpo)
    r = base.http.request(metodo, url, headers=h, content=texto)
    assert r.status_code == codigo and trecho in r.text, r.text
    for ingles in ("required", "should be", "Not Found", "Not Allowed", " or "):
        assert ingles not in r.text


def test_numero_sem_zeros_so_completa_quando_o_digito_confere() -> None:
    assert normalizar_entidade(CURTO) == LOJA
    errado = CURTO.replace("-", "9-", 1)
    assert normalizar_entidade(errado) == errado
