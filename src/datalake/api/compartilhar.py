"""Credenciais de carteira e triagem sem concessão automática de acesso."""

import hashlib
import json
import secrets
import time
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import conhecimento, pedidos
from ..biblioteca import Biblioteca, Peca
from ..chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ..db import inserir
from ..schema import auditoria, compartilhamentos, solicitacoes, visoes
from ..schema import pedidos as fila
from ..servicos import Servicos
from .auth import PEDIDOS, Identidade, exigir

Modo = Literal["nao", "revisar", "direto"]
# "dados do processo" é o que o cliente diz; os robôs capturam capa e andamentos.
ATALHOS = {"dados": ("capa", "movimentos")}
DIA = 86_400
# Quanto tempo o que a base já tem serve de resposta ao pedido direto. A petição não muda.
VALE_POR = {"peticao_inicial": None}
VALE_PADRAO = 7 * DIA
SITUACOES = {
    pedidos.ABERTO: "capturando",
    pedidos.RESERVADO: "capturando",
    pedidos.ATENDIDO: "pronto",
    pedidos.SEM_ACESSO: "sem acesso (sigilo ou segredo de justiça)",
    pedidos.INEXISTENTE: "não existe neste processo",
    pedidos.NAO_LOCALIZADO: "processo não localizado nos sistemas",
}


class Compartilhar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cliente: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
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
        description="nao; revisar: a equipe aprova cada pedido; direto: vai para os robôs",
    )
    solicitar: bool = Field(default=False, description="0.5.0: true equivale a pedidos=revisar")

    def modo(self) -> str:
        return self.pedidos or ("revisar" if self.solicitar else "nao")


class Alterar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dias: int | None = Field(default=None, ge=1, le=365, description="renova a partir de hoje")
    pedidos: Modo | None = None
    nome: str | None = Field(default=None, max_length=80)


class Captura(BaseModel):
    model_config = ConfigDict(extra="forbid")
    numero: str | None = Field(default=None, max_length=25)
    publicacao: dict[str, Any] | None = None
    pecas: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="dados, peticao_inicial, copia_integral ou outra peça do catálogo",
    )
    etiqueta: str | None = Field(
        default=None, max_length=80, description="pedido direto: em qual etiqueta sua entra"
    )
    atualizar: bool = Field(default=False, description="captura de novo mesmo se já houver")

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
        if not CNJ_FORMATADO.fullmatch(numero) or problema_cnj(numero):
            raise HTTPException(422, "CNJ inválido")
        return numero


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


async def rotulo_da_carteira(conn: AsyncConnection, cliente: str, pedida: str | None) -> str | None:
    """A etiqueta que faz o processo aparecer para o cliente. ``None``: visão geral, já vê."""
    minhas = sorted(await conhecimento.etiquetas_do_cliente(conn, cliente))
    if pedida:
        rotulo = conhecimento.normalizar_etiqueta(pedida)
        if rotulo not in minhas:
            raise HTTPException(422, f"etiqueta fora da carteira: use {', '.join(minhas)}")
        return rotulo
    if (await conhecimento.carteira_de(conn, cliente)).geral:
        return None
    if len(minhas) != 1:
        raise HTTPException(422, f"diga a etiqueta: uma de {', '.join(minhas) or 'nenhuma'}")
    return minhas[0]


