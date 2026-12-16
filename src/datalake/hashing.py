"""Os dois hashes (D-04): o do bruto e o do conteúdo limpo."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterable
from typing import Any


def hash_bruto(corpo: bytes) -> str:
    """Detecta reenvio idêntico, byte a byte."""
    return hashlib.sha256(corpo).hexdigest()


def json_canonico(dados: Any) -> str:
    return json.dumps(dados, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _remover(dados: Any, caminho: list[str]) -> None:
    if not caminho:
        return
    chave, resto = caminho[0], caminho[1:]
    if chave == "[]":
        if isinstance(dados, list):
            for item in dados:
                _remover(item, resto)
        return
    if not isinstance(dados, dict) or chave not in dados:
        return
    if resto:
        _remover(dados[chave], resto)
    else:
        del dados[chave]


def sem_volateis(dados: Any, volateis: Iterable[str]) -> Any:
    """Cópia sem os campos voláteis (ex.: ``consultado_em``, ``movimentos.[].visto_em``)."""
    caminhos = [c.split(".") for c in volateis]
    if not caminhos:
        return dados
    copia = copy.deepcopy(dados)
    for caminho in caminhos:
        _remover(copia, caminho)
    return copia


def hash_limpo(dados: Any, volateis: Iterable[str] = ()) -> str:
    """Detecta "mesma informação": um HTML muda a cada acesso, o conteúdo extraído não."""
    return hashlib.sha256(json_canonico(sem_volateis(dados, volateis)).encode()).hexdigest()
