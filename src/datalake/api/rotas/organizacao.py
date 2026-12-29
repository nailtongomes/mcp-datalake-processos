"""Etiquetas, visões, conflitos e anotações (D-20, D-21, D-32)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Path, Query
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from ... import analises, conhecimento, consulta_sql, curadoria, ligacoes, volta
from ...chaves import CNJ_FORMATADO, normalizar_entidade, problema_cnj
from ...pipeline import NaoEncontrado
from ...schema import entidades, etiquetas, visoes
from ..auth import Identidade
from ..entradas import (
    TEXTO_CURTO,
    AnotacoesIn,
    EtiquetagemFiltroIn,
    EtiquetagemIn,
    LigacoesIn,
    ResolucaoIn,
    TravaIn,
    VisaoIn,
)
from .apoio import Contexto, auditar, conferir_abertura, conferir_etiquetas

CONTA = r"^(token:)?[A-Za-z0-9._@-]{1,80}$"  # o cliente, ou o acesso da equipe


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    settings = c.settings
    leitor = c.leitor
    ia = c.ia
    curador = c.curador

    @app.post("/v1/etiquetas", tags=["organização"])
    async def etiquetar(corpo: EtiquetagemIn, ident: Identidade = ia) -> dict[str, int]:
        """Aplica (ou remove) etiquetas em bloco. Entidade ainda sem dados pode ser etiquetada."""
        alvo = sorted({normalizar_entidade(e) for e in corpo.entidades})
        await conferir_etiquetas(servicos, ident, corpo.etiquetas)
        rotulos = sorted({conhecimento.normalizar_etiqueta(e) for e in corpo.etiquetas})
        acao = "desetiquetar" if corpo.remover else "etiquetar"
        async with servicos.db.escrita() as conn:
            if corpo.remover:
                muda = await curadoria.o_que_muda(conn, rotulos, alvo, True)
                if muda and ident.papel != "curador":
                    raise HTTPException(403, f"{muda}: só o curador tira")
            elif corpo.avisar_clientes:
                await conferir_abertura(conn, rotulos, alvo)
            numero, quando = await volta.abrir(conn, ident.impressao, acao, ",".join(rotulos))
            if corpo.remover:
                e = etiquetas.c
                n = await volta.tirar(
                    conn, numero, and_(e.entidade.in_(alvo), e.etiqueta.in_(rotulos))
                )
            else:
                n = await conhecimento.etiquetar(conn, alvo, rotulos, ident.impressao, quando)
            await volta.fechar(conn, numero, n > 0, {"entidades": len(alvo), "alteradas": n})
        return {"alteradas": n}

    @app.post("/v1/etiquetas:filtro", tags=["organização"])
    async def etiquetar_filtro(
        corpo: EtiquetagemFiltroIn, ident: Identidade = ia
    ) -> dict[str, int]:
        """Etiqueta (ou remove) tudo o que o filtro alcança, sem listar uma a uma (D-29). Filtro
        vazio, ou etiqueta que muda o que um cliente vê, pede ``confirmar`` com o número de
        processos (D-252)."""
        filtro = corpo.filtro.filtro()
        analises.conferir_tem(filtro.tem, servicos.biblioteca)
        rotulos = sorted({conhecimento.normalizar_etiqueta(e) for e in corpo.etiquetas})
        acao = "desetiquetar_filtro" if corpo.remover else "etiquetar_filtro"
        recorte = corpo.filtro.model_dump(exclude_defaults=True)
        alvo = filtro.aplicar(select(entidades.c.entidade))
        async with servicos.db.escrita() as conn:
            muda = await curadoria.o_que_muda(conn, rotulos, alvo, corpo.remover)
            if muda and corpo.remover and ident.papel != "curador":
                raise HTTPException(403, f"{muda}: só o curador tira")
            if muda or not recorte:
                total = await conn.scalar(select(func.count()).select_from(alvo.subquery()))
                if corpo.confirmar != total:
                    vazio = "" if recorte else "o filtro está vazio e alcança a base inteira. "
                    raise HTTPException(
                        409,
                        f"{vazio}São {total} processo(s){f'; {muda}' if muda else ''}. "
                        f"Nada foi gravado: confira e repita com confirmar={total}",
                    )
            numero, quando = await volta.abrir(conn, ident.impressao, acao, ",".join(rotulos))
            n = await analises.etiquetar_filtro(
                conn, filtro, rotulos, ident.impressao, numero, quando, corpo.remover
            )
            await volta.fechar(conn, numero, n > 0, {"filtro": recorte, "alteradas": n})
        return {"alteradas": n}

    @app.delete("/v1/etiquetas/{etiqueta}", tags=["organização"])
    async def apagar_etiqueta(
        etiqueta: str, forcar: bool = False, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Tira a etiqueta de toda a base (fim da campanha). Se ela abre visão de cliente,
        só o curador, com ``forcar=true``. Desfaz-se na auditoria por 30 dias."""
        async with servicos.db.escrita() as conn:
            numero, _ = await volta.abrir(conn, ident.impressao, "apagar_etiqueta", etiqueta)
            r = await analises.apagar_etiqueta(
                conn, etiqueta, forcar and ident.papel == "curador", numero
            )
            await volta.fechar(conn, numero, r["removidas"] > 0, r)
        return r

    @app.post("/v1/anotacoes:lote", tags=["anotações"])
    async def anotar(corpo: AnotacoesIn, ident: Identidade = ia) -> dict[str, Any]:
        """Até 5 mil anotações por chamada (resultado de IA local, planilha do cliente, leitura
        humana). Ficam separadas dos fatos: não sobrescrevem campo de script; a mesma
        (entidade, campo, fonte, documento) com valor novo aposenta a anterior.

        Com ``versao_base`` (a ``versao`` da ficha exportada), a resposta lista em
        ``desatualizadas`` os processos cuja ficha mudou depois da exportação: a anotação é
        gravada assim mesmo, mas vale refazer a análise deles (D-60)."""
        registros = [a.registro() for a in corpo.itens]
        for reg in registros:
            reg["autor_papel"] = ident.papel
        bases: dict[str, float] = {}
        for a, reg in zip(corpo.itens, registros, strict=True):
            if a.versao_base is not None:
                bases[reg["entidade"]] = min(a.versao_base, bases.get(reg["entidade"], 1e18))
        async with servicos.db.escrita() as conn:
            desatualizadas: list[str] = []
            for pedaco in [list(bases)[i : i + 500] for i in range(0, len(bases), 500)]:
                linhas = await conn.execute(
                    select(
                        entidades.c.entidade, entidades.c.mudou_em, entidades.c.atualizado_em
                    ).where(entidades.c.entidade.in_(pedaco))
                )
                desatualizadas += [
                    x.entidade
                    for x in linhas
                    if (x.mudou_em or x.atualizado_em) > bases[x.entidade] + 1e-3
                ]
            r: dict[str, Any] = dict(
                await conhecimento.anotar(conn, servicos.biblioteca, registros, ident.impressao)
            )
        await auditar(servicos, ident, "anotar", None, r)
        if bases:
            r["desatualizadas"] = sorted(desatualizadas)[:500]
        return r

    @app.post("/v1/ligacoes", tags=["organização"])
    async def corrigir_ligacoes(corpo: LigacoesIn, ident: Identidade = ia) -> dict[str, Any]:
        """Liga dois processos, diz que não são ligados (``separado``) ou desfaz a correção
        (``automatico``). Vale nos dois sentidos e continua valendo depois de nova captura. O
        cliente só vê o ligado que também é dele (D-226)."""
        itens = [i.model_dump() for i in corpo.itens]
        async with servicos.db.escrita() as conn:
            r = await ligacoes.corrigir(conn, itens, ident.impressao)
        await auditar(servicos, ident, "corrigir_ligacoes", None, {**r, "itens": itens})
        return r

    @app.delete("/v1/anotacoes/{anotacao_id}", tags=["anotações"])
    async def retirar(anotacao_id: int, ident: Identidade = ia) -> dict[str, Any]:
        async with servicos.db.escrita() as conn:
            try:
                nome = await conhecimento.retirar_anotacao(conn, servicos.biblioteca, anotacao_id)
            except LookupError as exc:
                raise NaoEncontrado(str(exc)) from exc
        await auditar(servicos, ident, "retirar_anotacao", str(anotacao_id))
        return {"retirada": anotacao_id, "entidade": nome}

    @app.get("/v1/etiquetas", tags=["organização"])
    async def listar_etiquetas(
        limite: int = Query(500, ge=1, le=1_000),
        depois_de: str = Query("", max_length=80, description="o ``proximo`` recebido"),
        so: str | None = Query(None, max_length=80, description="só esta etiqueta"),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """As etiquetas em ordem alfabética, com quantos processos têm e que clientes as veem."""
        async with servicos.db.leitura() as conn:
            return await conhecimento.contar_etiquetas(conn, limite, depois_de, so)

    @app.get("/v1/carteira", tags=["organização"])
    async def ver_carteira(
        cliente: str | None = Query(None, pattern=TEXTO_CURTO, description="ia e curador"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """A carteira de um cliente por etiqueta (D-78): o que o token ``leitor@cliente``
        enxerga. Leitor vê a própria; ia e curador passam ``?cliente=`` ("ver como")."""
        dono = ident.escopo if ident.escopo is not None else cliente
        if not dono:
            raise ValueError("informe ?cliente= (a carteira de qual cliente)")
        admin = ident.escopo is None

        async def ler(conn: AsyncConnection) -> Any:
            alvo = await conhecimento.carteira_de(conn, dono)
            proprias = sorted(await conhecimento.etiquetas_do_cliente(conn, alvo))
            carteira = set(
                (await conn.execute(conhecimento.entidades_do_cliente(alvo))).scalars()
            ) | set((await conn.execute(conhecimento.entidades_da_visao(alvo))).scalars())
            carteira = {e for e in carteira if CNJ_FORMATADO.fullmatch(e) and not problema_cnj(e)}
            contagem: dict[str, int] = {}
            for rotulo, nome in await conn.execute(
                select(etiquetas.c.etiqueta, etiquetas.c.entidade).where(
                    etiquetas.c.etiqueta.in_(proprias)
                )
            ):
                if nome in carteira:
                    contagem[rotulo] = contagem.get(rotulo, 0) + 1
            donos: dict[str, list[str]] = {}
            for c, e in (
                await conn.execute(
                    select(visoes.c.cliente, visoes.c.etiqueta).where(
                        visoes.c.etiqueta.in_(proprias)
                    )
                )
            ).all():
                donos.setdefault(e, []).append(c)
            return alvo, proprias, carteira, contagem, donos

        alvo, proprias, carteira, contagem, donos = await servicos.db.num_passo(ler)
        itens = []
        for e in proprias:
            item: dict[str, Any] = {"etiqueta": e, "processos": contagem.get(e, 0)}
            outros = sorted(c for c in donos.get(e, []) if c != alvo)
            # Leitor sabe que a visão é compartilhada, não com quem (D-71, D-78).
            item["compartilhada"] = outros if admin else bool(outros)
            itens.append(item)
        return {
            "cliente": alvo,
            "geral": alvo.geral,
            "processos": len(carteira),
            "etiquetas": itens,
            "consulta_sql": not ident.compartilhado
            and consulta_sql.permitido(f"leitor@{alvo}", "leitor", settings.consulta_sql),
        }

    @app.get("/v1/visoes", tags=["organização"])
    async def listar_visoes(_: Identidade = curador) -> dict[str, Any]:
        """Quem lê o quê: cada cliente (token ``leitor@cliente``) e as etiquetas da visão dele."""
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(
                    select(visoes.c.cliente, visoes.c.etiqueta).order_by(
                        visoes.c.cliente, visoes.c.etiqueta
                    )
                )
            ).all()
        return {"visoes": [dict(r._mapping) for r in linhas]}

    @app.get("/v1/travas", tags=["organização"])
    async def listar_travas(_: Identidade = curador) -> dict[str, Any]:
        """Clientes travados por tirar a base em lote, e os que o curador mandou não travar
        (D-247)."""
        return {"travas": servicos.travas.listar()}

    @app.put("/v1/travas/{cliente}", tags=["organização"])
    async def decidir_trava(
        corpo: TravaIn,
        cliente: str = Path(pattern=CONTA),
        ident: Identidade = curador,
    ) -> dict[str, Any]:
        """Alarme falso: libere, ou desligue a trava deste cliente. Vale na hora. ``liberar``
        também tira da faixa lenta (D-299), o cliente ou o acesso da equipe (``token:...``)."""
        if corpo.acao == "liberar":
            servicos.ritmo.liberar(cliente)
        await servicos.travas.decidir(cliente, corpo.acao, ident.quem)
        return {"travas": servicos.travas.listar()}

    @app.put("/v1/visoes", tags=["organização"])
    async def visao(corpo: VisaoIn, ident: Identidade = curador) -> dict[str, Any]:
        """Cliente passa a ler (ou deixa de ler) toda entidade com a etiqueta."""
        async with servicos.db.escrita() as conn:
            mudou = await conhecimento.definir_visao(
                conn, corpo.cliente, corpo.etiqueta, corpo.ativa
            )
            numero, _ = await volta.abrir(conn, ident.impressao, "visao", corpo.cliente)
            await volta.fechar(conn, numero, mudou, corpo.model_dump())
        return corpo.model_dump()

    @app.post("/v1/entidades/{entidade:path}/resolucoes", tags=["organização"])
    async def resolver(
        entidade: str, corpo: ResolucaoIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Decide um conflito: o valor passa a valer na visão consolidada. Fontes não mudam."""
        nome = normalizar_entidade(entidade)
        async with servicos.db.escrita() as conn:
            r = await conhecimento.resolver(
                conn,
                servicos.biblioteca,
                nome,
                corpo.campo,
                corpo.valor,
                ident.impressao,
                corpo.motivo,
            )
        await auditar(servicos, ident, "resolver", f"{nome}#{corpo.campo}", corpo.model_dump())
        return r

    @app.delete("/v1/entidades/{entidade:path}/resolucoes/{campo}", tags=["organização"])
    async def desfazer(entidade: str, campo: str, ident: Identidade = curador) -> dict[str, str]:
        nome = normalizar_entidade(entidade)
        async with servicos.db.escrita() as conn:
            await conhecimento.desfazer_resolucao(conn, servicos.biblioteca, nome, campo)
        await auditar(servicos, ident, "desfazer_resolucao", f"{nome}#{campo}")
        return {"entidade": nome, "campo": campo}
