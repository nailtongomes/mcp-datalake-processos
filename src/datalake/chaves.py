"""Chave explícita ``fonte:entidade:tipo`` (D-01).

Exemplos::

    tjrn-pje-1g:0801234-56.2024.8.20.0001:capa
    djen:0801234-56.2024.8.20.0001:publicacao
    llm-xyz:0801234-56.2024.8.20.0001:analise-arquivamento

A ``entidade`` é o eixo que junta fontes diferentes da mesma coisa (a "nota" do processo).
Número CNJ chega com ou sem máscara conforme o sistema; normalizamos para a forma com máscara
para que todas as fontes caiam na mesma entidade.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_FONTE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
_ENTIDADE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,199}$")
_TIPO = re.compile(r"^[a-z][a-z0-9_-]{0,79}$")
CNJ_FORMATADO = re.compile(r"^\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}$")
_CNJ_MASCARA = re.compile(r"^(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})$")


class ChaveInvalida(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Chave:
    fonte: str
    entidade: str
    tipo: str

    @property
    def texto(self) -> str:
        return f"{self.fonte}:{self.entidade}:{self.tipo}"


def normalizar_entidade(entidade: str) -> str:
    """CNJ com ou sem máscara vira ``NNNNNNN-DD.AAAA.J.TR.OOOO``; o resto fica como veio."""
    bruto = entidade.strip()
    m = _CNJ_MASCARA.match(bruto)
    if m:
        return "{}-{}.{}.{}.{}.{}".format(*m.groups())
    return bruto


def digito_cnj(entidade: str) -> int | None:
    """Dígito verificador correto (módulo 97, Res. CNJ 65/2008) de um CNJ com máscara."""
    if not CNJ_FORMATADO.match(entidade):
        return None
    n, resto = entidade.split("-")
    _, ano, j, tr, origem = resto.split(".")
    return 98 - int(f"{n}{ano}{j}{tr}{origem}00") % 97


def problema_cnj(entidade: str) -> str | None:
    """``None`` se a entidade não é CNJ ou é um CNJ válido; senão, o que está errado (D-52).
    Número digitado errado vira processo fantasma: melhor parar e dizer."""
    certo = digito_cnj(entidade)
    if certo is None or int(entidade[8:10]) == certo:
        return None
    return f"dígito verificador do CNJ não confere (seria {certo:02d}): número digitado errado?"


def parse_chave(texto: str) -> Chave:
    partes = texto.strip().split(":")
    if len(partes) != 3:
        raise ChaveInvalida("a chave deve ter o formato fonte:entidade:tipo")
    fonte, entidade, tipo = partes[0].lower(), normalizar_entidade(partes[1]), partes[2].lower()
    if not _FONTE.match(fonte):
        raise ChaveInvalida("fonte inválida: use [a-z0-9._-], até 80 caracteres")
    if not _ENTIDADE.match(entidade):
        raise ChaveInvalida("entidade inválida: use [A-Za-z0-9._/@-], até 200 caracteres")
    if not _TIPO.match(tipo):
        raise ChaveInvalida("tipo inválido: use [a-z0-9_-] começando por letra")
    return Chave(fonte, entidade, tipo)
