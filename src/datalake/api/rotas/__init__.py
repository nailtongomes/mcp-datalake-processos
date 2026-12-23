"""As rotas da API, um arquivo por assunto. Cada um tem ``registrar(app, c)``, e ``c`` é o
``Contexto`` de ``apoio.py``: serviços, configuração e quem pode chamar o quê."""

from __future__ import annotations

from fastapi import FastAPI

from . import (
    adaptadores,
    administracao,
    analises,
    biblioteca,
    consulta,
    entrada,
    ficha,
    operacao,
    organizacao,
    painel,
    pedidos,
    pendencias,
    pessoas,
    propostas,
    qualidade,
    saude,
    sql,
    telemetria,
)
from .apoio import Contexto

# ``ficha`` por último: ``/v1/entidades/{entidade:path}`` aceita qualquer caminho.
ASSUNTOS = (
    saude,
    telemetria,
    entrada,
    consulta,
    sql,
    pessoas,
    organizacao,
    pedidos,
    analises,
    qualidade,
    painel,
    biblioteca,
    pendencias,
    propostas,
    operacao,
    adaptadores,
    administracao,
    ficha,
)


def registrar(app: FastAPI, c: Contexto) -> None:
    for assunto in ASSUNTOS:
        assunto.registrar(app, c)