async def pedir_direto(
    conn: AsyncConnection,
    bib: Biblioteca,
    ident: Identidade,
    numero: str,
    peca: str,
    atualizar: bool,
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
    vale = VALE_POR.get(peca, VALE_PADRAO)
    limite = None if atualizar else agora if vale is None else float(vale)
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


def chave_aberta(cliente: str, numero: str, peca: str | None) -> str:
    """Uma pendência por cliente, processo e peça. Sem peça é a chave da 0.5.0."""
    texto = f"{cliente}:{numero}" + (f":{peca}" if peca else "")
    return texto if len(texto) <= 120 else hashlib.sha256(texto.encode()).hexdigest()


def aberto_de(numero: str, peca: str) -> Any:
    f = fila.c
    return select(f.id).where(
        f.entidade == numero, f.peca == peca, f.alvo == "", f.estado.in_(pedidos.EM_ABERTO)
    )


def registrar(app: FastAPI, servicos: Servicos) -> None:
    db = servicos.db
    t = compartilhamentos.c
    s = solicitacoes.c
    curador = Depends(exigir())
    leitor = Depends(exigir("leitor", "ia"))
    operador = Depends(exigir("ia"))

    async def definir_acesso(conn: AsyncConnection, corpo: Compartilhar) -> bool:
        """Cria a carteira do cliente novo ou confere a do existente. Devolve se é geral.

        Só amplia um cliente que já existe quando o pedido é explícito (``acesso=geral``):
        etiqueta diferente da que ele tem é, quase sempre, nome de cliente trocado."""
        cliente = corpo.cliente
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
        carteira ``cliente_acme``; ``"acesso": "geral"`` abre a base. Segredo exibido uma vez."""
        token = "dlr_" + secrets.token_urlsafe(32)
        expira = int(time.time()) + corpo.dias * 86400
        async with db.escrita() as conn:
            geral = await definir_acesso(conn, corpo)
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
                    )
                    .returning(t.id)
                )
            ).scalar_one()
            await registrar_acao(conn, ident, "criar_compartilhamento", codigo, corpo.cliente)
        return dict(
            id=codigo,
            cliente=corpo.cliente,
            nome=corpo.nome,
            token=token,
            expira_em=expira,
            solicitar=corpo.modo() != "nao",
            pedidos=corpo.modo(),
            acesso="geral" if geral else "etiqueta",
            etiquetas=sorted(etiquetas),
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
        desde que o serviço subiu."""
        agora = time.time()
        async with db.leitura() as conn:
            gerais = set(
                await conn.scalars(
                    select(visoes.c.cliente).where(visoes.c.etiqueta == conhecimento.GERAL)
                )
            )
            rows = (
                await conn.execute(
                    select(t.id, t.cliente, t.expira, t.solicitar, t.nome, t.digest)
                    .where(t.revogado == 0)
                    .order_by(t.id.desc())
                )
            ).all()
        medidos = app.state.medidor.tokens
        saida: dict[str, Any] = {"ativos": [], "vencidos": []}
        for r in rows:
            uso = medidos.get(f"token:{r.digest[:10]}")
            saida["ativos" if r.expira > agora else "vencidos"].append(
                {
                    "id": r.id,
                    "cliente": r.cliente,
                    "nome": r.nome,
                    "expira": r.expira,
                    "solicitar": int(r.solicitar > 0),
                    "pedidos": PEDIDOS[r.solicitar],
                    "acesso": "geral" if r.cliente in gerais else "etiqueta",
                    "usos": uso.n if uso else 0,
                }
            )
        return saida

    @app.patch("/v1/compartilhamentos/{codigo}")
    async def alterar_compartilhamento(
        codigo: int, corpo: Alterar, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Renova, muda o modo de pedidos ou o nome sem trocar o token do cliente."""
        valores: dict[str, Any] = {}
        if corpo.dias is not None:
            valores["expira"] = int(time.time()) + corpo.dias * DIA
        if corpo.pedidos is not None:
            valores["solicitar"] = PEDIDOS.index(corpo.pedidos)
        if corpo.nome is not None:
            valores["nome"] = corpo.nome
        if not valores:
            raise HTTPException(422, "informe dias, pedidos ou nome")
        async with db.escrita() as conn:
            r = (
                await conn.execute(
                    update(compartilhamentos)
                    .where(t.id == codigo, t.revogado == 0)
                    .values(**valores)
                    .returning(t.cliente, t.expira, t.solicitar, t.nome)
                )
            ).first()
            if r is None:
                raise HTTPException(404, "credencial não encontrada")
            await registrar_acao(conn, ident, "alterar_compartilhamento", codigo, r.cliente)
        return {
            "id": codigo,
            "cliente": r.cliente,
            "nome": r.nome,
            "expira_em": r.expira,
            "pedidos": PEDIDOS[r.solicitar],
        }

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
            await registrar_acao(conn, ident, "revogar_compartilhamento", codigo, cliente)
        return {"revogado": codigo}

    @app.post("/v1/solicitacoes", status_code=202)
    async def solicitar_captura(
        corpo: Captura, ident: Identidade = Depends(exigir("leitor"))
    ) -> dict[str, Any]:
        """Pede dados do processo, petição inicial ou cópia integral: ``{"numero": "...",
        "pecas": ["dados", "copia_integral"]}``.

        Credencial com pedidos diretos: vai para os robôs e o processo entra na carteira.
        Com revisão: fica pendente até a equipe decidir, sem mudar o que o cliente vê."""
        if not ident.escopo:
            raise HTTPException(403, "use uma credencial de cliente")
        numero = corpo.cnj()
        pecas = corpo.pecas_do_catalogo(servicos.biblioteca.pecas)
        direto = ident.pedidos == "direto"
        aviso = None
        itens = []
        async with db.escrita() as conn:
            if direto:
                pecas = pecas or list(ATALHOS["dados"])
                hoje = await conn.scalar(
                    select(func.count())
                    .select_from(solicitacoes)
                    .where(s.cliente == ident.escopo, s.criado_em >= time.time() - DIA)
                )
                if (hoje or 0) + len(pecas) > servicos.settings.solicitacoes_diretas_por_dia:
                    direto = False
                    aviso = "limite diário de pedidos diretos atingido: este vai para a revisão"
            if direto:
                rotulo = await rotulo_da_carteira(conn, ident.escopo, corpo.etiqueta)
                if rotulo:
                    await conhecimento.etiquetar(conn, [numero], [rotulo], ident.impressao)
                for peca in pecas:
                    codigo, estado = await pedir_direto(
                        conn, servicos.biblioteca, ident, numero, peca, corpo.atualizar
                    )
                    itens.append({"id": codigo, "peca": peca, "estado": estado})
                    await registrar_acao(conn, ident, "solicitar_captura", codigo, ident.escopo)
            else:
                sem_peca: list[str | None] = [None]
                for pedida in pecas or sem_peca:
                    codigo = await pendurar(conn, ident, numero, pedida, corpo.publicacao)
                    itens.append({"id": codigo, "peca": pedida, "estado": "pendente"})
        if direto:
            servicos.sinal_pedidos.avisar()
        estados = {i["estado"] for i in itens}
        return {
            "id": itens[0]["id"],
            "numero": numero,
            "estado": next(e for e in ("pendente", "encaminhada", "disponivel") if e in estados),
            **({"itens": itens} if pecas else {}),
            **({"aviso": aviso} if aviso else {}),
        }

    async def pendurar(
        conn: AsyncConnection,
        ident: Identidade,
        numero: str,
        peca: str | None,
        publicacao: dict[str, Any] | None,
    ) -> int:
        """Pendência para a triagem; repetir devolve o mesmo protocolo."""
        assert ident.escopo is not None
        chave = chave_aberta(ident.escopo, numero, peca)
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
        depois_de: int = 0,
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Protocolos com a ``situacao`` em palavras e, quando pronto, onde baixar o arquivo.
        Publicações são conteúdo externo não confiável."""
        q = (
            select(
                s.id,
                s.cliente,
                s.numero,
                s.peca,
                s.estado,
                s.criado_em,
                fila.c.estado.label("captura"),
                fila.c.atendido_por,
            )
            .select_from(solicitacoes.outerjoin(fila, s.pedido_id == fila.c.id))
            .where(s.id > depois_de)
        )
        if ident.escopo:
            q = q.where(s.cliente == ident.escopo)
        else:
            q = q.add_columns(s.pedido_id, s.publicacao)
        if estado:
            q = q.where(s.estado == estado)
        itens = []
        async with db.leitura() as conn:
            for linha in (await conn.execute(q.order_by(s.id).limit(20))).mappings().all():
                item = dict(linha)
                origem = str(item.pop("atendido_por") or "")
                item["situacao"] = situacao(item["estado"], item["captura"])
                if item["situacao"] == "pronto":
                    dono = ident.escopo or await conhecimento.carteira_de(conn, item["cliente"])
                    if not await conhecimento.visivel(conn, item["numero"], dono):
                        item["situacao"] = "pronto, aguardando liberação na carteira"
                    elif item["peca"] == "copia_integral" or origem.endswith(":arquivo"):
                        item["baixar"] = f"/v1/entidades/{item['numero']}/arquivos/{item['peca']}"
                itens.append(item)
        return {"itens": itens}

    @app.post("/v1/solicitacoes/{codigo}/decidir")
    async def decidir_solicitacao(
        codigo: int, corpo: Decisao, ident: Identidade = operador
    ) -> dict[str, Any]:
        """Encaminha à fila de robôs ou recusa. Só com ``liberar`` o cliente passa a ver o
        processo (ele entra na carteira pela etiqueta)."""
        estado = "encaminhada" if corpo.acao == "encaminhar" else "recusada"
        pedido = None
        async with db.escrita() as conn:
            r = (
                await conn.execute(
                    update(solicitacoes)
                    .where(s.id == codigo, s.estado == "pendente")
                    .values(estado=estado, aberta=None)
                    .returning(s.numero, s.cliente, s.peca)
                )
            ).first()
            if not r:
                raise HTTPException(409, "solicitação ausente ou já decidida")
            if estado == "encaminhada":
                peca = corpo.peca or r.peca or "capa"
                if corpo.liberar:
                    rotulo = await rotulo_da_carteira(conn, r.cliente, corpo.etiqueta)
                    if rotulo:
                        await conhecimento.etiquetar(conn, [r.numero], [rotulo], ident.impressao)
                resultado = await pedidos.criar(
                    conn, servicos.biblioteca, [pedidos.Novo(r.numero, peca)], ident.impressao
                )
                pedido = next(iter(resultado["ids"]), None)
                if pedido is None:
                    pedido = await conn.scalar(aberto_de(r.numero, peca))
                await conn.execute(
                    update(solicitacoes).where(s.id == codigo).values(pedido_id=pedido, peca=peca)
                )
            await registrar_acao(conn, ident, estado, codigo, r.cliente)
        if pedido:
            servicos.sinal_pedidos.avisar()
        return dict(id=codigo, estado=estado, pedido_id=pedido)


def situacao(estado: str, captura: str | None) -> str:
    """O estado interno em palavras de cliente."""
    if estado == "pendente":
        return "em análise"
    if estado == "recusada":
        return "recusada"
    if estado == "disponivel":
        return "pronto"
    return SITUACOES.get(captura or pedidos.ABERTO, "não foi possível capturar")
