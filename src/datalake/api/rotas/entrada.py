"""O que os robôs entregam: capturas, dados classificados e descobertas."""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import ValidationError
from sqlalchemy import insert, select

from ... import pessoas, profundidade, radar
from ...chaves import (
    CNJ_FORMATADO,
    FONTE_DESCOBERTA,
    chave_pessoa,
    normalizar_entidade,
    problema_cnj,
)
from ...ingestao import Entrada, ingerir
from ...pipeline import carregar_corpo
from ...schema import auditoria, brutos
from ..auth import Identidade, exigir
from ..entradas import TEXTO_CURTO, BrutoIn, ClassificadosIn, DescobertasIn, LoteIn
from .apoio import Contexto, auditar
from .filtros import lista_param


def _decodificar(corpo: bytes, charset: str | None) -> str:
    """Bytes de página de tribunal para texto: charset declarado, senão UTF-8, senão cp1252."""
    if charset:
        try:
            return corpo.decode(charset, "replace")
        except LookupError:
            pass
    try:
        return corpo.decode("utf-8")
    except UnicodeDecodeError:
        return corpo.decode("cp1252", "replace")


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    medidor = c.medidor
    navegador = c.navegador
    ia = c.ia

    @app.get("/v1/amostras")
    async def amostras_recentes(
        dias: int = Query(1, ge=1),
        limite: int = Query(1, ge=1),
        sanitizar: bool = True,
        ident: Identidade = Depends(exigir("amostras")),
    ) -> dict[str, Any]:
        """Acesso temporário de diagnóstico, sem paginação ou pesquisa por pessoa."""
        if ident.papel != "amostras":
            raise HTTPException(403, "use um token dedicado de amostras")
        if dias > settings.amostras_dias or limite > settings.amostras_limite:
            raise HTTPException(422, "janela ou quantidade acima do limite configurado")
        agora = time.time()
        b = brutos.c
        acao = "amostra_recente"
        async with servicos.db.escrita() as conn:
            usados = set(
                (
                    await conn.execute(
                        select(auditoria.c.alvo)
                        .distinct()
                        .where(
                            auditoria.c.acao == acao,
                            auditoria.c.quando >= agora - settings.amostras_dias * 86400,
                        )
                    )
                ).scalars()
            )
            linhas = await conn.execute(
                select(b.id, b.fonte, b.tipo, b.formato, b.recebido_em, b.hash_bruto)
                .where(
                    b.historico == 0,
                    b.recebido_em.between(agora - dias * 86400, agora),
                    b.corpo_descartado_em.is_(None),
                    b.tamanho <= 500000,
                )
                .order_by(b.recebido_em.desc(), b.id.desc())
                .limit(limite)
            )
            itens = []
            for r in linhas:
                alvo = str(r.id)
                if alvo not in usados and len(usados) >= settings.amostras_limite:
                    continue
                itens.append(r)
                usados.add(alvo)
                await conn.execute(
                    insert(auditoria).values(
                        quando=agora,
                        quem=ident.impressao,
                        acao=acao,
                        alvo=alvo,
                        detalhes={"sanitizar": sanitizar},
                    )
                )
        resultado = []
        mascara = radar.Sanitizador()
        async with servicos.db.leitura() as conn:
            for r in itens:
                texto = await carregar_corpo(conn, r.hash_bruto)
                if texto is not None:
                    resultado.append(
                        dict(
                            id=r.id,
                            fonte=r.fonte,
                            tipo=r.tipo,
                            formato=r.formato,
                            recebido_em=r.recebido_em,
                            conteudo=mascara.entrada(texto) if sanitizar else texto,
                        )
                    )
        return dict(amostras=resultado, sanitizar=sanitizar)

    @app.post("/v1/brutos", status_code=202, tags=["robôs"])
    async def enviar(item: BrutoIn, ident: Identidade = navegador) -> dict[str, Any]:
        """Envia e esquece. ``status``: novo, repetido, nova_versao (ou invalido)."""
        return await _ingerir_um(item, ident)

    @app.post("/v1/brutos/{fonte}/{entidade}/{tipo}", status_code=202, tags=["robôs"])
    async def enviar_cru(
        fonte: str,
        entidade: str,
        tipo: str,
        request: Request,
        historico: bool = False,
        capturado_em: datetime | None = None,
        origem: str | None = Query(None, max_length=2000),
        motor: str | None = Query(None, pattern=TEXTO_CURTO),
        etiquetas: str | None = Query(None, max_length=2000, description='"a;b;c"'),
        clientes: str | None = Query(None, max_length=2000, description='"a,b"'),
        coletor: str | None = Query(None, max_length=95, description="nome#digital do script"),
        ident: Identidade = navegador,
    ) -> dict[str, Any]:
        """O corpo é a própria captura (HTML, texto, Markdown, JSON), sem envelope (D-46).

        Feito para o nó HTTP do n8n e para ``curl --data-binary @pagina.html``. O formato vem
        do ``Content-Type`` (``charset`` respeitado; sem ele, UTF-8 e depois Windows-1252)."""
        corpo = await request.body()
        tipo_midia, _, parametros = request.headers.get("content-type", "").partition(";")
        tipo_midia = tipo_midia.strip().lower()
        charset = parametros.partition("charset=")[2].strip().strip('"') or None
        texto = _decodificar(corpo, charset)
        conteudo: str | dict[str, Any] | list[Any] = texto
        formato: str | None = None
        if "json" in tipo_midia:
            if profundidade.excessiva(texto.encode("utf-8")):
                raise ValueError(profundidade.MENSAGEM)
            try:
                conteudo = json.loads(texto)
                formato = "json"
            except ValueError:
                formato = "texto"
        elif "html" in tipo_midia:
            formato = "html"
        elif tipo_midia.startswith("text/"):
            formato = "texto"
        try:
            item = BrutoIn(
                fonte=fonte,
                entidade=entidade,
                tipo=tipo,
                conteudo=conteudo,
                historico=historico,
                capturado_em=capturado_em,
                origem=origem,
                motor=motor,
                formato=formato,  # type: ignore[arg-type]
                etiquetas=etiquetas or [],
                clientes=lista_param(clientes) or [],
                coletor=coletor,
            )
        except ValidationError as exc:
            erros = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ValueError(erros) from exc
        return await _ingerir_um(item, ident)

    async def _ingerir_um(item: BrutoIn, ident: Identidade) -> dict[str, Any]:
        await c.conferir_entrega(ident, [item.entrada()])
        [resultado] = await ingerir(
            servicos.db, [item.entrada()], ident.impressao, servicos.biblioteca
        )
        if resultado["status"] == "invalido":
            raise ValueError(resultado["erro"])
        servicos.pipeline.acordar.set()
        if resultado.get("etiquetas_ignoradas"):
            medidor.recusa("/v1/brutos", "etiqueta inválida ignorada (a captura entrou)")
        return resultado

    @app.post("/v1/brutos:lote", tags=["robôs"])
    async def enviar_lote(lote: LoteIn, ident: Identidade = navegador) -> dict[str, Any]:
        if len(lote.itens) > settings.max_lote_itens:
            raise ValueError(f"no máximo {settings.max_lote_itens} itens por lote")
        entradas = [i.entrada() for i in lote.itens]
        await c.conferir_entrega(ident, entradas)
        await c.usar_envio(ident, lote.envio, entradas)
        resultados = await ingerir(servicos.db, entradas, ident.impressao, servicos.biblioteca)
        servicos.pipeline.acordar.set()
        contagem: dict[str, int] = {}
        for r in resultados:
            contagem[r["status"]] = contagem.get(r["status"], 0) + 1
            if r["status"] == "invalido":
                medidor.recusa("/v1/brutos:lote", str(r.get("erro", "")))
            elif r.get("etiquetas_ignoradas"):
                medidor.recusa("/v1/brutos:lote", "etiqueta inválida ignorada (a captura entrou)")
        return {"resultados": resultados, "contagem": contagem}

    @app.post("/v1/classificados:lote", tags=["robôs"])
    async def publicar_classificados(
        corpo: ClassificadosIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Serviço de IA externo publica o que já classificou (D-65): até 500 itens
        ``{fonte, entidade, tipo, dados, origem?, clientes?, etiquetas?, capturado_em?, autor?}``
        com ``dados`` no formato do schema do tipo (``GET /v1/tipos/{tipo}/schema``).

        Passa pelo schema, pela higiene e pela validação do CNJ e entra na consolidação na hora,
        como a fonte informada, sem script (fica registrado ``externo:<autor>``). O que não
        passa volta em ``recusados`` e nada é gravado. Para dado cru, use ``/v1/brutos``."""
        a = ident.agente
        padrao = a.nome if a else ident.impressao.replace("token:", "token-")
        por_autor: dict[str, list[tuple[Entrada, dict[str, Any]]]] = {}
        for i in corpo.itens:
            quem = padrao if a else i.autor or padrao  # o agente assina com o nome dele
            por_autor.setdefault(quem, []).append((i.entrada(), i.dados))
        entradas = [e for lote in por_autor.values() for e, _ in lote]
        fontes = {e.chave.partition(":")[0] for e in entradas}
        if a and (oficiais := await c.fontes_de_parser(fontes)):
            # Dado que não passou por parser não pode parecer leitura do tribunal (D-188).
            raise HTTPException(
                422,
                f"{', '.join(oficiais)} é fonte lida por parser: dê um nome seu à origem "
                "(ex.: planilha-acme) ou mande a página como veio, em /v1/brutos",
            )
        await c.conferir_entrega(ident, entradas)
        await c.usar_envio(ident, corpo.envio, entradas)
        saida: list[dict[str, Any]] = []
        for quem, lote in por_autor.items():
            saida += await servicos.pipeline.publicar_classificados(lote, quem)
        contagem: dict[str, int] = {}
        for r in saida:
            rotulo = r.get("estado") or r["status"]
            contagem[rotulo] = contagem.get(rotulo, 0) + 1
        recusados = [r for r in saida if r["status"] == "recusado"]
        await auditar(servicos, ident, "classificados", None, {"contagem": contagem})
        return {"contagem": contagem, "itens": saida[:500], "recusados": recusados[:100]}

    @app.post("/v1/descobertas:lote", tags=["robôs"])
    async def descobertas(
        lote: DescobertasIn, ident: Identidade = Depends(exigir("robo", "ia"))
    ) -> dict[str, Any]:
        """Ficha mínima em lote (D-56): fonte ``descoberta``, provisória. Processo que já tem
        captura só ganha a etiqueta e a busca; o que falta capturar sai por
        ``GET /v1/entidades?minima=true&etiqueta=...`` ou por ``POST /v1/pedidos:lote``."""
        entradas: list[Entrada] = []
        recusados: list[dict[str, Any]] = []
        for i, item in enumerate(lote.itens):
            bruto = next(
                (str(item[c]) for c in ("numero", "cnj", "numero_processo") if item.get(c)), ""
            )
            nome = normalizar_entidade(bruto)
            motivo = problema_cnj(nome) or (
                None if CNJ_FORMATADO.match(nome) else "não é um número CNJ"
            )
            if motivo:
                recusados.append({"item": i, "numero": bruto[:40], "motivo": motivo})
                continue
            conteudo = {**item, "numero": nome}
            if lote.busca and not (item.get("busca") or item.get("buscas")):
                conteudo["busca"] = lote.busca
            entradas.append(
                Entrada(
                    chave=f"{FONTE_DESCOBERTA}:{nome}:descoberta",
                    conteudo=conteudo,
                    origem="descoberta",
                    motor=lote.motor,
                    formato="json",
                    clientes=list(lote.clientes),
                    etiquetas=lote.etiquetas,
                )
            )
        if not entradas and lote.varredura is None:
            raise ValueError(f"nenhum item válido: {recusados[0]['motivo']}")
        varredura = None
        if lote.varredura is not None:
            alvo = chave_pessoa(lote.busca or "")
            if alvo is None:
                raise ValueError("busca da varredura: CPF/CNPJ com dígito certo ou OAB com UF")
            async with servicos.db.escrita() as conn:
                varredura = await pessoas.registrar_varredura(
                    conn,
                    alvo,
                    sorted({e.chave.split(":")[1] for e in entradas}),
                    lote.varredura.model_dump(),
                    ident.impressao,
                )
        contagem: dict[str, int] = {}
        if entradas:
            resultados = await ingerir(servicos.db, entradas, ident.impressao, servicos.biblioteca)
            servicos.pipeline.acordar.set()
            for r in resultados:
                contagem[r["status"]] = contagem.get(r["status"], 0) + 1
        if recusados:
            contagem["recusado"] = len(recusados)
            medidor.recusa("/v1/descobertas:lote", "item sem CNJ válido")
        saida: dict[str, Any] = {"contagem": contagem, "recusados": recusados[:100]}
        if varredura is not None:
            saida["varredura"] = varredura
        return saida
