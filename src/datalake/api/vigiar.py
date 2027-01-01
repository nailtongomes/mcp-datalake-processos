"""Rotas da vigia de OAB, CPF, CNPJ e nome (D-136), da equipe e do cliente (D-144)."""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .. import coletores, conhecimento, pausas, vigias
from ..chaves import CNJ_FORMATADO, FONTE_DESCOBERTA, normalizar_entidade, problema_cnj
from ..erros import Conflito, NaoEncontrado
from ..ingestao import Entrada, ingerir
from ..servicos import Servicos
from .auth import Identidade, exigir
from .compartilhar import rotulo_da_carteira

Entrega = Literal["chegada", "andamentos", "inicial"]
ENTREGA = (
    "o que o cliente recebe de cada processo que chegar. chegada: o número e de onde veio; "
    "andamentos: também a capa e os andamentos; inicial: também a petição inicial"
)
ONDE = (
    "onde pesquisar: coletores (apicnj, djen) ou lugares que se consultam à mão, como "
    "certidao_tjrn. Vazio: todo coletor que sabe"
)
Fontes = Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=vigias.MAX_FONTES)]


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
    entrega: Entrega | None = Field(default=None, description=ENTREGA)
    fontes: Fontes | None = Field(default=None, description=ONDE + ". Só da equipe")
    ate: date | None = Field(
        default=None, description="último dia de busca; vazio: sem fim. Depois dele a vigia para"
    )
    empresa: str | None = Field(
        default=None,
        max_length=130,
        description="razão social do CNPJ: onde só se busca por nome, como no DJEN, vale ela",
    )


class MudancaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pausar: bool | None = Field(
        default=None,
        description="false: volta a buscar, também a que terminou ou a do cliente sem acesso",
    )
    entrega: Entrega | None = Field(default=None, description=ENTREGA)
    fontes: Fontes | None = Field(default=None, description=ONDE)
    dias: int | None = Field(default=None, ge=1, le=90)
    ate: date | None = Field(
        default=None, description="último dia de busca; null: sem fim. Depois dele a vigia para"
    )
    empresa: str | None = Field(
        default=None,
        max_length=130,
        description="razão social do CNPJ: onde só se busca por nome, como no DJEN, vale ela",
    )


def _fim(corpo: VigiaIn | MudancaIn, por: str) -> dict[str, Any]:
    """``ate`` e ``empresa``, só se vieram: nulo tira, e calar deixa como estava."""
    vigias.conferir_fim(corpo.ate)
    valores = {
        "ate": corpo.ate.isoformat() if corpo.ate else None,
        "empresa": vigias.ler_empresa(corpo.empresa, por),
    }
    return {k: v for k, v in valores.items() if k in corpo.model_fields_set}


class AchadosIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    coletor: str = Field(
        pattern=rf"^{coletores.DECLARADO.pattern}$",
        description="onde se pesquisou: o coletor (nome ou nome#digital) ou o lugar",
    )
    numeros: list[Annotated[str, Field(max_length=60)]] = Field(
        default_factory=list,
        max_length=5_000,
        description="CNJs achados; vazio: a busca rodou e não achou nada",
    )
    erro: str | None = Field(
        default=None, max_length=1000, description="a busca não deu certo: continua por fazer"
    )


