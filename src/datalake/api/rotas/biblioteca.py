"""Scripts, schemas e versões de uma chave."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse

from ... import consultas
from ...pipeline import NaoEncontrado
from ..auth import Identidade
from .apoio import Contexto


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    consulta = c.consulta
    leitor = c.leitor

    @app.get("/v1/chaves/{chave}/versoes", tags=["consumo"])
    async def chave_versoes(chave: str, ident: Identidade = leitor) -> dict[str, Any]:
        from ...chaves import parse_chave

        texto = parse_chave(chave).texto
        async with servicos.db.leitura() as conn:
            itens = await consultas.versoes(conn, texto, cliente=ident.escopo)
        if not itens:
            raise NaoEncontrado("nenhuma versão limpa para esta chave")
        return {"chave": texto, "versoes": itens}

    @app.get("/v1/biblioteca", tags=["biblioteca"])
    async def biblioteca(_: Identidade = consulta) -> Response:
        bib = servicos.biblioteca
        if bib.catalogo_json is not None:
            return Response(bib.catalogo_json, media_type="application/json")
        dados = {
            "tipos": {
                t: {"versao": s.versao, "volateis": s.volateis} for t, s in bib.schemas.items()
            },
            "scripts": [
                {
                    "nome": s.nome,
                    "tipo": s.tipo,
                    "versao": s.versao,
                    "formatos": s.formatos,
                    "motores": s.motores,
                    "prioridade": s.prioridade,
                    "pacote": s.pacote,
                    "sha": s.sha,
                }
                for s in bib.scripts.values()
            ],
        }

        resposta = JSONResponse(dados)
        bib.catalogo_json = bytes(resposta.body)
        return resposta

    @app.get("/v1/tipos/{tipo}/schema", tags=["biblioteca"])
    async def schema_tipo(tipo: str, _: Identidade = consulta) -> Response:
        bib = servicos.biblioteca
        schema = bib.schemas.get(tipo)
        if schema is None:
            raise NaoEncontrado("tipo sem schema")
        if tipo not in bib.schemas_json:
            bib.schemas_json[tipo] = bytes(JSONResponse(schema.documento).body)
        return Response(bib.schemas_json[tipo], media_type="application/json")
