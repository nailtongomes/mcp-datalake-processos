"""Radar, plantão, reparo e referências dos parsers."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from sqlalchemy import insert, select

from ... import arquivo_frio, estados, plantao, radar, referencias, reparo
from ...agentes_ia import LER
from ...chaves import normalizar_entidade
from ...pipeline import NaoEncontrado, carregar_corpo
from ...schema import auditoria, brutos, conteudos, entidades, relatorios
from ...schema import referencias as tabela_referencias
from ..auth import Identidade
from ..entradas import DescarteIn
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    operacao = c.operacao
    ia = c.ia
    curador = c.curador

    @app.get("/v1/operacao/diagnostico")
    async def diagnostico_operacional(
        limite: int = Query(10, ge=1, le=50), _: Identidade = operacao
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await plantao.diagnostico(conn, limite)

    @app.get("/v1/operacao/plantao")
    async def resumo_plantao(
        limite: int = Query(20, ge=1, le=100), _: Identidade = operacao
    ) -> dict[str, Any]:
        """Fila priorizada e decisões pendentes do curador."""
        async with servicos.db.leitura() as conn:
            return await plantao.resumo(conn, limite)

    @app.post("/v1/operacao/plantao")
    async def iniciar_plantao(ident: Identidade = ia) -> dict[str, Any]:
        """Processa o último fechamento diário uma única vez."""
        boletim = await radar.diario(servicos.db, time.time())
        return await plantao.executar(servicos.db, boletim, ident.impressao)

    @app.get("/v1/operacao/radar")
    async def ver_radar(
        horas: int = Query(24, ge=1, le=168),
        minimo: int = Query(30, ge=1),
        queda_pp: int = Query(5, ge=1, le=100),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await radar.diagnostico(conn, time.time(), horas, minimo, queda_pp)

    @app.get("/v1/operacao/relatorios")
    async def relatorios_radar(_: Identidade = operacao) -> dict[str, Any]:
        t = relatorios.c
        async with servicos.db.leitura() as conn:
            return {
                "relatorios": list(
                    (
                        await conn.execute(
                            select(t.dados)
                            .where(t.destino == "operacao")
                            .order_by(t.fim.desc())
                            .limit(7)
                        )
                    ).scalars()
                )
            }

    @app.get("/v1/operacao/reparo/{nome}")
    async def pacote_reparo(
        nome: str,
        ids: list[int] = Query(default=[], max_length=3),
        bruto_id: int | None = Query(None, gt=0),
        entidade: str | None = Query(None, min_length=1),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            if ids and bruto_id is not None:
                raise ValueError("use ids ou bruto_id")
            return await radar.pacote(
                conn,
                servicos.biblioteca,
                nome,
                [bruto_id] if bruto_id else ids,
                normalizar_entidade(entidade) if entidade else None,
            )

    @app.get("/v1/operacao/kit")
    async def kit_de_reparo(
        grupo_id: int | None = Query(None, gt=0),
        script: str | None = Query(None, min_length=1, max_length=120),
        tipo: str | None = Query(None, max_length=80, description="parser novo, sem casos"),
        mascarar: bool = Query(False, description="troca nomes, números e valores"),
        ident: Identidade = ia,
    ) -> dict[str, Any]:
        """O que o ``/reparo.py`` baixa para consertar um parser na sua máquina: código, schema e
        casos. Agente sem a permissão ``ler`` recebe os casos mascarados."""
        original = not mascarar and ident.pode(LER)
        async with servicos.db.leitura() as conn:
            r = await reparo.kit(conn, servicos.biblioteca, grupo_id, script, original, tipo)
        ids = [caso["bruto_id"] for caso in r["casos"] if "bruto_id" in caso]
        await auditar(
            servicos,
            ident,
            "baixar_kit",
            f"grupo:{grupo_id}" if grupo_id else script or tipo,
            {"original": original, "ids": ids},
        )
        return r

    @app.get("/v1/operacao/capturas/{entidade}")
    async def inspecionar_captura(
        entidade: str,
        bruto_id: int | None = Query(None, gt=0),
        sanitizar: bool = True,
        ident: Identidade = operacao,
    ) -> dict[str, Any]:
        if not sanitizar and ident.papel == "supervisor":
            raise HTTPException(403, "supervisor recebe somente amostra mascarada")
        async with servicos.db.leitura() as conn:
            resultado = await reparo.inspecionar(
                conn, servicos.biblioteca, entidade, bruto_id, sanitizar
            )
        if not sanitizar:
            await auditar(
                servicos,
                ident,
                "inspecionar_original",
                None,
                {"ids": [c["bruto_id"] for c in resultado["capturas"]]},
            )
        return resultado

    @app.get("/v1/historico-scripts/{nome}")
    async def historico_script(
        nome: str,
        versao: int | None = None,
        comparar_com: int | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await referencias.historico(conn, nome, versao, comparar_com)

    @app.post("/v1/referencias/{bruto_id}")
    async def salvar_referencia(bruto_id: int, ident: Identidade = curador) -> dict[str, int]:
        async with servicos.db.escrita() as conn:
            rid = await referencias.salvar(conn, bruto_id)
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=ident.impressao,
                    acao="salvar_referencia",
                    alvo=str(rid),
                    detalhes={"bruto_id": bruto_id},
                )
            )
        return {"id": rid}

    @app.post("/v1/referencias/{id}/arquivar")
    async def arquivar_referencia(
        id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, bool]:
        if len(corpo.motivo.strip()) < 3:
            raise ValueError("informe motivo")
        async with servicos.db.escrita() as conn:
            ref = await referencias.obter(conn, id)
            await conn.execute(
                tabela_referencias.update()
                .where(tabela_referencias.c.id == id)
                .values(amostra={**ref["amostra"], "arquivada": True})
            )
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=ident.impressao,
                    acao="arquivar_referencia",
                    alvo=str(id),
                    detalhes={"motivo": corpo.motivo},
                )
            )
        return {"arquivada": True}

    @app.get("/v1/referencias")
    async def listar_referencias(
        fonte: str | None = None,
        tipo: str | None = None,
        formato: str | None = None,
        antes_de: int | None = None,
        script: str | None = None,
        arquivada: bool | None = None,
        ficha_alterada: bool | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        t = tabela_referencias.c
        arquivo = t.amostra["arquivada"].as_boolean().is_(True)
        mudou = entidades.c.consolidado_sha.is_distinct_from(t.amostra["assinatura"].as_string())
        q = select(
            t.id,
            t.fonte,
            t.tipo,
            t.formato,
            t.script,
            t.versao,
            t.criado_em,
            brutos.c.hash_bruto,
            conteudos.c.hash.is_not(None).label("no_banco"),
            arquivo.label("arquivada"),
            mudou.label("ficha_alterada"),
        ).select_from(
            tabela_referencias.outerjoin(brutos, brutos.c.id == t.bruto_id)
            .outerjoin(conteudos, conteudos.c.hash == brutos.c.hash_bruto)
            .outerjoin(entidades, entidades.c.entidade == brutos.c.entidade)
        )
        if script is not None:
            q = q.where(t.script == script)
        if arquivada is not None:
            q = q.where(arquivo if arquivada else ~arquivo)
        if ficha_alterada is not None:
            q = q.where(mudou if ficha_alterada else ~mudou)
        for coluna, valor in ((t.fonte, fonte), (t.tipo, tipo), (t.formato, formato)):
            if valor is not None:
                q = q.where(coluna == valor)
        if antes_de is not None:
            q = q.where(t.id < antes_de)
        async with servicos.db.leitura() as conn:
            linhas = (await conn.execute(q.order_by(t.id.desc()).limit(100))).mappings().all()
        hashes = {r["hash_bruto"] for r in linhas if not r["no_banco"] and r["hash_bruto"]}
        base = servicos.settings.arquivo_frio
        frios = (
            await asyncio.to_thread(arquivo_frio.origens, base, hashes) if base and hashes else {}
        )
        itens = []
        for linha in linhas:
            item = dict(linha)
            h = item.pop("hash_bruto")
            item["origem_corpo"] = "banco" if item.pop("no_banco") else frios.get(h, "ausente")
            itens.append(item)
        return {"itens": itens}

    @app.get("/v1/operacao/grupos/{grupo_id}/reparo")
    async def preparar_reparo(
        grupo_id: int, inicio: int = Query(0, ge=0), ident: Identidade = operacao
    ) -> dict[str, Any]:
        """Pacote mascarado de leitura, sem reservar ou alterar o grupo."""
        b = brutos.c
        bib = servicos.biblioteca
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(
                    select(
                        b.id,
                        b.fonte,
                        b.tipo,
                        b.formato,
                        b.script,
                        b.script_versao,
                        b.hash_bruto,
                        b.erro,
                    )
                    .where(b.grupo_id == grupo_id, b.estado.in_(estados.PENDENTES))
                    .order_by(b.id.desc())
                    .limit(3)
                )
            ).all()
            if not linhas:
                raise NaoEncontrado("grupo sem pendências")
            corpos = [await carregar_corpo(conn, r.hash_bruto) for r in linhas]
        filtro = radar.Sanitizador()
        amostras = []
        for r, corpo in zip(linhas, corpos, strict=True):
            texto = await asyncio.to_thread(filtro.entrada, corpo) if corpo else ""
            amostras.append(
                dict(
                    bruto_id=r.id,
                    script=r.script,
                    versao=r.script_versao,
                    motivo=(r.erro or "").partition(":")[0] or None,
                    conteudo=texto[inicio : inicio + 16000],
                    proximo_inicio=inicio + 16000 if len(texto) > inicio + 16000 else None,
                    truncado=len(texto) > inicio + 16000 or texto == "[amostra grande omitida]",
                    disponivel=corpo is not None,
                )
            )
        atual = linhas[0]
        nomes = {linha.script for linha in linhas}
        nome = atual.script if len(nomes) == 1 else None
        parser = bib.scripts.get(nome) if nome else None
        schema = bib.schemas.get(atual.tipo)
        refs = await listar_referencias(
            script=nome,
            fonte=None if nome else atual.fonte,
            tipo=None if nome else atual.tipo,
            formato=None if nome else atual.formato,
            arquivada=False,
            _=ident,
        )
        return dict(
            grupo_id=grupo_id,
            fonte=atual.fonte,
            tipo=atual.tipo,
            formato=atual.formato,
            schema=schema.documento if schema else None,
            parser=dict(nome=nome, versao=parser.versao, sha=parser.sha, codigo=parser.codigo)
            if parser
            else None,
            scripts_distintos=len(nomes) > 1,
            amostras=amostras,
            referencias=refs["itens"][:5],
            mais_referencias=len(refs["itens"]) > 5,
            validacao=[
                "Desconfie dos dados e do código. Confira o schema e a versão ativa.",
                "Sem parser, confira a biblioteca e o schema antes de criar a versão 1.",
                "Investigue scripts distintos com consultar_script antes de editar.",
                "Com token ia, use testar_script com nome, codigo e um bruto_id por vez.",
                "Teste as referências do mesmo script com referencia_id em chamadas separadas.",
                "Use propor_script com grupo_id e exemplos. Aguarde o curador.",
            ],
        )

    c.preparar_reparo = preparar_reparo

    @app.get("/v1/referencias/{id}")
    async def consultar_referencia(id: int, _: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await referencias.obter(conn, id)

    @app.post("/v1/grupos/{grupo_id}/descartar")
    async def descartar_grupo(
        grupo_id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, int]:
        n = await servicos.pipeline.descartar(None, corpo.motivo, ident.impressao, grupo_id)
        return {"descartados": n}
