"""Rotas do que muda em produção sem imagem nova: regras de indicador (D-125) e script local
superado (D-133)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, ConfigDict, Field

from .. import regras
from ..servicos import Servicos
from .auth import Identidade, exigir


class RegraIn(BaseModel):
    """Uma regra, com os mesmos campos do ``pacote.json``. O texto comparado vem em minúsculas e
    sem acento."""

    model_config = ConfigDict(extra="forbid")
    padrao: str = Field(max_length=regras.MAX_PADRAO, description="expressão, sem acento")
    valor: str | None = Field(default=None, max_length=80, description="vazio: sim")
    ignorar: str | None = Field(default=None, max_length=regras.MAX_PADRAO)
    em: list[str] | None = Field(default=None, max_length=10, description="movimentos, publicacoes")
    trecho: Literal["dispositivo"] | None = Field(
        default=None, description="só na parte que decide"
    )
    ignorar_tipo: str | None = Field(
        default=None, max_length=regras.MAX_PADRAO, description="tipo de documento em que não vale"
    )


class DefinicaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    regras: list[RegraIn] = Field(min_length=1, max_length=regras.MAX_REGRAS)
    escolha: Literal["recente", "ordem"] | None = Field(
        default=None, description="entre vários achados: o mais recente ou a regra de cima"
    )


class TesteIn(DefinicaoIn):
    texto: str | None = Field(default=None, max_length=200_000, description="testar só neste texto")
    lista: str = Field(default="publicacoes", max_length=40)
    tipo: str | None = Field(default=None, max_length=200, description="tipo do documento")
    numero: str | None = Field(default=None, max_length=60, description="CNJ do processo do texto")
    ultimas: int = Field(default=300, ge=0, le=regras.MAX_FICHAS, description="fichas da base")


class PropostaIn(DefinicaoIn):
    motivo: str = Field(min_length=5, max_length=2000)
    ultimas: int = Field(default=300, ge=1, le=regras.MAX_FICHAS)


class DecisaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acao: Literal["aprovar", "recusar"]


class ArquivarIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aplicar: bool = False


def registrar(
    app: FastAPI,
    servicos: Servicos,
    auditar: Callable[..., Awaitable[None]],
    publicador: Any,
) -> None:
    db = servicos.db
    ia = Depends(exigir("ia"))

    def _definicao(corpo: DefinicaoIn, indicador: str) -> dict[str, Any]:
        dados = {
            "regras": [r.model_dump(exclude_none=True) for r in corpo.regras],
            "escolha": corpo.escolha,
        }
        return regras.conferir(servicos.biblioteca, indicador, dados)

    @app.get("/v1/indicadores/regras", tags=["biblioteca"])
    async def listar_regras(_: Identidade = ia) -> dict[str, Any]:
        """Os indicadores, de onde vem a regra em uso e o que espera decisão."""
        async with db.leitura() as conn:
            return {"indicadores": await regras.listar(conn, servicos.biblioteca)}

    @app.get("/v1/indicadores/regras/{indicador}", tags=["biblioteca"])
    async def ver_regras(indicador: str, _: Identidade = ia) -> dict[str, Any]:
        """As regras em uso, as do pacote e o histórico de versões."""
        async with db.leitura() as conn:
            return await regras.detalhe(conn, servicos.biblioteca, indicador)

    @app.post("/v1/indicadores/regras/{indicador}/testar", tags=["biblioteca"])
    async def testar_regras(indicador: str, corpo: TesteIn, _: Identidade = ia) -> dict[str, Any]:
        """O que mudaria num texto e nas últimas fichas da base. Não grava nada."""
        definicao = _definicao(corpo, indicador)
        saida: dict[str, Any] = {"indicador": indicador}
        bib = servicos.biblioteca
        if corpo.texto:
            saida["texto"] = await regras.no_texto(
                servicos.executor,
                bib,
                indicador,
                definicao,
                texto=corpo.texto,
                lista=corpo.lista,
                tipo=corpo.tipo,
                numero=corpo.numero,
            )
        if corpo.ultimas:
            async with db.leitura() as conn:
                saida["base"] = await regras.medir(
                    conn, servicos.executor, bib, indicador, definicao, corpo.ultimas
                )
        return saida

    @app.post("/v1/indicadores/regras/{indicador}", status_code=201, tags=["biblioteca"])
    async def propor_regras(
        indicador: str, corpo: PropostaIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Guarda a proposta com a medição na base. Só vale depois que o curador aprovar."""
        definicao = _definicao(corpo, indicador)
        bib = servicos.biblioteca
        async with db.leitura() as conn:
            medida = await regras.medir(
                conn, servicos.executor, bib, indicador, definicao, corpo.ultimas
            )
        async with db.escrita() as conn:
            r = await regras.propor(
                conn, bib, indicador, definicao, corpo.motivo, medida, ident.impressao
            )
        await auditar(servicos, ident, "propor_regra", f"{indicador}@{r['versao']}", r)
        return {**r, "avaliacao": medida}

    @app.post("/v1/indicadores/propostas/{codigo}/decidir", tags=["biblioteca"])
    async def decidir_regras(
        codigo: int, corpo: DecisaoIn, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Aprovar põe em uso e refaz as fichas; aprovar uma versão antiga volta a ela."""
        if corpo.acao == "recusar":
            async with db.escrita() as conn:
                r = await regras.recusar(conn, codigo, ident.impressao)
        else:
            r = await servicos.trocar_regra(ident.impressao, codigo=codigo)
        await auditar(servicos, ident, f"{corpo.acao}_regra", f"{r['indicador']}:{codigo}", r)
        return r

    @app.post("/v1/indicadores/regras/{indicador}/voltar-ao-pacote", tags=["biblioteca"])
    async def voltar_ao_pacote(indicador: str, ident: Identidade = publicador) -> dict[str, Any]:
        r = await servicos.trocar_regra(ident.impressao, voltar=indicador)
        await auditar(servicos, ident, "voltar_regra_ao_pacote", indicador, r)
        return r

    @app.get("/v1/biblioteca/locais", tags=["biblioteca"])
    async def scripts_locais(
        _: Identidade = ia, limite: int = Query(200, ge=1, le=1000)
    ) -> dict[str, Any]:
        """Scripts que só existem nesta instalação e como cada um se relaciona com a imagem."""
        pasta = servicos.settings.pacote_local / "scripts"
        nomes = sorted(p.stem for p in pasta.glob("*.py")) if pasta.is_dir() else []
        return {
            "scripts": [await servicos.arquivar_local(n, "", aplicar=False) for n in nomes[:limite]]
        }

    @app.post("/v1/biblioteca/locais/{nome}/arquivar", tags=["biblioteca"])
    async def arquivar_script_local(
        nome: str, corpo: ArquivarIn, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Tira de uso um script local que a imagem superou. Sem ``aplicar``, só mostra o efeito."""
        return await servicos.arquivar_local(nome, ident.impressao, aplicar=corpo.aplicar)
