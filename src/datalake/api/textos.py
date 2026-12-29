"""O que os textos dizem: busca (D-158), intimações com prazo (D-157) e audiências (D-170)."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import Depends, FastAPI, Query
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import consultas, textos
from ..chaves import normalizar_oab
from ..entender import Dia
from ..servicos import Servicos
from .agentes import DATA
from .auth import Identidade, exigir
from .entradas import Continuar

DIA = 86_400
BRASIL = timezone(timedelta(hours=-3))  # à noite, em UTC já é amanhã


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
        desde: Dia | None = Query(None, pattern=DATA, description="AAAA-MM-DD, inclusive"),
        limite: int = Query(20, ge=1, le=50),
        depois_de: Continuar = 0,
        antigos: bool = Query(
            False, description="também nos processos que ninguém abre há mais de 180 dias"
        ),
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """Procura dentro das publicações, dos andamentos e do texto dos arquivos (petição inicial
        e documentos). Um item por processo, com até 3 trechos; as palavras precisam estar no
        mesmo texto. Arquivo não tem data: com ``desde``, só publicações e andamentos.
        ``antigos_fora`` diz que há processos parados que a busca não olhou."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await textos.buscar(
                conn,
                q,
                cliente=ident.escopo,
                onde=onde,
                etiqueta=etiqueta,
                desde=desde,
                limite=limite,
                inicio=depois_de,
                antigos=antigos,
            )

        return await db.num_passo(ler)

    @app.get("/v1/intimacoes", tags=["consumo"])
    async def intimacoes(
        dias: int = Query(15, ge=1, le=730, description="publicadas nos últimos N dias"),
        etiqueta: str | None = Query(None, max_length=800),
        oab: str | None = Query(None, max_length=20, description="advogado citado: RN12345"),
        limite: int = Query(50, ge=1, le=200, description="processos por página"),
        depois_de: Continuar = 0,
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """Publicações que pedem ação: o prazo **como está escrito**, para quem é, quem foi
        intimado e o trecho. O vencimento não é calculado: feriado, suspensão e prazo em dobro
        mudam a conta. De cada processo, as 3 mais novas com prazo."""
        advogado = None
        if oab and (advogado := normalizar_oab(oab)) is None:
            raise ValueError("oab: use UF e número (RN12345 ou 12345/RN)")
        desde = datetime.fromtimestamp(time.time() - dias * DIA, UTC).date().isoformat()

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await consultas.intimacoes_com_prazo(
                conn,
                cliente=ident.escopo,
                desde=desde,
                etiqueta=etiqueta,
                oab=advogado,
                limite=limite,
                inicio=depois_de,
            )

        return await db.num_passo(ler)

    @app.get("/v1/audiencias", tags=["consumo"])
    async def audiencias(
        dias: int = Query(30, ge=1, le=730, description="de hoje até daqui a N dias"),
        de: Dia | None = Query(None, pattern=DATA, description="AAAA-MM-DD, no lugar de hoje"),
        etiqueta: str | None = Query(None, max_length=800),
        limite: int = Query(100, ge=1, le=500),
        depois_de: Continuar = 0,
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """A agenda: data, hora, tipo, local ou link e o trecho de onde saiu, da mais próxima para
        a mais distante. As canceladas e as remarcadas também vêm, com ``situacao``: quem já tinha
        a data anotada precisa saber."""
        hoje = datetime.now(BRASIL).date()
        inicio_em = date.fromisoformat(de) if de else hoje

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await consultas.agenda_de_audiencias(
                conn,
                cliente=ident.escopo,
                de=inicio_em.isoformat(),
                ate=(inicio_em + timedelta(days=dias)).isoformat(),
                etiqueta=etiqueta,
                limite=limite,
                inicio=depois_de,
            )

        return await db.num_passo(ler)
