"""JSON grande guardado compactado, e lido como se não estivesse (D-210).

A coluna aceita os dois formatos: texto, como sempre foi, ou o mesmo texto em zlib. Quem lê pelo
SQLAlchemy usa ``JSONCompacto`` e não vê diferença. Quem procura dentro do JSON no SQL usa
``em_texto(coluna)``, que chama a função ``abrir`` registrada em cada conexão.

A ficha que foi para a base auxiliar (D-303) deixa no lugar uma marca com o número do processo. No
SQL, ``abrir`` a busca lá: quem lista, exporta ou procura não precisa saber onde ela está.
"""

from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Callable
from typing import Any

from sqlalchemy import JSON, ColumnElement, Dialect, case, func
from sqlalchemy.types import TypeDecorator

MARCA = b"@"  # nenhum zlib começa assim
MINIMO = 512  # bytes: abaixo disso o ganho é de poucas dezenas de bytes por linha


def compactar(texto: Any) -> Any:
    """O texto em zlib, ou ele mesmo se for pequeno, se não encolher ou se já estiver assim."""
    if not isinstance(texto, str) or len(texto) < MINIMO:
        return texto
    claro = texto.encode()
    compacto = zlib.compress(claro, 6)
    return compacto if len(compacto) < 0.9 * len(claro) else texto


def marca(entidade: str) -> bytes:
    return MARCA + entidade.encode()


def e_marca(valor: Any) -> bool:
    return isinstance(valor, bytes) and valor.startswith(MARCA)


def abrir(valor: Any, guardada: Callable[[str], str] | None = None) -> Any:
    """``guardada`` busca na base auxiliar. Sem ela, a ficha que está lá aparece vazia: é o caso de
    quem compara dois arquivos de banco, onde a marca não muda."""
    if not isinstance(valor, bytes):
        return valor
    if e_marca(valor):
        return guardada(valor[1:].decode()) if guardada else "{}"
    return zlib.decompress(valor).decode()


def registrar(conn: sqlite3.Connection | Any, guardada: Callable[[str], str] | None = None) -> None:
    """``abrir`` e ``compactar`` no SQL desta conexão."""
    conn.create_function("abrir", 1, lambda v: abrir(v, guardada), deterministic=True)
    conn.create_function("compactar", 1, compactar, deterministic=True)


def sql_em_texto(coluna: str) -> str:
    # O CASE evita passar pelo Python a ficha que já é texto: são centenas de KB de cópia.
    return f"CASE WHEN typeof({coluna}) = 'blob' THEN abrir({coluna}) ELSE {coluna} END"


def em_texto(coluna: ColumnElement[Any]) -> ColumnElement[Any]:
    """O JSON da coluna em texto, para ``json_extract`` e ``json_each``."""
    return case((func.typeof(coluna) == "blob", func.abrir(coluna)), else_=coluna)


class JSONCompacto(TypeDecorator[Any]):
    """``JSON`` que lê os dois formatos. ``ao_gravar``: já grava compactado. ``guardavel``: pode ter
    ido para a base auxiliar, e então é aberto pelo SQL, onde a conexão sabe qual é ela."""

    impl = JSON
    cache_ok = True

    def __init__(self, ao_gravar: bool = False, guardavel: bool = False) -> None:
        super().__init__()
        self.ao_gravar, self.guardavel = ao_gravar, guardavel

    def column_expression(self, column: ColumnElement[Any]) -> ColumnElement[Any]:
        return em_texto(column) if self.guardavel else column

    def bind_processor(self, dialect: Dialect) -> Any:
        em_json = super().bind_processor(dialect)
        if not self.ao_gravar or dialect.name != "sqlite" or em_json is None:
            return em_json
        return lambda valor: compactar(em_json(valor))

    def result_processor(self, dialect: Dialect, coltype: object) -> Any:
        de_json = super().result_processor(dialect, coltype)
        if dialect.name != "sqlite" or de_json is None:
            return de_json
        return lambda valor: de_json(abrir(valor))
