"""Credenciais de carteira e triagem sem concessão automática de acesso."""

import hashlib
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import (
    agentes_ia,
    conexoes,
    conhecimento,
    curadoria,
    entrega,
    esteira,
    eventos,
    fiscal,
    guardados,
    pedidos,
    uso,
)
from ..biblioteca import Biblioteca, Peca
from ..chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ..db import inserir
from ..entender import Numeros, Pecas
from ..schema import auditoria, compartilhamentos, solicitacoes, visoes
from ..schema import conexoes as conexoes_t
from ..schema import pedidos as fila
from ..servicos import Servicos
from .auth import AVISAR_DIAS, PEDIDOS, Identidade, exigir
from .entradas import Continuar

Modo = Literal["nao", "revisar", "direto"]
# "dados do processo" é o que o cliente diz; os robôs capturam capa e andamentos.
ATALHOS = {"dados": ("capa", "movimentos")}
DIA = 86_400
# Quanto tempo o que a base já tem serve de resposta ao pedido direto. A petição não muda.
VALE_POR = {"peticao_inicial": None}
VALE_PADRAO = 7 * DIA
MAX_LOTE = 100
MAX_DECISOES = 500


Permissao = Literal["operar", "capturar", "enviar", "propor", "ler", "fiscalizar", "saude"]
Fonte = Annotated[str, Field(pattern=r"^[a-z0-9*][a-z0-9*._-]{0,59}$")]


class CadernoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str = Field(max_length=fiscal.CADERNO_MAX)


class Compartilhar(BaseModel):
    """Acesso de um ``cliente`` à carteira dele, ou de um ``agente`` da equipe ao trabalho."""

    model_config = ConfigDict(extra="forbid")
    cliente: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    agente: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9][a-z0-9_.-]{0,29}$",
        description="nome de um agente da equipe, no lugar de cliente (D-176)",
    )
    permissoes: list[Permissao] = Field(
        default_factory=list,
        description="do agente. operar: o dia a dia (consultar, etiquetar, anotar, pedir captura e "
        "registrar problemas); capturar: pegar pedidos e entregar; enviar: mandar dados "
        "que já tem (pasta, planilha), que ele mesmo desfaz; propor: parser, coletor e "
        "roteiro, que o curador decide; ler: fichas e textos, e devolver o que entendeu; "
        "fiscalizar: conferir fichas com o original, medir o defeito e propor a correção; "
        "saude: a saúde do serviço, sem processo nenhum, e pedir cópia do banco",
    )
    fontes: list[Fonte] = Field(
        default_factory=list,
        max_length=50,
        description="do agente: sistemas e fontes que ele atende (tjrn-*); vazio: todas",
    )
    por_dia: int | None = Field(
        default=None,
        ge=1,
        le=100_000,
        description="do agente: pedidos, propostas e leituras por dia; vazio: sem limite. Do "
        "fiscal: processos a conferir por dia; vazio: 10",
    )
    acesso: Literal["etiqueta", "geral"] | None = Field(
        default=None,
        description="geral: a base inteira; etiqueta: só o que tem a etiqueta dele. Vazio "
        "mantém o acesso de um cliente existente e, num novo, vale etiqueta.",
    )
    etiqueta: str | None = Field(
        default=None, max_length=80, description="cliente novo; vazio: cliente_<nome>"
    )
    nome: str | None = Field(default=None, max_length=80, description="de quem é: ERP, Claude")
    dias: int = Field(default=30, ge=1, le=365)
    pedidos: Modo | None = Field(
        default=None,
        description="nao; revisar: a equipe aprova cada captura nova; direto: vai para os robôs",
    )
    solicitar: bool = Field(default=False, description="0.5.0: true equivale a pedidos=revisar")
    contribuir: bool = Field(
        default=False,
        description="o software do cliente também manda o que obteve, em POST /v1/contribuicoes",
    )
    etiqueta_automatica: str | None = Field(
        default=None,
        max_length=80,
        description="todo processo que este acesso mandar ou pedir ganha esta etiqueta, também "
        "com visão geral e no de um agente",
    )

    @model_validator(mode="after")
    def _um_ou_outro(self) -> Self:
        if (self.cliente is None) == (self.agente is None):
            raise ValueError("informe cliente ou agente")
        de_agente = self.permissoes or self.fontes or self.por_dia
        de_cliente = self.acesso or self.etiqueta or self.pedidos or self.solicitar
        de_cliente = de_cliente or self.contribuir
        if self.agente and not self.permissoes:
            raise ValueError("diga o que o agente pode: operar, capturar, enviar, propor, ler")
        if (self.cliente and de_agente) or (self.agente and de_cliente):
            raise ValueError(
                "permissoes, fontes e por_dia são de agente; acesso, etiqueta, pedidos e "
                "contribuir, de cliente"
            )
        return self

    def modo(self) -> str:
        return self.pedidos or ("revisar" if self.solicitar else "nao")


class Alterar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dias: int | None = Field(default=None, ge=1, le=365, description="renova a partir de hoje")
    pedidos: Modo | None = None
    contribuir: bool | None = None
    etiqueta_automatica: str | None = Field(
        default=None, max_length=80, description="vale do próximo envio em diante; vazia: tira"
    )
    nome: str | None = Field(default=None, max_length=80)
    permissoes: list[Permissao] | None = Field(default=None, min_length=1)
    fontes: list[Fonte] | None = Field(default=None, max_length=50, description="[]: todas")
    por_dia: int | None = Field(default=None, ge=0, le=100_000, description="0: sem limite")

    def do_agente(self) -> dict[str, Any]:
        d = self.model_dump(include={"permissoes", "fontes", "por_dia"}, exclude_none=True)
        return {k: (v or None) if k == "por_dia" else v for k, v in d.items()}


