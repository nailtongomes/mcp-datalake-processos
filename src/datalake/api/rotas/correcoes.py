"""O software corrige a leitura de uma publicação, o curador decide, e o que foi respondido sai
pronto para treinar um modelo (D-311 e D-312)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ... import conhecimento, correcoes, treino
from ...chaves import normalizar_entidade
from ...consolidacao import DA_PUBLICACAO
from ..auth import Identidade, exigir
from .apoio import Contexto, auditar, em_jsonl
from .contribuir import Usuario, so_dele

MAX_CORRECOES = 100


class CorrecaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    numero: str = Field(max_length=60)
    publicacao: str = Field(max_length=60, description="o id que /v1/publicacoes devolveu")
    campo: str = Field(max_length=40, description="ato, desfecho, liminar ou outro indicador")
    certo: str | bool = Field(
        description="o valor certo. Num indicador, false: o texto não diz isso"
    )
    trecho: str | None = Field(
        default=None, max_length=500, description="onde o texto diz, copiado sem mudar nada"
    )


class CorrecoesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correcoes: list[CorrecaoIn] = Field(min_length=1, max_length=MAX_CORRECOES)
    usuario: Usuario | None = None


class DecisaoCorrecoes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(min_length=1, max_length=200)
    acao: Literal["aceitar", "recusar"]


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos, db = c.servicos, c.servicos.db
    leitor = Depends(exigir("leitor"))
    quem_le = Depends(exigir("leitor", "ia"))

    @app.post("/v1/correcoes", tags=["consumo"])
    async def corrigir_publicacao(corpo: CorrecoesIn, ident: Identidade = leitor) -> dict[str, Any]:
        """Diga o que a leitura de uma publicação tem de errado: "isto não é sentença".

        ``{"correcoes": [{"numero", "publicacao", "campo": "ato", "certo": "despacho"}]}``. A ficha
        não muda na hora: a equipe confere e decide, e você acompanha em GET /v1/correcoes.
        Repetir troca a sugestão anterior. O prazo não se corrige por aqui (D-311)."""
        if so_dele(ident) is None or ident.escopo is None:
            raise HTTPException(403, "é do acesso de um software; use as resoluções da ficha")
        c.recepcao.cota.gastar(str(ident.cliente), corpo.usuario, len(corpo.correcoes), 0)
        itens: list[dict[str, Any]] = []
        for n, i in enumerate(corpo.correcoes):
            nome = normalizar_entidade(i.numero)
            dito: dict[str, Any] = {"item": n, "numero": nome, "publicacao": i.publicacao}
            itens.append(dito | {"campo": i.campo, "id": None, "dito": None, "dica": None})
            await servicos.trazer(nome, ident.escopo)
            try:
                async with db.escrita() as conn:
                    ve = await conhecimento.visivel(conn, nome, ident.escopo)
                    if not ve or await conhecimento.em_segredo(conn, nome):
                        raise ValueError("este processo não está na sua carteira")
                    itens[-1] |= await correcoes.sugerir(
                        conn,
                        servicos.biblioteca,
                        entidade=nome,
                        publicacao=i.publicacao,
                        campo=i.campo,
                        certo=i.certo,
                        trecho=i.trecho,
                        cliente=ident.escopo,
                        usuario=corpo.usuario,
                    )
            except ValueError as exc:
                itens[-1] |= {"situacao": "invalida", "dica": str(exc)}
        return {"itens": itens}

    @app.get("/v1/correcoes", tags=["consumo"])
    async def listar_correcoes(
        estado: Literal["aberta", "aceita", "recusada"] | None = Query(None),
        depois_de: int | None = Query(None, description="o ``proximo`` da página anterior"),
        limite: int = Query(50, ge=1, le=200),
        ident: Identidade = quem_le,
    ) -> dict[str, Any]:
        """As correções que o seu software mandou e o que foi decidido. Para a equipe, as de todos,
        com o começo do texto de cada publicação."""
        cliente = ident.escopo
        async with db.leitura() as conn:
            itens, proximo = await correcoes.listar(
                conn, cliente=cliente, estado=estado, depois_de=depois_de, limite=limite
            )
            if cliente is None:
                await correcoes.contexto(conn, itens)
        if cliente is not None:
            itens = [{k: v for k, v in i.items() if k != "cliente"} for i in itens]
        return {"itens": itens, "proximo": proximo}

    @app.post("/v1/correcoes:decidir", tags=["organização"])
    async def decidir_correcoes(
        corpo: DecisaoCorrecoes, ident: Identidade = c.curador
    ) -> dict[str, Any]:
        """Aceitar muda a ficha e cria um exemplo de treino; recusar só tira da fila. A aceita se
        desfaz em ``DELETE /v1/entidades/{numero}/resolucoes/{campo}`` e volta a esperar."""
        if corpo.acao == "recusar":
            async with db.escrita() as conn:
                feitos = await correcoes.recusar(conn, corpo.ids, ident.impressao)
            await auditar(servicos, ident, "recusar_correcao", "", {"ids": feitos})
            return {"decididas": feitos, "erros": []}
        async with db.leitura() as conn:
            itens, _ = await correcoes.listar(
                conn, estado=correcoes.ABERTA, ids=corpo.ids, limite=len(corpo.ids)
            )
        feitos, erros = [], []
        for i in reversed(itens):
            campo = f"{DA_PUBLICACAO}{i['publicacao']}:{i['campo']}"
            await servicos.trazer(i["numero"], None)
            try:
                async with db.escrita() as conn:
                    await conhecimento.resolver(
                        conn,
                        servicos.biblioteca,
                        i["numero"],
                        campo,
                        i["certo"],
                        ident.impressao,
                        i["trecho"],
                    )
            except ValueError as exc:
                erros.append({"id": i["id"], "motivo": str(exc)})
                continue
            feitos.append(i["id"])
            detalhes = {"campo": campo, "valor": i["certo"], "correcao": i["id"]}
            await auditar(servicos, ident, "resolver", f"{i['numero']}#{campo}", detalhes)
        return {"decididas": sorted(feitos), "erros": erros}

    @app.get("/v1/treino", tags=["análises"], response_model=None)
    async def exportar_treino(
        alvo: str = Query(description="ato, desfecho, liminar ou outro indicador"),
        quem: list[Literal["curador", "tribunal", "ia", "regra"]] = Query(
            default=["curador", "tribunal", "ia"],
            description="de quem aceitar a resposta. Só com as da regra, o modelo aprende a "
            "imitar a expressão regular",
        ),
        depois_de: str | None = Query(None, description="retomar após este processo"),
        limite_entidades: int | None = Query(None, ge=1, le=1_000_000),
        gzip: bool = Query(True, description="jsonl.gz (padrão) ou jsonl"),
        ident: Identidade = c.ia,
    ) -> StreamingResponse:
        """Exemplos para treinar um classificador fora daqui: uma linha por publicação com
        ``texto``, ``resposta``, ``quem`` respondeu e ``conjunto`` (treino ou teste).

        Um processo inteiro cai sempre no mesmo conjunto, e texto repetido sai uma vez só: a nota
        do teste é de texto que o modelo não viu. Processo em segredo de justiça fica de fora."""
        if not correcoes.aceitos(servicos.biblioteca, alvo):
            raise ValueError("alvo: use ato ou um indicador que as regras leem nas publicações")
        linhas = treino.exemplos(
            db, servicos.biblioteca, alvo, frozenset(quem), depois_de, limite_entidades
        )
        await auditar(servicos, ident, "treino", alvo, {"quem": sorted(quem)})
        return em_jsonl(linhas, f"treino-{alvo}", gzip)
