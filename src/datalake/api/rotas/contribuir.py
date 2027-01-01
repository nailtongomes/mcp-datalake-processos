"""O software de um cliente manda o que obteve e recebe a ficha na hora (D-232, D-233)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import delete, exists, select
from sqlalchemy.exc import DBAPIError

from ... import conhecimento, consultas, djen, ensaio, envios, estados, faltas, leitura, padrao
from ...chaves import FONTE_DESCOBERTA, FONTE_USUARIO, documento_forte, normalizar_entidade
from ...config import DIA
from ...ingestao import CONTRIBUICAO, Entrada, Preparado, ingerir
from ...pipeline import Resultado, diz_segredo
from ...schema import brutos, entidades
from ...schema import envios as tabela_envios
from ...simples import ficha_simples
from ..auth import Identidade, PorMinuto, ate_virar, exigir
from ..compartilhar import cnj_invalido, rotulos_do_acesso
from ..entradas import TEXTO_CURTO
from ..obter import TETO
from .apoio import Contexto
from .envios import DesfazerIn

log = logging.getLogger(__name__)

MAX_ITENS = 30
MAX_SEPARADOS = 100  # uma página do DJEN traz até 100 publicações
NA_FICHA, GUARDADA, LENDO, RECUSADA = "na_ficha", "guardada", "lendo", "recusada"
# Nomes que decidem a ficha ou que só o serviço dá: um software não fala por eles.
DESFAZ_ATE_DIAS = 7  # código vazado não apaga o que o software mandou o ano todo
AVISO_SEGREDO = (
    "segredo de justiça: a ficha traz só o que veio nesta chamada, e o processo não entra na "
    "carteira"
)
RESERVADAS = frozenset({"curador", FONTE_DESCOBERTA, FONTE_USUARIO})


def _sem_documento(usuario: str) -> str:
    if documento_forte(usuario):
        raise ValueError("mande o código interno do usuário, e não o CPF ou CNPJ")
    return usuario


class ItemIn(BaseModel):
    """Uma página, publicação ou resposta de API, como foi obtida."""

    model_config = ConfigDict(extra="forbid")
    numero: str = Field(max_length=60, description="CNJ do processo, com ou sem pontuação")
    fonte: str = Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$",
        description="sistema de origem: tjrn-pje-1g, tjsc-eproc-1g, djen",
    )
    conteudo: str | dict[str, Any] | list[Any] = Field(
        description="HTML, texto ou JSON (texto ou objeto), sem recortar. Dado já estruturado "
        'vai no formato padrão: {"formato": "padrao/1", "numero": ..., "classe": ...} (receita '
        "formato-padrao)"
    )
    anexo_do_usuario: bool = Field(
        default=False,
        description="true: arquivo que uma pessoa anexou, e não o que o seu sistema baixou da "
        "fonte. Só preenche o que falta na ficha",
    )
    tipo: str | None = Field(
        default=None,
        max_length=80,
        description=f"vazio: tenta {', '.join(ensaio.PAGINAS)}. Diga em peticao-inicial",
    )
    formato: Literal["html", "json", "texto"] | None = Field(default=None, description="vazio: vê")
    motor: str | None = Field(default=None, pattern=TEXTO_CURTO, description="pje, eproc, djen")
    url: str | None = Field(default=None, max_length=2000, description="de onde veio")
    capturado_em: datetime | None = Field(
        default=None, description="quando a fonte foi lida; vazio: agora"
    )


Usuario = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$",
        description="código interno de quem usa o seu software: sem nome, CPF ou e-mail",
    ),
    AfterValidator(_sem_documento),
]


class ContribuicaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    usuario: Usuario
    itens: list[ItemIn] = Field(min_length=1, max_length=MAX_ITENS)
    etiqueta: str | None = Field(
        default=None, max_length=80, description="só se o seu acesso tiver mais de uma"
    )


class Cota:
    """Itens por minuto de cada usuário e do software inteiro, e megabytes por dia, que é o que
    enche o disco. Um não gasta a vez do outro."""

    def __init__(self, por_usuario: int, por_software: int, mb_por_dia: int) -> None:
        self.por_usuario, self.por_software = por_usuario, por_software
        self.mb_por_dia = mb_por_dia
        self._usos = PorMinuto()
        self._dia = 0
        self._bytes: Counter[str] = Counter()

    def gastar(self, software: str, usuario: str | None, n: int, tamanho: int) -> None:
        if (dia := int(time.time() // DIA)) != self._dia:
            self._dia = dia
            self._bytes.clear()
        if self.mb_por_dia and self._bytes[software] + tamanho > self.mb_por_dia * 1_000_000:
            raise HTTPException(
                429,
                f"mais de {self.mb_por_dia} MB por dia deste software: nada desta chamada foi "
                "gravado; volta a aceitar à meia-noite UTC",
                headers={"Retry-After": str(DIA - int(time.time() % DIA) + 1)},
            )
        # Sem usuário, é a rotina do próprio software: vale só o limite dele.
        limites = [((software, ""), self.por_software, "deste software")]
        if usuario is not None:
            limites.insert(0, ((software, usuario), self.por_usuario, "deste usuário"))
        for chave, teto, de_quem in limites:
            if teto and n > teto:
                raise HTTPException(
                    422, f"o limite é de {teto} itens por minuto {de_quem}: divida a chamada"
                )
            if teto and self._usos.n(chave) + n > teto:
                raise HTTPException(
                    429,
                    f"mais de {teto} itens por minuto {de_quem}: nada desta chamada foi gravado; "
                    "repita no próximo minuto",
                    headers=ate_virar(),
                )
        for chave, _, _ in limites:
            self._usos.somar(chave, n)
        self._bytes[software] += tamanho


def so_dele(ident: Identidade) -> str | None:
    """O curador vê e desfaz qualquer contribuição; o software, só as próprias."""
    if ident.papel == "curador":
        return None
    if not ident.contribui:
        raise HTTPException(403, "este acesso só lê: peça a permissão de contribuir")
    return ident.impressao


def _da_contribuicao(codigo: str) -> str:
    if not codigo.startswith(CONTRIBUICAO):
        raise HTTPException(404, f"não há contribuição {codigo} deste acesso")
    return codigo


@dataclass
class Recebido:
    """O que uma chamada trouxe: o destino de cada item e, por processo, o que foi lido."""

    envio: str | None
    itens: list[dict[str, Any]]
    # processo -> (posição em ``itens``, captura preparada, resultado do parser)
    por_processo: dict[str, list[tuple[int, Preparado, Resultado]]]


class Recepcao:
    """Ler, gravar e mostrar o que um software manda: o mesmo caminho para a página de um processo
    (D-232) e para as publicações do dia (D-308)."""

    def __init__(self, c: Contexto) -> None:
        settings = c.settings
        self.servicos, self.settings, self.db = c.servicos, settings, c.servicos.db
        # A leitura divide os processos com quem publica as capturas: um fica sempre livre.
        self.vagas = asyncio.Semaphore(max(1, settings.executor_processos - 1))
        self.cota = Cota(
            settings.contribuicao_por_usuario,
            settings.contribuicao_por_software,
            settings.contribuicao_mb_por_dia,
        )

    async def ler(self, item: ItemIn, envio: str | None) -> tuple[Preparado, Resultado]:
        """A página lida, sem gravar. ``ValueError``: não serve como captura, com o motivo."""
        numero, fonte = normalizar_entidade(item.numero), item.fonte.lower()
        if motivo := cnj_invalido(numero):
            raise ValueError(motivo)
        if fonte in RESERVADAS:
            raise ValueError(f"fonte {fonte!r} é reservada: diga o sistema de onde a página veio")
        bib = self.servicos.biblioteca
        if item.tipo and item.tipo not in {s.tipo for s in bib.scripts.values()}:
            raise ValueError(f"tipo {item.tipo!r} não existe: omita, ou use peticao-inicial")
        padrao.conferir(item.conteudo)
        origem = item.url
        if item.anexo_do_usuario:
            origem = f"anexo de usuário, que diz ser de {fonte}"
            fonte = FONTE_USUARIO
        entrada = Entrada(
            chave=fonte,
            conteudo=item.conteudo,
            origem=origem,
            motor=item.motor,
            formato=item.formato,
            capturado_em=item.capturado_em,
            envio=envio,
        )
        async with self.vagas:
            return await ensaio.ler_pagina(
                bib, self.servicos.executor, self.settings, entrada, numero, item.tipo
            )

    async def gravar(
        self, lidos: list[tuple[Preparado, Resultado]], ident: Identidade, rotulos: list[str]
    ) -> list[int]:
        """Um processo por vez: o que derrubar um não tira os outros."""
        try:
            return await self.servicos.pipeline.contribuir(lidos, ident.impressao, rotulos)
        except DBAPIError:
            raise
        except Exception:
            # Nada se perde: entra como captura comum, e a esteira tenta de novo e diz por quê.
            log.exception("contribuição guardada para a esteira")
            for p, _ in lidos:
                p.entrada.etiquetas = list(rotulos)
            r = await ingerir(self.db, [p.entrada for p, _ in lidos], ident.impressao)
            self.servicos.pipeline.acordar.set()
            return [x["id"] for x in r]

    async def nota(
        self, nome: str, lidos: list[tuple[Preparado, Resultado]], ident: Identidade
    ) -> tuple[bool, bool, dict[str, Any]]:
        """(em segredo, na carteira, o que a base sabe). Em segredo a nota vem vazia (D-233)."""
        async with self.db.leitura() as conn:
            segredo = any(diz_segredo(r) for _, r in lidos)
            segredo = segredo or await conhecimento.em_segredo(conn, nome)
            assert ident.escopo is not None
            carteira = await conhecimento.visivel(conn, nome, ident.escopo)
            nota: dict[str, Any] = {}
            if carteira and not segredo:
                nota = await consultas.nota_entidade(
                    conn, nome, cliente=ident.escopo, bib=self.servicos.biblioteca
                )
                if nota.get("consolidado"):
                    nota["confianca"] = await leitura.confianca_da_nota(conn, nota, ident.escopo)
                    nota["falta"] = faltas.da_ficha(nota)
        return segredo, carteira, nota

    async def ficha(
        self, nome: str, lidos: list[tuple[Preparado, Resultado]], ident: Identidade
    ) -> dict[str, Any]:
        """O que a base sabe do processo ou, em segredo, só o que veio nesta chamada (D-233)."""
        segredo, carteira, nota = await self.nota(nome, lidos, ident)
        saida: dict[str, Any] = {
            "numero": nome,
            "em_segredo": segredo,
            "na_carteira": carteira,
            "ficha": ficha_simples(nota) if nota.get("consolidado") else None,
        }
        if segredo:
            saida["ficha"] = await asyncio.to_thread(
                ensaio.so_do_que_veio, self.servicos.biblioteca, nome, lidos_de(nome, lidos)
            )
            saida["aviso"] = AVISO_SEGREDO
        return saida

    async def receber(
        self,
        ident: Identidade,
        entram: list[tuple[int, ItemIn]],
        *,
        usuario: str | None,
        etiqueta: str | None,
        tamanho: int,
        ensaiar: bool = False,
        antes: Callable[[list[str]], Awaitable[None]] | None = None,
    ) -> Recebido:
        """``entram``: a posição do item na chamada e o item. ``ensaiar``: lê e não grava nada,
        mas gasta a cota e conta na trava, porque também mostra ficha. ``antes`` roda com os
        processos aceitos, depois dos limites e antes de gravar."""
        db, servicos = self.db, self.servicos
        assert ident.escopo is not None
        async with db.leitura() as conn:
            rotulos = await rotulos_do_acesso(conn, ident.escopo, etiqueta, ident.etiqueta)
            # Mandar qualquer página de um número abriria a ficha dele: a dos outros conta (D-247).
            nomes = list({normalizar_entidade(i.numero) for _, i in entram})
            retirados = await conhecimento.retirados_de(conn, nomes)
            minhas = await conhecimento.visiveis(conn, nomes, ident.escopo)
            e = entidades.c
            novas = await conn.execute(
                select(e.entidade).where(
                    e.entidade.in_([n for n in nomes if n not in minhas]),
                    e.consolidado.is_not(None),
                )
            )
            da_base = list(novas.scalars())
        self.cota.gastar(str(ident.cliente), usuario, len(entram), tamanho)
        if await servicos.travas.leu(str(ident.cliente), da_base):
            raise HTTPException(403, servicos.travas.mensagem(ident.cliente))
        if antes is not None:
            await antes(nomes)
        envio = None
        if not ensaiar:
            async with db.escrita() as conn:
                envio = await envios.criar(
                    conn,
                    f"usuário {usuario}" if usuario else "publicações do software",
                    ident.impressao,
                    ident.rotulo,
                    CONTRIBUICAO,
                    rotulos,
                )
        leituras = await asyncio.gather(
            *(self.ler(i, envio) for _, i in entram), return_exceptions=True
        )
        itens: list[dict[str, Any]] = []
        por_processo: dict[str, list[tuple[int, Preparado, Resultado]]] = {}
        for n, ((item, entrou), lida) in enumerate(zip(entram, leituras, strict=True)):
            dito: dict[str, Any] = {"item": item, "numero": normalizar_entidade(entrou.numero)}
            itens.append(dito)
            if isinstance(lida, ValueError):
                dito |= {"situacao": RECUSADA, "motivo": "invalido", "dica": str(lida)}
            elif isinstance(lida, BaseException):
                raise lida
            elif dito["numero"] in retirados:
                dito |= {
                    "situacao": RECUSADA,
                    "motivo": "retirado",
                    "dica": "saiu da base a pedido",
                }
            else:
                p, r = lida
                por_processo.setdefault(p.chave.entidade, []).append((n, p, r))
                dito |= {"tipo": p.chave.tipo, "motivo": r.motivo, "dica": None}
                if r.script:
                    dito["parser"] = f"{r.script}@{r.script_versao}"
                if r.motivo:
                    dito["dica"] = ensaio.DICAS_DO_SOFTWARE.get(r.motivo) or r.erro
                if ensaiar:
                    dito["situacao"] = NA_FICHA if r.motivo is None else GUARDADA
        if ensaiar:
            return Recebido(None, itens, por_processo)
        assert envio is not None
        ids: dict[int, int] = {}
        for grupo in por_processo.values():
            feitos = await self.gravar([(p, r) for _, p, r in grupo], ident, rotulos)
            ids |= dict(zip((n for n, _, _ in grupo), feitos, strict=True))
        usada = await self._destino(itens, ids, envio)
        return Recebido(envio if usada else None, itens, por_processo)

    async def _destino(self, itens: list[dict[str, Any]], ids: dict[int, int], envio: str) -> bool:
        """Põe em cada item onde ele foi parar. Devolve se a contribuição guardou alguma coisa."""
        b = brutos.c
        async with self.db.escrita() as conn:
            q = await conn.execute(
                select(b.id, b.estado, b.erro).where(b.id.in_(set(ids.values())))
            )
            linhas = q.all()
            destino = {r.id: r.estado for r in linhas}
            motivos = {r.id: r.erro for r in linhas}
            usada = bool(await conn.scalar(select(exists().where(b.envio == envio))))
            if not usada:  # tudo já estava aqui, ou nada serviu: não há o que desfazer
                await conn.execute(delete(tabela_envios).where(tabela_envios.c.codigo == envio))
        for n, codigo in ids.items():
            estado = destino[codigo]
            itens[n]["situacao"] = (
                NA_FICHA
                if estado in estados.TRATADOS
                else LENDO
                if estado in (estados.RECEBIDO, estados.CLASSIFICANDO)
                else RECUSADA
                if estado == estados.DESCARTADO
                else GUARDADA
            )
            if estado == estados.DESCARTADO:
                itens[n]["dica"] = f"{motivos[codigo]}: capture de novo"
        return usada


def lidos_de(nome: str, lidos: list[tuple[Preparado, Resultado]]) -> list[ensaio.Lido]:
    """Só o que deu para ler, como o ensaio espera."""
    return [(p.entrada, p.chave.fonte, nome, r) for p, r in lidos if r.motivo is None]


def separados(itens: list[ItemIn]) -> list[tuple[int, ItemIn]]:
    """A página do DJEN com vários processos vira um item por processo (D-308). Só quando o número
    informado está nela: a que é de outro processo continua recusada pelo parser."""
    saida: list[tuple[int, ItemIn]] = []
    for n, item in enumerate(itens):
        partes = {} if item.tipo not in (None, "publicacao") else djen.separar(item.conteudo)
        if normalizar_entidade(item.numero) not in partes:
            saida.append((n, item))
            continue
        saida += [
            (n, item.model_copy(update={"numero": numero, "conteudo": conteudo}))
            for numero, conteudo in partes.items()
        ]
    if len(saida) > MAX_SEPARADOS:
        raise HTTPException(
            413, f"mais de {MAX_SEPARADOS} processos numa chamada: divida. Nada foi gravado"
        )
    return saida


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos, db = c.servicos, c.servicos.db
    recepcao = c.recepcao = Recepcao(c)
    leitor = Depends(exigir("leitor"))

    @app.post("/v1/contribuicoes", tags=["consumo"], response_model=None)
    async def contribuir(
        corpo: ContribuicaoIn, request: Request, ident: Identidade = leitor
    ) -> JSONResponse:
        """Mande o que o seu software obteve de um ou mais processos, até 30 itens, e receba a
        ficha de cada um na hora. O que chega é gravado e melhora a base; o que não deu para ler
        fica guardado e vira tarefa da equipe. O processo entra na sua carteira.

        Para as publicações do dia, use POST /v1/publicacoes: a resposta é menor e já classificada.
        A página do DJEN com vários processos é separada: um item da chamada dá uma linha por
        processo em ``itens``.

        Um item ruim não derruba os outros: veja ``situacao`` em ``itens``. Repetir a mesma chamada
        não duplica nada. Precisa da permissão de contribuir (D-232)."""
        if so_dele(ident) is None or ident.escopo is None:
            raise HTTPException(403, "contribuir é do acesso de um cliente; use /v1/brutos:lote")
        r = await recepcao.receber(
            ident,
            await asyncio.to_thread(separados, corpo.itens),
            usuario=corpo.usuario,
            etiqueta=corpo.etiqueta,
            tamanho=len(await request.body()),
        )
        processos, gasto = [], 0
        for nome, grupo in r.por_processo.items():
            pronto = await recepcao.ficha(nome, [(p, lido) for _, p, lido in grupo], ident)
            tamanho = len(json.dumps(pronto["ficha"], ensure_ascii=False, default=str))
            if gasto and gasto + tamanho > TETO:
                pronto["ficha"] = None
                pronto["aviso"] = "a ficha não coube nesta resposta: leia em GET /v1/entidades/" + (
                    f"{nome}?formato=simples"
                    if not pronto["em_segredo"]
                    else "; em segredo, repita a chamada só com este processo"
                )
            gasto += tamanho
            processos.append(pronto)
        return JSONResponse(
            {
                "contribuicao": r.envio,
                "contagem": dict(Counter(i["situacao"] for i in r.itens)),
                "processos": processos,
                "itens": r.itens,
            }
        )

    @app.get("/v1/contribuicoes", tags=["consumo"])
    async def listar_contribuicoes(
        limite: int = Query(30, ge=1, le=200), ident: Identidade = leitor
    ) -> dict[str, Any]:
        """As contribuições mais novas: de que usuário, quanto entrou na ficha e o que espera."""
        async with db.leitura() as conn:
            return {
                "contribuicoes": await envios.listar(
                    conn, so_dele(ident), limite, contribuicoes=True
                )
            }

    @app.get("/v1/contribuicoes/{codigo}", tags=["consumo"])
    async def ver_contribuicao(codigo: str, ident: Identidade = leitor) -> dict[str, Any]:
        """O destino de cada item: ``ficha``, ``pendente`` (com o motivo), ``lendo`` ou
        ``descartado``."""
        quem = so_dele(ident)
        async with db.leitura() as conn:
            return await envios.situacao(conn, _da_contribuicao(codigo), quem, 0, MAX_ITENS)

    @app.post("/v1/contribuicoes/{codigo}/desfazer", tags=["consumo"])
    async def desfazer_contribuicao(
        codigo: str, corpo: DesfazerIn, ident: Identidade = leitor
    ) -> dict[str, Any]:
        """Tira da base o que aquela chamada trouxe e refaz as fichas com o resto. Sem ``aplicar``,
        só diz o que sairia. Não tem volta: para ter de novo, mande de novo. Passados 7 dias, só o
        curador desfaz (D-252)."""
        r = await envios.desfazer(
            db,
            servicos.biblioteca,
            servicos.executor,
            _da_contribuicao(codigo),
            quem=so_dele(ident),
            autor=ident.rotulo,
            aplicar=corpo.aplicar,
            ate_dias=DESFAZ_ATE_DIAS if ident.papel == "leitor" else None,
        )
        if corpo.aplicar:
            servicos.sinal_pedidos.avisar()  # pedido que ela atendia voltou à fila
        return r
