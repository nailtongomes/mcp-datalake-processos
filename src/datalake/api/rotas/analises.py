"""Listas de casos e análises em massa (D-29, D-30)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import FastAPI, Query, Response
from fastapi.responses import PlainTextResponse, StreamingResponse

from ... import analises, carteira, conhecimento, depara, modelos
from ...analises import Colunas, Filtro
from ...consolidacao import comparavel
from ...ficha import ficha_markdown
from .. import consumo
from ..auth import Identidade
from ..entradas import ListaIn
from .apoio import Contexto, auditar, conferir_abertura, em_jsonl
from .filtros import EM_NOME_DE, FiltroQuery, e_numero, lista_param, sem_vazios, serializar


def _recorte(filtro: Filtro) -> str:
    """O pedaço do nome do arquivo que diz o recorte. Vai num cabeçalho: só letra, número e "_",
    ou uma etiqueta com acento ou quebra de linha derrubaria a resposta."""
    return re.sub(r"[^a-z0-9_-]+", "_", comparavel(filtro.etiqueta or "base")).strip("_")[:80]


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    leitor = c.leitor
    ia = c.ia

    @app.get("/v1/analises/itens", tags=["análises"], response_model=None)
    async def exportar_itens(
        filtro: FiltroQuery,
        lista: str = Query(..., description=", ".join(analises.LISTAS_ITENS)),
        depois_de: str | None = Query(None, description="retomar após esta entidade"),
        limite_entidades: int | None = Query(None, ge=1, le=1_000_000),
        gzip: bool = Query(True, description="jsonl.gz (padrão) ou jsonl"),
        ident: Identidade = leitor,
    ) -> StreamingResponse:
        """Formato longo: uma linha JSON por item (andamento, documento, publicação, anotação,
        valor financeiro...), com a entidade. Para baixar, analisar fora (DuckDB, Polars, IA
        local) e devolver o que se descobriu em ``/v1/anotacoes:lote``. Em streaming, em lotes
        de 100 entidades; retome com ``depois_de`` = última entidade recebida."""
        filtro.validar()
        if lista not in analises.LISTAS_ITENS:
            raise ValueError(f"lista: use {', '.join(analises.LISTAS_ITENS)}")
        fluxo = analises.itens(
            servicos.db, filtro, lista, depois_de, limite_entidades, ident.escopo
        )
        await auditar(servicos, ident, "itens", lista, {"filtro": sem_vazios(filtro)})
        return em_jsonl(fluxo, f"{lista}-{_recorte(filtro)}", gzip)

    @app.get("/v1/analises/fichas", tags=["análises"], response_model=None)
    async def exportar_fichas(
        filtro: FiltroQuery,
        formato: Literal["jsonl", "md", "modelo", "modelo_csv"] = Query(
            "jsonl",
            description="jsonl: consolidado inteiro por linha; md: fichas para IA; modelo: uma "
            "linha por processo no formato do cliente (D-105); modelo_csv: o mesmo em planilha",
        ),
        depois_de: str | None = Query(None, description="retomar após esta entidade"),
        limite_entidades: int | None = Query(
            None, ge=1, le=1_000_000, description="md: padrão 50, até 500"
        ),
        gzip: bool = Query(False, description="comprimir (vale a pena acima de mil processos)"),
        separador: Literal[";", ",", "tab"] = Query(";", description="só no modelo_csv"),
        cliente: str | None = Query(
            None,
            pattern=consumo.CLIENTE,
            description="ia e curador: o formato e a carteira de qual cliente",
        ),
        ident: Identidade = leitor,
    ) -> StreamingResponse:
        """O processo inteiro, um por vez, do que o filtro alcança (D-60).

        - ``jsonl``: uma linha por processo com ``versao``, fontes, etiquetas e o consolidado
          (campos, listas, conflitos, marcos, indicadores, anotações). Para trabalhar fora; o
          que se descobrir volta em ``/v1/anotacoes:lote`` com ``versao_base``.
        - ``md``: as fichas objetivas em sequência, prontas para colar num modelo (cada uma
          até 30 mil caracteres, D-54). Use filtro estreito: 50 fichas já são muitos tokens."""
        filtro.validar()
        pronto = None
        escopo = ident.escopo
        if formato in ("modelo", "modelo_csv"):
            async with servicos.db.leitura() as conn:
                pronto = await consumo.modelo_de(conn, servicos.biblioteca, ident, cliente)
                if escopo is None and cliente:
                    # O arquivo que a equipe baixa para um cliente leva só o que ele pode ver.
                    escopo = await conhecimento.carteira_de(conn, cliente)
        sep = "\t" if separador == "tab" else separador
        planilha = formato == "modelo_csv" and pronto is not None
        nomes = modelos.colunas(pronto.raiz) if pronto is not None else []
        if formato == "md":
            if limite_entidades is not None and limite_entidades > 500:
                raise ValueError("md: até 500 fichas por chamada (retome com depois_de)")
            limite_entidades = limite_entidades or 50
        fluxo = servicos.travas.acompanhar(
            ident.cliente if ident.geral else None,
            analises.fichas(servicos.db, filtro, depois_de, limite_entidades, escopo),
        )
        await auditar(servicos, ident, "fichas", formato, {"filtro": sem_vazios(filtro)})

        def linha(item: dict[str, Any]) -> str:
            if pronto is not None:
                dados, _ = modelos.aplicar(pronto, item["entidade"], item["consolidado"] or {})
                if planilha:
                    return analises.csv_linhas([depara.achatar(dados)], nomes, sep)
                return json.dumps(dados, ensure_ascii=False) + "\n"
            if formato == "jsonl":
                return json.dumps(item, ensure_ascii=False) + "\n"
            nota = {k: item[k] for k in ("entidade", "fontes", "etiquetas", "consolidado")}
            return ficha_markdown(nota) + f"\n<!-- versao {item['versao']} -->\n\n---\n\n"

        async def corpo() -> AsyncIterator[bytes]:
            z = analises.Gzip() if gzip else None
            ultimo = None
            if planilha:
                topo = analises.csv_cabecalho(nomes, sep).encode()
                yield z.parte(topo) if z else topo
            async for item in fluxo:
                ultimo = item["entidade"]
                dados = linha(item).encode()
                yield z.parte(dados) if z else dados
            if formato == "md":
                fim = f"<!-- fim; para continuar: depois_de={ultimo or ''} -->\n".encode()
                yield z.parte(fim) if z else fim
            if z:
                yield z.fim()

        extensao = {"md": "md", "modelo_csv": "csv"}.get(formato, "jsonl")
        nome = f"fichas-{_recorte(filtro)}-{time.strftime('%Y%m%d')}.{extensao}"
        tipo_midia = {"md": "text/markdown", "csv": "text/csv; charset=utf-8"}.get(
            extensao, "application/x-ndjson"
        )
        return StreamingResponse(
            corpo(),
            media_type="application/gzip" if gzip else tipo_midia,
            headers={
                "Content-Disposition": f'attachment; filename="{nome}{".gz" if gzip else ""}"'
            },
        )

    @app.post("/v1/listas", tags=["análises"])
    async def lista(corpo: ListaIn, ident: Identidade = ia) -> dict[str, Any]:
        """Recebe uma relação de casos (20, 30 mil CNJs), etiqueta todos e diz o que já está
        na base, o que está velho e o que nunca chegou. Os sem dados também ficam etiquetados:
        quando o robô trouxer, já caem na relação."""
        nomes, invalidos = analises.ler_lista(corpo.entidades, corpo.texto)
        if not nomes:
            raise ValueError("nenhum CNJ ou entidade válida na relação")
        rotulo = conhecimento.normalizar_etiqueta(corpo.etiqueta)
        async with servicos.db.escrita() as conn:
            if corpo.avisar_clientes:
                await conferir_abertura(conn, [rotulo], nomes)
            novas = 0
            for parte in analises._pedacos(nomes, 5000):
                novas += await conhecimento.etiquetar(conn, parte, [rotulo], ident.impressao)
            estado = await analises.situacao(conn, nomes, corpo.dias)
        contagem = {s: 0 for s in ("atual", "desatualizado", "sem_dados")}
        amostras: dict[str, list[str]] = {s: [] for s in contagem}
        for nome, s in estado.items():
            contagem[s] += 1
            if len(amostras[s]) < 10:
                amostras[s].append(nome)
        resposta = {
            "etiqueta": rotulo,
            "recebidos": len(nomes) + len(invalidos),
            "unicos": len(nomes),
            "invalidos": len(invalidos),
            "invalidos_amostra": invalidos[:10],
            "etiquetas_novas": novas,
            "dias": corpo.dias,
            **contagem,
            "a_consultar": contagem["desatualizado"] + contagem["sem_dados"],
            "amostras": amostras,
        }
        await auditar(
            servicos,
            ident,
            "lista",
            rotulo,
            {k: resposta[k] for k in ("unicos", "invalidos", "a_consultar")},
        )
        return resposta

    @app.get("/v1/listas/{etiqueta}/consultar", tags=["análises"], response_model=None)
    async def a_consultar(
        etiqueta: str,
        dias: int = Query(30, ge=0, le=3650),
        formato: Literal["txt", "json"] = "txt",
        _: Identidade = c.navegador,
    ) -> PlainTextResponse | dict[str, Any]:
        """O que o robô precisa buscar: entidades da etiqueta sem dados ou com captura mais
        velha que ``dias``. Em txt, um CNJ por linha (para o n8n iterar)."""
        async with servicos.db.leitura() as conn:
            nomes = await analises.entidades_da_etiqueta(conn, etiqueta)
            estado = await analises.situacao(conn, nomes, dias)
        faltam = [n for n in nomes if estado[n] != "atual"]
        if formato == "json":
            return {
                "etiqueta": etiqueta,
                "total": len(nomes),
                "a_consultar": len(faltam),
                "entidades": [{"entidade": n, "situacao": estado[n]} for n in faltam],
            }
        return PlainTextResponse("".join(f"{n}\n" for n in faltam))

    @app.get("/v1/analises/colunas", tags=["análises"])
    async def colunas(_: Identidade = leitor) -> dict[str, Any]:
        """O vocabulário da tabela: colunas fixas, indicadores do pacote e sufixos."""
        c = Colunas(servicos.biblioteca, None, "x")
        return {
            "padrao": c.nomes,
            "fixas": [*analises._FIXAS, "parte_polo", "qtd_<lista>"],
            "campos": sorted(c.campos),
            "quantidades": sorted(f"qtd_{x}" for x in c.listas),
            "indicadores": c.indicadores,
            "fases": list(analises.FASES),
            # As listas fechadas: cada valor que a ficha pode trazer, com o que ele quer dizer.
            "tipos": servicos.biblioteca.listas_fechadas(),
            "indicadores_sim_nao": sorted(c.booleanos),
            "indicadores_com_parte": sorted(c.com_alvo),
            "sufixos": list(analises._SUFIXOS),
            "anotacoes": "anot_<campo>: o valor anotado por fora mais recente (D-32)",
            "financeiro": "fin_<item>: valor_causa, valor_condenacao... ou campo anotado (D-33)",
        }

    @app.get("/v1/analises/tabela", tags=["análises"], response_model=None)
    async def tabela(
        filtro: FiltroQuery,
        campos: str | None = Query(
            None, max_length=2000, description="colunas separadas por vírgula (vazio: padrão)"
        ),
        parte: str | None = Query(
            None, max_length=200, description="regex do nome do cliente: banco x|empresa y"
        ),
        evidencias: bool = Query(False, description="inclui o trecho de cada indicador"),
        formato: Literal["csv", "jsonl", "json"] = "csv",
        separador: Literal[";", ",", "tab"] = ";",
        limite: int | None = Query(None, ge=1, le=1_000_000),
        ident: Identidade = leitor,
    ) -> StreamingResponse | dict[str, Any]:
        """Uma linha por entidade, para planilha ou n8n. CSV com ``;`` e vírgula decimal abre
        direto no Excel em português. Em streaming: 30 mil linhas sem segurar memória."""
        filtro.validar()
        cols = Colunas(servicos.biblioteca, lista_param(campos), parte, evidencias)
        fluxo = servicos.travas.acompanhar(
            ident.cliente if ident.geral else None,
            analises.linhas(servicos.db, filtro, cols, ident.escopo, limite=limite),
        )
        await auditar(
            servicos, ident, "tabela", formato, {"filtro": sem_vazios(filtro), "parte": parte}
        )
        if formato == "json":
            itens = [x async for x in fluxo]
            return {"colunas": cols.nomes, "total": len(itens), "itens": itens}
        sep = "\t" if separador == "tab" else separador

        async def corpo() -> AsyncIterator[bytes]:
            if formato == "csv":
                yield analises.csv_cabecalho(cols.nomes, sep).encode()
            bloco: list[dict[str, Any]] = []
            async for item in fluxo:
                bloco.append(item)
                if len(bloco) >= analises.LOTE:
                    yield serializar(bloco, cols.nomes, formato, sep)
                    bloco = []
            if bloco:
                yield serializar(bloco, cols.nomes, formato, sep)

        nome = f"analise-{_recorte(filtro)}-{time.strftime('%Y%m%d')}"
        tipo = "text/csv; charset=utf-8" if formato == "csv" else "application/x-ndjson"
        extensao = "csv" if formato == "csv" else "jsonl"
        return StreamingResponse(
            corpo(),
            media_type=tipo,
            headers={"Content-Disposition": f'attachment; filename="{nome}.{extensao}"'},
        )

    @app.get("/v1/analises/carteira", tags=["análises"], response_model=None)
    async def relatorio_da_carteira(
        filtro: FiltroQuery,
        em_nome_de: str = Query(..., max_length=600, description=EM_NOME_DE),
        por: str | None = Query(
            None, max_length=200, description="separa o placar por até 2 colunas: tribunal,classe"
        ),
        dias: int = Query(
            carteira.MUITO_TEMPO, ge=1, le=3650, description="a partir de quando é muito tempo"
        ),
        lista: str | None = Query(
            None, max_length=30, description="só os processos de: " + ", ".join(carteira.LISTAS)
        ),
        formato: Literal["json", "md", "csv"] = Query(
            "json", description="md: em texto; csv: com lista, todos os processos dela"
        ),
        limite: int = Query(50, ge=1, le=500, description="com lista: por página"),
        depois_de: str | None = Query(None, max_length=240, description="o proximo recebido"),
        ident: Identidade = leitor,
    ) -> dict[str, Any] | Response:
        """O que pede atenção e como a carteira está indo, do lado de quem você disser (D-338).

        ``em_nome_de`` vale só nesta chamada: nada fica guardado. O processo em que a pessoa não
        aparece fica de fora, e ``fora`` diz quantos. Em ``atencao`` cada processo está uma vez,
        no motivo mais urgente. Percentual só a partir de 20 casos (D-339).

        Com ``lista``, vêm os processos dela, com o motivo e desde quando; ``csv`` traz todos."""
        filtro.validar()
        quem = carteira.ler(em_nome_de)
        if lista is not None and lista not in carteira.LISTAS:
            raise ValueError(f"lista: use {', '.join(carteira.LISTAS)}")
        if formato == "csv" and lista is None:
            raise ValueError("csv: diga a lista (todos traz o recorte inteiro)")
        if formato == "md" and lista is not None:
            raise ValueError("md: é do relatório inteiro; da lista, use json ou csv")
        grupos = lista_param(por)
        if grupos and len(grupos) > 2:
            raise ValueError("por: até 2 colunas")
        todas, fora = await carteira.ler_carteira(
            servicos.db,
            filtro,
            quem,
            servicos.biblioteca,
            cliente=ident.escopo,
            por=grupos,
            dias=dias,
            esperar=servicos.esperar,
        )
        if lista is None:
            relatorio = carteira.montar(todas, quem, grupos, fora, dias)
            if formato == "md":
                return PlainTextResponse(
                    carteira.em_markdown(relatorio), media_type="text/markdown"
                )
            return relatorio
        if formato == "json":
            return carteira.pagina(todas, lista, limite, depois_de)
        await auditar(servicos, ident, "carteira", lista, {"filtro": sem_vazios(filtro)})

        async def cada() -> AsyncIterator[dict[str, Any]]:
            for item in carteira.pagina(todas, lista, len(todas) or 1, None)["itens"]:
                yield {"entidade": item["numero"], **item}

        fluxo = servicos.travas.acompanhar(ident.cliente if ident.geral else None, cada())

        async def corpo() -> AsyncIterator[bytes]:
            yield analises.csv_cabecalho(carteira.PLANILHA, ";").encode()
            async for item in fluxo:
                yield analises.csv_linhas([item], carteira.PLANILHA, ";").encode()

        nome = f"carteira-{lista}-{time.strftime('%Y%m%d')}.csv"
        return StreamingResponse(
            corpo(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    @app.get("/v1/analises/contagem", tags=["análises"])
    async def contagem(
        filtro: FiltroQuery,
        por: str = Query(..., max_length=300, description="até 3 colunas: desfecho,tribunal"),
        parte: str | None = Query(None, max_length=200),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Quantos processos (e quanto em valor da causa) por combinação de colunas.

        ``etiqueta`` conta cada etiqueta (o processo com duas aparece nas duas, e ``total`` não
        o conta duas vezes); ``etiquetas`` agrupa pela combinação. ``fonte`` conta cada fonte.
        ``tribunal`` (sem capa), ``uf``, ``ano`` e ``nasceu_em`` saem do número (D-319).

        Leitor: só os processos inteiros nas visões dele, e só colunas lidas do resumo
        (campos, indicadores, último marco, quantidades): etiquetas e anotações são internas."""
        filtro.validar()
        grupos = lista_param(por) or []
        if not 1 <= len(grupos) <= 3:
            raise ValueError("por: de 1 a 3 colunas")
        cols = Colunas(servicos.biblioteca, list(dict.fromkeys([*grupos, "valor_causa"])), parte)
        rapido = await analises.contar_sql(
            servicos.db, filtro, cols, grupos, ident.escopo, inteiras=ident.escopo is not None
        )
        if rapido is None and ident.escopo is not None:
            raise ValueError(
                "para leitor, conte por campo, indicador, ultimo_marco ou qtd_* (sem parte)"
            )
        if rapido is not None:
            # Um processo com duas etiquetas ou fontes está em dois grupos: o total sai à parte.
            unicos: list[dict[str, Any]] | None = rapido
            if {"etiqueta", "fonte"} & {*grupos}:
                unicos = await analises.contar_sql(
                    servicos.db,
                    filtro,
                    cols,
                    ["entidade_unica"],
                    ident.escopo,
                    inteiras=ident.escopo is not None,
                )
            return {
                "por": grupos,
                "total": sum(g["entidades"] for g in unicos or []),
                "valor_causa": round(sum(g.get("valor_causa", 0.0) for g in unicos or []), 2),
                "grupos": rapido,
            }
        itens = [x async for x in analises.linhas(servicos.db, filtro, cols)]
        return {
            "por": grupos,
            "total": len(itens),
            "valor_causa": round(
                sum(float(x["valor_causa"]) for x in itens if e_numero(x.get("valor_causa"))), 2
            ),
            "grupos": analises.contar(itens, grupos),
        }
