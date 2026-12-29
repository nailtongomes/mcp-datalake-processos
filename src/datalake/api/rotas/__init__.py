"""As rotas da API, um arquivo por assunto. Cada um tem ``registrar(app, c)``, e ``c`` é o
``Contexto`` de ``apoio.py``: serviços, configuração e quem pode chamar o quê."""

from __future__ import annotations

from fastapi import FastAPI

from . import (
    administracao,
    analises,
    biblioteca,
    consulta,
    contribuir,
    correcoes,
    entrada,
    envios,
    ficha,
    operacao,
    organizacao,
    painel,
    pedidos,
    pendencias,
    pessoas,
    propostas,
    publicacoes,
    qualidade,
    saude,
    sql,
    telemetria,
    testes,
    trabalhos,
)
from .apoio import Contexto

# ``ficha`` por último: ``/v1/entidades/{entidade:path}`` aceita qualquer caminho.
ASSUNTOS = (
    saude,
    telemetria,
    entrada,
    envios,
    contribuir,
    publicacoes,
    correcoes,
    consulta,
    sql,
    pessoas,
    organizacao,
    pedidos,
    analises,
    trabalhos,
    qualidade,
    painel,
    biblioteca,
    pendencias,
    propostas,
    operacao,
    testes,
    administracao,
    ficha,
)


def registrar(app: FastAPI, c: Contexto) -> None:
    for assunto in ASSUNTOS:
        assunto.registrar(app, c)