class Pedida(BaseModel):
    """O que o cliente quer, para um processo ou para uma lista deles."""

    model_config = ConfigDict(extra="forbid")
    pecas: Pecas = Field(
        default_factory=list,
        max_length=6,
        description="dados, peticao_inicial, copia_integral ou outra peça do catálogo",
    )
    etiqueta: str | None = Field(
        default=None, max_length=80, description="pedido direto: em qual etiqueta sua entra"
    )
    atualizar: bool = Field(default=False, description="captura de novo mesmo se já houver")
    max_dias: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description="aceita captura de até N dias; vazio: 7 dias, e a petição de qualquer época",
    )

    def vale(self, peca: str) -> float | None:
        """Por quantos segundos o que a base tem serve de resposta. ``None``: para sempre."""
        return self.max_dias * DIA if self.max_dias else VALE_POR.get(peca, VALE_PADRAO)

    def pecas_do_catalogo(self, catalogo: dict[str, Peca]) -> list[str]:
        """Peças como os robôs as conhecem, sem repetir."""
        saida: list[str] = []
        for p in self.pecas:
            saida.extend(ATALHOS.get(p, (p,)))
        servem = {n for n, regra in catalogo.items() if not regra.alvo}
        if ruins := sorted(set(saida) - servem):
            opcoes = ", ".join(sorted(servem | set(ATALHOS)))
            raise HTTPException(422, f"peça desconhecida: {', '.join(ruins)} (use {opcoes})")
        return list(dict.fromkeys(saida))


class Lote(Pedida):
    numeros: Numeros = Field(min_length=1, max_length=MAX_LOTE, description="CNJs")


class Captura(Pedida):
    numero: str | None = Field(default=None, max_length=25)
    publicacao: dict[str, Any] | None = None

    def cnj(self) -> str:
        valores = [self.numero] if self.numero else []
        if self.publicacao is not None:
            p = self.publicacao
            if len(json.dumps(p, ensure_ascii=False).encode()) > 65536:
                raise HTTPException(413, "publicação acima de 64 KiB")
            if "items" in p:
                itens = p["items"]
                if not isinstance(itens, list) or len(itens) != 1 or not isinstance(itens[0], dict):
                    raise HTTPException(422, "envie uma publicação por vez")
                p = itens[0]
            numeros = [
                str(p[k]) for k in ("numeroprocessocommascara", "numero_processo") if p.get(k)
            ]
            if not numeros or not isinstance(p.get("texto"), str) or not p["texto"].strip():
                raise HTTPException(422, "informe texto e número na publicação DJEN")
            valores.extend(numeros)
        numeros_cnj = {normalizar_entidade(v) for v in valores}
        if len(numeros_cnj) != 1:
            raise HTTPException(422, "informe um único CNJ consistente")
        numero = numeros_cnj.pop()
        if motivo := cnj_invalido(numero):
            raise HTTPException(422, motivo)
        return numero


def cnj_invalido(numero: str) -> str | None:
    """O que está errado no número (já normalizado), de um jeito que dê para corrigir."""
    if not CNJ_FORMATADO.fullmatch(numero):
        return "CNJ inválido: informe os 20 dígitos, com ou sem pontuação"
    motivo = problema_cnj(numero)
    return f"CNJ inválido: {motivo}" if motivo else None


class Decisao(BaseModel):
    acao: Literal["encaminhar", "recusar"]
    peca: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]{0,79}$",
        description="vazio: a que o cliente pediu ou, se ele não disse, capa",
    )
    liberar: bool = Field(
        default=False, description="ao encaminhar, põe o processo na carteira do cliente"
    )
    etiqueta: str | None = Field(default=None, max_length=80, description="com liberar")


class DecisaoLote(Decisao):
    ids: list[int] = Field(min_length=1, max_length=MAX_DECISOES)


async def registrar_acao(
    conn: AsyncConnection, ident: Identidade, acao: str, alvo: int, cliente: str
) -> None:
    await conn.execute(
        insert(auditoria).values(
            quando=time.time(),
            quem=ident.impressao,
            acao=acao,
            alvo=str(alvo),
            detalhes={"cliente": cliente},
        )
    )


async def rotulo_da_carteira(
    conn: AsyncConnection, cliente: str, pedida: str | None, do_acesso: str | None = None
) -> str | None:
    """A etiqueta que faz o processo aparecer para o cliente. ``None``: visão geral, já vê.
    A do acesso, quando é uma das dele, dispensa dizer qual."""
    minhas = sorted(await conhecimento.etiquetas_do_cliente(conn, cliente))
    if pedida:
        rotulo = conhecimento.normalizar_etiqueta(pedida)
        if rotulo not in minhas:
            raise HTTPException(422, f"etiqueta fora da carteira: use {', '.join(minhas)}")
        return rotulo
    if do_acesso in minhas:
        return do_acesso
    if (await conhecimento.carteira_de(conn, cliente)).geral:
        return None
    if len(minhas) != 1:
        raise HTTPException(422, f"diga a etiqueta: uma de {', '.join(minhas) or 'nenhuma'}")
    return minhas[0]


