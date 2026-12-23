"""O que os textos dizem: busca dentro deles (D-158) e intimações com prazo (D-157)."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI, Query

from .. import consultas, textos
from ..chaves import normalizar_oab
from ..servicos import Servicos
from .agentes import DATA
from .auth import Identidade, exigir

DIA = 86_400


def registrar(app: FastAPI, servicos: Servicos) -> None:
    db = servicos.db
    consumidor = Depends(exigir("leitor", "ia", "curador"))

    @app.get("/v1/textos", tags=["consumo"])
    async def buscar_nos_textos(
        q: str = Query(
            min_length=2,
            max_length=200,
            description='todas as palavras, sem acento; "entre aspas" é a expressão exata; '
            "rescis* é o começo da palavra",
        ),
        onde: Literal["publicacoes", "andamentos", "arquivos"] | None = None,
        etiqueta: str | None = Query(None, max_length=800),
        desde: str | None = Query(None, pattern=DATA, description="AAAA-MM-DD, inclusive"),
        limite: int = Query(20, ge=1, le=50),
        inicio: int = Query(0, ge=0, le=1_000_000, description="o ``proximo`` da resposta"),
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """Procura dentro das publicações, dos andamentos e do texto dos arquivos (petição inicial
        e documentos). Um item por processo, com até 3 trechos; as palavras precisam estar no
        mesmo texto. Arquivo não tem data: com ``desde``, só publicações e andamentos."""
        async with db.leitura() as conn:
            return await textos.buscar(
                conn,
                q,
                cliente=ident.escopo,
                onde=onde,
                etiqueta=etiqueta,
                desde=desde,
                limite=limite,
                inicio=inicio,
            )

    @app.get("/v1/intimacoes", tags=["consumo"])
    async def intimacoes(
        dias: int = Query(15, ge=1, le=730, description="publicadas nos últimos N dias"),
        etiqueta: str | None = Query(None, max_length=800),
        oab: str | None = Query(None, max_length=20, description="advogado citado: RN12345"),
        limite: int = Query(50, ge=1, le=200, description="processos por página"),
        inicio: int = Query(0, ge=0, le=1_000_000, description="o ``proximo`` da resposta"),
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """Publicações que pedem ação: o prazo **como está escrito**, para quem é, quem foi
        intimado e o trecho. O vencimento não é calculado: feriado, suspensão e prazo em dobro
        mudam a conta. De cada processo, as 3 mais novas com prazo."""
        advogado = None
        if oab and (advogado := normalizar_oab(oab)) is None:
            raise ValueError("oab: use UF e número (RN12345 ou 12345/RN)")
        desde = datetime.fromtimestamp(time.time() - dias * DIA, UTC).date().isoformat()
        async with db.leitura() as conn:
            return await consultas.intimacoes_com_prazo(
                conn,
                cliente=ident.escopo,
                desde=desde,
                etiqueta=etiqueta,
                oab=advogado,
                limite=limite,
                inicio=inicio,
            )
