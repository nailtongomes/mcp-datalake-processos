"""Rotas da vigia de OAB, CPF, CNPJ e nome (D-136), da equipe e do cliente (D-144)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .. import coletores, conhecimento, vigias
from ..chaves import CNJ_FORMATADO, FONTE_DESCOBERTA, normalizar_entidade, problema_cnj
from ..erros import NaoEncontrado
from ..ingestao import Entrada, ingerir
from ..servicos import Servicos
from .auth import Identidade, exigir
from .compartilhar import rotulo_da_carteira


class VigiaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alvo: str = Field(
        min_length=3,
        max_length=140,
        description="OAB com UF, CPF, CNPJ ou nome; do advogado, representante:CPF ou nome",
    )
    etiqueta: str | None = Field(
        default=None,
        min_length=1,
        max_length=80,
        description="vai em todo processo achado; o cliente só precisa dela se tiver mais de uma",
    )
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


class DecisaoVigia(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acao: Literal["aprovar", "recusar"]
    motivo: str | None = Field(default=None, max_length=200, description="o cliente lê")


def registrar(app: FastAPI, servicos: Servicos, auditar: Callable[..., Awaitable[None]]) -> None:
    db = servicos.db
    quem_pede = Depends(exigir("ia", "leitor"))

    @app.get("/v1/vigias", tags=["pedidos"])
    async def listar_vigias(ident: Identidade = quem_pede) -> dict[str, Any]:
        """Quem está sendo vigiado, a última busca e o que está atrasado. O cliente vê as dele,
        com o ``estado``: ativa, em_analise (espera a aprovação da equipe) ou recusada."""
        async with db.leitura() as conn:
            return {"itens": await vigias.listar(conn, cliente=ident.escopo)}

    async def do_cliente(corpo: VigiaIn, ident: Identidade) -> dict[str, Any]:
        """Só na carteira dele, com limite; o que passar espera o curador (D-144)."""
        if not ident.solicitar:
            raise HTTPException(403, "este token não pede captura nem vigia")
        assert ident.escopo is not None
        por, valor, papel = vigias.ler_alvo(corpo.alvo)
        settings = servicos.settings
        async with db.escrita() as conn:
            rotulo = await rotulo_da_carteira(conn, ident.escopo, corpo.etiqueta, ident.etiqueta)
            if rotulo is None:  # visão geral não tem etiqueta: ganha a dele, para achar depois
                rotulo = conhecimento.normalizar_etiqueta(f"cliente_{ident.escopo}")
                await conhecimento.definir_visao(conn, ident.escopo, rotulo, True)
            try:
                codigo = await vigias.do_cliente(
                    conn,
                    cliente=ident.escopo,
                    por=por,
                    valor=valor,
                    papel=papel,
                    etiqueta=rotulo,
                    dias=corpo.dias,
                    desde=corpo.desde,
                    autor=ident.impressao,
                    livres=settings.vigias_por_cliente,
                    teto=settings.vigia_processos_sem_aprovacao,
                    revisar=ident.pedidos != "direto",
                )
            except vigias.LimiteAtingido as exc:
                raise HTTPException(429, str(exc)) from exc
        async with db.leitura() as conn:
            minhas = await vigias.listar(conn, cliente=ident.escopo)
        [v] = [i for i in minhas if i["id"] == codigo]
        await auditar(servicos, ident, "vigiar", f"vigia-{codigo}", {"estado": v["estado"]})
        if v["estado"] == vigias.EM_ANALISE:
            v["aviso"] = f"espera a aprovação da equipe: {v['motivo']}"
        elif not v["busca_automatica"]:
            v["aviso"] = f"a equipe ainda não tem busca automática por {v['busca']}: pode demorar"
        return v

    @app.put("/v1/vigias", tags=["pedidos"])
    async def vigiar(corpo: VigiaIn, ident: Identidade = quem_pede) -> dict[str, Any]:
        """Vigia uma OAB, CPF, CNPJ ou nome. A busca entra em ``GET /v1/pedidos/a-capturar``
        quando vence, e cada processo achado ganha a etiqueta. Uma vigia por alvo: enviar de novo
        muda etiqueta e prazo; com ``desde``, busca outra vez desde aquela data. O cliente vigia
        na carteira dele: algumas valem na hora, e as demais esperam a aprovação da equipe."""
        if ident.escopo is not None:
            return await do_cliente(corpo, ident)
        por, valor, papel = vigias.ler_alvo(corpo.alvo)
        if corpo.etiqueta is None:
            raise HTTPException(422, "diga a etiqueta: é ela que marca os processos achados")
        etiqueta = conhecimento.normalizar_etiqueta(corpo.etiqueta)
        async with db.escrita() as conn:
            codigo = await vigias.definir(
                conn,
                por=por,
                valor=valor,
                papel=papel,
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
                f"nenhum coletor em uso busca por {v['busca']}: salve um com o campo buscas, "
                "ou a busca não acontece"
            )
        return v

    @app.delete("/v1/vigias/{codigo}", tags=["pedidos"])
    async def parar_de_vigiar(codigo: int, ident: Identidade = quem_pede) -> dict[str, Any]:
        """Para de buscar. Os processos achados e a etiqueta continuam."""
        async with db.escrita() as conn:
            alvo = await vigias.remover(conn, codigo, ident.escopo)
        if alvo is None:
            raise NaoEncontrado("vigia não encontrada")
        await auditar(servicos, ident, "parar_de_vigiar", f"vigia-{codigo}")
        return {"removida": codigo, "alvo": alvo}

    @app.post("/v1/vigias/{codigo}/decidir", tags=["pedidos"])
    async def decidir_vigia(
        codigo: int, corpo: DecisaoVigia, ident: Identidade = Depends(exigir())
    ) -> dict[str, Any]:
        """Só o curador. Aprovar tira o limite daquela vigia e a busca começa; recusar encerra, e
        o cliente lê o motivo."""
        async with db.escrita() as conn:
            r = await vigias.decidir(conn, codigo, corpo.acao == "aprovar", corpo.motivo)
        if r is None:
            raise NaoEncontrado("vigia de cliente não encontrada")
        await auditar(
            servicos, ident, f"{corpo.acao}_vigia", f"vigia-{codigo}", {"cliente": r["cliente"]}
        )
        return r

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
        if v["estado"] != vigias.ATIVA:  # decidida ou parada enquanto a busca rodava
            return {"achados": 0, "novos": [], "recusados": [], "suspensa": v["estado"]}
        nomes = list(dict.fromkeys(normalizar_entidade(n) for n in corpo.numeros))
        bons = [n for n in nomes if CNJ_FORMATADO.fullmatch(n) and not problema_cnj(n)]
        coletor = corpo.coletor.split("#")[0].split("@")[0]
        async with db.leitura() as conn:
            novos = await vigias.sem_a_etiqueta(conn, v["etiqueta"], bons)
        if v["teto"] is not None and v["trazidos"] + len(novos) > v["teto"]:
            motivo = (
                f"trouxe {v['trazidos'] + len(novos)} processos novos, acima dos {v['teto']} "
                "sem aprovação"
            )
            async with db.escrita() as conn:
                await vigias.suspender(conn, codigo, motivo)
            await auditar(servicos, ident, "suspender_vigia", f"vigia-{codigo}")
            return {"achados": 0, "novos": [], "recusados": [], "suspensa": motivo}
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
