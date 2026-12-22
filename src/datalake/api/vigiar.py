"""Rotas da vigia de OAB, CPF, CNPJ e nome (D-136)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from .. import coletores, conhecimento, vigias
from ..chaves import CNJ_FORMATADO, FONTE_DESCOBERTA, normalizar_entidade, problema_cnj
from ..erros import NaoEncontrado
from ..ingestao import Entrada, ingerir
from ..servicos import Servicos
from .auth import Identidade, exigir


class VigiaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alvo: str = Field(
        min_length=3, max_length=140, description="OAB com UF, CPF, CNPJ ou nome; aceita nome:..."
    )
    etiqueta: str = Field(min_length=1, max_length=80, description="vai em todo processo achado")
    dias: int = Field(default=1, ge=1, le=90, description="busca de novo a cada N dias")
    desde: date | None = Field(
        default=None, description="primeira busca a partir daqui; vazio: 30 dias atrás"
    )


class AchadosIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    coletor: str = Field(
        pattern=rf"^{coletores.DECLARADO.pattern}$", description="quem buscou: nome ou nome#digital"
    )
    numeros: list[Annotated[str, Field(max_length=60)]] = Field(
        max_length=5_000, description="CNJs achados; vazio: a busca rodou e não achou nada"
    )


def registrar(app: FastAPI, servicos: Servicos, auditar: Callable[..., Awaitable[None]]) -> None:
    db = servicos.db

    @app.get("/v1/vigias", tags=["pedidos"])
    async def listar_vigias(_: Identidade = Depends(exigir("ia"))) -> dict[str, Any]:
        """Quem está sendo vigiado, a última busca de cada coletor e o que está atrasado."""
        async with db.leitura() as conn:
            return {"itens": await vigias.listar(conn)}

    @app.put("/v1/vigias", tags=["pedidos"])
    async def vigiar(corpo: VigiaIn, ident: Identidade = Depends(exigir("ia"))) -> dict[str, Any]:
        """Vigia uma OAB, CPF, CNPJ ou nome. A busca entra em ``GET /v1/pedidos/a-capturar``
        quando vence, e cada processo achado ganha a etiqueta. Uma vigia por alvo: enviar de novo
        muda etiqueta e prazo; com ``desde``, busca outra vez desde aquela data."""
        por, valor = vigias.ler_alvo(corpo.alvo)
        etiqueta = conhecimento.normalizar_etiqueta(corpo.etiqueta)
        async with db.escrita() as conn:
            codigo = await vigias.definir(
                conn,
                por=por,
                valor=valor,
                etiqueta=etiqueta,
                dias=corpo.dias,
                desde=corpo.desde,
                autor=ident.impressao,
            )
        async with db.leitura() as conn:
            [v] = [i for i in await vigias.listar(conn) if i["id"] == codigo]
        await auditar(servicos, ident, "vigiar", f"vigia-{codigo}", {"por": por, "dias": v["dias"]})
        if not v["coletores"]:
            v["aviso"] = (
                f"nenhum coletor em uso busca por {por}: salve um com o campo buscas, ou a busca "
                "não acontece"
            )
        return v

    @app.delete("/v1/vigias/{codigo}", tags=["pedidos"])
    async def parar_de_vigiar(
        codigo: int, ident: Identidade = Depends(exigir("ia"))
    ) -> dict[str, Any]:
        """Para de buscar. Os processos achados e a etiqueta continuam."""
        async with db.escrita() as conn:
            alvo = await vigias.remover(conn, codigo)
        if alvo is None:
            raise NaoEncontrado("vigia não encontrada")
        await auditar(servicos, ident, "parar_de_vigiar", f"vigia-{codigo}")
        return {"removida": codigo, "alvo": alvo}

    @app.post("/v1/vigias/{codigo}/achados", tags=["pedidos"])
    async def achados(
        codigo: int, corpo: AchadosIn, ident: Identidade = Depends(exigir("robo", "ia"))
    ) -> dict[str, Any]:
        """O que a busca achou. Processo novo ganha a ficha mínima; todos ganham a etiqueta da
        vigia. Mande também quando não achar nada: é o que diz que a busca foi feita."""
        async with db.leitura() as conn:
            v = await vigias.obter(conn, codigo)
        if v is None:
            raise NaoEncontrado("vigia não encontrada")
        nomes = list(dict.fromkeys(normalizar_entidade(n) for n in corpo.numeros))
        bons = [n for n in nomes if CNJ_FORMATADO.fullmatch(n) and not problema_cnj(n)]
        coletor = corpo.coletor.split("#")[0].split("@")[0]
        async with db.leitura() as conn:
            novos = await vigias.sem_a_etiqueta(conn, v["etiqueta"], bons)
        if bons:
            await ingerir(
                db,
                [
                    Entrada(
                        chave=f"{FONTE_DESCOBERTA}:{n}:descoberta",
                        conteudo={
                            "numero": n,
                            "busca": {"por": v["por"], "valor": v["valor"]},
                            "fonte": coletor,
                        },
                        origem="vigia",
                        formato="json",
                        etiquetas=[v["etiqueta"]],
                    )
                    for n in bons
                ],
                ident.impressao,
                servicos.biblioteca,
            )
            servicos.pipeline.acordar.set()
        async with db.escrita() as conn:
            await vigias.registrar_busca(conn, codigo, coletor, len(bons), len(novos))
        return {
            "achados": len(bons),
            "novos": novos,
            "recusados": [n[:40] for n in nomes if n not in set(bons)][:100],
        }
