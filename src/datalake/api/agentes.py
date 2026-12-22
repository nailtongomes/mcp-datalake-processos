"""Rotas para agentes: ler em pedaços (D-110), curar em lote e a fila do dia (D-111)."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import insert

from .. import conhecimento, consultas, curadoria, eficiencia, leitura
from ..chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ..ficha import ficha_markdown
from ..pipeline import NaoEncontrado
from ..schema import auditoria
from ..servicos import Servicos
from .auth import Identidade, exigir

DATA = r"^\d{4}-\d{2}(-\d{2})?$"
MAX_FICHAS = 20
# Vinte fichas inteiras não cabem no contexto de um modelo: o que passar do teto fica em
# ``faltam`` para a chamada seguinte. Em JSON o teto só protege a memória do serviço.
TETO = {"md": 60_000, "json": 8_000_000}
MAX_DECISOES = 200


class Decisao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entidade: str = Field(max_length=200, description="número CNJ")
    campo: str = Field(max_length=80)
    valor: Any = Field(default=None, description="um dos valores do conflito")
    fonte: str | None = Field(
        default=None, max_length=80, description="ou: fica o valor que esta fonte informou"
    )

    @model_validator(mode="after")
    def _um_dos_dois(self) -> Decisao:
        if (self.valor is None) == (self.fonte is None):
            raise ValueError("diga valor ou fonte, um dos dois")
        return self


class Decisoes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    itens: list[Decisao] = Field(min_length=1, max_length=MAX_DECISOES)
    motivo: str = Field(min_length=3, max_length=500, description="fica na auditoria")
    aplicar: bool = Field(default=False, description="false só simula; true exige curador")


def registrar(
    app: FastAPI, servicos: Servicos, retrato: Callable[[], Awaitable[dict[str, Any]]]
) -> None:
    db = servicos.db
    consumidor = Depends(exigir("ia", "leitor"))
    ia = Depends(exigir("ia"))

    @app.get("/v1/entidades/{entidade:path}/andamentos", tags=["consumo"])
    async def andamentos(
        entidade: str,
        lista: Literal["andamentos", "publicacoes"] = "andamentos",
        q: str | None = Query(None, max_length=200, description="todas as palavras, sem acento"),
        desde: str | None = Query(None, pattern=DATA, description="AAAA-MM-DD, inclusive"),
        ate: str | None = Query(None, pattern=DATA, description="AAAA-MM-DD, inclusive"),
        limite: int = Query(50, ge=1, le=500),
        antes_de: int | None = Query(None, ge=1, description="o ``proximo`` da página anterior"),
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """Todos os andamentos (ou publicações) do processo, do mais novo para o mais antigo, em
        páginas. A ficha em Markdown mostra só os principais; aqui está o resto, com o texto
        inteiro. Item sem data só aparece sem filtro de data."""
        nome = normalizar_entidade(entidade)
        async with db.leitura() as conn:
            c = None
            if ident.escopo is None or await conhecimento.visivel(conn, nome, ident.escopo):
                c = await consultas.consolidado(conn, nome)
        if c is None:
            raise NaoEncontrado("nada publicado para esta entidade")
        return leitura.andamentos(
            nome, c, lista=lista, q=q, desde=desde, ate=ate, limite=limite, antes_de=antes_de
        )

    @app.get("/v1/fichas", tags=["consumo"], response_model=None)
    async def varias_fichas(
        numeros: str = Query(max_length=1000, description=f"até {MAX_FICHAS} CNJs, com vírgula"),
        formato: Literal["resumo", "md", "json"] = "resumo",
        ident: Identidade = consumidor,
    ) -> JSONResponse:
        """Várias fichas numa chamada. ``resumo``: o essencial e se dá para confiar; ``md`` e
        ``json``: a ficha inteira, até o teto de tamanho (o que não coube volta em ``faltam``,
        para a próxima chamada). Número errado ou fora da carteira vem com o estado dele e não
        derruba os outros."""
        pedidos = list(dict.fromkeys(n.strip() for n in numeros.split(",") if n.strip()))
        if not 1 <= len(pedidos) <= MAX_FICHAS:
            raise HTTPException(422, f"informe de 1 a {MAX_FICHAS} números, separados por vírgula")
        itens: list[dict[str, Any]] = []
        faltam: list[str] = []
        gasto = 0
        async with db.leitura() as conn:
            nomes = {p: normalizar_entidade(p) for p in pedidos}
            visiveis = [
                n
                for n in dict.fromkeys(nomes.values())
                if ident.escopo is None or await conhecimento.visivel(conn, n, ident.escopo)
            ]
            curtos = (
                await leitura.resumos(conn, visiveis, ident.escopo) if formato == "resumo" else {}
            )
            for nome in dict.fromkeys(nomes.values()):
                if formato == "resumo":
                    conteudo = curtos.get(nome)
                elif nome not in visiveis:
                    conteudo = None
                elif gasto >= TETO[formato]:
                    faltam.append(nome)
                    continue
                else:
                    nota = await consultas.nota_entidade(
                        conn, nome, cliente=ident.escopo, bib=servicos.biblioteca
                    )
                    if not nota.get("consolidado"):
                        conteudo = None
                    else:
                        nota["confianca"] = await leitura.confianca_da_nota(
                            conn, nota, ident.escopo
                        )
                        if formato == "md":
                            conteudo = {"texto": ficha_markdown(nota)}
                            tamanho = len(conteudo["texto"])
                        else:
                            conteudo = {"ficha": nota}
                            tamanho = len(json.dumps(nota, default=str))
                        if gasto and gasto + tamanho > TETO[formato]:
                            faltam.append(nome)
                            gasto = TETO[formato]  # os seguintes também: mantém a ordem pedida
                            continue
                        gasto += tamanho
                if conteudo is not None:
                    itens.append({"numero": nome, "estado": "ok", **conteudo})
                    continue
                motivo = problema_cnj(nome) or (
                    None if CNJ_FORMATADO.fullmatch(nome) else "não é um número CNJ"
                )
                # O mesmo texto exista ou não na base: não conta a um cliente o que é de outro.
                itens.append(
                    {"numero": nome[:60], "estado": "invalido", "motivo": motivo}
                    if motivo
                    else {"numero": nome, "estado": "nao_encontrada"}
                )
        contagem: dict[str, int] = {}
        for i in itens:
            contagem[i["estado"]] = contagem.get(i["estado"], 0) + 1
        # Já é JSON puro: passar pelo codificador do FastAPI dobraria o tempo de fichas grandes.
        return JSONResponse({"contagem": contagem, "itens": itens, "faltam": faltam})

    @app.get("/v1/conflitos", tags=["organização"])
    async def listar_conflitos(
        campo: str | None = Query(None, pattern=r"^[a-z][a-z0-9_]{0,79}$"),
        fonte: str | None = Query(None, max_length=80, description="só os que envolvem a fonte"),
        etiqueta: str | None = Query(None, max_length=800),
        depois_de: str | None = Query(None, max_length=200, description="o ``proximo`` recebido"),
        limite: int = Query(50, ge=1, le=200),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Conflitos em aberto com os valores, as fontes de cada um e uma sugestão com o motivo e a
        certeza. A primeira página traz ``padroes``: o que se repete em muitos processos."""
        async with db.leitura() as conn:
            return await curadoria.listar_conflitos(
                conn,
                campo=campo,
                fonte=fonte,
                etiqueta=etiqueta,
                depois_de=depois_de,
                limite=limite,
            )

    @app.post("/v1/conflitos:resolver", tags=["organização"])
    async def resolver_conflitos(corpo: Decisoes, ident: Identidade = ia) -> dict[str, Any]:
        """Decide até 200 conflitos. Sem ``aplicar``, só mostra o que mudaria. Cada processo é uma
        transação: o que não der (já resolvido, valor que nenhuma fonte informou) volta em
        ``erros`` e os outros seguem. A IA ensaia; aplicar é do curador."""
        if corpo.aplicar and ident.papel != "curador":
            raise HTTPException(403, "a IA simula; para aplicar, use um token de curador")
        feitos, erros = [], []
        vistos: set[tuple[str, str]] = set()
        for item in corpo.itens:
            nome = normalizar_entidade(item.entidade)
            try:
                if (nome, item.campo) in vistos:
                    raise ValueError("repetido nesta chamada")
                vistos.add((nome, item.campo))
                if not corpo.aplicar:
                    async with db.leitura() as conn:
                        feitos.append(
                            await curadoria.conferir_decisao(
                                conn, nome, item.campo, item.valor, item.fonte
                            )
                        )
                    continue
                async with db.escrita() as conn:
                    r = await curadoria.conferir_decisao(
                        conn, nome, item.campo, item.valor, item.fonte
                    )
                    await conhecimento.resolver(
                        conn,
                        servicos.biblioteca,
                        nome,
                        item.campo,
                        r["depois"],
                        ident.impressao,
                        corpo.motivo,
                    )
                    await conn.execute(
                        insert(auditoria).values(
                            quando=time.time(),
                            quem=ident.impressao,
                            acao="resolver",
                            alvo=f"{nome}#{item.campo}",
                            detalhes={
                                "campo": item.campo,
                                "valor": r["depois"],
                                "motivo": corpo.motivo,
                                "em_lote": True,
                            },
                        )
                    )
                feitos.append(r)
            except ValueError as exc:
                erros.append({"entidade": nome[:60], "campo": item.campo, "motivo": str(exc)})
        return {"aplicado": corpo.aplicar, "itens": feitos, "erros": erros}

    @app.get("/v1/curadoria/hoje", tags=["organização"])
    async def fazer_hoje(ident: Identidade = ia) -> dict[str, Any]:
        """A fila única: o que espera decisão, do mais urgente ao que pode esperar, com a
        ferramenta (ou rota) que resolve cada item e quem pode decidir."""
        atual = await retrato()
        async with db.leitura() as conn:
            return await curadoria.hoje(conn, atual, ident.papel == "curador")


def resumo_eficiencia(retrato: dict[str, Any]) -> str:
    """A eficiência em Markdown curto, sem o resto da telemetria."""
    linhas = eficiencia.linhas(retrato["eficiencia"])
    urgentes = [m for m in retrato["melhorias"] if m["gravidade"] == "alta"]
    if urgentes:
        linhas += ["", "Urgente:"] + [f"- {m['titulo']}. {m['acao']}" for m in urgentes[:3]]
    return "\n".join(linhas) + "\n"
