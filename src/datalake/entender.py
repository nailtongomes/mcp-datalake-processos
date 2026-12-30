"""O jeito de escrever de quem pergunta, num lugar só, para a API e o MCP (D-250).

Aqui só entra o que tem um sentido só no Brasil: ``01/10/2026``, ``R$ 40.000,00``, "Helena x Ponte
Alta", "Tribunal de Justiça do Rio de Janeiro". O que não for entendido volta como veio, e quem
recebe diz o erro. Nome digitado errado não é adivinhado.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BeforeValidator, Field

from .chaves import UFS, documento_forte, normalizar_entidade, normalizar_oab
from .consolidacao import comparavel, normalizar

DIA = 86_400

# --- Datas e valores ------------------------------------------------------------------------

_DIA = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?:[ T,]+(\d{2}:\d{2}.*))?")
_VALOR = re.compile(
    r"(?:R\$)?\s*(-?[\d.,]+)\s*(mil|[mb]ilh[ãa]o|[mb]ilh[õo]es)?(?:\s*(?:de )?reais)?",
    re.I,
)
_ESCALA = {"mil": 10**3, "milhao": 10**6, "milhoes": 10**6, "bilhao": 10**9, "bilhoes": 10**9}


def dia(texto: Any) -> Any:
    """``1/10/2026`` -> ``2026-10-01``. A data que não existe é recusada por quem a usa."""
    if isinstance(texto, str) and (m := _DIA.fullmatch(texto.strip())):
        return f"{m[3]}-{m[2]:0>2}-{m[1]:0>2}" + (f"T{m[4]}" if m[4] else "")
    return texto


def valor(texto: Any) -> Any:
    """``R$ 40.000,00``, ``40.000`` ou ``40 mil`` -> ``40000.0``."""
    m = _VALOR.fullmatch(texto.strip()) if isinstance(texto, str) else None
    if m is None or m[1].rfind(".") > m[1].rfind(",") > -1:  # 40,000.00 não é daqui
        return texto
    n = m[1]
    if "," in n or re.fullmatch(r"-?\d{1,3}(\.\d{3})+", n):
        n = n.replace(".", "").replace(",", ".")
    try:
        return round(float(n) * _ESCALA.get(comparavel(m[2] or ""), 1), 2)
    except ValueError:
        return texto


def dinheiro(quantia: float) -> str:
    """``40000.5`` -> ``40.000,50``."""
    return f"{quantia:,.2f}".translate(str.maketrans(",.", ".,"))


def reais(quantia: Any) -> str:
    """``40000.5`` -> ``R$ 40.000,50``. O que não é número volta como veio."""
    return f"R$ {dinheiro(quantia)}" if isinstance(quantia, int | float) else str(quantia)


def ja_chegou(nome: str, data: str | None) -> None:
    """Recorte que começa no futuro não acha nada: é ano digitado errado."""
    if data and data[:10] > datetime.fromtimestamp(time.time() + DIA, UTC).strftime("%Y-%m-%d"):
        raise ValueError(f"{nome}: {data[:10]} ainda não chegou")


def em_ordem(de: str, menor: Any, ate: str, maior: Any) -> None:
    if menor not in (None, "") and maior not in (None, "") and menor > maior:
        raise ValueError(f"{de} é maior que {ate}: nada cabe entre os dois")


# --- Tribunal -------------------------------------------------------------------------------

_UF = {
    "acre": "AC",
    "alagoas": "AL",
    "amapa": "AP",
    "amazonas": "AM",
    "bahia": "BA",
    "ceara": "CE",
    "distritofederal": "DF",
    "espiritosanto": "ES",
    "goias": "GO",
    "maranhao": "MA",
    "matogrosso": "MT",
    "matogrossodosul": "MS",
    "minasgerais": "MG",
    "para": "PA",
    "paraiba": "PB",
    "parana": "PR",
    "pernambuco": "PE",
    "piaui": "PI",
    "riodejaneiro": "RJ",
    "riograndedonorte": "RN",
    "riograndedosul": "RS",
    "rondonia": "RO",
    "roraima": "RR",
    "santacatarina": "SC",
    "saopaulo": "SP",
    "sergipe": "SE",
    "tocantins": "TO",
}
_SUPERIORES = {
    "supremotribunalfederal": "STF",
    "superiortribunaldejustica": "STJ",
    "tribunalsuperiordotrabalho": "TST",
    "tribunalsuperioreleitoral": "TSE",
    "superiortribunalmilitar": "STM",
}
_ELEITORAL = re.compile(r"(?:tribunalregionaleleitoral(?:d[oae])?|tre)(.+)")
_REGIONAL = re.compile(r"(?:tribunalregional(federal|dotrabalho)|(trf|trt))(?:da)?0?(\d{1,2})a?")


def tribunal(texto: str) -> str:
    """A sigla: ``Tribunal de Justiça do Rio de Janeiro``, ``TJ-RJ`` e ``RJ`` -> ``TJRJ``."""
    limpo = comparavel(texto)
    if limpo in _SUPERIORES:
        return _SUPERIORES[limpo]
    if m := _REGIONAL.fullmatch(limpo.removesuffix("regiao")):
        return ("TRF" if m[1] == "federal" or m[2] == "trf" else "TRT") + m[3]
    if m := _ELEITORAL.fullmatch(limpo):
        uf = _UF.get(m[1]) or m[1].upper()
        return f"TRE-{uf}" if uf in UFS else texto.strip().upper()
    lugar = re.sub(r"^tribunaldejustica(?:d[oae])?(?:estado(?:d[oae])?)?|^tj", "", limpo)
    uf = _UF.get(lugar) or lugar.upper()
    if uf in UFS or uf == "DFT" or lugar.startswith("distritofederal"):
        return "TJDFT" if uf not in UFS or uf == "DF" else f"TJ{uf}"
    return texto.strip().upper()


def estado(texto: str) -> str:
    """``Rio Grande do Norte`` e ``rn`` -> ``RN``. O que não é estado é erro."""
    limpo = comparavel(texto)
    if (uf := _UF.get(limpo) or limpo.upper()) not in UFS:
        raise ValueError(f"uf: {texto[:40]!r} não é um estado. Use a sigla: RN, SP, DF")
    return uf


def por_estado(texto: str) -> bool:
    """Disse só o estado, que tem também a Justiça do Trabalho e a Federal."""
    limpo = comparavel(texto)
    return limpo in _UF or limpo.upper() in UFS


# --- Números, pessoas e nomes ---------------------------------------------------------------

_ROTULO = r"(?:processos?|proc|autos?|cnj|numeros?|n|no)"
_ANTES_DO_NUMERO = re.compile(rf"^(?:{_ROTULO}[\s.:º°]*)+(?=\d)", re.I)
_CNJ_NO_TEXTO = re.compile(r"(?<!\d)\d{1,7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}(?!\d)")
_SEM_ZEROS = re.compile(r"(?<!\d)\d{1,6}(?=-\d{2}\.\d{4})")
_SOLTAS = re.compile(rf"{_ROTULO}[.:º°]*|e", re.I)


def lista_de_numeros(valor: Any) -> Any:
    """Os números, venham em lista, num texto só, com "processo" antes ou com as aspas que o
    modelo escreveu junto."""
    textos = [valor] if isinstance(valor, str) else valor
    if not isinstance(textos, list) or not all(isinstance(t, str) for t in textos):
        return valor
    return [
        n
        for t in textos
        for n in re.split(r"[\s,;\[\]\"']+", t.replace("nº", " ").replace("n°", " "))
        if n and not _SOLTAS.fullmatch(n)
    ]


def numero(texto: str) -> str:
    """O número de processo que está no texto, inteiro ou só o começo; senão, o texto."""
    if m := _CNJ_NO_TEXTO.search(texto):
        return normalizar_entidade(m[0])
    sem_rotulo = _ANTES_DO_NUMERO.sub("", texto.strip())
    return _SEM_ZEROS.sub(lambda m: m[0].zfill(7), sem_rotulo, count=1)


def pessoa(texto: str) -> tuple[str, str] | None:
    """``("documento", …)`` ou ``("oab", …)`` quando a busca é por um CPF, CNPJ ou OAB."""
    if documento_forte(texto) and not re.search(r"[A-Za-z]{3}", texto):
        return "documento", texto.strip()
    oab = normalizar_oab(texto)
    if oab and ("oab" in texto.lower() or len(re.sub(r"\D", "", texto)) >= 3):
        return "oab", oab
    return None


_LIGA_NOMES = {"x", "vs", "versus", "contra"}
_EMPRESA = {"ltda", "sa", "s", "a", "me", "epp", "eireli", "cia"}
_SEM_PESO = _EMPRESA | {"de", "da", "do", "das", "dos", "e"}
_COMECO = re.compile(r"^(?:processos?|autos|acao|acoes) (?:d[eao]s?|contra|entre) ")


def palavras(texto: str) -> list[str]:
    """As palavras que contam na busca por nome: "Helena x Banco Aurora S.A." -> helena, banco,
    aurora. O tipo da empresa varia de uma fonte para outra ("Ltda", "S/A") e não decide nada."""
    todas = re.findall(r"\w+", _COMECO.sub("", normalizar(texto)))
    contam = [
        p
        for i, p in enumerate(todas)
        if p not in _SEM_PESO and not (p in _LIGA_NOMES and 0 < i < len(todas) - 1)
    ]
    return contam or todas


# --- Nomes dos pedidos ----------------------------------------------------------------------

_PECAS = {
    "inicial": "peticao_inicial",
    "peticaoinicial": "peticao_inicial",
    "copiaintegral": "copia_integral",
    "copiacompleta": "copia_integral",
    "copiacompletaempdf": "copia_integral",
    "pdfcompleto": "copia_integral",
    "autoscompletos": "copia_integral",
    "integradosautos": "copia_integral",
    "andamentos": "movimentos",
    "movimentacoes": "movimentos",
}


def lista_de_pecas(valor: Any) -> Any:
    """``"inicial"`` ou ``["petição inicial"]`` -> ``["peticao_inicial"]``."""
    textos = re.split(r"[,;]", valor) if isinstance(valor, str) else valor
    if not isinstance(textos, list):
        return valor
    return [_PECAS.get(comparavel(p), p.strip()) if isinstance(p, str) else p for p in textos]


def escolha(**nomes: str) -> Callable[[Any], Any]:
    """Outros nomes do mesmo valor: ``escolha(audiencia="audiencias")``."""
    return lambda v: nomes.get(comparavel(v), v) if isinstance(v, str) else v


Dia = Annotated[str, BeforeValidator(dia)]
Valor = Annotated[float, BeforeValidator(valor)]
Numeros = Annotated[list[Annotated[str, Field(max_length=60)]], BeforeValidator(lista_de_numeros)]
Pecas = Annotated[list[str], BeforeValidator(lista_de_pecas)]
