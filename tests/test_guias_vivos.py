"""Guia e receita são lidos por agente, que faz o que está escrito (D-192). O que eles citam —
ferramenta, argumento, rota, variável — precisa existir no serviço de hoje."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from datalake.api.declaracao import FERRAMENTAS, SUBSTITUIDAS
from datalake.config import Settings

from .conftest import Cliente
from .test_ferramentas_juntas import _ferramentas

RAIZ = Path(__file__).parents[1]
GUIAS = [
    RAIZ / "README.md",
    *(
        RAIZ / f"docs/{g}.md"
        for g in (
            "agentes",
            "api",
            "cliente",
            "curador",
            "desenvolver",
            "duvidas",
            "etiquetas",
            "sucessor",
        )
    ),
    RAIZ / "src/datalake/receitas.md",
]
# Funciona para quem já usa, mas não é o caminho que se ensina.
APOSENTADO = ("DATALAKE_TOKENS_ARQUIVO", "aba Propostas")


@pytest.fixture(params=GUIAS, ids=lambda p: p.stem)
def guia(request: pytest.FixtureRequest) -> str:
    texto: str = request.param.read_text(encoding="utf-8")
    return texto


def test_ferramentas_e_argumentos_existem(cliente: Cliente, guia: str) -> None:
    esquemas = _ferramentas(cliente) | _ferramentas(cliente, "ia")
    erros = [nome for nome in SUBSTITUIDAS if re.search(rf"^(?!#).*`{nome}[`(]", guia, re.M)]
    for nome, argumentos in re.findall(r"`(\w+)\(([^`]*)\)`", guia):
        if nome in FERRAMENTAS and nome in esquemas:
            aceitos = esquemas[nome]["inputSchema"]["properties"]
            usados = re.findall(r"(\w+)=", re.sub(r'"[^"]*"', "", argumentos))
            erros += [f"{nome}({a}=)" for a in usados if a not in aceitos]
    assert not erros


def test_rotas_existem(cliente: Cliente, guia: str) -> None:
    rotas = [
        (metodo.upper(), re.compile(re.sub(r"\\\{.*?\\\}", "[^/]+", re.escape(caminho)) + "$"))
        for caminho, metodos in cliente.http.app.openapi()["paths"].items()  # type: ignore[attr-defined]
        for metodo in metodos
    ]
    citadas = re.findall(r"\b(GET|POST|PUT|PATCH|DELETE) (/v1/[^\s`\"'?,;)\]]+)", guia)
    fora = [f"{m} {c}" for m, c in citadas if not any(r == m and p.match(c) for r, p in rotas)]
    assert not fora


def test_variaveis_existem_e_nada_aposentado(guia: str) -> None:
    fontes = [
        *(RAIZ / "src").rglob("*.py"),
        *(RAIZ / "deploy").glob("*"),
        *RAIZ.glob("examples/**/*"),
    ]
    fontes += [RAIZ / "verificar.sh", RAIZ / "tests/test_estresse.py", RAIZ / "deploy/.env.example"]
    codigo = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore") for p in fontes if p.is_file()
    )
    campos = codigo.lower()
    for nome in set(re.findall(r"DATALAKE_[A-Z0-9_]*[A-Z0-9]", guia)):
        conhecido = nome in codigo or nome.removeprefix("DATALAKE_").lower() in campos
        assert conhecido, nome
    assert not [a for a in APOSENTADO if a in guia]


def test_env_de_exemplo_mostra_tudo_o_que_se_ajusta() -> None:
    """Variável nova entra no exemplo com o valor que já vale, ou vira constante (D-240)."""
    texto = (RAIZ / "deploy" / ".env.example").read_text("utf-8")
    exemplo = {
        nome.lower(): valor
        for nome, valor in re.findall(r"^(?:# )?DATALAKE_([A-Z0-9_]+)=(.*)$", texto, re.M)
    }
    do_compose = {"dominio", "tag", "memoria"}
    assert set(exemplo) == set(Settings.model_fields) | do_compose
    for nome, campo in Settings.model_fields.items():
        if isinstance(campo.default, int | float) and nome not in {
            "retencao_bruto_seconds",
            "versoes_por_chave",
        }:  # com o arquivo frio ligado, a produção guarda menos no banco
            valor = {"true": "1", "false": "0"}.get(exemplo[nome], exemplo[nome])
            assert float(valor) == float(campo.default), nome
