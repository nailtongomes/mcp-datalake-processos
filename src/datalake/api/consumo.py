"""O que o cliente usa além da ficha: o formato dele (D-105) e os PDFs (D-106)."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import conhecimento, consultas, depara, modelos
from ..analises import Filtro
from ..biblioteca import Biblioteca
from ..chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ..ingestao import Entrada, ingerir
from ..pedidos import solto
from ..pipeline import NaoEncontrado
from ..schema import auditoria, entidades
from ..servicos import Servicos
from .auth import Identidade, exigir
from .rotas.apoio import conferir_entrega, conferir_etiquetas

CLIENTE = r"^[A-Za-z0-9._@-]{1,80}$"
INICIAL = "Petição inicial"
LEITURA = (7_000, 5_000)  # início e fim servidos de uma vez: qualificação, pedidos e assinatura
PEDACO = sum(LEITURA)

SEM_FORMATO = (
    "nenhum formato cadastrado: envie um exemplo preenchido, a tabela de para ou o JSON Schema em "
    "PUT /v1/modelo (MCP: definir_formato)"
)


class ModeloIn(BaseModel):
    """O formato do cliente, do jeito que for mais fácil para ele (D-165): um ``exemplo``
    preenchido, a tabela ``de_para``, os dois (o ``de_para`` corrige o exemplo) ou o JSON Schema."""

    model_config = ConfigDict(extra="forbid")
    exemplo: dict[str, Any] | list[dict[str, Any]] | str | None = Field(
        default=None,
        description="um processo como o seu sistema usa: objeto JSON, ou o cabeçalho e uma "
        "linha da planilha",
    )
    de_para: depara.DePara | None = Field(
        default=None,
        description='{"NUM_PROC": {"de": "numero", "ajuste": "digitos"}, "DS_CLASSE": "classe"}',
    )
    esquema: dict[str, Any] | None = Field(default=None, description="o JSON Schema do cliente")
    aplicar: bool = Field(default=False, description="false só ensaia: nada é gravado")
    numero: str | None = Field(default=None, max_length=200, description="processo do ensaio")

    @model_validator(mode="after")
    def _um_jeito(self) -> ModeloIn:
        if (self.esquema is None) == (self.exemplo is None and self.de_para is None):
            raise ValueError("envie exemplo, de_para ou os dois; ou então só o esquema")
        return self


class AnexoIn(BaseModel):
    """Um arquivo do processo: o endereço (D-36), o texto extraído dele, ou os dois (D-151)."""

    model_config = ConfigDict(extra="forbid")
    link: str | None = Field(
        default=None,
        max_length=2000,
        pattern=r"^(https?|s3|file|smb)://\S+$",
        validation_alias=AliasChoices("link", "local"),
        description="onde o arquivo está; dispensável quando vai o texto",
    )
    peca: Literal["copia_integral", "peticao_inicial", "documento"] = "documento"
    nome: str | None = Field(default=None, max_length=300)
    documento: str | None = Field(default=None, max_length=120, description="id no sistema")
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    paginas: int | None = Field(default=None, ge=0)
    texto: str | None = Field(default=None, max_length=3_000_000, description="texto extraído")
    tamanho: int | None = Field(default=None, ge=0, description="bytes")
    mime: str | None = Field(default=None, max_length=100)
    origem: str | None = Field(default=None, max_length=100, description="ocr, pdf_texto, autos")
    fonte: str = Field(default="anexo", pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$")
    etiquetas: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _tem_algo(self) -> AnexoIn:
        if not self.link and not (self.texto or "").strip():
            raise ValueError("envie o link do arquivo, o texto dele, ou os dois")
        return self


def dono_de(ident: Identidade, cliente: str | None) -> str:
    """O leitor mexe só no que é dele; ia e curador dizem de qual cliente."""
    if ident.escopo is not None:
        return ident.escopo
    if not cliente:
        raise ValueError("informe ?cliente= (de qual cliente)")
    return cliente


async def modelo_de(
    conn: AsyncConnection, bib: Biblioteca, ident: Identidade, cliente: str | None
) -> modelos.Modelo:
    guardado = await modelos.ler(conn, dono_de(ident, cliente))
    if guardado is None:
        raise NaoEncontrado(SEM_FORMATO)
    return modelos.preparar(guardado["esquema"], bib)


def _arquivos(consolidado: dict[str, Any] | None) -> list[dict[str, Any]]:
    itens = ((consolidado or {}).get("listas") or {}).get("arquivos") or []
    return [i for i in itens if isinstance(i, dict) and i.get("id")]


def _peca(arquivo: dict[str, Any]) -> str:
    if arquivo.get("escopo") == "integral":
        return "copia_integral"
    if solto(arquivo.get("nome")) == solto(INICIAL):
        return "peticao_inicial"
    return "documento" if arquivo.get("escopo") == "documento" else "dados"


def _na_pasta(local: str, pasta: Path | None) -> Path | None:
    """O arquivo de um ``file://``, só se estiver dentro da pasta liberada (sem ``..`` nem
    link simbólico para fora)."""
    if pasta is None:
        return None
    try:
        alvo = Path(unquote(urlsplit(local).path)).resolve(strict=True)
    except (OSError, ValueError):
        return None
    return alvo if alvo.is_file() and alvo.is_relative_to(pasta.resolve()) else None


def registrar(app: FastAPI, servicos: Servicos) -> None:
    db = servicos.db
    leitor = Depends(exigir("leitor", "ia"))
    pasta = servicos.settings.arquivos_dir

    async def auditar(ident: Identidade, acao: str, alvo: str, detalhes: Any = None) -> None:
        async with db.escrita() as conn:
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=ident.impressao,
                    acao=acao,
                    alvo=alvo,
                    detalhes=detalhes,
                )
            )

    # --- Formato do cliente ---------------------------------------------------------------

    @app.get("/v1/modelo", tags=["consumo"])
    async def ver_modelo(
        cliente: str | None = Query(None, pattern=CLIENTE), ident: Identidade = leitor
    ) -> dict[str, Any]:
        """O JSON Schema cadastrado e de onde sai cada propriedade dele."""
        dono = dono_de(ident, cliente)
        async with db.leitura() as conn:
            guardado = await modelos.ler(conn, dono)
        if guardado is None:
            raise NaoEncontrado(SEM_FORMATO)
        m = modelos.preparar(guardado["esquema"], servicos.biblioteca)
        if regras := guardado["esquema"].get("x-de-para"):
            guardado = {**guardado, "esquema": None, "de_para": regras}
        return {"cliente": dono, **guardado, "mapeados": m.mapeados, "sem_origem": m.sem_origem}

    @app.put("/v1/modelo", tags=["consumo"])
    async def definir_modelo(
        corpo: ModeloIn,
        cliente: str | None = Query(None, pattern=CLIENTE),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Ensaia (padrão) ou grava, com ``aplicar=true``, o único formato próprio do cliente.

        Mande um ``exemplo``: um processo da carteira como o seu sistema o mostra. A resposta traz
        o ``de_para`` descoberto, o que precisa de ``confira``, o que ficou ``sem_origem`` e as
        ``diferencas`` entre o exemplo e o que sairia. Corrija mandando só o que mudou em
        ``de_para``, junto com o mesmo exemplo. ``exemplo`` e ``outros_exemplos`` mostram
        processos reais no formato novo. Depois de gravar, use ``?formato=modelo`` em
        ``/v1/entidades/{numero}`` e ``/v1/analises/fichas`` (lá também ``modelo_csv``)."""
        dono = dono_de(ident, cliente)
        bib = servicos.biblioteca
        cru = depara.ler_exemplo(corpo.exemplo) if corpo.exemplo is not None else None
        pedido = corpo.numero or (depara.numero_no_exemplo(cru) if cru else None)
        alvo = normalizar_entidade(pedido) if pedido else None
        e = entidades.c
        async with db.leitura() as conn:
            carteira = await conhecimento.carteira_de(conn, dono)
            q = Filtro().aplicar(select(e.entidade, e.consolidado), carteira)
            primeira = (await conn.execute(q.where(e.entidade == alvo))).first() if alvo else None
            recentes = (
                await conn.execute(
                    q.where(e.entidade != (alvo or "")).order_by(e.atualizado_em.desc()).limit(3)
                )
            ).all()
        if corpo.numero and primeira is None:
            raise NaoEncontrado("nada publicado para esta entidade")
        avisos: list[str] = []
        saida: dict[str, Any] = {}
        regras: dict[str, Any] = corpo.model_dump(exclude_unset=True).get("de_para") or {}
        if cru is not None:
            if primeira is None:
                porque = "não está na carteira" if alvo else "veio sem o número"
                avisos.append(
                    f"o processo do exemplo {porque}: traduzi só pelos nomes. Mande um da "
                    "carteira, com o número, para eu comparar os valores"
                )
            nossa = (
                modelos.ficha_plana(primeira.entidade, primeira.consolidado) if primeira else None
            )
            proposta = await asyncio.to_thread(depara.inferir, cru, nossa, bib, regras)
            regras = proposta.de_para
            saida = {"confira": proposta.confira}
        esquema = corpo.esquema
        if esquema is None:
            esquema = depara.compilar(regras)
            saida = {"de_para": regras, **saida}
        m = modelos.preparar(esquema, bib)
        if not m.mapeados:
            raise ValueError("nenhum campo achou origem na ficha: diga no de_para de onde sai")
        prontas = []
        for linha in [x for x in (primeira, *recentes) if x is not None][:3]:
            dados, faltou = modelos.aplicar(m, linha.entidade, linha.consolidado)
            prontas.append(dados)
            avisos += [a for a in faltou if a not in avisos]
        if cru is not None and primeira is not None:
            saida["diferencas"] = depara.diferencas(cru, prontas[0])[:50]
        if corpo.aplicar:
            async with db.escrita() as conn:
                await modelos.gravar(conn, dono, esquema, ident.impressao)
            await auditar(ident, "definir_modelo", dono, {"propriedades": len(m.mapeados)})
        return {
            "gravado": corpo.aplicar,
            **saida,
            "mapeados": m.mapeados,
            "sem_origem": m.sem_origem,
            "avisos": avisos[: modelos.MAX_AVISOS],
            "exemplo": prontas[0] if prontas else None,
            "outros_exemplos": prontas[1:],
        }

    @app.delete("/v1/modelo", tags=["consumo"])
    async def remover_modelo(
        cliente: str | None = Query(None, pattern=CLIENTE), ident: Identidade = leitor
    ) -> dict[str, Any]:
        dono = dono_de(ident, cliente)
        async with db.escrita() as conn:
            removido = await modelos.remover(conn, dono)
        if not removido:
            raise NaoEncontrado("nenhum formato cadastrado")
        await auditar(ident, "remover_modelo", dono)
        return {"removido": dono}

    # --- PDFs e outros arquivos da ficha ----------------------------------------------------

    async def ficha(entidade: str, ident: Identidade) -> tuple[str, list[dict[str, Any]]]:
        nome = normalizar_entidade(entidade)

        async def ler(conn: AsyncConnection) -> Any:
            ve = ident.escopo is None or await conhecimento.visivel(conn, nome, ident.escopo)
            c = await consultas.consolidado(conn, nome) if ve else None
            return c

        c = await db.num_passo(ler)
        if c is None:
            raise NaoEncontrado("nada publicado para esta entidade")
        return nome, _arquivos(c)

    @app.get("/v1/entidades/{entidade:path}/arquivos", tags=["consumo"])
    async def listar_arquivos(entidade: str, ident: Identidade = leitor) -> dict[str, Any]:
        """Cópia integral, petição inicial e outros PDFs anexados à ficha, com ``baixar``."""
        nome, itens = await ficha(entidade, ident)
        base = f"/v1/entidades/{quote(nome, safe='')}/arquivos/"
        campos = ("id", "nome", "documento", "paginas", "tamanho", "mime", "sha256", "origem")
        return {
            "entidade": nome,
            "arquivos": [
                {
                    **{c: a[c] for c in campos if a.get(c) is not None},
                    "peca": _peca(a),
                    "baixar": base + quote(a["id"], safe=":"),
                    "tem_texto": bool(a.get("tem_texto")),
                    **(
                        {"ler": base + quote(a["id"], safe=":") + "/texto"}
                        if a.get("tem_texto")
                        else {}
                    ),
                    # Atalho para navegador, que não manda o token numa âncora comum.
                    **(
                        {"link": a["local"]}
                        if urlsplit(str(a.get("local") or "")).scheme in ("http", "https")
                        else {}
                    ),
                }
                for a in itens
            ],
        }

    def procurar(itens: list[dict[str, Any]], arquivo: str) -> dict[str, Any]:
        achado = next((a for a in itens if a["id"] == arquivo), None) or next(
            (a for a in itens if _peca(a) == arquivo and arquivo != "documento"), None
        )
        if achado is None:
            raise NaoEncontrado("a ficha não tem este arquivo; dá para pedir em /v1/solicitacoes")
        return achado

    @app.get("/v1/entidades/{entidade:path}/arquivos/{arquivo:path}/texto", tags=["consumo"])
    async def ler_arquivo(
        entidade: str,
        arquivo: str,
        inicio: int | None = Query(None, ge=0, description="lê a partir deste caractere"),
        inteiro: bool = Query(False, description="tudo o que está guardado, de uma vez"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """O texto de um arquivo da ficha, pelo ``id`` ou pela peça (``peticao_inicial``) (D-151).

        Sem nada, vêm o início e o fim (12 mil caracteres): na petição inicial, é onde estão as
        partes, os pedidos e o valor da causa. ``recortado`` diz se ficou algo de fora;
        ``inicio`` lê em pedaços e ``proximo`` diz de onde continuar."""
        nome, itens = await ficha(entidade, ident)
        achado = procurar(itens, arquivo)
        async with db.leitura() as conn:
            guardado = await conhecimento.texto_do_arquivo(conn, nome, achado["id"])
        if guardado is None:
            raise NaoEncontrado("este arquivo está na ficha sem o texto: abra em baixar")
        texto = guardado.pop("texto")
        total, proximo = len(texto), None
        if inicio is not None:
            texto = texto[inicio : inicio + PEDACO]
            proximo = inicio + PEDACO if inicio + PEDACO < total else None
        elif not inteiro and total > PEDACO:
            comeco, fim = LEITURA
            fora = total - PEDACO
            texto = f"{texto[:comeco]}\n\n[… {fora} caracteres do meio …]\n\n{texto[-fim:]}"
        return {
            "entidade": nome,
            "id": achado["id"],
            "peca": _peca(achado),
            "nome": achado.get("nome"),
            **guardado,
            "caracteres": total,
            "recortado": not inteiro and total > PEDACO,
            "proximo": proximo,
            "texto": texto,
        }

    @app.get(
        "/v1/entidades/{entidade:path}/arquivos/{arquivo:path}",
        tags=["consumo"],
        response_model=None,
    )
    async def baixar_arquivo(entidade: str, arquivo: str, ident: Identidade = leitor) -> Response:
        """O arquivo pelo ``id`` ou pela peça (``copia_integral``, ``peticao_inicial``).

        Link http(s): redireciona. ``file://`` dentro da pasta liberada
        (``DATALAKE_ARQUIVOS_DIR``): entrega o conteúdo. Outro armazenamento: 409, com o local."""
        nome, itens = await ficha(entidade, ident)
        achado = procurar(itens, arquivo)
        if not (local := str(achado.get("local") or "")):
            async with db.leitura() as conn:
                guardado = await conhecimento.texto_do_arquivo(conn, nome, achado["id"])
            if guardado is None:
                raise NaoEncontrado("a ficha não tem o endereço nem o texto deste arquivo")
            return PlainTextResponse(guardado["texto"])
        if urlsplit(local).scheme in ("http", "https"):
            return RedirectResponse(local, status_code=302)
        caminho = (
            await asyncio.to_thread(_na_pasta, local, pasta)
            if local.startswith("file://")
            else None
        )
        if caminho is None:
            raise HTTPException(409, f"guardado fora do alcance da API, em {local}")
        rotulo = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{nome}-{_peca(achado)}") + caminho.suffix
        return FileResponse(caminho, filename=rotulo, media_type=achado.get("mime"))

    @app.post("/v1/entidades/{entidade:path}/arquivos", status_code=202, tags=["robôs"])
    async def anexar_arquivo(
        entidade: str, corpo: AnexoIn, ident: Identidade = Depends(exigir("robo", "ia"))
    ) -> dict[str, Any]:
        """Anexa à ficha o link de um PDF baixado, o texto dele, ou os dois, e atende quem pediu a
        peça. O texto da petição inicial sai sem o ruído do OCR e com os sinais que uma regra lê
        (valor da causa, OABs, pedido de gratuidade e de tutela).

        Atalho para a receita ``links``: passa pela mesma esteira."""
        nome = normalizar_entidade(entidade)
        if CNJ_FORMATADO.match(nome) and (motivo := problema_cnj(nome)):
            raise ValueError(motivo)
        titulo = corpo.nome or (INICIAL if corpo.peca == "peticao_inicial" else None)
        if corpo.peca == "peticao_inicial":
            titulo = INICIAL
        if corpo.peca == "documento" and not (corpo.documento or titulo):
            raise ValueError("documento precisa do nome ou do id no sistema")
        item = {
            "escopo": "integral" if corpo.peca == "copia_integral" else "documento",
            "local": corpo.link,
            "nome": titulo,
            "documento": corpo.documento,
            "sha256": corpo.sha256,
            "paginas": corpo.paginas,
            "texto": corpo.texto,
            "tamanho": corpo.tamanho,
            "mime": corpo.mime,
            "origem": corpo.origem,
        }
        item = {k: v for k, v in item.items() if v is not None}
        conteudo: dict[str, Any] = {"arquivos": [item]}
        tipo = "arquivo"
        if corpo.peca == "peticao_inicial" and corpo.texto:
            tipo, conteudo = "peticao-inicial", {**item, "peca": corpo.peca}
            del conteudo["escopo"]
        entrada = Entrada(f"{corpo.fonte}:{nome}:{tipo}", conteudo, etiquetas=corpo.etiquetas)
        await conferir_etiquetas(
            servicos, ident, conhecimento.etiquetas_da_captura(corpo.etiquetas)[0]
        )
        await conferir_entrega(servicos, ident, [entrada])
        [r] = await ingerir(
            db,
            [entrada],
            ident.impressao,
            servicos.biblioteca,
        )
        if r["status"] == "invalido":
            raise ValueError(r["erro"])
        servicos.pipeline.acordar.set()
        return {**r, "entidade": nome, "peca": corpo.peca}
