"""Rotas de quem desenvolve: coletores (D-121) e pacote de amostras (D-120)."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, update
from starlette.background import BackgroundTask

from .. import amostras, coletores
from ..chaves import normalizar_entidade
from ..schema import links_amostras
from ..servicos import Servicos
from .auth import Identidade, bearer, exigir, ip_de

PREFIXO = "dla_"
ROTA_PACOTE = "/v1/amostras/pacote"
Auditar = Callable[..., Awaitable[None]]


class ColetorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    codigo: str = Field(max_length=coletores.MAX_CODIGO)
    descricao: str = Field(min_length=5, max_length=2000, description="o que busca e de onde")
    acesso: Literal["publica", "privada"] = Field(description="privada: a fonte pede credencial")
    fonte: str | None = Field(
        default=None, pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$", description="a fonte no Datalake"
    )
    arquivo: str | None = Field(
        default=None, max_length=96, description="nome do arquivo; vazio: <nome>.py"
    )
    uso: str | None = Field(default=None, max_length=1000, description="linha de comando")


class VersaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versao: int = Field(ge=1)


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    horas: int = Field(default=24, ge=1, le=72)


def _digest(chave: str) -> str:
    return hashlib.sha256(chave.encode()).hexdigest()


def registrar(app: FastAPI, servicos: Servicos, auditar: Auditar) -> None:
    db = servicos.db
    leitura = Depends(exigir("robo", "ia"))
    escrita = Depends(exigir("ia"))
    curador = Depends(exigir("curador"))
    um_por_vez = asyncio.Lock()

    # --- Coletores ------------------------------------------------------------------------

    @app.get("/v1/coletores", tags=["coletores"])
    async def listar_coletores(ident: Identidade = leitura) -> dict[str, Any]:
        """Scripts de obtenção de dados: os seus e os padrões. Rodam na máquina de quem usa."""
        async with db.leitura() as conn:
            return {
                "coletores": await coletores.listar(conn, rascunhos=ident.papel != "robo"),
            }

    @app.get("/v1/coletores/{nome}", tags=["coletores"])
    async def ver_coletor(
        nome: str, versao: int | None = Query(None, ge=1), ident: Identidade = leitura
    ) -> dict[str, Any]:
        """O coletor com o código, as variáveis que ele lê e o histórico de versões."""
        async with db.leitura() as conn:
            return await coletores.obter(conn, nome, versao, rascunhos=ident.papel != "robo")

    @app.get("/v1/coletores/{nome}/codigo", tags=["coletores"], response_class=PlainTextResponse)
    async def baixar_coletor(
        nome: str, versao: int | None = Query(None, ge=1), ident: Identidade = leitura
    ) -> PlainTextResponse:
        """Só o arquivo, para salvar com ``curl -o``."""
        async with db.leitura() as conn:
            c = await coletores.obter(conn, nome, versao, rascunhos=ident.papel != "robo")
        return PlainTextResponse(
            c["codigo"],
            headers={
                "Content-Disposition": f'attachment; filename="{c["arquivo"]}"',
                "X-Coletor-Versao": str(c["versao"]),
                "X-Coletor-Sha256": c["sha"],
            },
        )

    @app.put("/v1/coletores/{nome}", tags=["coletores"])
    async def salvar_coletor(
        nome: str, corpo: ColetorIn, ident: Identidade = escrita
    ) -> dict[str, Any]:
        """Guarda uma versão nova. Do curador já vale; da IA fica em rascunho até ele aprovar."""
        async with db.escrita() as conn:
            r = await coletores.salvar(
                conn,
                nome=nome,
                quem=ident.impressao,
                aprovado=ident.papel == "curador",
                **corpo.model_dump(),
            )
        await auditar(servicos, ident, "salvar_coletor", f"{nome}@{r['versao']}", r)
        return r

    @app.post("/v1/coletores/{nome}/aprovar", tags=["coletores"])
    async def aprovar_coletor(
        nome: str, corpo: VersaoIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        async with db.escrita() as conn:
            await coletores.aprovar(conn, nome, corpo.versao, ident.impressao)
        await auditar(servicos, ident, "aprovar_coletor", f"{nome}@{corpo.versao}")
        return {"nome": nome, "versao": corpo.versao, "situacao": "aprovado"}

    @app.post("/v1/coletores/{nome}/arquivar", tags=["coletores"])
    async def arquivar_coletor(nome: str, ident: Identidade = curador) -> dict[str, Any]:
        """Tira da lista. As versões ficam guardadas; salvar de novo traz o nome de volta."""
        async with db.escrita() as conn:
            await coletores.arquivar(conn, nome)
        await auditar(servicos, ident, "arquivar_coletor", nome)
        return {"nome": nome, "arquivado": True}

    # --- Amostras -------------------------------------------------------------------------

    @app.post("/v1/amostras/links", status_code=201, tags=["amostras"])
    async def criar_link_amostras(corpo: LinkIn, ident: Identidade = curador) -> dict[str, Any]:
        """Link do dia. A chave aparece só aqui; o banco guarda o resumo dela."""
        agora = time.time()
        chave = PREFIXO + secrets.token_urlsafe(32)
        async with db.escrita() as conn:
            codigo = await conn.scalar(
                insert(links_amostras)
                .returning(links_amostras.c.id)
                .values(
                    digest=_digest(chave),
                    autor=ident.impressao,
                    criado_em=agora,
                    expira=agora + corpo.horas * 3600,
                )
            )
        await auditar(servicos, ident, "link_amostras", str(codigo), {"horas": corpo.horas})
        return {
            "id": codigo,
            # Depois do #: não vai para log de servidor nem de proxy se alguém abrir o link.
            "caminho": f"{ROTA_PACOTE}#{chave}",
            "expira_em": agora + corpo.horas * 3600,
        }

    @app.get("/v1/amostras/links", tags=["amostras"])
    async def listar_links_amostras(_: Identidade = curador) -> dict[str, Any]:
        t = links_amostras.c
        async with db.leitura() as conn:
            linhas = await conn.execute(
                select(t.id, t.criado_em, t.expira, t.usos, t.ultimo_uso)
                .where(t.revogado == 0, t.expira > time.time())
                .order_by(t.id.desc())
            )
            return {"links": [dict(r) for r in linhas.mappings()]}

    @app.post("/v1/amostras/links/{codigo}/revogar", tags=["amostras"])
    async def revogar_link_amostras(codigo: int, ident: Identidade = curador) -> dict[str, Any]:
        t = links_amostras.c
        async with db.escrita() as conn:
            feito = await conn.execute(
                update(links_amostras).where(t.id == codigo, t.revogado == 0).values(revogado=1)
            )
        if not feito.rowcount:
            raise HTTPException(404, "link inexistente ou já revogado")
        await auditar(servicos, ident, "revogar_link_amostras", str(codigo))
        return {"id": codigo, "revogado": True}

    async def quem_baixa(request: Request, _credencial: object = bearer) -> str:
        """A chave do link serve só para esta rota; fora ela, o token do curador."""
        esquema, _, chave = request.headers.get("authorization", "").partition(" ")
        chave = chave.strip()
        if esquema.lower() != "bearer" or not chave:
            raise HTTPException(
                401, 'envie o que vem depois de # como "Authorization: Bearer <chave>"'
            )
        if not chave.startswith(PREFIXO):
            ident: Identidade = await exigir("curador")(request)
            return ident.impressao
        t = links_amostras.c
        async with db.escrita() as conn:
            linha = (
                await conn.execute(
                    select(t.id, t.expira).where(t.digest == _digest(chave), t.revogado == 0)
                )
            ).first()
            if linha is not None and linha.expira > time.time():
                await conn.execute(
                    update(links_amostras)
                    .where(t.id == linha.id)
                    .values(usos=t.usos + 1, ultimo_uso=time.time())
                )
                return f"link:{linha.id}"
        request.app.state.medidor.falha_autenticacao(ip_de(request))
        raise HTTPException(
            401,
            "link vencido: gere outro no painel, em Scripts, Amostras"
            if linha is not None
            else "link inválido ou revogado",
        )

    @app.get(ROTA_PACOTE, tags=["amostras"], response_class=FileResponse)
    async def pacote_amostras(
        numeros: list[str] = Query(default_factory=list, max_length=100, description="só estes"),
        por_formato: int = Query(amostras.POR_FORMATO, ge=1, le=20),
        processos: int = Query(amostras.MAX_PROCESSOS, ge=1, le=300),
        quem: str = Depends(quem_baixa),
    ) -> FileResponse:
        """Zip com um recorte do banco (processos inteiros, **sem máscara**), a biblioteca que
        está valendo e um manifesto. Abra com ``datalake amostras``."""
        if um_por_vez.locked():
            raise HTTPException(429, "outro pacote está sendo montado", {"Retry-After": "15"})
        async with um_por_vez:
            try:
                arquivo = await asyncio.to_thread(
                    amostras.montar,
                    servicos.settings,
                    servicos.biblioteca,
                    numeros=list(dict.fromkeys(normalizar_entidade(n) for n in numeros)),
                    por_formato=por_formato,
                    maximo=processos,
                )
            except amostras.SemAmostras as exc:
                raise HTTPException(404, str(exc)) from exc
        await auditar(
            servicos,
            Identidade("amostras", None, quem, quem),
            "baixar_amostras",
            None,
            {"numeros": numeros[:20], "bytes": arquivo.stat().st_size},
        )
        return FileResponse(
            arquivo,
            media_type="application/zip",
            filename="amostras.zip",
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(amostras.descartar, arquivo.parent),
        )
