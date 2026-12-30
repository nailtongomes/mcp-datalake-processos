"""Pendências tratadas por fora e propostas de script (D-48)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import select

from ... import agentes_ia, esteira, propostas, radar, reparo, sinais, trocas
from ...agentes_ia import FISCALIZAR
from ...isolamento import AvaliacaoInterrompida, Isolado
from ...pipeline import Conflito, NaoEncontrado
from ...schema import referencias as tabela_referencias
from ..auth import Identidade
from ..entradas import AutomaticaIn, DecisaoIn, DevolucaoIn, PropostaIn
from .apoio import Contexto, auditar


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    operacao = c.operacao
    ia = c.ia
    publicador = c.publicador

    @app.get("/v1/pendencias/exportar", tags=["pendências"])
    async def exportar_pendencias(
        tipo: str | None = Query(None, max_length=80),
        grupo_id: int | None = None,
        motivo: str | None = Query(None, max_length=40),
        depois_de: int = Query(0, ge=0),
        limite: int = Query(200, ge=1, le=2000),
        sanitizar: bool | None = None,
        ident: Identidade = operacao,
    ) -> StreamingResponse:
        """Pendências com o conteúdo, em JSONL (uma por linha). Pagine com ``depois_de`` = o
        último ``bruto_id`` recebido. A primeira linha traz o schema de cada tipo exportado."""
        if ident.papel == "supervisor" and (grupo_id is None or limite > 5):
            raise HTTPException(403, "supervisor precisa de grupo_id e limite até 5")
        if ident.papel == "supervisor":
            if sanitizar is False:
                raise HTTPException(403, "supervisor recebe somente amostra mascarada")
            sanitizar = True
        itens = await propostas.exportar(
            servicos.db,
            tipo=tipo,
            grupo_id=grupo_id,
            motivo=motivo,
            depois_de=depois_de,
            limite=limite,
        )
        if sanitizar:
            filtro = radar.Sanitizador()
            itens = [
                {
                    "bruto_id": i["bruto_id"],
                    "tipo": i["tipo"],
                    "formato": i["formato"],
                    "conteudo": await asyncio.to_thread(filtro.entrada, i["conteudo"] or ""),
                }
                for i in itens
            ]
        else:
            await auditar(
                servicos, ident, "exportar_originais", None, {"ids": [i["bruto_id"] for i in itens]}
            )
        tipos = sorted({i["tipo"] for i in itens})
        cabecalho = {
            "_schemas": {
                t: servicos.biblioteca.schemas[t].documento
                for t in tipos
                if t in servicos.biblioteca.schemas
            },
            "itens": len(itens),
            "proximo_depois_de": itens[-1]["bruto_id"] if itens else None,
        }

        def linhas() -> Any:
            yield json.dumps(cabecalho, ensure_ascii=False) + "\n"
            for item in itens:
                yield json.dumps(item, ensure_ascii=False) + "\n"

        return StreamingResponse(linhas(), media_type="application/x-ndjson")

    async def _avaliar(
        script: Any,
        grupo_id: int | None,
        devolvidos: dict[int, Any] | None,
        amostra: int,
        exemplos: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        executor = Isolado(settings.script_timeout_seconds)
        referencia = Isolado(settings.script_timeout_seconds)
        bloqueios = [f"uso proibido: {uso}" for uso in propostas.usos_proibidos(script.codigo)]
        if c.vaga_avaliacao.locked():
            bloqueios.append("outra avaliação em andamento; reenvie a proposta")
        if not bloqueios:
            async with c.vaga_avaliacao:
                try:
                    async with asyncio.timeout(90):
                        avaliacao = await propostas.avaliar(
                            servicos.db,
                            servicos.biblioteca,
                            executor,
                            script,
                            referencia=referencia,
                            grupo_id=grupo_id,
                            devolvidos=devolvidos,
                            amostra=amostra,
                            exemplos=exemplos,
                        )
                        async with servicos.db.leitura() as conn:
                            refs = tabela_referencias.c
                            ids = (
                                (
                                    await conn.execute(
                                        select(refs.id)
                                        .where(
                                            refs.script == script.nome,
                                            refs.amostra["arquivada"].as_boolean().is_not(True),
                                        )
                                        .order_by(refs.id)
                                    )
                                )
                                .scalars()
                                .all()
                            )
                            falhas, avisos = [], []
                            for rid in ids:
                                try:
                                    teste = await reparo.testar_parser(
                                        conn,
                                        servicos.biblioteca,
                                        reparo.Parser(
                                            nome=script.nome,
                                            codigo=script.codigo,
                                            referencia_id=rid,
                                            bruto_id=None,
                                            entrada=None,
                                        ),
                                        settings.script_timeout_seconds,
                                    )
                                    if not teste["valido"] or not teste["extracao_igual"]:
                                        onde = [x["campo"] for x in teste["diff"]["caminhos"][:5]]
                                        falhas.append(
                                            {
                                                "id": rid,
                                                "motivo": "lê diferente em " + ", ".join(onde)
                                                if teste["valido"] and onde
                                                else f"não lê a captura: {teste['motivo']}",
                                            }
                                        )
                                except NaoEncontrado as exc:  # sem o original, não prova nada
                                    avisos.append({"id": rid, "motivo": str(exc)[:180]})
                                except (ValueError, LookupError) as exc:
                                    falhas.append({"id": rid, "motivo": str(exc)[:180]})
                            avaliacao["referencias"] = {
                                "total": len(ids),
                                "falhas": falhas,
                                "vencidas": avisos,
                            }
                            if falhas:
                                avaliacao["aprovavel"] = avaliacao["so_perda"] = False
                                avaliacao["bloqueios"].append(
                                    f"{len(falhas)} referência(s) que o parser lê diferente: "
                                    + "; ".join(f"{f['id']} {f['motivo']}" for f in falhas[:3])
                                )
                except (AvaliacaoInterrompida, TimeoutError):
                    bloqueios.append("avaliação interrompida: confira seccomp, tempo e memória")
                finally:
                    await asyncio.gather(executor.fechar(), referencia.fechar())
        if bloqueios:
            avaliacao = {
                "script": f"{script.nome}@{script.versao}",
                "tipo": script.tipo,
                "aprovavel": False,
                "so_perda": False,
                "bloqueios": bloqueios,
                "seguranca": bloqueios,
                "extracoes_ok": 0,
                "backtest": {},
                "exemplos": {},
                "pendencias": {},
            }
        return avaliacao

    async def _avaliar_e_registrar(
        script: Any,
        ident: Identidade,
        autor: str,
        grupo_id: int | None,
        devolvidos: dict[int, Any] | None,
        amostra: int,
        exemplos: list[dict[str, Any]] | None = None,
        sinal_id: int | None = None,
        de_fora: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        avaliacao = await _avaliar(script, grupo_id, devolvidos, amostra, exemplos)
        avaliacao |= de_fora or {}
        registro = avaliacao.copy()
        # Decidível: sem bloqueio, ou só com a perda que o curador pode aceitar (D-150).
        decidivel = avaliacao["aprovavel"] or avaliacao["so_perda"]
        if decidivel:
            registro["_entradas"] = {
                "amostra": amostra,
                "exemplos": exemplos,
                "devolvidos": devolvidos,
            }
        async with servicos.db.escrita() as conn:
            pid = await propostas.registrar(conn, script, autor, registro, grupo_id)
            if sinal_id is not None:
                ok = decidivel
                await sinais.atualizar(
                    conn,
                    sinal_id,
                    ident.impressao,
                    "correcao_proposta" if ok else "diagnosticado",
                    f"{script.nome}@{script.versao} — "
                    + ("aguarda revisão" if ok else "avaliação bloqueada"),
                    grupo_id,
                    pid,
                    None,
                )
        await auditar(
            servicos,
            ident,
            "propor_script",
            f"proposta:{pid}",
            {"script": avaliacao["script"], "aprovavel": avaliacao["aprovavel"]},
        )
        return {"id": pid, "estado": propostas.AVALIADA, **avaliacao}

    @app.post("/v1/pendencias/devolver", tags=["pendências"])
    async def devolver(corpo: DevolucaoIn, ident: Identidade = ia) -> dict[str, Any]:
        """Lote processado por fora. Cada item passa pelo schema e publica na hora; um item
        ruim não derruba os outros. Com ``script``, ele vira uma proposta avaliada (inclusive
        contra o que foi devolvido) para o curador aprovar."""
        if not corpo.itens and corpo.script is None:
            raise ValueError("envie itens, script ou os dois")
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        script = (
            propostas.ler(corpo.script.codigo, corpo.script.nome, servicos.biblioteca)
            if corpo.script
            else None
        )
        resultados = []
        for item in corpo.itens:
            try:
                r = await servicos.pipeline.classificacao_externa(item.bruto_id, item.dados, autor)
                resultados.append({"bruto_id": item.bruto_id, "ok": True, **r})
            except (ValueError, Conflito, NaoEncontrado) as erro:
                resultados.append({"bruto_id": item.bruto_id, "ok": False, "erro": str(erro)})
        publicados = sum(1 for r in resultados if r["ok"])
        await auditar(
            servicos,
            ident,
            "devolver_lote",
            None,
            {"itens": len(resultados), "publicados": publicados},
        )
        proposta = None
        if script is not None:
            proposta = await _avaliar_e_registrar(
                script,
                ident,
                autor,
                None,
                {
                    i.bruto_id: i.dados
                    for i, r in zip(corpo.itens, resultados, strict=True)
                    if r["ok"]
                },
                corpo.amostra,
            )
        return {
            "publicados": publicados,
            "recusados": len(resultados) - publicados,
            "itens": resultados,
            "proposta": proposta,
        }

    @app.post("/v1/propostas", status_code=201, tags=["biblioteca"])
    async def propor(corpo: PropostaIn, ident: Identidade = ia) -> dict[str, Any]:
        """Script novo ou corrigido. É avaliado na hora (fixtures, pendências, backtest) sem
        mudar nada; vale depois que o curador aprova. A do fiscal que só acrescenta ganha um prazo
        e entra sozinha se ninguém recusar (D-326). Se ele ligou a aprovação automática deste
        parser e a correção só acrescenta (D-182), vale na hora: ``estado`` vem ``aprovada``. Se
        não couber, ``precisa_do_curador`` diz por quê."""
        script = propostas.ler(corpo.codigo, corpo.nome, servicos.biblioteca)
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        if ident.agente:
            autor = ident.quem[:40]
            async with servicos.db.escrita() as conn:
                await agentes_ia.gastar(conn, ident.agente, "propostas")
        r = await _avaliar_e_registrar(
            script,
            ident,
            autor,
            corpo.grupo_id,
            None,
            corpo.amostra,
            [e.model_dump() for e in corpo.exemplos],
            sinal_id=corpo.sinal_id,
            de_fora=corpo.model_dump(include={"motivo", "comparacao"}, exclude_none=True),
        )
        feito = await _talvez_aprovar(r["id"], script.nome, r)
        if ident.agente and ident.pode(FISCALIZAR):
            marca = esteira.marca(trocas.por_que_nao(r, script.nome in servicos.biblioteca.scripts))
            async with servicos.db.escrita() as conn:
                await esteira.anotar(conn, esteira.PARSER, r["id"], marca)
            feito |= marca if feito.get("estado") != propostas.APROVADA else {}
        return r | feito

    async def _talvez_aprovar(pid: int, nome: str, avaliacao: dict[str, Any]) -> dict[str, Any]:
        """Aprovação automática (D-182): mesma reavaliação da aprovação do curador, e só passa o
        que for seguro nas duas."""
        async with servicos.db.leitura() as conn:
            if not await trocas.vale_para(conn, nome):
                return {}
            motivo = trocas.por_que_nao(avaliacao, nome in servicos.biblioteca.scripts)
            if motivo is None and await trocas.observada(conn, nome):
                motivo = "a troca anterior deste parser ainda está em observação"
        if motivo is None:
            try:
                feito = await _aprovar(pid, DecisaoIn(), trocas.QUEM, so_segura=True)
                return {"estado": feito["estado"], "reprocessados": feito["reprocessados"]}
            except Conflito as erro:
                motivo = str(erro)
        return {"precisa_do_curador": motivo}

    @app.get("/v1/propostas", tags=["biblioteca"])
    async def listar_propostas(
        estado: Literal["avaliada", "aprovada", "recusada"] | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {"propostas": await propostas.listar(conn, estado)}

    @app.get("/v1/propostas/{proposta_id}", tags=["biblioteca"])
    async def ver_proposta(proposta_id: int, _: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id)
        p.pop("codigo")
        return p

    @app.get("/v1/propostas/{proposta_id}/codigo", tags=["biblioteca"])
    async def codigo_proposta(proposta_id: int, _: Identidade = ia) -> PlainTextResponse:
        """O arquivo exato, para commitar no repositório (mesma VERSAO, mesmo conteúdo)."""
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id)
        return PlainTextResponse(
            p["codigo"],
            media_type="text/x-python; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{p["nome"]}.py"'},
        )

    @app.post("/v1/propostas/{proposta_id}/aprovar", tags=["biblioteca"])
    async def aprovar_proposta(
        proposta_id: int, corpo: DecisaoIn | None = None, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Grava no pacote local e recarrega a biblioteca: vale já, sem build nem deploy."""
        return await _aprovar(proposta_id, corpo or DecisaoIn(), ident.impressao)

    async def aprovar_segura(proposta_id: int, quem: str) -> dict[str, Any]:
        """A da esteira: a mesma reavaliação, e só passa o que continua só acrescentando."""
        return await _aprovar(proposta_id, DecisaoIn(), quem, so_segura=True)

    c.aprovar_segura = aprovar_segura

    async def _aprovar(
        proposta_id: int, decisao: DecisaoIn, quem: str, *, so_segura: bool = False
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id, incluir_entradas=True)
        if p["estado"] != propostas.AVALIADA:
            raise Conflito("a proposta já foi decidida")
        if seguranca := p["avaliacao"].get("seguranca"):
            # D-73: rede, disco, processo ou execução dinâmica não passam nem com forcar.
            raise Conflito("bloqueio de segurança: " + "; ".join(seguranca))
        if p["avaliacao"].get("isolamento") != "seccomp-v1":
            raise Conflito("reenvie a proposta para avaliação isolada")
        aceita = decisao.aceitar_perdas
        if aceita and len((decisao.motivo or "").strip()) < 3:
            raise ValueError("aceitar_perdas precisa de motivo")
        if not p["avaliacao"].get("aprovavel") and not (aceita and p["avaliacao"].get("so_perda")):
            raise Conflito(
                "a avaliação tem bloqueios: "
                + "; ".join(p["avaliacao"].get("bloqueios", []))
                + " (forcar não remove bloqueios de qualidade)"
            )
        # Releitura: a biblioteca pode ter mudado desde a avaliação (outra versão aprovada).
        entradas = p["avaliacao"]["_entradas"]
        script = propostas.ler(p["codigo"], p["nome"], servicos.biblioteca)
        if script.sha != p["sha"]:
            raise Conflito("código diferente do avaliado")
        devolvidos = {int(k): v for k, v in (entradas["devolvidos"] or {}).items()}
        atual = await _avaliar(
            script, p["grupo_id"], devolvidos, entradas["amostra"], entradas["exemplos"]
        )
        if not atual["aprovavel"] and not (aceita and atual["so_perda"]):
            raise Conflito("reavaliação bloqueada: " + "; ".join(atual["bloqueios"]))
        if devolvidos and atual["conferencia_com_devolvidos"]["iguais"] != len(devolvidos):
            raise Conflito("reavaliação incompleta dos itens devolvidos")
        if so_segura and (motivo := trocas.por_que_nao(atual, True)):
            raise Conflito(motivo)
        return await servicos.publicar(
            p, quem, decisao.motivo, atual, reprocessar=decisao.reprocessar_pendentes
        )

    @app.get("/v1/trocas", tags=["biblioteca"])
    async def listar_trocas(
        dias: int = Query(30, ge=1, le=365), _: Identidade = operacao
    ) -> dict[str, Any]:
        """As trocas de parser, com o que o vigia achou nas primeiras capturas (D-183), e os parsers
        com aprovação automática (D-182)."""
        async with servicos.db.leitura() as conn:
            return {
                "trocas": await trocas.recentes(conn, dias),
                "automaticas": await trocas.ligadas(conn),
            }

    @app.put("/v1/esteira", tags=["biblioteca"])
    async def ligar_esteira(corpo: AutomaticaIn, ident: Identidade = publicador) -> dict[str, Any]:
        """Para ou religa a entrada automática das correções do fiscal (D-326). Religar devolve o
        prazo inteiro a quem esperava."""
        async with servicos.db.escrita() as conn:
            await esteira.ligar(conn, corpo.ligada, ident.impressao)
            situacao = await esteira.situacao(conn)
        await auditar(servicos, ident, "esteira", None, {"ligada": corpo.ligada})
        return situacao

    @app.put("/v1/trocas/automaticas/{script}", tags=["biblioteca"])
    async def aprovar_sozinho(
        script: str, corpo: AutomaticaIn, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Liga ou desliga a aprovação automática de um parser. Vale só para a correção que
        acrescenta sem tirar nem mudar nada; o resto continua esperando o curador."""
        if corpo.ligada and script not in servicos.biblioteca.scripts:
            raise NaoEncontrado("parser não encontrado")
        async with servicos.db.escrita() as conn:
            await trocas.ligar(conn, script, corpo.ligada, ident.impressao)
        await auditar(servicos, ident, "aprovacao_automatica", script, {"ligada": corpo.ligada})
        return {"script": script, "ligada": corpo.ligada}

    @app.post("/v1/propostas/{proposta_id}/reverter", tags=["biblioteca"])
    async def reverter_proposta(
        proposta_id: int, corpo: DecisaoIn, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Restaura o parser anterior sem alterar o histórico de dados."""
        if not corpo.motivo or not corpo.motivo.strip():
            raise ValueError("informe o motivo da reversão")
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id)
        return await servicos.publicar(p, ident.impressao, corpo.motivo, None)

    @app.post("/v1/propostas/{proposta_id}/recusar", tags=["biblioteca"])
    async def recusar_proposta(
        proposta_id: int, corpo: DecisaoIn | None = None, ident: Identidade = publicador
    ) -> dict[str, Any]:
        async with servicos.db.escrita() as conn:
            await propostas.decidir(
                conn,
                proposta_id,
                propostas.RECUSADA,
                ident.impressao,
                corpo.motivo if corpo else None,
            )
        await auditar(servicos, ident, "recusar_proposta", f"proposta:{proposta_id}")
        return {"id": proposta_id, "estado": propostas.RECUSADA}
