"""O corpo de uma captura, comum às rotas que gravam e às que só ensaiam."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_validator

from .. import coletores
from ..ingestao import Entrada

TEXTO_CURTO = r"^[A-Za-z0-9._@-]{1,80}$"


class BrutoIn(BaseModel):
    """Uma captura. Mande ``chave`` ou, se preferir, ``fonte`` + ``entidade`` + ``tipo`` (D-40)."""

    chave: str | None = Field(default=None, max_length=300, description="fonte:entidade:tipo")
    fonte: str | None = Field(default=None, max_length=80, description="sem chave: ex. tjrn-pje-1g")
    entidade: str | None = Field(default=None, max_length=200, description="sem chave: o CNJ")
    tipo: str | None = Field(default=None, max_length=80, description="sem chave: ex. capa")
    conteudo: str | dict[str, Any] | list[Any] = Field(
        description="HTML, texto ou JSON (texto ou objeto) como foi capturado"
    )
    origem: str | None = Field(default=None, max_length=2000, description="URL ou sistema")
    motor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    formato: Literal["html", "json", "texto"] | None = None
    clientes: list[Annotated[str, Field(pattern=TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    etiquetas: str | list[Annotated[str, Field(max_length=2000)]] = Field(
        default_factory=list,
        max_length=2000,
        description='etiquetas da entidade (D-21, D-45): lista ou "cliente_x;novo_processo"',
    )
    metadados: dict[str, Any] | None = None
    historico: bool = False
    capturado_em: datetime | None = None
    coletor: str | None = Field(
        default=None,
        pattern=rf"^{coletores.DECLARADO.pattern}$",
        description="o script que trouxe: nome, nome@versao ou nome#digital (D-130)",
    )

    @model_validator(mode="after")
    def _montar_chave(self) -> BrutoIn:
        if self.historico and (
            not self.capturado_em
            or self.capturado_em.utcoffset() is None
            or self.capturado_em.timestamp() > time.time()
        ):
            raise ValueError("carga histórica exige capturado_em passado com fuso")
        partes = (self.fonte, self.entidade, self.tipo)
        if self.chave is None:
            if not all(partes):
                raise ValueError("envie chave (fonte:entidade:tipo) ou fonte, entidade e tipo")
            self.chave = ":".join(p.strip() for p in partes if p)
        elif any(partes):
            raise ValueError("envie chave ou fonte/entidade/tipo, não os dois")
        return self

    def entrada(self) -> Entrada:
        dados = self.model_dump(exclude={"fonte", "entidade", "tipo"})
        return Entrada(**dados)
