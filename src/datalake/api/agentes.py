"""Rotas para agentes: ler em pedaços (D-110), curar em lote e a fila do dia (D-111)."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import (
    aceitos,
    aprendizado,
    atualizacao,
    carteira,
    conhecimento,
    consultas,
    curadoria,
    eficiencia,
    entrega,
    faltas,
    leitura,
    relacoes,
    releitura,
    saude,
)
from ..chaves import CNJ_FORMATADO, FONTE_DESCOBERTA, normalizar_entidade, problema_cnj
from ..entender import Dia, em_ordem
from ..ficha import ficha_markdown
from ..ingestao import Entrada, ingerir
from ..objetiva import ficha_objetiva
from ..pipeline import NaoEncontrado
from ..schema import auditoria
from ..servicos import Servicos
from ..simples import ficha_simples
from ..sintese import sintese
from ..verificacao import ERRO, a_avisar
from .auth import Identidade, exigir
from .entradas import AceiteIn, Continuar, Remessa
from .rotas.apoio import (
    auditar,
    conferir_abertura,
    conferir_entrega,
    conferir_etiquetas,
    usar_envio,
)
from .rotas.filtros import EM_NOME_DE

DATA = r"^\d{4}-\d{2}(-\d{2})?$"
MAX_FICHAS = 20
# Vinte fichas inteiras não cabem no contexto de um modelo: o que passar do teto fica em
# ``faltam`` para a chamada seguinte. Em JSON o teto só protege a memória do serviço.
TETO = {
    "md": 60_000,
    "sintese": 60_000,
    "resumida": 1_000_000,
    "simples": 2_000_000,
    "json": 8_000_000,
}
MAX_DECISOES = 200
LOTE_RELACAO = 100  # por transação: planilha grande não faz a captura dos robôs esperar


def _escrever_cursor(quando: float, nome: str) -> str:
    return f"{quando!r}~{nome}"


def _cursor(texto: str | None) -> tuple[float, str]:
    """Até onde o cliente já leu. Só o instante não basta: uma carga grava muitas de uma vez."""
    if not texto:
        return 0.0, ""
    quando, _, nome = texto.partition("~")
    try:
        instante = float(quando)
    except ValueError:
        instante = math.nan
    if not math.isfinite(instante) or not nome:
        raise HTTPException(422, "``depois_de`` não é um ``proximo`` desta rota: mande como veio")
    return instante, nome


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


class CopiaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acao: saude.Acao


class RelacaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dados: str | list[Any] | dict[str, Any] = Field(
        description="como vier: planilha colada, CSV, lista de objetos ou de linhas, DataFrame"
    )
    busca: str | None = Field(
        default=None,
        max_length=140,
        description="o que foi pesquisado, para as linhas que não dizem: cnpj:..., cpf:..., "
        "oab:RN12345 ou nome:...",
    )
    fonte: str | None = Field(
        default=None, min_length=2, max_length=200, description="de onde saiu: certidão do TJRN"
    )
    etiquetas: str | list[str] = Field(default_factory=list, description="de todos os processos")
    colunas: dict[str, str] = Field(
        default_factory=dict,
        max_length=60,
        description='corrige o reconhecimento: {"Feito": "numero"}. Campos: '
        + ", ".join(relacoes.CAMPOS),
    )
    simular: bool = Field(default=False, description="true: só mostra o que seria feito")
    avisar_clientes: bool = Field(
        default=True,
        description="se uma etiqueta abre processo a algum cliente, responde 409 com quem e "
        "quantos em vez de gravar; repita com false para confirmar. Token de robô não confirma",
    )
    envio: Remessa = None


def registrar(
    app: FastAPI,
    servicos: Servicos,
    retrato: Callable[[], Awaitable[dict[str, Any]]],
    fontes_piorando: Callable[[], Awaitable[list[dict[str, Any]]]],
) -> None:
    db = servicos.db
    consumidor = Depends(exigir("ia", "leitor"))
    ia = Depends(exigir("ia"))
    curador = Depends(exigir("curador"))
    robo = Depends(exigir("robo", "ia"))
    # Só o agente com essa permissão: a IA da equipe já tem ver_operacao, e a lista dela tem teto.
    da_saude = Depends(exigir("agente"))

    @app.post("/v1/relacoes", tags=["robôs"])
    async def enviar_relacao(corpo: RelacaoIn, ident: Identidade = robo) -> dict[str, Any]:
        """Vários processos numa chamada, sem formato fixo (D-114). Acha as colunas do número, do
        que foi pesquisado e da fonte; junta as linhas do mesmo processo e cria a ficha mínima.

        ``novos`` são os que a base não tinha; ``novas_buscas``, os que ela tinha mas não por esta
        pesquisa ou fonte. Nada é pedido aos robôs: enriquecer é outra chamada
        (``POST /v1/pedidos:lote`` com a etiqueta)."""
        gerais, ruins = conhecimento.etiquetas_da_captura(corpo.etiquetas)
        if ruins:
            raise HTTPException(422, f"etiqueta inválida: {', '.join(ruins)}")
        r = await asyncio.to_thread(
            relacoes.ler, corpo.dados, busca=corpo.busca, fonte=corpo.fonte, colunas=corpo.colunas
        )
        if not r.itens:
            motivo = r.recusados[0]["motivo"] if r.recusados else "a relação está vazia"
            raise HTTPException(422, f"nenhum processo na relação: {motivo}")
        rotulos = {n: list(dict.fromkeys([*gerais, *r.etiquetas.get(n, [])])) for n in r.itens}
        if not corpo.simular:
            await conferir_etiquetas(
                servicos, ident, sorted({e for es in rotulos.values() for e in es})
            )
            if corpo.avisar_clientes and ident.papel != "robo":
                por_rotulo: dict[str, list[str]] = {}
                for n, es in rotulos.items():
                    for e in es:
                        por_rotulo.setdefault(e, []).append(n)
                async with db.leitura() as conn:
                    for e, nomes in sorted(por_rotulo.items()):
                        await conferir_abertura(conn, [e], nomes)
        if ident.etiqueta:  # a do acesso, também no processo que veio repetido (D-234)
            rotulos = {n: list(dict.fromkeys([ident.etiqueta, *es])) for n, es in rotulos.items()}
        async with db.leitura() as conn:
            situacao = await relacoes.comparar(conn, r.itens)
            abre = await curadoria.clientes_que_veem(
                conn, sorted({e for es in rotulos.values() for e in es})
            )
        if not corpo.simular:
            await gravar_relacao(r, situacao, rotulos, ident, corpo.envio)
        contagem = {s: 0 for s in (relacoes.NOVO, relacoes.NOVA_BUSCA, relacoes.REPETIDO)}
        for s in situacao.values():
            contagem[s] += 1
        return {
            "simulado": corpo.simular,
            "contagem": {
                "linhas": r.linhas,
                "processos": len(r.itens),
                **contagem,
                "recusado": len(r.recusados),
            },
            "novos": [n for n, s in situacao.items() if s == relacoes.NOVO],
            "novas_buscas": [n for n, s in situacao.items() if s == relacoes.NOVA_BUSCA],
            "recusados": r.recusados[:500],
            "avisos": r.avisos[:100],
            "colunas": r.colunas,
            "colunas_ignoradas": r.ignoradas,
            "clientes_que_veem": abre,
            "exemplos": list(r.itens.values())[:3],
        }

    async def gravar_relacao(
        r: relacoes.Relacao,
        situacao: dict[str, str],
        rotulos: dict[str, list[str]],
        ident: Identidade,
        envio: str | None,
    ) -> None:
        # O worker que varre todo dia reenvia quase tudo igual: só a etiqueta ainda interessa.
        iguais = {
            n
            for n, item in r.itens.items()
            if situacao[n] == relacoes.REPETIDO and not relacoes.DETALHES & item.keys()
        }
        entradas = [
            Entrada(
                chave=f"{FONTE_DESCOBERTA}:{n}:descoberta",
                conteudo=item,
                origem="relacao",
                formato="json",
                etiquetas=rotulos[n],
            )
            for n, item in r.itens.items()
            if n not in iguais
        ]
        await conferir_entrega(servicos, ident, entradas)
        await usar_envio(servicos, ident, envio, entradas)
        for i in range(0, len(entradas), LOTE_RELACAO):
            await ingerir(db, entradas[i : i + LOTE_RELACAO], ident.impressao, servicos.biblioteca)
            servicos.pipeline.acordar.set()
        por_rotulo: dict[str, list[str]] = {}
        for n in iguais:
            for rotulo in rotulos[n]:
                por_rotulo.setdefault(rotulo, []).append(n)
        async with db.escrita() as conn:
            for rotulo, nomes in por_rotulo.items():
                for i in range(0, len(nomes), LOTE_RELACAO):
                    parte = nomes[i : i + LOTE_RELACAO]
                    await conhecimento.etiquetar(conn, parte, [rotulo], ident.impressao)
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=ident.impressao,
                    acao="relacao",
                    alvo=",".join(sorted({e for es in rotulos.values() for e in es}))[:300] or None,
                    detalhes={"processos": len(r.itens), "enviados": len(entradas)},
                )
            )

    @app.get("/v1/entidades/{entidade:path}/andamentos", tags=["consumo"])
    async def andamentos(
        entidade: str,
        lista: Literal["andamentos", "publicacoes"] = "andamentos",
        q: str | None = Query(None, max_length=200, description="todas as palavras, sem acento"),
        desde: Dia | None = Query(None, pattern=DATA, description="AAAA-MM-DD, inclusive"),
        ate: Dia | None = Query(None, pattern=DATA, description="AAAA-MM-DD, inclusive"),
        limite: int = Query(50, ge=1, le=500),
        depois_de: Continuar = 0,
        antes_de: int = Query(0, ge=0, include_in_schema=False),  # o nome antigo (D-239)
        ident: Identidade = consumidor,
    ) -> dict[str, Any]:
        """Todos os andamentos (ou publicações) do processo, do mais novo para o mais antigo, em
        páginas. A ficha em Markdown mostra só os principais; aqui está o resto, com o texto
        inteiro. Item sem data só aparece sem filtro de data."""
        nome = normalizar_entidade(entidade)

        async def ler(conn: AsyncConnection) -> Any:
            c = None
            if ident.escopo is None or await conhecimento.visivel(conn, nome, ident.escopo):
                c = await consultas.consolidado(conn, nome)
            return c

        c = await db.num_passo(ler)
        if c is None:
            raise NaoEncontrado("nada publicado para esta entidade")
        em_ordem("desde", desde, "ate", ate)
        return leitura.andamentos(
            nome,
            c,
            lista=lista,
            q=q,
            desde=desde,
            ate=ate,
            limite=limite,
            antes_de=depois_de or antes_de,
        )

    @app.get("/v1/fichas", tags=["consumo"], response_model=None)
    async def varias_fichas(
        numeros: str | None = Query(
            None,
            max_length=1000,
            description=f"até {MAX_FICHAS} CNJs, com vírgula. Sem ele: as que mudaram",
        ),
        formato: Literal["resumo", "resumida", "sintese", "simples", "md", "json"] = "resumo",
        depois_de: str | None = Query(
            None, max_length=240, description="sem ``numeros``: o ``proximo`` recebido"
        ),
        limite: int = Query(MAX_FICHAS, ge=1, le=100, description="sem ``numeros``: por página"),
        em_nome_de: str | None = Query(
            None, max_length=600, description=f"só na resumida; {EM_NOME_DE}"
        ),
        ident: Identidade = consumidor,
    ) -> JSONResponse:
        """Várias fichas numa chamada: as que você citar ou, sem ``numeros``, as que mudaram.

        Só o que mudou: guarde o ``proximo`` e mande em ``depois_de`` na vez seguinte; na primeira,
        chame sem ele e vem a carteira toda. Repita enquanto ``mais`` for verdadeiro. O processo
        antigo que entrou agora na carteira também vem. ``na_carteira`` diz quantos são: se você
        guarda mais do que isso, algum saiu, e ``GET /v1/entidades`` traz a lista (D-336).

        ``resumida``: uma tela por processo, em JSON, para o software do escritório;
        ``resumo``: o essencial e se dá para confiar; ``sintese``:
        meia página de texto por processo, com a fonte de cada linha; ``simples``
        (valor direto, fontes à parte), ``md`` e ``json``: a ficha inteira, até o teto de tamanho
        (o que não coube volta em ``faltam``, para a próxima chamada). Número errado ou fora da
        carteira vem com o estado dele, e com o pedido em andamento se houver, e não derruba os
        outros."""
        pedidos = list(dict.fromkeys(n.strip() for n in (numeros or "").split(",") if n.strip()))
        if numeros is not None and not 1 <= len(pedidos) <= MAX_FICHAS:
            raise HTTPException(422, f"informe de 1 a {MAX_FICHAS} números, separados por vírgula")
        if numeros is not None and depois_de is not None:
            raise HTTPException(422, "``depois_de`` é de quem não manda ``numeros``: use um só")
        cursor = _cursor(depois_de)
        quem = carteira.para_a_ficha(em_nome_de, formato)

        async def ler(conn: AsyncConnection) -> Any:
            quando: dict[str, float] = {}
            if numeros is None:  # um a mais, para saber se há outra página
                quando = dict(await conhecimento.mudadas(conn, ident.escopo, cursor, limite + 1))
            itens: list[dict[str, Any]] = []
            faltam: list[str] = []
            gasto = 0
            nomes = {p: normalizar_entidade(p) for p in pedidos} or {
                n: n for n in list(quando)[:limite]
            }
            visiveis = (
                list(nomes)
                if quando
                else [
                    n
                    for n in dict.fromkeys(nomes.values())
                    if ident.escopo is None or await conhecimento.visivel(conn, n, ident.escopo)
                ]
            )
            curtos = (
                await leitura.resumos(conn, visiveis, ident.escopo) if formato == "resumo" else {}
            )
            em_pe = await entrega.andamento(conn, list(nomes.values()), ident.escopo)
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
                        nota["falta"] = faltas.da_ficha(nota)
                        if formato in ("resumida", "sintese"):
                            nota["esperar"] = servicos.esperar.na_ficha(nota)
                        if formato in ("simples", "resumida"):
                            conteudo = {
                                "ficha": ficha_simples(nota)
                                if formato == "simples"
                                else ficha_objetiva(
                                    nota,
                                    em_nome_de=await carteira.da_nota(
                                        conn, quem, nota, ident.escopo
                                    ),
                                )
                            }
                            tamanho = len(json.dumps(conteudo, default=str))
                        elif formato in ("md", "sintese"):
                            montar = ficha_markdown if formato == "md" else sintese
                            conteudo = {"texto": montar(nota)}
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
                    else {"numero": nome, "estado": "nao_encontrada", **em_pe.get(nome, {})}
                )
            if numeros is not None:
                return itens, faltam, {}
            vieram = [i["numero"] for i in itens]
            mais = len(quando) > len(vieram)
            fim = _escrever_cursor(quando[vieram[-1]], vieram[-1]) if vieram else depois_de
            pagina: dict[str, Any] = {"proximo": fim, "mais": mais}
            if not mais:
                pagina["na_carteira"] = await conhecimento.quantos(conn, ident.escopo)
            return itens, [], pagina

        itens, faltam, pagina = await db.num_passo(ler)
        contagem: dict[str, int] = {}
        for i in itens:
            contagem[i["estado"]] = contagem.get(i["estado"], 0) + 1
        if numeros is not None:  # acompanhar a carteira não é abrir cada processo dela
            servicos.leituras.abriu(i["numero"] for i in itens if i["estado"] == "ok")
        # Já é JSON puro: passar pelo codificador do FastAPI dobraria o tempo de fichas grandes.
        return JSONResponse({"contagem": contagem, "itens": itens, "faltam": faltam, **pagina})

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
        certeza. O que se repete em muitos processos: ``GET /v1/conflitos/padroes``."""
        async with db.leitura() as conn:
            return await curadoria.listar_conflitos(
                conn,
                campo=campo,
                fonte=fonte,
                etiqueta=etiqueta,
                depois_de=depois_de,
                limite=limite,
            )

    @app.get("/v1/conflitos/padroes", tags=["organização"])
    async def padroes_de_conflito(
        campo: str | None = Query(None, pattern=r"^[a-z][a-z0-9_]{0,79}$"),
        etiqueta: str | None = Query(None, max_length=800),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """O mesmo par de fontes discordando do mesmo campo em muitos processos: vale uma regra ou
        a correção do script, e não decidir um a um. ``cem_vezes``: os processos em que um valor é
        exatamente 100 vezes o outro, sinal de vírgula perdida (D-328)."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await curadoria.padroes_de_conflito(conn, campo=campo, etiqueta=etiqueta)

        return await db.num_passo(ler)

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
        piorando = await fontes_piorando()
        bib = servicos.biblioteca
        scripts_locais = sorted(
            s.nome
            for s in bib.scripts.values()
            if s.caminho.is_relative_to(servicos.settings.pacote_local)
        )
        parados = [x["script"] for x in bib.locais if x["situacao"] == "ignorado"]

        relendo, faltam = servicos.relendo, servicos.faltam

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            parada = await releitura.parada(conn, bib)
            fila = await curadoria.hoje(
                conn,
                atual,
                ident.papel == "curador",
                scripts_locais=scripts_locais,
                parados=parados,
                piorando=piorando,
                repetidas=await aprendizado.repetidas(conn, bib),
                configuracao=a_avisar(servicos.settings, app.state.medidor.endereco_errado),
                travados=servicos.travas.travados(),
                fora_do_ritmo=servicos.ritmo.a_ver(),
                webhooks=await servicos.webhooks.parados(conn),
                parada=parada,
                fixos=servicos.webhooks.fixos(),
            )
            for i in fila["itens"]:
                if i["ferramenta"] in servicos.fora_do_mcp.nomes:  # tirada do MCP: é da pessoa
                    i["ferramenta"] = None
            decisoes = sum(i["quem_decide"] == "curador" for i in fila["itens"])
            aviso = await atualizacao.aviso(conn, relendo, decisoes, faltam=faltam, parada=parada)
            return {**fila, "atualizacao": aviso}

        return await db.num_passo(ler)

    @app.get("/v1/operacao/saude", tags=["saúde"])
    async def ver_saude(ident: Identidade = da_saude) -> dict[str, Any]:
        """A saúde do serviço para a IA que cuida dele: eficiência, máquina, cópias, erros e o que
        fazer, com o comando pronto para o dono. Sem processo, pessoa, cliente nem texto de
        terceiros (D-367)."""
        fila = await fazer_hoje(ident)
        async with db.leitura() as conn:
            percebidos = await saude.anotados(conn)
        return saude.montar(await retrato(), fila["itens"], percebidos, servicos.copia.ultima)

    @app.post("/v1/operacao/copia", tags=["saúde"], status_code=202)
    async def pedir_copia(corpo: CopiaIn, ident: Identidade = da_saude) -> dict[str, Any]:
        """Faz agora uma cópia do banco (``fazer``) ou baixa e abre a de fora do servidor
        (``testar_fora``). Responde na hora; o resultado sai em ``copias.pedida`` da saúde. Uma por
        vez, com uma hora entre cópias e seis entre testes."""
        feito = servicos.copia.pedir(corpo.acao)
        await auditar(servicos, ident, "pedir_copia", None, {"acao": corpo.acao})
        return feito

    @app.post("/v1/curadoria/hoje:visto", tags=["organização"])
    async def visto(ident: Identidade = curador) -> dict[str, Any]:
        """Tira da fila do dia o resumo da última atualização (``atualizacao``). Sozinho, ele sai
        em uma semana."""
        async with db.escrita() as conn:
            await atualizacao.marcar_visto(conn, ident.quem)
        return {"visto": True}

    @app.put("/v1/curadoria/aceitos", tags=["organização"])
    async def conviver(corpo: AceiteIn, ident: Identidade = curador) -> dict[str, Any]:
        """“Convivo com isso”: tira da fila do dia um aviso que não atrasa ninguém, ou o põe de
        volta (D-356). Ele volta sozinho se crescer metade a mais, e pelo menos cinco, sobre o
        ``total`` aceito."""
        codigo = corpo.tipo.removeprefix(aceitos.CONFIGURACAO)
        if corpo.acao == "aceitar" and corpo.tipo not in aceitos.ACEITAVEIS:
            avisos = a_avisar(servicos.settings, app.state.medidor.endereco_errado)
            alertas = {a.codigo for a in avisos if a.nivel != ERRO}
            if codigo == corpo.tipo or codigo not in alertas:
                raise HTTPException(
                    422,
                    f"{corpo.tipo!r} não se aceita: pede ação. Dá para aceitar: "
                    + ", ".join(
                        [
                            *aceitos.ACEITAVEIS,
                            *(aceitos.CONFIGURACAO + c for c in sorted(alertas)),
                        ]
                    ),
                )
        async with db.escrita() as conn:
            mudou = await aceitos.decidir(
                conn, corpo.tipo, corpo.acao, corpo.total, ident.quem, ident.rotulo
            )
        return {"mudou": mudou}


def resumo_eficiencia(retrato: dict[str, Any]) -> str:
    """A eficiência em Markdown curto, sem o resto da telemetria."""
    linhas = eficiencia.linhas(retrato["eficiencia"])
    urgentes = [m for m in retrato["melhorias"] if m["gravidade"] == "alta"]
    if urgentes:
        linhas += ["", "Urgente:"] + [f"- {m['titulo']}. {m['acao']}" for m in urgentes[:3]]
    return "\n".join(linhas) + "\n"
