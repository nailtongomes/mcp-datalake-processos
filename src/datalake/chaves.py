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


_CNJ_CURTO = re.compile(r"^(\d{1,6})(-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})$")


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
    if m := _CNJ_CURTO.match(bruto):  # planilha come os zeros da frente; o dígito diz se é ele
        inteiro = f"{m[1]:0>7}{m[2]}"
        bruto = inteiro if problema_cnj(inteiro) is None else bruto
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


def numero_errado(entidade: str) -> bool:
    """Parece um número de processo (só dígitos e pontuação) e não é um CNJ válido: quase sempre
    é erro de digitação. Entidade com letras é outra coisa e não passa por aqui."""
    digitos = re.sub(r"[\s./-]", "", entidade)
    if not digitos.isdigit():
        return False
    return not CNJ_FORMATADO.fullmatch(entidade) or problema_cnj(entidade) is not None


# --- Pessoas (D-57) -------------------------------------------------------------------------

# Fonte do serviço de descoberta: provisória no pacote jurídico (D-56).
FONTE_DESCOBERTA = "descoberta"
# Arquivo que o usuário de um software anexou (D-233): pode ter sido alterado no caminho.
FONTE_USUARIO = "enviado-por-usuario"
_OAB_UF_NUM = re.compile(r"^(?:OAB)?([A-Z]{2})(\d{1,7}[A-Z]?)$")
_OAB_NUM_UF = re.compile(r"^(?:OAB)?(\d{1,7}[A-Z]?)([A-Z]{2})$")
UFS = frozenset(
    {"AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA"}
    | {"PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO"}
)


def _dv_mod11(digitos: str, pesos: range | list[int]) -> int:
    resto = sum(int(d) * p for d, p in zip(digitos, pesos, strict=False)) % 11
    return 0 if resto < 2 else 11 - resto


def cpf_valido(digitos: str) -> bool:
    if len(digitos) != 11 or not digitos.isdigit() or len(set(digitos)) == 1:
        return False
    return digitos[9] == str(_dv_mod11(digitos[:9], range(10, 1, -1))) and digitos[10] == str(
        _dv_mod11(digitos[:10], range(11, 1, -1))
    )


def cnpj_valido(digitos: str) -> bool:
    if len(digitos) != 14 or not digitos.isdigit() or len(set(digitos)) == 1:
        return False
    p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return digitos[12] == str(_dv_mod11(digitos[:12], p1)) and digitos[13] == str(
        _dv_mod11(digitos[:13], [6, *p1])
    )


def documento_forte(valor: object) -> str | None:
    """``cpf:<11 dígitos>`` ou ``cnpj:<14>`` quando o dígito verificador confere; senão ``None``.

    Só chave forte junta pessoas entre processos (D-57): CPF digitado errado não pode colar
    dois desconhecidos."""
    digitos = re.sub(r"\D", "", str(valor or ""))
    if cpf_valido(digitos):
        return f"cpf:{digitos}"
    if cnpj_valido(digitos):
        return f"cnpj:{digitos}"
    return None


def normalizar_oab(valor: object) -> str | None:
    """``12.345/RN``, ``RN 12345``, ``OAB/RN 12.345`` -> ``RN12345``; UF precisa existir."""
    texto = re.sub(r"[\s/.:-]", "", str(valor or "").upper())
    if m := _OAB_UF_NUM.match(texto):
        uf, numero = m.group(1), m.group(2)
    elif m := _OAB_NUM_UF.match(texto):
        numero, uf = m.group(1), m.group(2)
    else:
        return None
    return f"{uf}{numero.lstrip('0') or '0'}" if uf in UFS else None


def chave_pessoa(texto: str) -> str | None:
    """Chave de busca: ``cpf:...``, ``cnpj:...``, ``oab:RN12345`` ou só o documento/OAB."""
    tipo, _, valor = texto.strip().partition(":")
    if not valor:
        tipo, valor = "", tipo
    tipo = tipo.lower()
    if tipo == "adv" and re.fullmatch(r"[0-9a-f]{20}", valor):
        return f"adv:{valor}"  # advogado sem OAB conhecida, pelo código que a base deu (D-315)
    if tipo in ("", "cpf", "cnpj", "documento") and (doc := documento_forte(valor)):
        return doc if tipo in ("", "documento") or doc.startswith(tipo) else None
    if tipo in ("", "oab") and (oab := normalizar_oab(valor)):
        return f"oab:{oab}"
    return None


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
    if tipo == "pagina-lixo":
        raise ChaveInvalida("tipo reservado: quem diz que a página é lixo é o parser (D-249)")
    return Chave(fonte, entidade, tipo)
