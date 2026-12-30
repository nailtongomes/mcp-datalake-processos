"""As publicações do dia que um software de gestão já tem: classificadas e com a ficha (D-308)."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, WithJsonSchema, model_validator
from sqlalchemy import func, select

from ... import carteira as relatorio
from ... import conhecimento, djen, ensaio, eventos, leitura
from ...chaves import normalizar_entidade
from ...consolidacao import CANCELADAS, identidade
from ...ingestao import Preparado
from ...objetiva import ficha_objetiva, ler_publicacao
from ...pipeline import Resultado
from ...schema import entidades
from ...schema import eventos as trilha
from ..auth import Identidade, exigir
from ..mensagens import curtos
from ..obter import Obter
from .apoio import Contexto
from .contribuir import AVISO_SEGREDO, RECUSADA, ItemIn, Usuario, lidos_de, so_dele
from .filtros import EM_NOME_DE

MAX_PUBLICACOES = 100  # uma página do DJEN


class PublicacaoIn(BaseModel):
    """Só os campos que o software tem. O texto vai inteiro: é dele que sai a classificação."""

    model_config = ConfigDict(extra="forbid")
    numero: str = Field(max_length=60, description="CNJ do processo, com ou sem pontuação")
    data: str = Field(max_length=30, description="da disponibilização: AAAA-MM-DD ou DD/MM/AAAA")
    texto: str = Field(min_length=10, description="inteiro; HTML simples pode ficar")
    codigo: str | int | None = Field(
        default=None, description="o código dela no seu sistema: volta na resposta e não é gravado"
    )
    orgao: str | None = Field(default=None, max_length=400)
    tribunal: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9]{2,10}$", description="vazio: o que o número diz"
    )
    tipo: str | None = Field(
        default=None, max_length=200, description="como veio: Sentença, Despacho, Intimação"
    )
    comunicacao: str | None = Field(
        default=None, max_length=200, description="Intimação, Citação, Edital"
    )
    classe: str | None = Field(default=None, max_length=300)
    destinatarios: list[str | dict[str, Any]] = Field(
        default=[], max_length=500, description='nomes, ou {"nome", "polo": "ativo" ou "passivo"}'
    )
    advogados: list[str | dict[str, Any]] = Field(
        default=[], max_length=500, description='nomes, ou {"nome", "oab": "RN12345"}'
    )
    link: str | None = Field(default=None, max_length=2000)
    id_djen: int | str | None = Field(default=None, description="o id do DJEN, se você o guardou")
    fonte: str = Field(
        default="djen",
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$",
        description="de onde o seu sistema a recebeu",
    )
    cancelada: bool = Field(default=False, description="o diário a retirou")
    cancelada_em: str | None = Field(default=None, max_length=30)
    motivo_cancelamento: str | None = Field(default=None, max_length=500)


Lista = Annotated[
    list[Any],
    Field(max_length=MAX_PUBLICACOES),
    WithJsonSchema(
        {
            "type": "array",
            "maxItems": MAX_PUBLICACOES,
            "items": {
                "anyOf": [
                    PublicacaoIn.model_json_schema(),
                    {
                        "type": "object",
                        "description": "o item como a API do DJEN devolve, sem recortar",
                        "additionalProperties": True,
                    },
                ]
            },
        }
    ),
]


class PublicacoesIn(BaseModel):
    """``publicacoes`` com o que o seu banco tem, ou a própria resposta do DJEN, com ``items``."""

    model_config = ConfigDict(extra="forbid")
    publicacoes: Lista | None = None
    items: Lista | None = Field(default=None, description="a resposta do DJEN, como veio")
    status: Any = Field(default=None, description="da resposta do DJEN; não é usado")
    message: Any = Field(default=None, description="da resposta do DJEN; não é usado")
    count: Any = Field(default=None, description="da resposta do DJEN; não é usado")
    usuario: Usuario | None = Field(
        default=None,
        description="código interno de quem usa o seu software, sem nome, CPF ou e-mail. Vazio na "
        "rotina do dia: conta só o limite do software",
    )
    etiqueta: str | None = Field(
        default=None, max_length=80, description="só se o seu acesso tiver mais de uma"
    )
    ensaiar: bool = Field(
        default=False, description="responde igual e não grava nada: para testar a integração"
    )
    pedir_captura: bool = Field(
        default=False,
        description="pede ao tribunal os dados do processo que só tem publicação; precisa da "
        "permissão de pedir",
    )
    em_nome_de: str | None = Field(
        default=None,
        max_length=600,
        description=f"a ficha diz também se essa pessoa ganhou ou perdeu; {EM_NOME_DE}",
    )

    @model_validator(mode="after")
    def _uma_lista(self) -> PublicacoesIn:
        if (self.publicacoes is None) == (self.items is None):
            raise ValueError("mande publicacoes, ou a resposta do DJEN com items: um dos dois")
        return self


def _entrada(p: Any) -> tuple[Any, ItemIn]:
    """(o código de quem mandou, o item como a recepção espera). ``ValueError`` diz o que falta."""
    if djen.eh_item(p):
        item, fonte, codigo = djen.completo(p), "djen", p.get("codigo", p.get("id"))
    else:
        try:
            campos = PublicacaoIn.model_validate(p)
        except ValidationError as exc:
            raise ValueError(curtos(exc.errors()) or "publicação inválida") from exc
        item, fonte, codigo = djen.de_campos(campos.model_dump()), campos.fonte, campos.codigo
    if not item["siglaTribunal"]:
        raise ValueError("tribunal: não deu para saber pelo número; informe a sigla")
    return codigo, ItemIn(
        numero=item["numeroprocessocommascara"],
        fonte=fonte,
        conteudo={"status": "success", "message": "Sucesso", "count": 1, "items": [item]},
        tipo="publicacao",
        motor="djen",
        formato="json",
    )


def _lida(r: Resultado) -> dict[str, Any] | None:
    """A publicação que o parser tirou do item."""
    for f in r.fragmentos or []:
        if f.tipo == "publicacao" and (itens := f.dados.get("publicacoes")):
            return dict(itens[0])
    return None


class _Conhecidas:
    """As publicações que a ficha já tinha, pelas três formas de dizer que é a mesma (D-51)."""

    def __init__(self, consolidado: dict[str, Any] | None, unico: tuple[str, ...]) -> None:
        listas = (consolidado or {}).get("listas", {})
        self.unico = unico
        self.vistas: dict[Any, dict[str, Any]] = {}
        for p in [*listas.get("publicacoes", []), *listas.get(CANCELADAS, [])]:
            self.anotar(p)

    def _formas(self, p: dict[str, Any]) -> list[Any]:
        origem = p.get("id_origem")
        return [
            p.get("id"),
            (str(origem), p.get("data_disponibilizacao")) if origem else None,
            identidade(p, self.unico),
        ]

    def anotar(self, p: dict[str, Any]) -> None:
        for forma in self._formas(p):
            if forma is not None:
                self.vistas.setdefault(forma, p)

    def achar(self, p: dict[str, Any]) -> dict[str, Any] | None:
        return next((v for f in self._formas(p) if f and (v := self.vistas.get(f))), None)


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos, db, recepcao = c.servicos, c.servicos.db, c.recepcao
    leitor = Depends(exigir("leitor"))

    async def antes_de(
        nomes: list[str], cliente: str | None
    ) -> tuple[int, dict[str, dict[str, Any] | None]]:
        """O último evento da trilha e a ficha de cada processo antes de gravar. O que estava na
        base auxiliar volta agora, porque a publicação o traria de qualquer jeito."""
        for nome in nomes:
            await servicos.trazer(nome, cliente)
        async with db.leitura() as conn:
            ultimo = await conn.scalar(select(func.max(trilha.c.id))) or 0
            q = select(entidades.c.entidade, entidades.c.consolidado)
            linhas = await conn.execute(q.where(entidades.c.entidade.in_(nomes)))
            return int(ultimo), {r.entidade: r.consolidado for r in linhas}

    async def o_que_mudou(nome: str, desde: int) -> list[str]:
        async with db.leitura() as conn:
            q = select(trilha).where(trilha.c.entidade == nome, trilha.c.id > desde)
            linhas = [dict(r._mapping) for r in await conn.execute(q.order_by(trilha.c.id))]
        return eventos.em_frases(linhas)

    async def ensaiado(
        nome: str, lidos: list[ensaio.Lido], carteira: bool
    ) -> tuple[dict[str, Any], list[str] | None]:
        """A nota que sairia e o que mudaria. Só olha a base se o acesso já vê o processo."""
        bib = servicos.biblioteca
        if not carteira:
            return (await ensaio.notas_previstas(None, bib, nome, lidos))[1], None
        async with db.leitura() as conn:
            era, fica = await ensaio.notas_previstas(conn, bib, nome, lidos)
            capturas = (await leitura.ultimas_capturas(conn, [nome])).get(nome)
        if era is None:
            return fica, None
        fica["confianca"] = leitura.confianca(
            fontes=fica["consolidado"]["fontes"],
            parcial=None,
            conflitos=[x["campo"] for x in fica["consolidado"]["conflitos"]],
            ultima_captura=capturas or time.time(),
            incompleta=leitura.faltam(nome, fica["tipos"]),
            suspeitas=leitura.virgulas_perdidas(fica["consolidado"]["conflitos"]),
        )
        antes, depois = (conhecimento.resumo_com_agenda(n["consolidado"], bib) for n in (era, fica))
        derivados = eventos.derivar(nome, antes, depois, set(), set())
        return fica, eventos.em_frases([{**e, "quando": 0.0} for e in derivados])

    async def do_processo(
        nome: str,
        lidos: list[tuple[Preparado, Resultado]],
        ident: Identidade,
        corpo: PublicacoesIn,
        desde: int,
    ) -> dict[str, Any]:
        segredo, carteira, nota = await recepcao.nota(nome, lidos, ident)
        mudou: list[str] | None = None
        bons = lidos_de(nome, lidos)
        saida: dict[str, Any] = {"numero": nome, "em_segredo": segredo, "na_carteira": carteira}
        if segredo:
            nota = (
                await asyncio.to_thread(ensaio.nota_do_que_veio, servicos.biblioteca, nome, bons)
                or {}
            )
            saida["aviso"] = AVISO_SEGREDO
        elif corpo.ensaiar:
            nota, mudou = await ensaiado(nome, bons, carteira)
            if not carteira:
                saida["aviso"] = (
                    "ensaio: o processo não está na sua carteira, e a ficha traz só o que veio "
                    "nesta chamada. Ao gravar, vem com o que a base souber"
                )
        else:
            mudou = await o_que_mudou(nome, desde)
        saida["mudou"] = mudou
        saida["ficha"] = None
        if nota.get("consolidado"):
            do_lado = None
            if corpo.em_nome_de:
                quem = relatorio.ler(corpo.em_nome_de)
                if segredo or corpo.ensaiar:
                    lado = relatorio.lado_no_que_veio(quem, nome, nota["consolidado"])
                    do_lado = relatorio.na_ficha(lado, nota["consolidado"])
                else:
                    async with db.leitura() as conn:
                        do_lado = await relatorio.da_nota(conn, quem, nota, ident.escopo)
            nota["esperar"] = servicos.esperar.na_ficha(nota)
            saida["ficha"] = ficha_objetiva(nota, em_nome_de=do_lado)
        if corpo.pedir_captura:
            saida["captura"] = await capturar(nome, nota, segredo, corpo, ident)
        return saida

    async def capturar(
        nome: str,
        nota: dict[str, Any],
        segredo: bool,
        corpo: PublicacoesIn,
        ident: Identidade,
    ) -> dict[str, Any]:
        """Pede os dados do processo que só tem publicação, sem insistir no que não deu (D-115)."""
        if segredo:
            return {"situacao": "nao_deu", "motivo": "segredo de justiça: não é pedido daqui"}
        if nota.get("consolidado") and not leitura.faltam(nome, nota.get("tipos", [])):
            return {"situacao": "nao_precisa", "motivo": "a base já tem a capa e os andamentos"}
        if corpo.ensaiar:
            return {"situacao": "seria_pedida", "motivo": None}
        r = await c.obter(
            nome,
            Obter(numeros=[nome], pecas=["dados"], formato="nenhum", etiqueta=corpo.etiqueta),
            ident,
        )
        motivo = r.get("aviso") or next((p["motivo"] for p in r["pedidos"] if p.get("motivo")), "")
        return {"situacao": r["situacao"], "motivo": motivo or None}

    @app.post("/v1/publicacoes", tags=["consumo"], response_model=None)
    async def receber_publicacoes(
        corpo: PublicacoesIn, request: Request, ident: Identidade = leitor
    ) -> JSONResponse:
        """Mande as publicações que o seu software já recebeu, até 100, e receba cada uma
        classificada e a ficha atualizada do processo. Nada é baixado do DJEN de novo.

        Serve o item como a API do DJEN devolve, a página inteira (``items``) ou só os campos do
        seu banco: ``{"publicacoes": [{"numero", "data", "texto", "codigo"}]}``. Cada publicação
        volta com ``nova``, o ato, o prazo e para quem, a audiência e os resultados, sempre com o
        trecho; cada processo, com ``mudou`` e a ficha objetiva. Repetir não duplica.

        ``ensaiar`` responde igual e não grava. Precisa da permissão de contribuir (D-308)."""
        if so_dele(ident) is None or ident.escopo is None:
            raise HTTPException(403, "esta rota é do acesso de um software; use /v1/brutos:lote")
        if corpo.em_nome_de:
            relatorio.ler(corpo.em_nome_de)  # errado: recusa antes de gravar
        recebidas = corpo.publicacoes if corpo.publicacoes is not None else corpo.items or []
        linhas: list[dict[str, Any]] = []
        entram: list[tuple[int, ItemIn]] = []
        for n, p in enumerate(recebidas):
            linha: dict[str, Any] = {"item": n, "codigo": None, "numero": None, "id": None}
            linha |= {"motivo": None, "dica": None}
            linhas.append(linha)
            try:
                linha["codigo"], entrada = _entrada(p)
            except ValueError as exc:
                if isinstance(p, dict):
                    codigo = p.get("codigo", p.get("id"))
                    linha["codigo"] = codigo if isinstance(codigo, str | int) else None
                    linha["numero"] = str(p.get("numero") or djen.numero_de(p))[:60] or None
                linha |= {"situacao": RECUSADA, "motivo": "invalido", "dica": str(exc)}
                continue
            linha["numero"] = normalizar_entidade(entrada.numero)
            entram.append((n, entrada))
        desde, fichas = 0, dict[str, dict[str, Any] | None]()

        async def antes(nomes: list[str]) -> None:
            nonlocal desde, fichas
            desde, fichas = await antes_de(nomes, ident.escopo if corpo.ensaiar else None)

        r = await recepcao.receber(
            ident,
            entram,
            usuario=corpo.usuario,
            etiqueta=corpo.etiqueta,
            tamanho=len(await request.body()),
            ensaiar=corpo.ensaiar,
            antes=antes,
        )
        processos = [
            await do_processo(nome, [(p, lido) for _, p, lido in grupo], ident, corpo, desde)
            for nome, grupo in r.por_processo.items()
        ]
        situacao = {p["numero"]: p for p in processos}
        colecao = servicos.biblioteca.schemas["publicacao"].colecao
        assert colecao is not None
        for dito in r.itens:
            linhas[dito["item"]] |= {k: dito.get(k) for k in ("situacao", "motivo", "dica")}
        for nome, grupo in r.por_processo.items():
            conhecidas = _Conhecidas(fichas.get(nome), colecao.unico)
            # Em segredo, ou no ensaio de um processo que não é dele, não se conta o que a base tem.
            calado = situacao[nome]["em_segredo"] or (
                corpo.ensaiar and not situacao[nome]["na_carteira"]
            )
            for posicao, _, lido in grupo:
                if (publicacao := _lida(lido)) is None:
                    continue
                linha = linhas[r.itens[posicao]["item"]]
                igual = conhecidas.achar(publicacao)
                if igual and not calado:
                    publicacao["id"] = igual["id"]
                    if certo := igual.get("corrigido"):
                        publicacao["corrigido"] = certo
                    if igual.get("cancelada"):
                        publicacao.setdefault("cancelada", igual["cancelada"])
                conhecidas.anotar(publicacao)
                linha |= {
                    "id": publicacao["id"],
                    "nova": None if calado else igual is None,
                    "cancelada": bool(publicacao.get("cancelada")),
                    **ler_publicacao(publicacao, servicos.biblioteca, nome),
                }
        return JSONResponse(
            {
                "contribuicao": r.envio,
                "ensaio": corpo.ensaiar,
                "contagem": dict(Counter(x["situacao"] for x in linhas)),
                "publicacoes": linhas,
                "processos": processos,
            }
        )
