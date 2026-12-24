"""Rotas do webhook do cliente (D-212): onde o sistema dele recebe o aviso de mudança."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .. import webhooks
from ..erros import Conflito, NaoEncontrado
from ..schema import webhooks as tabela
from ..servicos import Servicos
from .auth import Identidade, exigir
from .consumo import CLIENTE, dono_de

SEM_WEBHOOK = "nenhum webhook cadastrado: informe a url em PUT /v1/webhook"


class WebhookIn(BaseModel):
    """O que não vier fica como está."""

    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(
        default=None, max_length=2048, description="https://, sem usuário nem senha"
    )
    por_aviso: int | None = Field(
        default=None,
        ge=1,
        le=webhooks.POR_AVISO_MAXIMO,
        description=f"processos em cada chamada; padrão {webhooks.POR_AVISO}",
    )
    pausado: bool | None = Field(
        default=None, description="true para; false volta, a contar de agora"
    )
    trocar_segredo: bool = Field(default=False, description="o anterior deixa de valer")


def _ver(linha: Any) -> dict[str, Any]:
    return {
        "cliente": linha.cliente,
        "url": linha.url,
        "por_aviso": linha.por_aviso,
        "pausado": linha.pausado_em is not None,
        "ultimo_em": linha.ultimo_em,
        "erro": linha.erro,
    }


def registrar(app: FastAPI, servicos: Servicos, auditar: Callable[..., Awaitable[None]]) -> None:
    db, despachante = servicos.db, servicos.webhooks
    quem = Depends(exigir("leitor", "ia"))

    @app.get("/v1/webhook", tags=["consumo"])
    async def ver_webhook(
        cliente: str | None = Query(None, pattern=CLIENTE), ident: Identidade = quem
    ) -> dict[str, Any]:
        """O webhook do cliente; para a equipe, sem ``cliente``, o de todos. ``erro`` é o motivo de
        o mensageiro ter recusado o endereço. ``ligado: false``: o serviço não tem mensageiro."""
        q = select(tabela).order_by(tabela.c.cliente)
        if so := ident.escopo or cliente:
            q = q.where(tabela.c.cliente == so)
        async with db.leitura() as conn:
            linhas = (await conn.execute(q)).all()
        return {"ligado": despachante.ligado, "itens": [_ver(x) for x in linhas]}

    @app.put("/v1/webhook", tags=["consumo"])
    async def definir_webhook(
        corpo: WebhookIn,
        cliente: str | None = Query(None, pattern=CLIENTE),
        ident: Identidade = quem,
    ) -> dict[str, Any]:
        """Cadastra ou muda o endereço que recebe os avisos (um por cliente).

        O ``segredo`` só aparece aqui, quando nasce ou é trocado: com ele o seu sistema confere a
        assinatura (padrão Standard Webhooks). Os avisos começam de agora. Confira a entrega em
        ``POST /v1/webhook:testar``."""
        dono = dono_de(ident, cliente)
        if corpo.url is not None and (motivo := webhooks.problema_da_url(corpo.url)):
            raise ValueError(f"url: {motivo}")
        async with db.escrita() as conn:
            if dono not in await webhooks.com_acesso(conn, despachante.fixos()):
                raise ValueError("este cliente não tem acesso ativo: crie o acesso dele antes")
            linha, segredo = await webhooks.definir(
                conn,
                dono,
                url=corpo.url,
                por_aviso=corpo.por_aviso,
                pausado=corpo.pausado,
                trocar_segredo=corpo.trocar_segredo,
                autor=ident.impressao,
            )
        mudou = sorted(corpo.model_dump(exclude_none=True, exclude_defaults=True))
        await auditar(servicos, ident, "definir_webhook", dono, {"mudou": mudou})
        return {
            "ligado": despachante.ligado,
            **_ver(linha),
            **({"segredo": segredo} if segredo else {}),
        }

    @app.delete("/v1/webhook", tags=["consumo"])
    async def remover_webhook(
        cliente: str | None = Query(None, pattern=CLIENTE), ident: Identidade = quem
    ) -> dict[str, Any]:
        dono = dono_de(ident, cliente)
        async with db.escrita() as conn:
            removido = await webhooks.remover(conn, dono)
        if not removido:
            raise NaoEncontrado(SEM_WEBHOOK)
        await auditar(servicos, ident, "remover_webhook", dono)
        return {"removido": dono}

    @app.post("/v1/webhook:testar", tags=["consumo"])
    async def testar_webhook(
        cliente: str | None = Query(None, pattern=CLIENTE), ident: Identidade = quem
    ) -> dict[str, Any]:
        """Manda um aviso de teste (``"evento": "teste"``) ao endereço cadastrado e espera até 10
        segundos para dizer se ele foi entregue."""
        dono = dono_de(ident, cliente)
        if not despachante.ligado:
            raise Conflito("o serviço ainda não tem mensageiro: fale com a equipe")
        async with db.leitura() as conn:
            linha = await webhooks.ler(conn, dono)
        if linha is None:
            raise NaoEncontrado(SEM_WEBHOOK)
        try:
            return await despachante.testar(linha)
        except webhooks.Fora as exc:
            raise HTTPException(502, str(exc)) from exc