class DecisaoVigia(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acao: Literal["aprovar", "recusar"]
    motivo: str | None = Field(default=None, max_length=200, description="o cliente lê")


def registrar(app: FastAPI, servicos: Servicos, auditar: Callable[..., Awaitable[None]]) -> None:
    db = servicos.db
    quem_pede = Depends(exigir("ia", "leitor"))

    def fixos() -> set[str]:
        return servicos.webhooks.fixos()

    @app.get("/v1/vigias", tags=["pedidos"])
    async def listar_vigias(ident: Identidade = quem_pede) -> dict[str, Any]:
        """Quem está sendo vigiado, a última busca e o que está atrasado. O cliente vê as dele,
        com o ``estado``: ativa, em_analise (espera a aprovação da equipe), recusada, encerrada
        (passou de ``ate``) ou, para a equipe, sem_acesso: o cliente perdeu o último acesso, e a
        busca volta sozinha se ele ganhar outro."""
        async with db.leitura() as conn:
            return {"itens": await vigias.listar(conn, cliente=ident.escopo, fixos=fixos())}

    async def do_cliente(corpo: VigiaIn, ident: Identidade) -> dict[str, Any]:
        """Só na carteira dele, com limite; o que passar espera o curador (D-144)."""
        if not ident.solicitar:
            raise HTTPException(403, "este token não pede captura nem vigia")
        assert ident.escopo is not None
        if corpo.fontes:
            raise HTTPException(403, "onde pesquisar é escolha da equipe")
        por, valor, papel = vigias.ler_alvo(corpo.alvo)
        fim = _fim(corpo, por)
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
                    entrega=corpo.entrega,
                    fim=fim,
                )
            except vigias.LimiteAtingido as exc:
                raise HTTPException(429, str(exc)) from exc
        async with db.leitura() as conn:
            minhas = await vigias.listar(conn, cliente=ident.escopo, fixos=fixos())
        [v] = [i for i in minhas if i["id"] == codigo]
        await auditar(servicos, ident, "vigiar", f"vigia-{codigo}", {"estado": v["estado"]})
        if v["estado"] == vigias.EM_ANALISE:
            v["aviso"] = f"espera a aprovação da equipe: {v['motivo']}"
        elif not v["busca_automatica"]:
            v["aviso"] = f"a equipe ainda não tem busca automática por {v['busca']}: pode demorar"
            if v["por"] == "cnpj" and not v["empresa"]:
                v["aviso"] += ". Mande também a razão social em empresa: pelo nome já há busca"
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
        fim = _fim(corpo, por)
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
                entrega=corpo.entrega,
                fontes=vigias.ler_fontes(corpo.fontes),
                fim=fim,
            )
        async with db.leitura() as conn:
            [v] = [i for i in await vigias.listar(conn, fixos=fixos()) if i["id"] == codigo]
        await auditar(servicos, ident, "vigiar", f"vigia-{codigo}", {"por": por, "dias": v["dias"]})
        if not v["coletores"] and not v["a_mao"]:
            v["aviso"] = (
                f"nenhum coletor em uso busca por {v['busca']}: salve um com o campo buscas, "
                "ou a busca não acontece"
            )
            if por == "cnpj":
                v["aviso"] += ". Ou mande a razão social em empresa, e a busca vai pelo nome"
                if nome := v.get("empresa_sugerida"):
                    v["aviso"] += f". Nas fichas, este CNPJ é {nome}"
        return v

    @app.patch("/v1/vigias/{codigo}", tags=["pedidos"])
    async def mudar_vigia(
        codigo: int, corpo: MudancaIn, ident: Identidade = Depends(exigir("ia"))
    ) -> dict[str, Any]:
        """Da equipe: pausa, volta, ou muda o que entregar, onde pesquisar e de quanto em quanto
        tempo, em qualquer vigia. Vale para o que chegar daqui em diante."""
        async with db.escrita() as conn:
            atual = await vigias.obter(conn, codigo)
            if atual is None:
                raise NaoEncontrado("vigia não encontrada")
            mudou = await vigias.mudar(
                conn,
                codigo,
                pausar=corpo.pausar,
                entrega=corpo.entrega,
                fontes=vigias.ler_fontes(corpo.fontes),
                dias=corpo.dias,
                fim=_fim(corpo, atual["por"]),
                fixos=fixos(),
            )
        async with db.leitura() as conn:
            achada = [i for i in await vigias.listar(conn, fixos=fixos()) if i["id"] == codigo]
        if not achada:
            raise NaoEncontrado("vigia não encontrada")
        if not mudou:
            raise Conflito(f"esta vigia está {achada[0]['estado']}: não dá para pausar nem voltar")
        dito = corpo.model_dump(mode="json", exclude_unset=True)
        await auditar(servicos, ident, "mudar_vigia", f"vigia-{codigo}", dito)
        return achada[0]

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
        """O que a busca achou, em que lugar. Processo novo ganha a ficha mínima; todos ganham a
        etiqueta da vigia, e o que ela promete de cada um vira pedido de captura. As outras vigias
        do mesmo alvo recebem também, cada uma na sua etiqueta (D-358). Mande também quando não
        achar nada: é o que diz que a busca foi feita. Não deu certo? ``erro``."""
        coletor = corpo.coletor.split("#")[0].split("@")[0]
        async with db.leitura() as conn:
            v = await vigias.obter(conn, codigo)
            if v is None:
                raise NaoEncontrado("vigia não encontrada")
            turma = await vigias.da_mesma_busca(conn, v, coletor, fixos())
            procurado = await vigias.pesquisado(conn, v, coletor)
        nada: dict[str, Any] = {"achados": 0, "novos": [], "recusados": []}
        suspensa: str | None = None
        if codigo not in {w["id"] for w in turma}:  # decidida ou parada enquanto a busca rodava
            suspensa = v["estado"] if v["estado"] != vigias.ATIVA else "parou de buscar"
        if not turma:
            return nada | {"suspensa": suspensa}
        nomes = list(dict.fromkeys(normalizar_entidade(n) for n in corpo.numeros))
        bons = [n for n in nomes if CNJ_FORMATADO.fullmatch(n) and not problema_cnj(n)]
        if corpo.erro is not None:
            async with db.escrita() as conn:
                for w in turma:
                    await vigias.registrar_busca(conn, w["id"], coletor, erro=corpo.erro)
                if pausas.token_vencido(corpo.erro):
                    nome = pausas.COLETOR + coletor
                    await pausas.pausar(conn, nome, pausas.LOGIN_VENCIDO, corpo.erro, ident.quem)
            return nada | {"erro": corpo.erro[:200]}
        recebem: list[tuple[dict[str, Any], list[str]]] = []
        for w in turma:
            async with db.leitura() as conn:
                novos = await vigias.sem_a_etiqueta(conn, w["etiqueta"], bons)
            if w["teto"] is None or w["trazidos"] + len(novos) <= w["teto"]:
                recebem.append((w, novos))
                continue
            motivo = (
                f"trouxe {w['trazidos'] + len(novos)} processos novos, acima dos {w['teto']} "
                "sem aprovação"
            )
            async with db.escrita() as conn:
                await vigias.suspender(conn, w["id"], motivo)
            await auditar(servicos, ident, "suspender_vigia", f"vigia-{w['id']}")
            if w["id"] == codigo:
                suspensa = motivo
        if bons and recebem:
            await ingerir(
                db,
                [
                    Entrada(
                        chave=f"{FONTE_DESCOBERTA}:{n}:descoberta",
                        conteudo={"numero": n, "busca": procurado, "fonte": coletor},
                        origem="vigia",
                        formato="json",
                        etiquetas=sorted({w["etiqueta"] for w, _ in recebem}),
                    )
                    for n in bons
                ],
                ident.impressao,
                servicos.biblioteca,
            )
            servicos.pipeline.acordar.set()
        pedidas = 0
        async with db.escrita() as conn:
            for w, novos in recebem:
                await vigias.registrar_busca(conn, w["id"], coletor, len(bons), len(novos))
                with contextlib.suppress(Conflito):  # todos retirados a pedido
                    pedidas += await vigias.pedir_capturas(conn, servicos.biblioteca, w, novos)
        if pedidas:
            servicos.sinal_pedidos.avisar()
        if suspensa:
            return nada | {"suspensa": suspensa}
        return {
            "achados": len(bons),
            "novos": next(novos for w, novos in recebem if w["id"] == codigo),
            "tambem": [w["id"] for w, _ in recebem if w["id"] != codigo],
            "capturas_pedidas": pedidas,
            "recusados": [n[:40] for n in nomes if n not in set(bons)][:100],
        }
