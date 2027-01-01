"""O formato padrão: o JSON que um software preenche sem precisar de um parser próprio (D-361).

Aqui só se confere, para dizer na hora qual campo está errado. Quem lê é o parser ``padrao_json``,
como em qualquer captura: o robô que manda o mesmo JSON em ``/v1/brutos`` dá no mesmo.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

FORMATO = "padrao/1"
MAX_ERROS = 5
_QUANDO = re.compile(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?")
_CAPA = (
    "classe",
    "classe_codigo",
    "assuntos",
    "tribunal",
    "orgao_julgador",
    "comarca",
    "grau",
    "data_distribuicao",
    "valor_causa",
    "segredo_justica",
    "justica_gratuita",
    "magistrado",
    "partes",
)


def _quando(valor: str) -> str:
    if not _QUANDO.fullmatch(valor):
        raise ValueError("use AAAA-MM-DD ou AAAA-MM-DDTHH:MM:SS, na hora de Brasília")
    date.fromisoformat(valor[:10])
    return valor


def _dia(valor: str) -> str:
    if len(_quando(valor)) != 10:
        raise ValueError("use só a data: AAAA-MM-DD")
    return valor


Quando = Annotated[str, AfterValidator(_quando)]
Dia = Annotated[str, AfterValidator(_dia)]
Curto = Annotated[str, Field(min_length=2, max_length=300)]
Grau = Literal["G1", "JE", "G2", "TR", "SUP"]


class _Bloco(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Advogado(_Bloco):
    nome: Curto
    oab: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}[ /-]?[\d.]{1,9}[A-Za-z]?$")


class Parte(_Bloco):
    polo: Annotated[
        Literal["ativo", "passivo", "outros"],
        BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),
    ]
    nome: Curto
    documento: str | None = Field(default=None, max_length=20)
    papel: str | None = Field(default=None, max_length=100)
    advogados: list[Advogado] = Field(default_factory=list, max_length=200)


class Andamento(_Bloco):
    data: Quando
    descricao: str = Field(min_length=2, max_length=20_000)
    grau: Grau | None = None
    magistrado: str | None = Field(default=None, min_length=3, max_length=200)


class Publicacao(_Bloco):
    data: Dia
    texto: str = Field(min_length=10)
    id: str | None = Field(default=None, max_length=100)
    orgao: str | None = Field(default=None, max_length=300)
    tipo: str | None = Field(default=None, max_length=100)
    link: str | None = Field(default=None, max_length=2_000)


class Documento(_Bloco):
    nome: str = Field(min_length=1, max_length=300)
    id: str | None = Field(default=None, max_length=100)
    tipo: str | None = Field(default=None, max_length=100)
    data: Quando | None = None
    link: str | None = Field(default=None, pattern=r"^https?://", max_length=2_000)


class Processo(_Bloco):
    formato: Literal["padrao/1"]
    numero: str = Field(max_length=60)
    consultado_em: Quando | None = None
    classe: Curto | None = None
    classe_codigo: str | None = Field(default=None, pattern=r"^\d{1,8}$")
    assuntos: list[Curto] = Field(default_factory=list, max_length=100)
    tribunal: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2,10}$")
    orgao_julgador: Curto | None = None
    comarca: Curto | None = None
    grau: Grau | None = None
    data_distribuicao: Dia | None = None
    valor_causa: float | None = Field(default=None, ge=0)
    segredo_justica: bool | None = None
    justica_gratuita: bool | None = None
    magistrado: str | None = Field(default=None, min_length=3, max_length=200)
    partes: list[Parte] = Field(default_factory=list, max_length=5_000)
    andamentos: list[Andamento] = Field(default_factory=list, max_length=20_000)
    publicacoes: list[Publicacao] = Field(default_factory=list, max_length=5_000)
    documentos: list[Documento] = Field(default_factory=list, max_length=20_000)

    @model_validator(mode="after")
    def _basta(self) -> Processo:
        capa = [c for c in _CAPA if getattr(self, c) not in (None, [])]
        if not (capa or self.andamentos or self.publicacoes or self.documentos):
            raise ValueError("só veio o número: mande capa, andamentos, publicacoes ou documentos")
        # A capa sem nada que a identifique é, quase sempre, campo trocado.
        if capa and not (
            self.classe
            or (self.orgao_julgador and self.partes)
            or (self.tribunal and self.assuntos)
        ):
            raise ValueError("a capa precisa da classe, ou do orgao_julgador com as partes")
        return self


def _dito(erro: Any) -> str:
    onde = "".join(f"[{x}]" if isinstance(x, int) else f".{x}" for x in erro["loc"]).lstrip(".")
    motivo = {
        "missing": "é obrigatório",
        "extra_forbidden": "não existe neste formato",
    }.get(erro["type"])
    if motivo is None:
        motivo = str((erro.get("ctx") or {}).get("error") or "")
        if opcoes := (erro.get("ctx") or {}).get("expected"):
            motivo = f"use {opcoes}".replace(" or ", " ou ")
        elif not motivo:
            motivo = "valor fora do formato"
    return f"{onde}: {motivo}" if onde else motivo


def conferir(conteudo: Any) -> None:
    """``ValueError`` com os campos errados. O que não diz ser deste formato passa direto."""
    if isinstance(conteudo, str) and f'"{FORMATO}"' in conteudo:
        try:
            conteudo = json.loads(conteudo)
        except ValueError as exc:
            raise ValueError("o conteudo não é um JSON válido") from exc
    if not isinstance(conteudo, dict) or conteudo.get("formato") != FORMATO:
        return
    try:
        Processo.model_validate(conteudo)
    except ValidationError as exc:
        erros = [_dito(e) for e in exc.errors(include_url=False)]
        resto = f"; e mais {len(erros) - MAX_ERROS}" if len(erros) > MAX_ERROS else ""
        raise ValueError("; ".join(erros[:MAX_ERROS]) + resto) from exc
