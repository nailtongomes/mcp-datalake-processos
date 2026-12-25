"""Analisar sem gravar (D-232): recebe a página crua e devolve a ficha só do que veio nela."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from ... import ensaio
from ...agentes_ia import gastar
from ...ingestao import Entrada
from ..auth import Identidade, exigir
from ..contrato import ArquivoLido, FichaSimples, LigadoLido
from ..entradas import TEXTO_CURTO
from .apoio import Contexto


class AnaliseIn(BaseModel):
    """Uma página do tribunal ou do diário, como foi capturada."""

    model_config = ConfigDict(extra="forbid")
    fonte: str = Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$",
        description="sistema de origem: tjrn-pje-1g, tjsc-eproc-1g, djen",
    )
    conteudo: str | dict[str, Any] | list[Any] = Field(
        description="HTML, texto ou JSON (texto ou objeto)"
    )
    numero: str | None = Field(
        default=None, max_length=200, description="CNJ; vazio: o que estiver no conteúdo"
    )
    tipo: str | None = Field(
        default=None,
        max_length=80,
        description=f"vazio: tenta {', '.join(ensaio.PAGINAS)}; outros só se você disser",
    )
    formato: Literal["html", "json", "texto"] | None = Field(default=None, description="vazio: vê")
    motor: str | None = Field(default=None, pattern=TEXTO_CURTO, description="pje, eproc, djen")
    capturado_em: datetime | None = None


class Diagnostico(BaseModel):
    formato: Literal["html", "json", "texto"]
    assinatura: str = Field(description="digital da estrutura da página, sem o conteúdo")
    tipo: str | None = Field(description="como o conteúdo foi lido")
    parser: str | None = Field(description="nome@versão de quem leu")
    motivo: str | None = Field(description="por que não há ficha; nulo: há")
    erro: str | None
    dica: str | None
    traz: dict[str, Any] = Field(description="por tipo: campos e listas que o parser tirou")
    avisos: list[str]
    falta: list[str] = Field(description="o que a ficha ainda não tem")
    conhecidos: list[str] = Field(default=[], description="não reconhecida: os parsers tentados")


class FichaAnalisada(FichaSimples):
    numero: str | None = Field(  # type: ignore[assignment]
        description="nulo: nem você informou nem o conteúdo traz"
    )
    arquivos: list[ArquivoLido]  # type: ignore[assignment]
    ligados: list[LigadoLido] = Field(default=[])  # type: ignore[assignment]


class Analise(BaseModel):
    situacao: Literal["completa", "parcial", "nao_lida", "nao_reconhecida"]
    diagnostico: Diagnostico
    ficha: FichaAnalisada | None


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos, settings = c.servicos, c.settings
    # A leitura divide os processos com quem publica as capturas: um fica sempre livre para elas.
    vagas = asyncio.Semaphore(max(1, settings.executor_processos - 1))

    @app.post("/v1/analises/ficha", tags=["análises"], responses={200: {"model": Analise}})
    async def analisar_ficha(
        corpo: AnaliseIn, ident: Identidade = Depends(exigir("robo", "ia"))
    ) -> dict[str, Any]:
        """A ficha de uma página crua, no formato ``simples``, sem gravar o que veio nem consultar
        a base. ``diagnostico`` diz que parser leu e o que faltou. Página que nenhum parser lê
        também é resposta 200, com ``situacao: nao_reconhecida`` (D-232)."""
        if ident.agente:
            ident.agente.conferir_fonte(corpo.fonte.lower())
            async with servicos.db.escrita() as conn:
                await gastar(conn, ident.agente, "analises")
        entrada = Entrada(
            chave="",
            conteudo=corpo.conteudo,
            motor=corpo.motor,
            formato=corpo.formato,
            capturado_em=corpo.capturado_em,
        )
        async with vagas:
            r = await ensaio.analisar(
                servicos.biblioteca,
                servicos.executor,
                settings,
                corpo.fonte,
                entrada,
                corpo.numero,
                corpo.tipo,
            )
        if settings.analise_contar and r["situacao"] == ensaio.NAO_RECONHECIDA:
            # O nome vem de quem chama: fora dos sistemas conhecidos, não se guarda.
            fonte = corpo.fonte.lower()
            conhecida = servicos.biblioteca.oficial(fonte)
            c.medidor.nao_reconhecida(fonte if conhecida else "outro sistema")
        return r
