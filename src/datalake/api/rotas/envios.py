"""Remessas: abrir, ver o destino de cada item e desfazer (D-187)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel, ConfigDict, Field

from ... import envios
from ..auth import Identidade
from .apoio import Contexto


class EnvioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nome: str = Field(min_length=1, max_length=120, description="para achar depois: pasta-do-rn")


class DesfazerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aplicar: bool = Field(default=False, description="false só diz o que sairia")


def registrar(app: FastAPI, c: Contexto) -> None:
    db = c.servicos.db
    entrega = c.navegador

    def _so_dele(ident: Identidade) -> str | None:
        """O curador vê e desfaz qualquer remessa; os outros, só as próprias."""
        return None if ident.papel == "curador" else ident.impressao

    @app.post("/v1/envios", status_code=201, tags=["robôs"])
    async def abrir_envio(corpo: EnvioIn, ident: Identidade = entrega) -> dict[str, str]:
        """Abre uma remessa. Mande o ``codigo`` como ``envio`` em ``/v1/brutos:lote``,
        ``/v1/classificados:lote`` e ``/v1/relacoes``: dá para acompanhar e desfazer tudo junto."""
        async with db.escrita() as conn:
            codigo = await envios.criar(conn, corpo.nome.strip(), ident.impressao, ident.rotulo)
        return {"codigo": codigo}

    @app.get("/v1/envios", tags=["robôs"])
    async def listar_envios(
        limite: int = Query(30, ge=1, le=200), ident: Identidade = entrega
    ) -> dict[str, Any]:
        """As remessas mais novas, com quantas capturas entraram na ficha e quantas esperam."""
        async with db.leitura() as conn:
            return {"envios": await envios.listar(conn, _so_dele(ident), limite)}

    @app.get("/v1/envios/{codigo}", tags=["robôs"])
    async def ver_envio(
        codigo: str,
        depois_de: int = Query(0, ge=0),
        limite: int = Query(500, ge=1, le=1000),
        ident: Identidade = entrega,
    ) -> dict[str, Any]:
        """O destino de cada captura: ``ficha`` (com o que ainda falta), ``pendente`` (com o
        motivo), ``lendo`` ou ``descartado``. Siga ``proximo`` até vir nulo."""
        async with db.leitura() as conn:
            return await envios.situacao(conn, codigo, _so_dele(ident), depois_de, limite)

    @app.post("/v1/envios/{codigo}/desfazer", tags=["robôs"])
    async def desfazer_envio(
        codigo: str, corpo: DesfazerIn, ident: Identidade = entrega
    ) -> dict[str, Any]:
        """Tira da base o que a remessa trouxe e refaz as fichas com o resto. Por padrão só diz o
        que sairia. Com ``aplicar``, repita enquanto ``restam`` não for zero. Não tem volta: para
        ter os dados de novo, envie de novo."""
        r = await envios.desfazer(
            db,
            c.servicos.biblioteca,
            c.servicos.executor,
            codigo,
            quem=_so_dele(ident),
            autor=ident.rotulo,
            aplicar=corpo.aplicar,
        )
        if corpo.aplicar:
            c.servicos.sinal_pedidos.avisar()  # pedido que a remessa atendia voltou à fila
        return r