async def rotulos_do_acesso(
    conn: AsyncConnection, cliente: str, pedida: str | None, do_acesso: str | None
) -> list[str]:
    """O que marca um processo que entra pelo acesso: a etiqueta da carteira e a dele (D-234)."""
    carteira = await rotulo_da_carteira(conn, cliente, pedida, do_acesso)
    return list(dict.fromkeys(r for r in (carteira, do_acesso) if r))


async def pedir_direto(
    conn: AsyncConnection,
    bib: Biblioteca,
    ident: Identidade,
    numero: str,
    peca: str,
    corpo: Pedida,
) -> tuple[int, str]:
    """Uma peça direto na fila dos robôs. Devolve (id, estado) da solicitação."""
    s, f = solicitacoes.c, fila.c
    assert ident.escopo is not None
    agora = time.time()
    # Repetir o pedido enquanto o robô trabalha devolve o mesmo protocolo.
    mesmo = await conn.scalar(
        select(s.id)
        .join(fila, s.pedido_id == f.id)
        .where(
            s.cliente == ident.escopo,
            s.numero == numero,
            s.peca == peca,
            f.estado.in_(pedidos.EM_ABERTO),
        )
        .limit(1)
    )
    if mesmo is not None:
        return mesmo, "encaminhada"
    vale = corpo.vale(peca)
    limite = None if corpo.atualizar else agora if vale is None else float(vale)
    r = await pedidos.criar(
        conn, bib, [pedidos.Novo(numero, peca)], ident.impressao, se_mais_velho_que_seconds=limite
    )
    pedido = next(iter(r["ids"]), None)
    if pedido is None and not r["recentes"]:
        pedido = await conn.scalar(aberto_de(numero, peca))
    estado = "encaminhada" if pedido is not None else "disponivel"
    valores = {"estado": estado, "pedido_id": pedido, "aberta": None}
    # Ficou uma pendente de quando a credencial passava por revisão: é ela que anda.
    pendente = await conn.scalar(
        update(solicitacoes)
        .where(s.aberta == chave_aberta(ident.escopo, numero, peca))
        .values(**valores)
        .returning(s.id)
    )
    if pendente is not None:
        return pendente, estado
    codigo = await conn.scalar(
        insert(solicitacoes)
        .values(cliente=ident.escopo, numero=numero, peca=peca, criado_em=agora, **valores)
        .returning(s.id)
    )
    assert codigo is not None
    return codigo, estado


def etiqueta_do_acesso(texto: str | None) -> str | None:
    return conhecimento.normalizar_etiqueta(texto) if texto and texto.strip() else None


async def quem_mais_ve(conn: AsyncConnection, rotulo: str | None, dono: str) -> list[str]:
    """Os clientes que passam a ver o que entrar com a etiqueta do acesso, fora o dono dele."""
    if rotulo is None:
        return []
    veem = await curadoria.clientes_que_veem(conn, [rotulo])
    return [c for c in veem.get(rotulo, []) if c != dono]


def chave_aberta(cliente: str, numero: str, peca: str | None) -> str:
    """Uma pendência por cliente, processo e peça. Sem peça é a chave da 0.5.0."""
    texto = f"{cliente}:{numero}" + (f":{peca}" if peca else "")
    return texto if len(texto) <= 120 else hashlib.sha256(texto.encode()).hexdigest()


def aberto_de(numero: str, peca: str) -> Any:
    f = fila.c
    return select(f.id).where(
        f.entidade == numero, f.peca == peca, f.alvo == "", f.estado.in_(pedidos.EM_ABERTO)
    )


