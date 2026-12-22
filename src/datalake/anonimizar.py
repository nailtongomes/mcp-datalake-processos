"""Troca dado pessoal por dado de teste, sempre igual para o mesmo dado (D-139).

Serve para levar ao repositório, que é público, a captura real que um parser aprovado na produção
lê. Troca o que tem forma (número de processo, CPF, CNPJ, OAB, e-mail, telefone, CEP, RG) e os
nomes que a base conhece. Nome solto no meio de um texto não tem forma: ``conferir`` lista o que
sobrou com cara de nome, e uma pessoa decide.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator
from typing import Any

from .chaves import digito_cnj

_CNJ = re.compile(r"(?<!\d)(\d{7})(-?)(\d{2})(\.?)(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})(?!\d)")
_DOCUMENTO = re.compile(
    r"(?<![\d.\-/])(?:\d{3}\.?\d{3}\.?\d{3}-?\d{2}|\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})(?![\d\-/])"
)
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+\.[\w.-]+)")
_TELEFONE = re.compile(r"\(\d{2}\)\s?(?:9\s?)?\d{4}-?\d{4}")
_CEP = re.compile(r"(?<![\d.\-/])\d{2}\.?\d{3}-\d{3}(?![\d\-/])")
_RG = re.compile(r"(\bRG\b[\s:.nºo°-]{0,8})(\d[\d.xX-]{4,13})")
_NASCIMENTO = re.compile(r"(nasc\w*[^\d<]{0,20})(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})", re.I)
_OAB = re.compile(r"(\bOAB\b[^\w<]{0,6}(?:[A-Z]{2}\b)?[^\w<]{0,6}?(?:n[ºo°.]*\s*)?)(\d[\d.]{1,7})")
_OAB_JUNTA = re.compile(r"(?<![A-Z0-9])([A-Z]{2}[\s/-]?)(\d{3,7})(?=[A-Z]?(?![A-Z0-9]))")
_LETRA_HTML = re.compile(r"&[A-Za-z](?:acute|grave|tilde|circ|cedil|uml);|&#(?:19[2-9]|2\d\d);")
_NOME = (
    r"[A-ZÀ-Ý][\wÀ-ÿ'.]+(?:\s+(?:d[aeo]s?|e|DE|DA|DO|DOS|DAS|E)\b)?"
    r"(?:\s+(?:(?:d[aeo]s?|e|DE|DA|DO|DOS|DAS|E)\s+)?[A-ZÀ-Ý][\wÀ-ÿ'.]+){1,6}"
)
# Quem assina, julga ou recebe a intimação aparece no texto e não está na lista de partes.
_CARGO = re.compile(
    r"(?i:assinado\s+(?:eletronicamente|digitalmente)?\s*por|ju[ií]z[a]?(?:\(a\))?"
    r"(?:\s+de\s+direito)?|relatora?(?:\(a\))?|desembargadora?(?:\(a\))?|servidora?(?:\(a\))?"
    r"|advogad[oa](?:\(a\))?|perit[oa])\s*[:\-]\s*(" + _NOME + ")"
)
_EMPRESA = re.compile(
    r"\b(ltda|s/?a|eireli|epp|banco|companhia|cia|associacao|sociedade|cooperativa|seguros?"
    r"|seguradora|fundo|condominio|servicos|comercio|industria)\b"
)
_ORGAO = re.compile(
    r"\b(municipio|estado d|uniao federal|instituto nacional|ministerio publico|fazenda"
    r"|defensoria|procuradoria|tribunal|vara|juizo|turma|secretaria|camara)\b"
)
# Campos de JSON em que o valor inteiro é pessoal, tenha a forma que tiver.
_CAMPOS = (
    (re.compile(r"e-?mail"), "teste@exemplo.com.br"),
    (re.compile(r"telefone|celular|whatsapp"), "(00) 0000-0000"),
    (re.compile(r"endereco|logradouro"), "RUA DE TESTE, 1"),
    (re.compile(r"nascimento"), "1980-01-01"),
    (re.compile(r"(^|_)(nome_)?(da_)?mae$"), "PESSOA DE TESTE MAE"),
)
# Exemplos conhecidos, usados em documentação e geradores de teste.
_DE_EXEMPLO = {"52998224725", "11222333000181"}


def _base(texto: str) -> str:
    """Minúsculo e sem acento, com o mesmo comprimento: as posições valem no original."""
    return "".join(unicodedata.normalize("NFD", c)[0].lower()[:1] or c for c in texto)


def _letras(n: int) -> str:
    saida = ""
    while True:
        saida = chr(65 + n % 26) + saida
        n = n // 26 - 1
        if n < 0:
            return saida


def _dv(numeros: str, pesos: range | list[int]) -> str:
    resto = sum(int(n) * p for n, p in zip(numeros, pesos, strict=True)) % 11
    return "0" if resto < 2 else str(11 - resto)


def documento_valido(n: str) -> bool:
    if len(set(n)) == 1:
        return False
    if len(n) == 11:
        return n[9] == _dv(n[:9], range(10, 1, -1)) and n[10] == _dv(n[:10], range(11, 1, -1))
    pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return n[12] == _dv(n[:12], pesos[1:]) and n[13] == _dv(n[:13], pesos)


def dados_que_parecem_reais(texto: str) -> list[str]:
    """CPF ou CNPJ com dígito certo (fora os de exemplo e os que começam por zeros), e-mail fora
    de domínio de exemplo e telefone. Nome de pessoa não dá para reconhecer: fica com a revisão."""
    achados = []
    for m in _DOCUMENTO.finditer(texto):
        n = re.sub(r"\D", "", m[0])
        if documento_valido(n) and n not in _DE_EXEMPLO and not n.startswith("0000000"):
            achados.append(f"documento {m[0][:4]}…")
    achados += [f"e-mail em {d}" for d in _EMAIL.findall(texto) if "exempl" not in d.lower()]
    achados += ["telefone" for t in _TELEFONE.findall(texto) if len(set(re.sub(r"\D", "", t))) > 3]
    return achados


def _forma(modelo: str, digitos: str) -> str:
    """``digitos`` com a pontuação de ``modelo``."""
    fila = iter(digitos)
    return "".join(next(fila) if c.isdigit() else c for c in modelo)


class Anonimizador:
    def __init__(self, nomes: Iterable[str] = ()) -> None:
        self.trocas: dict[tuple[str, str], str] = {}
        self.nomes: dict[str, str] = {}  # nome normalizado -> nome de teste
        for nome in nomes:
            self.conhecer(nome)

    # --- O que vira o quê ---

    def conhecer(self, nome: str) -> None:
        chave = " ".join(_base(nome).split())
        # Uma palavra só casaria com texto comum; órgão público não é dado pessoal.
        if chave in self.nomes or len(chave.split()) < 2 or _ORGAO.search(chave):
            return
        empresa = _EMPRESA.search(chave)
        letra = _letras(len(self.nomes))
        self.nomes[chave] = f"EMPRESA TESTE {letra} LTDA" if empresa else f"PESSOA TESTE {letra}"

    def _troca(self, tipo: str, digitos: str, novo: str) -> str:
        return self.trocas.setdefault((tipo, digitos), novo)

    def _quantos(self, tipo: str) -> int:
        return sum(t == tipo for t, _ in self.trocas) + 1

    def _cnj(self, m: re.Match[str]) -> str:
        _, traco, dv, ponto, ano, ramo, tribunal, origem = m.groups()
        original = "".join((m[1], dv, ano, ramo, tribunal, origem))
        inicio = f"{1_000_000 + self._quantos('cnj'):07}"
        certo = digito_cnj(f"{inicio}-00.{ano}.{ramo}.{tribunal}.{origem}")
        novo = self._troca("cnj", original, f"{inicio}{certo:02}{ano}{ramo}{tribunal}{origem}")
        del traco, ponto
        return _forma(m[0], novo)

    def _documento(self, m: re.Match[str]) -> str:
        n = re.sub(r"\D", "", m[0])
        # Sem pontuação, só o que é documento mesmo: 20260414000000 é data e hora, não CNPJ.
        if n in _DE_EXEMPLO or (n == m[0] and not documento_valido(n)):
            return m[0]
        # Começa por zeros: ninguém tem, e a trava do CI reconhece como de teste.
        return _forma(m[0], self._troca("doc", n, f"{self._quantos('doc'):0{len(n)}}"))

    def _oab(self, digitos: str) -> str:
        n = digitos.replace(".", "")
        novo = str(9 * 10 ** (len(n) - 1) + self._quantos("oab"))[-len(n) :]
        return _forma(digitos, self._troca("oab", n, novo))

    # --- Aplicar ---

    def texto(self, t: str) -> str:
        t = _LETRA_HTML.sub(lambda m: html.unescape(m[0]), t)
        for m in _CARGO.finditer(t):
            self.conhecer(m[1])
        t = _CNJ.sub(self._cnj, t)
        t = _DOCUMENTO.sub(self._documento, t)
        t = _EMAIL.sub("teste@exemplo.com.br", t)
        t = _TELEFONE.sub(lambda m: re.sub(r"\d", "0", m[0]), t)
        t = _CEP.sub(lambda m: re.sub(r"\d", "0", m[0]), t)
        t = _RG.sub(lambda m: m[1] + re.sub(r"\d", "0", m[2]), t)
        t = _NASCIMENTO.sub(lambda m: m[1] + ("01/01/1980" if "/" in m[2] else "1980-01-01"), t)
        t = _OAB.sub(lambda m: m[1] + self._oab(m[2]), t)
        conhecidas = {n for tipo, n in self.trocas if tipo == "oab"}
        t = _OAB_JUNTA.sub(lambda m: m[1] + self._oab(m[2]) if m[2] in conhecidas else m[0], t)
        return self._trocar_nomes(t)

    def _trocar_nomes(self, t: str) -> str:
        if not self.nomes:
            return t
        maiores = sorted(self.nomes, key=len, reverse=True)
        junta = r"(?:\s|&nbsp;)+"
        padrao = re.compile(
            r"(?<!\w)(?:" + "|".join(junta.join(map(re.escape, n.split())) for n in maiores) + ")"
            r"(?!\w)"
        )
        saida, fim = [], 0
        for m in padrao.finditer(_base(t)):
            novo = self.nomes[" ".join(m[0].replace("&nbsp;", " ").split())]
            original = t[m.start() : m.end()]
            saida += [t[fim : m.start()], novo if original.isupper() else novo.title()]
            fim = m.end()
        return "".join([*saida, t[fim:]])

    def dados(self, valor: Any, campo: str = "") -> Any:
        if isinstance(valor, dict):
            return {self.texto(k): self.dados(v, _base(str(k))) for k, v in valor.items()}
        if isinstance(valor, list):
            return [self.dados(v, campo) for v in valor]
        if isinstance(valor, bool) or valor is None or valor == "":
            return valor
        for padrao, fixo in _CAMPOS:
            if padrao.search(campo) and isinstance(valor, str):
                return fixo
        texto = str(valor)
        if "oab" in campo and re.fullmatch(r"\D*\d[\d.]*\D*", texto):
            novo = re.sub(r"\d[\d.]*", lambda m: self._oab(m[0]), texto)
        elif isinstance(valor, str):
            return self.texto(valor)
        elif isinstance(valor, int) and len(texto) >= 11:
            novo = self.texto(texto)
        else:
            return valor
        return int(novo) if isinstance(valor, int) else novo


def nomes_em(dados: Any, campo: str = "") -> Iterator[str]:
    """Os nomes de gente e de empresa que um dado estruturado traz."""
    if isinstance(dados, dict):
        for k, v in dados.items():
            yield from nomes_em(v, _base(str(k)))
    elif isinstance(dados, list):
        for v in dados:
            yield from nomes_em(v, campo)
    elif (
        isinstance(dados, str)
        and re.search(r"(^|_)nome($|_(parte|advogado|completo|social))|^alvos$|magistrado", campo)
        and re.fullmatch(_NOME, " ".join(dados.split()))
    ):
        yield dados


def palavras(texto: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", _base(texto)))


def conferir(texto: str, comuns: set[str]) -> list[str]:
    """O que sobrou com cara de nome: sequências com inicial maiúscula em que alguma palavra não
    aparece nos casos que já estão no repositório."""
    vistas = dict.fromkeys(
        " ".join(m[0].split()) for m in re.finditer(_NOME, re.sub(r"<[^>]*>", " ", texto))
    )
    return [v for v in vistas if palavras(v) - comuns - {"teste", "pessoa", "empresa", "ltda"}]


def compacto(dados: Any) -> str:
    return json.dumps(dados, ensure_ascii=False, indent=2) + "\n"
