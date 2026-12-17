"""Plausibilidade declarada no schema (D-38): ``x-plausivel``.

O JSON Schema diz se o dado tem o formato certo; não diz se faz sentido. Uma data de 1800, um
valor da causa de R$ 10 trilhões ou "Polo ativo" como nome de parte passam no schema e são
sinal de página mal lida ou de lixo. A regra fica no schema, declarativa::

    "x-plausivel": {
      "data_autuacao": {"data": ["1900-01-01", "hoje+1"]},
      "valor_causa": {"numero": [0, 1e13]},
      "partes[].nome": {"nao_em": ["polo ativo", "polo passivo", "advogado"]},
      "movimentos[].data_hora": {"data": ["1900-01-01", "hoje+1"], "se_falhar": "descartar_item"}
    }

``[]`` percorre cada item de uma lista. Sem ``se_falhar``, uma regra que falha manda a captura
inteira para a quarentena (pendência ``implausivel``): ela não publica e não sobrescreve o dado
bom que já existe. Com ``"se_falhar": "descartar_item"`` (só em caminhos com um ``[]``), sai
só o item ruim da lista e o resto publica; o descarte vira aviso na auditoria. Assim um movimento
com data impossível não segura os outros 199.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}")
_RELATIVA = re.compile(r"^hoje(?:([+-])(\d{1,5}))?$")
ACOES = ("quarentena", "descartar_item")


class RegraInvalida(ValueError):
    pass


def _rotulo(texto: str) -> str:
    return " ".join(texto.casefold().strip().rstrip(":").split())


def _limite_data(valor: Any) -> str:
    if isinstance(valor, str) and (_DATA.match(valor) or _RELATIVA.match(valor)):
        return valor
    raise RegraInvalida(f"limite de data {valor!r}: use AAAA-MM-DD ou hoje, hoje+N, hoje-N")


def _resolver(limite: str, hoje: date) -> str:
    m = _RELATIVA.match(limite)
    if not m:
        return limite[:10]
    dias = int(m[2] or 0) * (-1 if m[1] == "-" else 1)
    return (hoje + timedelta(days=dias)).isoformat()


@dataclass(frozen=True)
class Regra:
    caminho: str
    data: tuple[str, str] | None = None
    numero: tuple[float, float] | None = None
    nao_em: frozenset[str] = field(default_factory=frozenset)
    descartar_item: bool = False

    def falha(self, valor: Any, hoje: date) -> str | None:
        """Por que o valor não é plausível (``None``: passa ou não se aplica)."""
        if valor is None:
            return None
        if self.data and isinstance(valor, str) and _DATA.match(valor):
            de, ate = (_resolver(x, hoje) for x in self.data)
            if not de <= valor[:10] <= ate:
                return f"data {valor[:10]} fora de {de}..{ate}"
        if self.numero and isinstance(valor, int | float) and not isinstance(valor, bool):
            de_n, ate_n = self.numero
            if not de_n <= valor <= ate_n:
                return f"número {valor:g} fora de {de_n:g}..{ate_n:g}"
        if self.nao_em and isinstance(valor, str) and _rotulo(valor) in self.nao_em:
            return f"{valor!r} é rótulo de tela, não valor"
        return None


def ler_regras(documento: Any) -> tuple[Regra, ...]:
    if documento is None:
        return ()
    if not isinstance(documento, dict):
        raise RegraInvalida("x-plausivel deve ser um objeto {caminho: regra}")
    regras = []
    for caminho, r in documento.items():
        if not isinstance(r, dict) or not r:
            raise RegraInvalida(f"x-plausivel.{caminho}: regra deve ser um objeto")
        sobra = set(r) - {"data", "numero", "nao_em", "se_falhar"}
        if sobra:
            raise RegraInvalida(f"x-plausivel.{caminho}: chave desconhecida {sorted(sobra)}")
        data = numero = None
        if "data" in r:
            if not isinstance(r["data"], list) or len(r["data"]) != 2:
                raise RegraInvalida(f"x-plausivel.{caminho}.data: use [de, ate]")
            data = (_limite_data(r["data"][0]), _limite_data(r["data"][1]))
        if "numero" in r:
            n = r["numero"]
            if (
                not isinstance(n, list)
                or len(n) != 2
                or not all(isinstance(x, int | float) and not isinstance(x, bool) for x in n)
            ):
                raise RegraInvalida(f"x-plausivel.{caminho}.numero: use [minimo, maximo]")
            numero = (float(n[0]), float(n[1]))
        nao_em = r.get("nao_em", [])
        if not isinstance(nao_em, list) or not all(isinstance(x, str) for x in nao_em):
            raise RegraInvalida(f"x-plausivel.{caminho}.nao_em: use uma lista de textos")
        acao = r.get("se_falhar", "quarentena")
        if acao not in ACOES:
            raise RegraInvalida(f"x-plausivel.{caminho}.se_falhar: use {' ou '.join(ACOES)}")
        if acao == "descartar_item" and caminho.count("[]") != 1:
            raise RegraInvalida(
                f"x-plausivel.{caminho}: descartar_item exige um caminho com exatamente um []"
            )
        regras.append(
            Regra(
                caminho=caminho,
                data=data,
                numero=numero,
                nao_em=frozenset(_rotulo(x) for x in nao_em),
                descartar_item=acao == "descartar_item",
            )
        )
    return tuple(regras)


def _valores(dados: Any, partes: list[str], onde: str) -> list[tuple[str, Any]]:
    if not partes:
        return [(onde, dados)]
    parte, resto = partes[0], partes[1:]
    lista = parte.endswith("[]")
    nome = parte[:-2] if lista else parte
    if not isinstance(dados, dict):
        return []
    valor = dados.get(nome)
    aqui = f"{onde}.{nome}" if onde else nome
    if not lista:
        return _valores(valor, resto, aqui)
    if not isinstance(valor, list):
        return []
    saida = []
    for i, item in enumerate(valor):
        saida.extend(_valores(item, resto, f"{aqui}.{i}"))
    return saida


@dataclass
class Verificacao:
    dados: Any
    erros: list[str] = field(default_factory=list)  # qualquer um: quarentena
    avisos: list[str] = field(default_factory=list)  # itens descartados


def verificar(dados: Any, regras: tuple[Regra, ...], hoje: date | None = None) -> Verificacao:
    hoje = hoje or date.today()
    v = Verificacao(dados)
    for regra in regras:
        if not regra.descartar_item:
            for onde, valor in _valores(v.dados, regra.caminho.split("."), ""):
                if motivo := regra.falha(valor, hoje):
                    v.erros.append(f"{onde}: {motivo}")
            continue
        lista_caminho, campo = regra.caminho.split("[]", 1)
        campo = campo.lstrip(".")
        alvo = v.dados
        *pais, ultimo = lista_caminho.split(".")
        for p in pais:
            alvo = alvo.get(p) if isinstance(alvo, dict) else None
        if not isinstance(alvo, dict) or not isinstance(alvo.get(ultimo), list):
            continue
        manter = []
        for i, item in enumerate(alvo[ultimo]):
            motivos = [
                m
                for _, valor in _valores(item, campo.split(".") if campo else [], "")
                if (m := regra.falha(valor, hoje))
            ]
            if motivos:
                v.avisos.append(f"{lista_caminho}.{i}: item descartado ({motivos[0]})")
            else:
                manter.append(item)
        alvo[ultimo] = manter
    return v
