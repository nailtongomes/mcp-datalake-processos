"""Rotas do classificador externo (D-152): o que ele pode ler e o que faz a ficha com a resposta.

O motor de IA roda fora. O ciclo é: ``GET /v1/classificacoes/pendentes`` diz em que processos uma
leitura ajuda e o que está em aberto; a IA lê os textos; ``POST /v1/classificacoes`` ensaia e, com
``aplicar``, grava.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, true

from .. import agentes_ia, classificacao, conhecimento, faltas, pacote
from ..analises import Filtro
from ..chaves import normalizar_entidade, numero_errado
from ..consolidacao import Registro, consolidar
from ..ingestao import Entrada
from ..pipeline import validar
from ..schema import entidades, limpos
from ..schema import guardados as na_auxiliar
from ..servicos import Servicos
from .auth import Identidade, exigir

TIPO = "classificacao"
Certeza = Literal["alta", "media", "baixa"]
Quantia = Annotated[float | None, Field(ge=0, le=1e13)]


class _Lido(BaseModel):
    model_config = ConfigDict(extra="forbid")
    valor: Any
    trecho: str | None = Field(
        default=None,
        max_length=4000,
        description="a frase, copiada como está (... entre pedaços)",
    )
    confianca: Certeza | None = None
    motivo: str | None = Field(default=None, max_length=1000)
    documento: str | None = Field(default=None, max_length=120)


class CampoLido(_Lido):
    campo: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$", description="orgao_julgador, classe...")


class IndicadorLido(_Lido):
    indicador: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$", description="desfecho, liminar...")
    data: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}")


class Leitura(BaseModel):
    """O que a IA leu num processo. Tudo é opcional: mande só o que o texto sustenta."""

    model_config = ConfigDict(extra="forbid")
    numero: str = Field(max_length=60, description="CNJ")
    produto: str | None = Field(default=None, max_length=200)
    fonte_produto: str | None = Field(default=None, max_length=100)
    valor_causa_referencia: Quantia = None
    valor_condenacao_sentenca: Quantia = None
    valor_peticao_execucao: Quantia = None
    valor_pedido_restituicao: Quantia = None
    trecho_fonte: str | None = Field(default=None, max_length=4000)
    confianca: Certeza | None = None
    motivo_flag: str | None = Field(default=None, max_length=1000)
    campos: list[CampoLido] = Field(default_factory=list, max_length=60)
    indicadores: list[IndicadorLido] = Field(default_factory=list, max_length=60)
    sem_achados: bool | None = Field(
        default=None, description="true: leu e não havia o que dizer; sai da fila"
    )

    def dados(self) -> dict[str, Any]:
        d = self.model_dump(exclude_none=True, exclude={"numero"})
        return {k: v for k, v in d.items() if v != []}


class LeiturasIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    itens: list[Leitura] = Field(min_length=1, max_length=200)
    fonte: str = Field(
        default="classificador",
        pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$",
        description="nome do classificador; aparece na ficha",
    )
    modelo: str | None = Field(default=None, max_length=100)
    aplicar: bool = Field(default=False, description="false só ensaia: nada é gravado")
    substituir: bool = Field(
        default=False, description="troca a leitura anterior desta fonte em vez de somar a ela"
    )


def _somar(antes: dict[str, Any], agora: dict[str, Any]) -> dict[str, Any]:
    """Uma leitura nova completa a anterior: o que ela não fala continua valendo."""
    saida = {**antes, **agora}
    for lista, nome in (("campos", "campo"), ("indicadores", "indicador")):
        novos = {i[nome] for i in agora.get(lista, [])}
        if juntos := [
            *(i for i in antes.get(lista, []) if i[nome] not in novos),
            *agora.get(lista, []),
        ]:
            saida[lista] = juntos
    return saida


def registrar(
    app: FastAPI, servicos: Servicos, auditar: Callable[..., Awaitable[None]]
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Devolve ``pendentes``, que a próxima tarefa também usa."""
    db = servicos.db
    ia = Depends(exigir("ia"))

    @app.post("/v1/classificacoes", tags=["qualidade"])
    async def classificar_leituras(corpo: LeiturasIn, ident: Identidade = ia) -> dict[str, Any]:
        """Entrega à ficha o que uma IA de fora leu no processo. Sem ``aplicar``, só ensaia.

        Cada valor volta com a ``situacao``: ``completou`` (o campo estava vazio), ``desempatou``
        (as fontes discordavam), ``corrigiu`` (a regra leu errado um texto), ``confirma``,
        ``sugestao`` (o curador decide; ``por_que`` diz o motivo), ``decidida`` (o curador já
        decidiu) ou ``ignorada`` (campo ou valor que a ficha não aceita). ``confere`` diz se o
        trecho foi achado nos textos da base. Para desempatar ou corrigir sozinha, a IA precisa
        de confiança alta e trecho que confere. Dado de tribunal nunca é trocado."""
        bib = servicos.biblioteca
        saida: list[dict[str, Any]] = []
        lote: list[tuple[Entrada, dict[str, Any]]] = []
        vistos: set[str] = set()
        agora = time.time()
        for item in corpo.itens:
            nome = normalizar_entidade(item.numero)
            chave = f"{corpo.fonte}:{nome}:{TIPO}"
            motivo = (
                "número CNJ inválido"
                if numero_errado(nome)
                else "número repetido no lote"
                if nome in vistos
                else None
            )
            vistos.add(nome)
            dados = item.dados()
            if motivo is None and not dados:
                motivo = "nada informado"
            if motivo is not None:
                saida.append({"numero": item.numero, "status": "recusado", "motivo": motivo})
                continue
            async with db.leitura() as conn:
                registros = await conhecimento.registros_atuais(conn, nome)
                decisoes = await conhecimento.resolucoes_de(conn, nome)
            anterior = next((r for r in registros if r.chave == chave), None)
            if anterior is not None and not corpo.substituir:
                dados = _somar(anterior.dados, dados)
            if corpo.modelo:
                dados["modelo"] = corpo.modelo
            r = validar(
                bib.schemas,
                TIPO,
                {"status": "ok", "script": "", "versao": 0, "sha": None, "dados": dados},
                nome,
            )
            if r.motivo is not None:
                saida.append({"numero": nome, "status": "recusado", "motivo": str(r.erro)})
                continue
            novo = Registro(chave, corpo.fonte, TIPO, dados, agora, externo=True)
            outros = [x for x in registros if x.chave != chave]
            consolidado = consolidar([*outros, novo], bib, decisoes)
            pareceres = [
                {k: v for k, v in p.items() if k != "fonte"}
                for p in consolidado.get("classificacao", [])
                if p["fonte"] == corpo.fonte
            ]
            saida.append(
                {
                    "numero": nome,
                    "status": "ok",
                    "na_base": bool(outros),
                    "leitura": pareceres,
                    "anotacoes": sorted(
                        c
                        for c, notas in consolidado["anotacoes"].items()
                        if any(n["fonte"] == corpo.fonte for n in notas)
                    ),
                }
            )
            lote.append((Entrada(chave, dados, origem="classificador"), dados))
        if corpo.aplicar and lote:
            if ident.agente:
                async with db.escrita() as conn:
                    await agentes_ia.gastar(conn, ident.agente, "leituras", len(lote))
            gravados = await servicos.pipeline.publicar_classificados(lote, corpo.fonte)
            falhas = {g["chave"]: g["erro"] for g in gravados if g["status"] == "recusado"}
            for i in saida:
                if erro := falhas.get(f"{corpo.fonte}:{i['numero']}:{TIPO}"):
                    i.update(status="recusado", motivo=erro)
        contagem = Counter(p["situacao"] for i in saida for p in i.get("leitura", []))
        if corpo.aplicar:
            await auditar(
                servicos,
                ident,
                "classificar",
                corpo.fonte,
                {"processos": len(lote), "contagem": dict(contagem)},
            )
        return {
            "gravado": corpo.aplicar and bool(lote),
            "contagem": dict(contagem),
            "itens": saida,
        }

    @app.get("/v1/classificacoes/pendentes", tags=["qualidade"])
    async def rota_pendentes(
        por: Literal["conflito", "falta", "nunca_lido", "sugestao"] | None = Query(
            None,
            description="conflito entre fontes, campo vazio, processo que nenhuma IA leu, ou "
            "sugestão de IA que espera o curador",
        ),
        etiqueta: str | None = Query(None, max_length=80),
        depois_de: str = Query("", max_length=200, description="o ``proximo`` da resposta"),
        limite: int = Query(10, ge=1, le=50),
        trechos: bool = Query(
            False, description="o pacote pronto: cada pergunta com os trechos e os valores aceitos"
        ),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Em que processos a leitura de uma IA ajuda, com o que está em aberto e onde ler.

        Só entram processos com texto na base. Um processo lido só volta quando chega captura
        nova. Sugestão em aberto se decide em ``/v1/entidades/{cnj}/resolucoes`` com o
        ``campo`` e o ``valor`` escolhido (o da IA ou o ``atual``). ``aceitos`` traz os campos e
        os valores de indicador que a ficha entende.

        Com ``trechos``, cada processo traz ``perguntas``: o que está em aberto, os valores aceitos
        e os pedaços do texto que falam disso, copiados como estão. O que nenhum texto menciona vai
        em ``sem_trecho``; ``ler`` continua ali para quem quiser o texto inteiro."""
        return await pendentes(por, etiqueta, depois_de, limite, trechos)

    async def pendentes(
        por: str | None,
        etiqueta: str | None,
        depois_de: str,
        limite: int,
        trechos: bool,
        exceto: Sequence[str] = (),
    ) -> dict[str, Any]:
        bib = servicos.biblioteca
        e, x = entidades.c, limpos.c
        res = e.resumo

        def conta(lista: str) -> Any:
            return func.coalesce(func.json_extract(res, f"$.contagens.{lista}"), 0)

        lida = (
            select(func.max(x.publicado_em))
            .where(x.entidade == e.entidade, x.tipo == TIPO)
            .scalar_subquery()
        )
        captura = (
            select(func.max(x.publicado_em))
            .where(x.entidade == e.entidade, x.tipo != TIPO)
            .scalar_subquery()
        )
        campos = [f.codigo for f in faltas.FALTAS.values() if f.onde == "campo"]
        vazio = or_(*(faltas.condicao(c) for c in campos))
        em_conflito = e.conflitos > 0
        nunca = lida.is_(None)
        aberta = func.json_array_length(res, "$.sugestoes") > 0
        escolha = {"conflito": em_conflito, "falta": vazio, "nunca_lido": nunca, "sugestao": aberta}
        q = (
            select(e.entidade, e.consolidado, lida.label("lida"))
            .where(
                e.entidade > depois_de,
                e.entidade.not_in(select(na_auxiliar.c.entidade)),  # parado: ninguém espera por ele
                conta("publicacoes") + conta("movimentos") + conta("arquivos") > 0,
                true() if por == "sugestao" else or_(nunca, captura > lida),
                escolha[por] if por else or_(em_conflito, vazio, nunca),
                e.entidade.not_in(exceto) if exceto else true(),
            )
            .order_by(e.entidade)
            .limit(limite + 1)
        )
        async with db.leitura() as conn:
            linhas = (await conn.execute(Filtro(etiqueta=etiqueta).aplicar(q))).all()
            guardados = (
                {r.entidade: await conhecimento.registros_atuais(conn, r.entidade) for r in linhas}
                if trechos
                else {}
            )
        itens: list[dict[str, Any]] = []
        for r in linhas[:limite]:
            c = r.consolidado
            base = f"/v1/entidades/{quote(r.entidade, safe='')}"
            listas = c["listas"]
            vazios = [n for n in campos if n not in c["campos"]]
            sugestoes = [p for p in c.get("classificacao", []) if p["situacao"] == "sugestao"]
            ler = {
                **(
                    {"publicacoes": f"{base}/andamentos?lista=publicacoes"}
                    if listas.get("publicacoes")
                    else {}
                ),
                **({"andamentos": f"{base}/andamentos"} if listas.get("movimentos") else {}),
                "arquivos": [
                    f"{base}/arquivos/{quote(a['id'], safe=':')}/texto"
                    for a in listas.get("arquivos", [])
                    if a.get("tem_texto")
                ],
            }
            if trechos:
                pronto = await asyncio.to_thread(
                    pacote.montar, c, guardados[r.entidade], bib, vazios
                )
                extra = {"sugestoes": sugestoes} if sugestoes else {}
                itens.append({"numero": r.entidade, **pronto, **extra, "ler": ler})
                continue
            itens.append(
                {
                    "numero": r.entidade,
                    "conflitos": [
                        {
                            "campo": k["campo"],
                            "mostrado": k["escolhido"],
                            "valores": [
                                {"valor": v["valor"], "fontes": v["fontes"]} for v in k["valores"]
                            ],
                        }
                        for k in c["conflitos"]
                    ],
                    "sugestoes": sugestoes,
                    "faltam": vazios,
                    # Achado em texto corrido: é onde a regra mais erra.
                    "indicadores_a_conferir": [
                        {"indicador": n, **{k: i.get(k) for k in ("valor", "data", "evidencia")}}
                        for n, i in c["indicadores"].items()
                        if i.get("inferido") and i.get("origem") != "ia"
                    ],
                    "ler": ler,
                    "lido_em": r.lida,
                }
            )
        proximo = itens[-1]["numero"] if len(linhas) > limite else None
        if trechos:
            return {"itens": itens, "proximo": proximo}
        return {
            "itens": itens,
            "proximo": proximo,
            "aceitos": {
                "campos": sorted(classificacao.campos_aceitos(bib)),
                "indicadores": classificacao.valores_de_indicador(bib),
            },
        }

    return pendentes