def registrar(
    app: FastAPI, servicos: Servicos
) -> Callable[[Identidade, str, Pedida], Awaitable[dict[str, Any]]]:
    """Devolve ``atender``: o mesmo pedido, para quem pede e recebe numa chamada (D-115)."""
    db = servicos.db
    t = compartilhamentos.c
    s = solicitacoes.c
    curador = Depends(exigir())
    leitor = Depends(exigir("leitor", "ia"))
    operador = Depends(exigir("ia"))

    async def criar_agente(
        corpo: Compartilhar, ident: Identidade, token: str, expira: int
    ) -> dict[str, Any]:
        """Um acesso por agente: o nome é o que separa o trabalho de um do de outro."""
        dono = f"{agentes_ia.PREFIXO}{corpo.agente}"
        dados = {
            "permissoes": sorted(set(corpo.permissoes)),
            "fontes": corpo.fontes,
            "por_dia": corpo.por_dia,
        }
        marca = etiqueta_do_acesso(corpo.etiqueta_automatica)
        async with db.escrita() as conn:
            if await conn.scalar(
                select(t.id).where(t.cliente == dono, t.revogado == 0, t.expira > time.time())
            ):
                raise HTTPException(
                    409, f"o agente {corpo.agente} já tem acesso: altere-o, ou revogue e crie outro"
                )
            codigo = await conn.scalar(
                insert(compartilhamentos)
                .values(
                    cliente=dono,
                    digest=hashlib.sha256(token.encode()).hexdigest(),
                    expira=expira,
                    solicitar=0,
                    revogado=0,
                    nome=corpo.nome,
                    agente=dados,
                    etiqueta=marca,
                )
                .returning(t.id)
            )
            assert codigo is not None
            abre = await quem_mais_ve(conn, marca, dono)
            await registrar_acao(conn, ident, "criar_compartilhamento", codigo, dono)
        return {
            "id": codigo,
            "agente": corpo.agente,
            "nome": corpo.nome,
            "token": token,
            "expira_em": expira,
            **dados,
            "etiqueta_automatica": marca,
            "abre_para": abre,
            "conexao": {
                "cabecalho": f"Authorization: Bearer {token}",
                "mcp": "/mcp",
                "comece_por": "proxima_tarefa",
            },
        }

    async def definir_acesso(conn: AsyncConnection, corpo: Compartilhar, cliente: str) -> bool:
        """Cria a carteira do cliente novo ou confere a do existente. Devolve se é geral.

        Só amplia um cliente que já existe quando o pedido é explícito (``acesso=geral``):
        etiqueta diferente da que ele tem é, quase sempre, nome de cliente trocado."""
        atuais = await conhecimento.etiquetas_do_cliente(conn, cliente)
        geral = (await conhecimento.carteira_de(conn, cliente)).geral
        existe = bool(atuais) or geral
        if corpo.acesso == "etiqueta" and geral:
            raise HTTPException(409, "este cliente tem visão geral; retire-a em Clientes antes")
        nova = conhecimento.normalizar_etiqueta(corpo.etiqueta) if corpo.etiqueta else None
        if nova is None and not existe and corpo.acesso != "geral":
            nova = conhecimento.normalizar_etiqueta(f"cliente_{cliente.lower()}")
        if nova is not None and nova not in atuais:
            if existe:
                raise HTTPException(
                    409,
                    f"{cliente} já existe com {', '.join(sorted(atuais)) or 'visão geral'}"
                    "; omita a etiqueta ou acrescente-a em PUT /v1/visoes",
                )
            await conhecimento.definir_visao(conn, cliente, nova, True)
        if corpo.acesso == "geral" and not geral:
            await conhecimento.definir_visao(conn, cliente, conhecimento.GERAL, True)
            geral = True
        return geral

    @app.post("/v1/compartilhamentos", status_code=201)
    async def criar_compartilhamento(
        corpo: Compartilhar, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Token de leitura para um cliente, numa chamada só: ``{"cliente": "acme"}`` cria a
        carteira ``cliente_acme``; ``"acesso": "geral"`` abre a base. Ou, para um agente da equipe,
        ``{"agente": "robo-rn", "permissoes": ["capturar"]}``. Segredo exibido uma vez."""
        token = "dlr_" + secrets.token_urlsafe(32)
        expira = int(time.time()) + corpo.dias * 86400
        if corpo.agente:
            return await criar_agente(corpo, ident, token, expira)
        assert corpo.cliente is not None
        marca = etiqueta_do_acesso(corpo.etiqueta_automatica)
        async with db.escrita() as conn:
            geral = await definir_acesso(conn, corpo, corpo.cliente)
            etiquetas = await conhecimento.etiquetas_do_cliente(conn, corpo.cliente)
            codigo = (
                await conn.execute(
                    insert(compartilhamentos)
                    .values(
                        cliente=corpo.cliente,
                        digest=hashlib.sha256(token.encode()).hexdigest(),
                        expira=expira,
                        solicitar=PEDIDOS.index(corpo.modo()),
                        revogado=0,
                        nome=corpo.nome,
                        contribuir=int(corpo.contribuir),
                        etiqueta=marca,
                    )
                    .returning(t.id)
                )
            ).scalar_one()
            abre = await quem_mais_ve(conn, marca, corpo.cliente)
            await registrar_acao(conn, ident, "criar_compartilhamento", codigo, corpo.cliente)
        return dict(
            id=codigo,
            cliente=corpo.cliente,
            nome=corpo.nome,
            token=token,
            expira_em=expira,
            solicitar=corpo.modo() != "nao",
            pedidos=corpo.modo(),
            contribuir=corpo.contribuir,
            acesso="geral" if geral else "etiqueta",
            etiquetas=sorted(etiquetas),
            etiqueta_automatica=marca,
            abre_para=abre,
            conexao={
                "cabecalho": f"Authorization: Bearer {token}",
                "api": "/v1",
                "mcp": "/mcp",
                "painel": "/ui",
            },
        )

    @app.get("/v1/compartilhamentos")
    async def listar_compartilhamentos(_: Identidade = curador) -> dict[str, Any]:
        """Credenciais válidas e as vencidas (dá para renovar), sem o segredo. ``usos``: chamadas
        em 30 dias. ``aplicativos``: os conectados com este código (D-140).
        ``agentes``: os da equipe, com o que podem, o gasto de hoje e o que fizeram em 30 dias.
        ``esteira``: o que o fiscal rendeu e as correções dele que entram sozinhas (D-326)."""
        agora = time.time()
        async with db.leitura() as conn:
            veem: dict[str, list[str]] = {}
            for v in await conn.execute(select(visoes).order_by(visoes.c.cliente)):
                veem.setdefault(v.etiqueta, []).append(v.cliente)
            gerais = set(veem.get(conhecimento.GERAL, []))
            rows = (
                await conn.execute(
                    select(compartilhamentos).where(t.revogado == 0).order_by(t.id.desc())
                )
            ).all()
            ligados = await conexoes.do_compartilhamento(conn)
            donos = {
                f"token:{r.digest[:10]}": r.cliente.removeprefix(agentes_ia.PREFIXO)
                for r in rows
                if r.agente
            }
            feitos = await agentes_ia.resultados(conn, donos) if donos else {}
            usados = await uso.por_acesso(conn, app.state.uso)
            gastos = await agentes_ia.gasto_de_hoje(conn) if donos else {}
            do_fiscal = await esteira.situacao(conn)
        saida: dict[str, Any] = {"ativos": [], "vencidos": [], "agentes": [], "esteira": do_fiscal}
        for r in rows:
            marca = {
                "etiqueta_automatica": r.etiqueta,
                "abre_para": [x for x in veem.get(r.etiqueta, []) if x != r.cliente],
            }
            chamadas = usados.get(f"token:{r.digest[:10]}", 0)
            if r.agente:
                nome = r.cliente.removeprefix(agentes_ia.PREFIXO)
                saida["agentes"].append(
                    {
                        "id": r.id,
                        "agente": nome,
                        "nome": r.nome,
                        "expira": r.expira,
                        "vencido": r.expira <= agora,
                        "dias_restantes": max(0, int((r.expira - agora) // DIA)),
                        **r.agente,
                        **marca,
                        "hoje": gastos.get(r.id, {}),
                        "em_30_dias": feitos[nome],
                        "usos": chamadas,
                        "aplicativos": ligados.get(r.id, []),
                    }
                )
                continue
            saida["ativos" if r.expira > agora else "vencidos"].append(
                {
                    "id": r.id,
                    "cliente": r.cliente,
                    "nome": r.nome,
                    "expira": r.expira,
                    "dias_restantes": max(0, int((r.expira - agora) // DIA)),
                    "vencendo": agora < r.expira <= agora + AVISAR_DIAS * DIA,
                    "solicitar": int(r.solicitar > 0),
                    "pedidos": PEDIDOS[r.solicitar],
                    "contribuir": bool(r.contribuir),
                    **marca,
                    "acesso": "geral" if r.cliente in gerais else "etiqueta",
                    "usos": chamadas,
                    "aplicativos": ligados.get(r.id, []),
                }
            )
        return saida

    @app.patch("/v1/compartilhamentos/{codigo}")
    async def alterar_compartilhamento(
        codigo: int, corpo: Alterar, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Renova, muda o modo de pedidos, a permissão de contribuir, a etiqueta automática ou o
        nome sem trocar o token.
        No de um agente, também ``permissoes``, ``fontes`` e ``por_dia``. Vale na chamada
        seguinte."""
        valores: dict[str, Any] = {}
        if corpo.dias is not None:
            valores["expira"] = int(time.time()) + corpo.dias * DIA
        if corpo.pedidos is not None:
            valores["solicitar"] = PEDIDOS.index(corpo.pedidos)
        if corpo.nome is not None:
            valores["nome"] = corpo.nome
        if corpo.contribuir is not None:
            valores["contribuir"] = int(corpo.contribuir)
        if corpo.etiqueta_automatica is not None:
            valores["etiqueta"] = etiqueta_do_acesso(corpo.etiqueta_automatica)
        agente = corpo.do_agente()
        if not valores and not agente:
            raise HTTPException(
                422, "informe dias, pedidos, contribuir, etiqueta_automatica ou nome"
            )
        async with db.escrita() as conn:
            atual = (
                await conn.execute(select(t.agente).where(t.id == codigo, t.revogado == 0))
            ).first()
            if atual is None:
                raise HTTPException(404, "credencial não encontrada")
            de_cliente = corpo.pedidos or corpo.contribuir is not None
            if (agente and not atual.agente) or (de_cliente and atual.agente):
                raise HTTPException(422, "isto não se aplica a este tipo de acesso")
            if agente:
                valores["agente"] = {**atual.agente, **agente}
            r = (
                await conn.execute(
                    update(compartilhamentos)
                    .where(t.id == codigo, t.revogado == 0)
                    .values(**valores)
                    .returning(*t)
                )
            ).one()
            await registrar_acao(conn, ident, "alterar_compartilhamento", codigo, r.cliente)
            marca = {
                "etiqueta_automatica": r.etiqueta,
                "abre_para": await quem_mais_ve(conn, r.etiqueta, r.cliente),
            }
        if r.agente:
            nome = r.cliente.removeprefix(agentes_ia.PREFIXO)
            return {"id": codigo, "agente": nome, "expira_em": r.expira, **r.agente, **marca}
        return {
            "id": codigo,
            "cliente": r.cliente,
            "nome": r.nome,
            "expira_em": r.expira,
            "pedidos": PEDIDOS[r.solicitar],
            "contribuir": bool(r.contribuir),
            **marca,
        }

    async def assento(conn: AsyncConnection, codigo: int) -> str:
        r = (await conn.execute(select(t.cliente, t.agente).where(t.id == codigo))).first()
        if r is None or agentes_ia.FISCALIZAR not in (r.agente or {}).get("permissoes", []):
            raise HTTPException(404, "este acesso não é de um fiscal")
        return str(r.cliente)

    @app.get("/v1/compartilhamentos/{codigo}/caderno")
    async def ver_caderno(codigo: int, _: Identidade = curador) -> dict[str, Any]:
        """O caderno do fiscal, com as versões anteriores (D-325). A primeira é a que vale."""
        async with db.leitura() as conn:
            return {"versoes": await fiscal.versoes(conn, await assento(conn, codigo))}

    @app.put("/v1/compartilhamentos/{codigo}/caderno")
    async def escrever_caderno(
        codigo: int, corpo: CadernoIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Corrige o caderno. Voltar a uma versão é mandar o texto dela; a atual fica guardada."""
        async with db.escrita() as conn:
            de = await assento(conn, codigo)
            await fiscal.escrever(conn, de, corpo.texto, ident.impressao)
            return {"versoes": await fiscal.versoes(conn, de)}

    @app.post("/v1/compartilhamentos/{codigo}/revogar")
    async def revogar_compartilhamento(codigo: int, ident: Identidade = curador) -> dict[str, Any]:
        async with db.escrita() as conn:
            cliente = (
                await conn.execute(
                    update(compartilhamentos)
                    .where(t.id == codigo, t.revogado == 0)
                    .values(revogado=1)
                    .returning(t.cliente)
                )
            ).scalar_one_or_none()
            if not cliente:
                raise HTTPException(404, "credencial não encontrada")
            await conn.execute(delete(conexoes_t).where(conexoes_t.c.compartilhamento_id == codigo))
            await registrar_acao(conn, ident, "revogar_compartilhamento", codigo, cliente)
        return {"revogado": codigo}

    async def em_dia(
        conn: AsyncConnection, numero: str, pecas: list[str], corpo: Pedida
    ) -> list[str]:
        """Das peças pedidas, as que a base tem e servem de resposta."""
        await guardados.chegou(conn, [numero])
        prontas = []
        for p in pecas if not corpo.atualizar else []:
            vale = corpo.vale(p)
            desde = 0.0 if vale is None else time.time() - vale
            if not await pedidos.vencidos(
                conn, servicos.biblioteca, [pedidos.Novo(numero, p)], desde
            ):
                prontas.append(p)
        return prontas

    async def atender(
        ident: Identidade, numero: str, corpo: Pedida, publicacao: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """O pedido de um processo, numa transação só dele: um lote não segura o banco.

        O que a base já tem sai na hora, com a etiqueta de quem pediu, também no modo com revisão:
        a equipe decide o que ocupa robô (D-236). Em segredo de justiça, decide tudo."""
        assert ident.escopo is not None
        pecas = corpo.pecas_do_catalogo(servicos.biblioteca.pecas)
        direto = ident.pedidos == "direto"
        aviso, excedente = None, False
        itens: list[dict[str, Any]] = []
        async with db.escrita() as conn:
            segredo = await conhecimento.em_segredo(conn, numero)
            if direto and segredo and not await conhecimento.visivel(conn, numero, ident.escopo):
                direto = False  # e não se diz por quê: seria contar o que a base sabe (D-197)
                aviso = "este pedido espera a aprovação do curador"
            reusa = not direto and not segredo and await conhecimento.tem_ficha(conn, numero)
            rotulos: list[str] = []
            if direto or reusa:
                try:
                    rotulos = await rotulos_do_acesso(
                        conn, ident.escopo, corpo.etiqueta, ident.etiqueta
                    )
                except HTTPException:
                    if direto:
                        raise
                    reusa = False  # não se sabe em que etiqueta entra: a equipe diz ao aprovar
            if direto or reusa:
                pedidas = pecas or list(ATALHOS["dados"])
                hoje = await conn.scalar(
                    select(func.count())
                    .select_from(solicitacoes)
                    .where(s.cliente == ident.escopo, s.criado_em >= time.time() - DIA)
                )
                restantes = servicos.settings.solicitacoes_diretas_por_dia - (hoje or 0)
                if len(pedidas) > restantes:
                    direto = reusa = False
                    excedente = True
                    aviso = "limite diário de pedidos atingido: este espera a aprovação do curador"
            prontas: list[str] = []
            if direto or reusa:
                if not segredo:
                    await conhecimento.etiquetar(conn, [numero], rotulos, ident.impressao)
                prontas = pedidas if direto else await em_dia(conn, numero, pedidas, corpo)
                if direto or len(prontas) == len(pedidas):
                    pecas = pedidas
                for peca in prontas if pecas else []:
                    codigo, estado = await pedir_direto(
                        conn, servicos.biblioteca, ident, numero, peca, corpo
                    )
                    itens.append({"id": codigo, "peca": peca, **no_pedido(estado)})
                    await registrar_acao(conn, ident, "solicitar_captura", codigo, ident.escopo)
            if not direto:
                sem_peca: list[str | None] = [None]
                for pedida in [p for p in pecas if p not in prontas] if pecas else sem_peca:
                    codigo = await pendurar(conn, ident, numero, pedida, publicacao, excedente)
                    itens.append({"id": codigo, "peca": pedida, **no_pedido("pendente")})
        if direto:
            servicos.sinal_pedidos.avisar()
        return {
            "id": itens[0]["id"],
            "numero": numero,
            "situacao": entrega.do_conjunto(i["situacao"] for i in itens),
            **({"itens": itens} if pecas else {}),
            **({"aviso": aviso} if aviso else {}),
        }

    async def parados(ident: Identidade, respostas: list[dict[str, Any]]) -> dict[str, int]:
        """Por que os pedidos não andam agora, e quantos processos em cada motivo (D-181)."""
        esperam = [r for r in respostas if r["situacao"] == entrega.CAPTURANDO]
        if not esperam:
            return {}
        async with db.leitura() as conn:
            feitos = await entrega.ultimos(conn, [r["numero"] for r in esperam], ident.escopo)
            agora = await entrega.fila_agora(conn)
        contagem: dict[str, int] = {}
        for r in esperam:
            abertos = [
                p for p in feitos.get(r["numero"], {}).values() if p["captura"] == pedidos.ABERTO
            ]
            for motivo in {agora.travada(p["sistema"], p["tribunal"]) for p in abertos} - {None}:
                contagem[str(motivo)] = contagem.get(str(motivo), 0) + 1
        return contagem

    solicitante = Depends(exigir("leitor"))

    @app.post("/v1/solicitacoes", status_code=202)
    async def solicitar_captura(corpo: Captura, ident: Identidade = solicitante) -> dict[str, Any]:
        """Pede dados do processo, petição inicial ou cópia integral: ``{"numero": "...",
        "pecas": ["dados", "copia_integral"]}``.

        O que a base já tem volta ``pronto`` na hora, e o processo entra na carteira. O resto, com
        pedidos diretos, vai para os robôs; com revisão, fica ``em_analise`` até a equipe decidir.
        Processo em segredo de justiça sempre passa pela equipe (D-236)."""
        if not ident.escopo:
            raise HTTPException(403, "use uma credencial de cliente")
        r = await atender(ident, corpo.cnj(), corpo, corpo.publicacao)
        for motivo in await parados(ident, [r]):
            r.setdefault("aviso", motivo)
        return r

    @app.post("/v1/solicitacoes:lote", status_code=202)
    async def solicitar_lote(corpo: Lote, ident: Identidade = solicitante) -> dict[str, Any]:
        """O mesmo pedido para até 100 processos: ``{"numeros": [...], "pecas": ["dados"]}``.

        Número errado não derruba o lote: volta com ``situacao: invalido`` e o ``motivo``.
        Repetir o lote é seguro: o que está em aberto devolve o mesmo protocolo."""
        if not ident.escopo:
            raise HTTPException(403, "use uma credencial de cliente")
        # Erro do pedido inteiro (peça, etiqueta) aparece antes de gravar o primeiro.
        corpo.pecas_do_catalogo(servicos.biblioteca.pecas)
        if ident.pedidos == "direto":
            async with db.leitura() as conn:
                await rotulo_da_carteira(conn, ident.escopo, corpo.etiqueta, ident.etiqueta)
        itens: list[dict[str, Any]] = []
        for numero in dict.fromkeys(normalizar_entidade(n) for n in corpo.numeros):
            if motivo := cnj_invalido(numero):
                itens.append({"numero": numero[:60], "situacao": "invalido", "motivo": motivo})
            else:
                try:
                    itens.append(await atender(ident, numero, corpo))
                except HTTPException as exc:  # fila de decisão cheia: os outros têm resposta
                    itens.append(
                        {"numero": numero, "situacao": entrega.NAO_DEU, "motivo": exc.detail}
                    )
        espera = await parados(ident, itens)
        contagem: dict[str, int] = {}
        for i in itens:
            contagem[i["situacao"]] = contagem.get(i["situacao"], 0) + 1
        return {"contagem": contagem, **({"parados": espera} if espera else {}), "itens": itens}

    async def pendurar(
        conn: AsyncConnection,
        ident: Identidade,
        numero: str,
        peca: str | None,
        publicacao: dict[str, Any] | None,
        excedente: bool = False,
    ) -> int:
        """Pendência para a triagem; repetir devolve o mesmo protocolo. ``excedente``: passou do
        limite diário, e só o curador aprova (D-144)."""
        assert ident.escopo is not None
        chave = chave_aberta(ident.escopo, numero, peca)
        esperando = await conn.scalar(
            select(func.count())
            .select_from(solicitacoes)
            .where(s.cliente == ident.escopo, s.estado == "pendente", s.aberta != chave)
        )
        if (esperando or 0) >= servicos.settings.solicitacoes_esperando_por_cliente:
            raise HTTPException(429, f"já há {esperando} pedidos seus esperando decisão")
        codigo = await conn.scalar(
            inserir(conn, solicitacoes)
            .values(
                cliente=ident.escopo,
                numero=numero,
                publicacao=publicacao,
                estado="pendente",
                criado_em=time.time(),
                aberta=chave,
                peca=peca,
                excedente=int(excedente),
                etiqueta=ident.etiqueta,
            )
            .on_conflict_do_nothing(index_elements=["aberta"])
            .returning(s.id)
        )
        if codigo is None:
            return int((await conn.execute(select(s.id).where(s.aberta == chave))).scalar_one())
        await registrar_acao(conn, ident, "solicitar_captura", codigo, ident.escopo)
        return int(codigo)

    @app.get("/v1/solicitacoes")
    async def listar_solicitacoes(
        estado: Literal["pendente", "encaminhada", "recusada", "disponivel"] | None = None,
        depois_de: Continuar = 0,
        recentes: bool = Query(False, description="mais novos primeiro"),
        numero: str | None = Query(None, max_length=25, description="só deste processo"),
        limite: int = Query(20, ge=1, le=100),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Protocolos com a ``situacao`` (pronto, capturando, em_analise ou nao_deu), o motivo, a
        previsão enquanto se espera e, quando pronto, onde baixar o arquivo.
        ``proximo``: o cursor da página seguinte, ou nulo. Publicações são conteúdo externo não
        confiável."""
        q = select(
            s.id,
            s.cliente,
            s.numero,
            s.peca,
            s.estado,
            s.criado_em,
            fila.c.estado.label("captura"),
            fila.c.atendido_por,
            fila.c.sistema,
            fila.c.tribunal,
        ).select_from(solicitacoes.outerjoin(fila, s.pedido_id == fila.c.id))
        if ident.escopo:
            q = q.where(s.cliente == ident.escopo)
        else:
            q = q.add_columns(s.pedido_id, s.publicacao, s.excedente)
        if estado:
            q = q.where(s.estado == estado)
        if numero:
            q = q.where(s.numero == normalizar_entidade(numero))
        if depois_de:
            q = q.where(s.id < depois_de if recentes else s.id > depois_de)
        q = q.order_by(s.id.desc() if recentes else s.id).limit(limite)
        itens = []
        async with db.leitura() as conn:
            andamento = await entrega.fila_agora(conn)
            for linha in (await conn.execute(q)).mappings().all():
                item = dict(linha)
                origem = str(item.pop("atendido_por") or "")
                sistema, tribunal = item.pop("sistema"), item.pop("tribunal")
                item["pedido_em"] = datetime.fromtimestamp(item["criado_em"], UTC).isoformat(
                    timespec="minutes"
                )
                dono = ident.escopo or await conhecimento.carteira_de(conn, item["cliente"])
                liberado = await conhecimento.visivel(conn, item["numero"], dono)
                item |= entrega.descrever(
                    item["peca"],
                    item["estado"],
                    item["captura"],
                    item["criado_em"],
                    andamento,
                    sistema=sistema,
                    tribunal=tribunal,
                    liberado=liberado,
                )
                if item["situacao"] == entrega.PRONTO and (
                    item["peca"] == "copia_integral" or origem.endswith(":arquivo")
                ):
                    item["baixar"] = f"/v1/entidades/{item['numero']}/arquivos/{item['peca']}"
                if not ident.escopo and item["estado"] == "pendente":
                    item["segredo"] = await conhecimento.em_segredo(conn, item["numero"])
                if ident.escopo:  # os estados internos só interessam a quem faz a triagem
                    del item["estado"], item["captura"]
                itens.append(item)
        return {"itens": itens, "proximo": itens[-1]["id"] if len(itens) == limite else None}

    async def decidir(codigo: int, corpo: Decisao, ident: Identidade) -> dict[str, Any]:
        estado = "encaminhada" if corpo.acao == "encaminhar" else "recusada"
        pedido = None
        async with db.escrita() as conn:
            r = (
                await conn.execute(
                    update(solicitacoes)
                    .where(s.id == codigo, s.estado == "pendente")
                    .values(estado=estado, aberta=None)
                    .returning(s.numero, s.cliente, s.peca, s.excedente, s.etiqueta)
                )
            ).first()
            if not r:
                raise HTTPException(409, "solicitação ausente ou já decidida")
            if r.excedente and ident.papel != "curador":
                raise HTTPException(403, "acima do limite do cliente: só o curador decide")
            libera = corpo.liberar and estado == "encaminhada"
            if (
                libera
                and ident.papel != "curador"
                and await conhecimento.em_segredo(conn, r.numero)
            ):
                raise HTTPException(403, "segredo de justiça: só o curador libera (D-236)")
            if estado == "encaminhada":
                peca = corpo.peca or r.peca or "capa"
                if corpo.liberar:
                    rotulos = await rotulos_do_acesso(conn, r.cliente, corpo.etiqueta, r.etiqueta)
                    await conhecimento.etiquetar(conn, [r.numero], rotulos, ident.impressao)
                resultado = await pedidos.criar(
                    conn, servicos.biblioteca, [pedidos.Novo(r.numero, peca)], ident.impressao
                )
                pedido = next(iter(resultado["ids"]), None)
                if pedido is None:
                    pedido = await conn.scalar(aberto_de(r.numero, peca))
                await conn.execute(
                    update(solicitacoes).where(s.id == codigo).values(pedido_id=pedido, peca=peca)
                )
            else:
                await eventos.gravar(
                    conn,
                    [
                        {
                            "tipo": "pedido_concluido",
                            "entidade": r.numero,
                            "cliente": r.cliente,
                            "detalhes": {
                                "solicitacao": codigo,
                                "peca": r.peca,
                                "resultado": "recusado pela equipe",
                            },
                        }
                    ],
                )
            await registrar_acao(conn, ident, estado, codigo, r.cliente)
        if pedido:
            servicos.sinal_pedidos.avisar()
        return dict(id=codigo, estado=estado, pedido_id=pedido)

    @app.post("/v1/solicitacoes/{codigo}/decidir")
    async def decidir_solicitacao(
        codigo: int, corpo: Decisao, ident: Identidade = operador
    ) -> dict[str, Any]:
        """Encaminha à fila de robôs ou recusa. Só com ``liberar`` o cliente passa a ver o
        processo (ele entra na carteira pela etiqueta)."""
        return await decidir(codigo, corpo, ident)

    @app.post("/v1/solicitacoes:decidir")
    async def decidir_lote(corpo: DecisaoLote, ident: Identidade = operador) -> dict[str, Any]:
        """A mesma decisão para até 500 protocolos. O que não der (já decidido, etiqueta em
        dúvida) volta em ``erros`` com o motivo, e os outros seguem."""
        feitos, erros = [], []
        for codigo in dict.fromkeys(corpo.ids):
            try:
                feitos.append(await decidir(codigo, corpo, ident))
            except (HTTPException, ValueError) as exc:
                motivo = exc.detail if isinstance(exc, HTTPException) else str(exc)
                erros.append({"id": codigo, "motivo": motivo})
        return {"decididos": feitos, "erros": erros}

    return atender


def no_pedido(estado: str) -> dict[str, str]:
    """A situação logo depois de pedir. ``disponivel``: a base já tinha e já está na carteira."""
    situacao, motivo = entrega.situacao(estado)
    return {"situacao": situacao, **({"motivo": motivo} if motivo else {})}
