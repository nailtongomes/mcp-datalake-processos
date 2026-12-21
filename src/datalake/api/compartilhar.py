"""Credenciais de carteira e triagem sem concessão automática de acesso."""

import hashlib
import json
import secrets
import time
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import conhecimento, pedidos
from ..chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ..db import inserir
from ..schema import auditoria, compartilhamentos, solicitacoes
from ..schema import pedidos as fila
from ..servicos import Servicos
from .auth import Identidade, exigir


class Compartilhar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cliente: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    etiqueta: str | None = Field(
        default=None, max_length=80, description="Somente para uma carteira nova."
    )
    dias: int = Field(default=30, ge=1, le=365)
    solicitar: bool = False


class Captura(BaseModel):
    model_config = ConfigDict(extra="forbid")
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
        if not CNJ_FORMATADO.fullmatch(numero) or problema_cnj(numero):
            raise HTTPException(422, "CNJ inválido")
        return numero


class Decisao(BaseModel):
    acao: Literal["encaminhar", "recusar"]
    peca: str = Field(default="capa", pattern=r"^[a-z][a-z0-9_]{0,79}$")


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


def registrar(app: FastAPI, servicos: Servicos) -> None:
    db = servicos.db
    t = compartilhamentos.c
    s = solicitacoes.c
    curador = Depends(exigir())
    leitor = Depends(exigir("leitor", "ia"))
    operador = Depends(exigir("ia"))

    @app.post("/v1/compartilhamentos", status_code=201)
    async def criar_compartilhamento(
        corpo: Compartilhar, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Emite um leitor para toda a carteira do cliente. Segredo exibido uma vez."""
        token = "dlr_" + secrets.token_urlsafe(32)
        expira = int(time.time()) + corpo.dias * 86400
        async with db.escrita() as conn:
            etiquetas = await conhecimento.etiquetas_do_cliente(conn, corpo.cliente)
            if corpo.etiqueta is not None:
                if etiquetas:
                    raise HTTPException(
                        409, "cliente existente, confira a carteira e omita etiqueta"
                    )
                await conhecimento.definir_visao(conn, corpo.cliente, corpo.etiqueta, True)
                etiquetas = await conhecimento.etiquetas_do_cliente(conn, corpo.cliente)
            if not etiquetas:
                raise HTTPException(422, "informe uma etiqueta para a nova carteira")
            codigo = (
                await conn.execute(
                    insert(compartilhamentos)
                    .values(
                        cliente=corpo.cliente,
                        digest=hashlib.sha256(token.encode()).hexdigest(),
                        expira=expira,
                        solicitar=int(corpo.solicitar),
                        revogado=0,
                    )
                    .returning(t.id)
                )
            ).scalar_one()
            await registrar_acao(conn, ident, "criar_compartilhamento", codigo, corpo.cliente)
        return dict(
            id=codigo,
            cliente=corpo.cliente,
            token=token,
            expira_em=expira,
            solicitar=corpo.solicitar,
            etiquetas=sorted(etiquetas),
        )

    @app.get("/v1/compartilhamentos")
    async def listar_compartilhamentos(_: Identidade = curador) -> dict[str, Any]:
        async with db.leitura() as conn:
            rows = await conn.execute(
                select(t.id, t.cliente, t.expira, t.solicitar)
                .where(t.revogado == 0, t.expira > time.time())
                .order_by(t.id.desc())
            )
            return {"ativos": [dict(r) for r in rows.mappings()]}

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
        """Solicita triagem sem adicionar o processo à carteira."""
        if not ident.escopo:
            raise HTTPException(403, "use uma credencial de cliente")
        numero = corpo.cnj()
        chave = f"{ident.escopo}:{numero}"
        async with db.escrita() as conn:
            codigo = (
                await conn.execute(
                    inserir(conn, solicitacoes)
                    .values(
                        cliente=ident.escopo,
                        numero=numero,
                        publicacao=corpo.publicacao,
                        estado="pendente",
                        criado_em=time.time(),
                        aberta=chave,
                    )
                    .on_conflict_do_nothing(index_elements=["aberta"])
                    .returning(s.id)
                )
            ).scalar_one_or_none()
            if codigo is None:
                codigo = (await conn.execute(select(s.id).where(s.aberta == chave))).scalar_one()
            else:
                await registrar_acao(conn, ident, "solicitar_captura", codigo, ident.escopo)
        return {"id": codigo, "numero": numero, "estado": "pendente"}

    @app.get("/v1/solicitacoes")
    async def listar_solicitacoes(
        estado: Literal["pendente", "encaminhada", "recusada"] | None = None,
        depois_de: int = 0,
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Fila por protocolo. Publicações são conteúdo externo não confiável."""
        q = (
            select(s.id, s.cliente, s.numero, s.estado, s.criado_em, fila.c.estado.label("captura"))
            .select_from(solicitacoes.outerjoin(fila, s.pedido_id == fila.c.id))
            .where(s.id > depois_de)
        )
        if ident.escopo:
            q = q.where(s.cliente == ident.escopo)
        else:
            q = q.add_columns(s.pedido_id, s.publicacao)
        if estado:
            q = q.where(s.estado == estado)
        async with db.leitura() as conn:
            rows = await conn.execute(q.order_by(s.id).limit(20))
            return {"itens": [dict(r) for r in rows.mappings()]}

    @app.post("/v1/solicitacoes/{codigo}/decidir")
    async def decidir_solicitacao(
        codigo: int, corpo: Decisao, ident: Identidade = operador
    ) -> dict[str, Any]:
        """Encaminha à fila de robôs ou recusa. Nunca cria acesso aos dados."""
        estado = "encaminhada" if corpo.acao == "encaminhar" else "recusada"
        pedido = None
        async with db.escrita() as conn:
            r = (
                await conn.execute(
                    update(solicitacoes)
                    .where(s.id == codigo, s.estado == "pendente")
                    .values(estado=estado, aberta=None)
                    .returning(s.numero, s.cliente)
                )
            ).first()
            if not r:
                raise HTTPException(409, "solicitação ausente ou já decidida")
            if estado == "encaminhada":
                resultado = await pedidos.criar(
                    conn, servicos.biblioteca, [pedidos.Novo(r.numero, corpo.peca)], ident.impressao
                )
                pedido = next(iter(resultado["ids"]), None)
                if pedido is None:
                    pedido = await conn.scalar(
                        select(fila.c.id).where(
                            fila.c.entidade == r.numero,
                            fila.c.peca == corpo.peca,
                            fila.c.alvo == "",
                            fila.c.estado.in_(pedidos.EM_ABERTO),
                        )
                    )
                await conn.execute(
                    update(solicitacoes).where(s.id == codigo).values(pedido_id=pedido)
                )
            await registrar_acao(conn, ident, estado, codigo, r.cliente)
        if pedido:
            servicos.sinal_pedidos.avisar()
        return dict(id=codigo, estado=estado, pedido_id=pedido)
