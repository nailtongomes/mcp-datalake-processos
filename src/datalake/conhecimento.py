"""Camada de conhecimento: entidade consolidada, etiquetas, visões e resoluções (D-20, D-21)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    func,
    insert,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from . import audiencias, conferencia, correcoes, prazos
from .biblioteca import Biblioteca
from .classificacao import INDICADOR, campos_aceitos, valores_de_indicador
from .consolidacao import (
    DA_PUBLICACAO,
    Registro,
    comparavel,
    consolidar,
    resumo,
    texto_busca,
    ultimo_evento,
)
from .db import Database, inserir
from .erros import Conflito
from .schema import (
    acessos,
    anotacoes,
    brutos,
    enderecos,
    entidades,
    etiquetas,
    guardados,
    limpos,
    resolucoes,
    retirados,
    visoes,
)

log = logging.getLogger(__name__)
EXTERNO = "externo:"  # prefixo do "script" de quem publicou por fora (D-12, D-24)
ETIQUETA = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,79}$")
MAX_ETIQUETAS_CAPTURA = 20
# Visão geral (D-104): uma linha em ``visoes`` com este valor abre a base inteira ao cliente.
# Fora do formato de ETIQUETA de propósito: nenhum robô ou curador etiqueta processo com ela.
GERAL = "*"


class Carteira(str):
    """O cliente de um leitor, sabendo se ele tem visão geral (D-104).

    Continua sendo o nome do cliente para todo o resto. Perder a marca no caminho só reduz o
    que se vê: quem não a confere filtra pelas etiquetas, como sempre."""

    __slots__ = ("geral",)
    geral: bool

    def __new__(cls, cliente: str, geral: bool = False) -> Carteira:
        novo = super().__new__(cls, cliente)
        novo.geral = geral
        return novo


def ve_tudo(cliente: str | None) -> bool:
    return isinstance(cliente, Carteira) and cliente.geral


async def carteira_de(conn: AsyncConnection, cliente: str) -> Carteira:
    """Resolve a visão geral de um cliente citado pelo nome (não pelo token)."""
    q = select(visoes.c.cliente).where(visoes.c.cliente == cliente, visoes.c.etiqueta == GERAL)
    return Carteira(cliente, (await conn.execute(q)).first() is not None)


_SEPARADORES = re.compile(r"[;,\n]")


def normalizar_etiqueta(texto: str) -> str:
    etiqueta = texto.strip().lower()
    if not ETIQUETA.match(etiqueta):
        raise ValueError(f"etiqueta inválida: {texto!r} (use [a-z0-9_.:-], até 80 caracteres)")
    return etiqueta


def separar_etiquetas(valor: str | list[str] | None) -> list[str]:
    """``"novo_processo;cliente_kje"`` ou lista (com ou sem ``;`` dentro) vira lista simples."""
    if not valor:
        return []
    itens = [valor] if isinstance(valor, str) else valor
    return [parte.strip() for item in itens for parte in _SEPARADORES.split(item) if parte.strip()]


def etiquetas_da_captura(valor: str | list[str] | None) -> tuple[list[str], list[str]]:
    """Tolerante, para o robô (D-45): acento sai, espaço vira hífen, repetida conta uma vez.

    O que ainda for inválido é ignorado e devolvido à parte; a captura nunca se perde por causa
    de uma etiqueta.
    """
    validas: list[str] = []
    ignoradas: list[str] = []
    for texto in separar_etiquetas(valor):
        sem_acento = "".join(
            c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
        )
        etiqueta = re.sub(r"\s+", "-", sem_acento.strip().lower())
        if not ETIQUETA.match(etiqueta) or len(validas) >= MAX_ETIQUETAS_CAPTURA:
            ignoradas.append(texto[:80])
        elif etiqueta not in validas:
            validas.append(etiqueta)
    return validas, ignoradas


def entidades_da_visao(cliente: str) -> Select[Any]:
    """Entidades que o cliente vê inteiras: as das etiquetas das suas visões (D-21). Análise
    agregada do leitor (contagem) fica nelas: o resumo é da entidade inteira, e somar o de uma
    entidade liberada só em parte (acesso a uma chave) mostraria fonte que não é dele (D-53)."""
    if ve_tudo(cliente):
        return select(entidades.c.entidade)
    return (
        select(etiquetas.c.entidade)
        .join(visoes, visoes.c.etiqueta == etiquetas.c.etiqueta)
        .where(visoes.c.cliente == cliente)
    )


def escopo_limpos(cliente: str | None) -> ColumnElement[bool] | None:
    """``None``: sem filtro. Cliente lê chaves liberadas (D-11) e entidades das suas visões."""
    if cliente is None or ve_tudo(cliente):
        return None
    por_etiqueta = entidades_da_visao(cliente)
    return or_(
        limpos.c.chave.in_(select(acessos.c.chave).where(acessos.c.cliente == cliente)),
        limpos.c.entidade.in_(por_etiqueta),
    )


def entidades_do_cliente(cliente: str) -> Select[Any]:
    """Processos que o leitor enxerga: alguma chave liberada a ele (D-11) ou numa visão sua.
    Enxergando, vê a ficha inteira, com todas as fontes e anotações (D-64)."""
    if ve_tudo(cliente):
        return select(entidades.c.entidade)
    return select(limpos.c.entidade).where(escopo_limpos(cliente))  # type: ignore[arg-type]


def _desde_quando(cliente: str) -> Any:
    """Cada processo do cliente e desde quando ele o enxerga: o antigo que entrou hoje na carteira
    é novidade para ele, mesmo sem ter mudado (D-336)."""
    etiquetado = case(
        (etiquetas.c.criado_em > visoes.c.criado_em, etiquetas.c.criado_em),
        else_=visoes.c.criado_em,
    )
    todos = union_all(
        select(etiquetas.c.entidade, etiquetado.label("desde"))
        .join(visoes, visoes.c.etiqueta == etiquetas.c.etiqueta)
        .where(visoes.c.cliente == cliente),
        select(limpos.c.entidade, acessos.c.concedido_em.label("desde"))
        .join(acessos, acessos.c.chave == limpos.c.chave)
        .where(acessos.c.cliente == cliente),
    ).subquery()
    return (
        select(todos.c.entidade, func.min(todos.c.desde).label("desde"))
        .group_by(todos.c.entidade)
        .subquery()
    )


async def mudadas(
    conn: AsyncConnection, cliente: str | None, depois: tuple[float, str], limite: int
) -> list[tuple[str, float]]:
    """As fichas que mudaram depois do cursor, da mais antiga para a mais nova, com o instante."""
    if cliente is None or ve_tudo(cliente):
        quando: Any = entidades.c.mudou_em
        q = select(entidades.c.entidade, quando)
    else:
        dele = _desde_quando(cliente)
        quando = case(
            (dele.c.desde > entidades.c.mudou_em, dele.c.desde), else_=entidades.c.mudou_em
        )
        q = select(entidades.c.entidade, quando).join(dele, dele.c.entidade == entidades.c.entidade)
    instante, nome = depois
    q = q.where(quando >= instante, or_(quando > instante, entidades.c.entidade > nome))
    q = q.order_by(quando, entidades.c.entidade).limit(limite)
    return [(str(e), float(t)) for e, t in await conn.execute(q)]


async def quantos(conn: AsyncConnection, cliente: str | None) -> int:
    """Processos com ficha que ele enxerga."""
    if cliente is None or ve_tudo(cliente):
        return int(await conn.scalar(select(func.count()).select_from(entidades)) or 0)
    dele = _desde_quando(cliente)
    q = select(func.count()).select_from(
        dele.join(entidades, entidades.c.entidade == dele.c.entidade)
    )
    return int(await conn.scalar(q) or 0)


async def visivel(conn: AsyncConnection, entidade: str, cliente: str) -> bool:
    if ve_tudo(cliente):
        return True
    consulta = entidades_do_cliente(cliente).where(limpos.c.entidade == entidade).limit(1)
    if (await conn.execute(consulta)).first() is not None:
        return True
    # Processo só com anotação ou descoberta, sem limpo de chave liberada: pela visão.
    return await na_visao(conn, entidade, cliente)


async def visiveis(conn: AsyncConnection, nomes: list[str], cliente: str) -> set[str]:
    """Dos processos citados, os que o cliente enxerga: ``visivel`` para muitos de uma vez."""
    if ve_tudo(cliente):
        return set(nomes)
    por_chave = entidades_do_cliente(cliente).where(limpos.c.entidade.in_(nomes)).distinct()
    por_visao = entidades_da_visao(cliente).where(etiquetas.c.entidade.in_(nomes))
    return {
        *(await conn.execute(por_chave)).scalars(),
        *(await conn.execute(por_visao)).scalars(),
    }


async def na_visao(conn: AsyncConnection, entidade: str, cliente: str) -> bool:
    if ve_tudo(cliente):
        return True
    pela_visao = entidades_da_visao(cliente).where(etiquetas.c.entidade == entidade).limit(1)
    return (await conn.execute(pela_visao)).first() is not None


async def etiquetas_do_cliente(conn: AsyncConnection, cliente: str) -> set[str]:
    """Etiquetas que o leitor pode ver: as das visões dele (as outras dizem de outro cliente)."""
    linhas = await conn.execute(select(visoes.c.etiqueta).where(visoes.c.cliente == cliente))
    return {r.etiqueta for r in linhas} - {GERAL}


async def registros_atuais(
    conn: AsyncConnection, entidade: str, cliente: str | None = None
) -> list[Registro]:
    """A última versão limpa de cada chave da entidade (dentro do escopo do cliente)."""
    ultimas = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .where(limpos.c.entidade == entidade)
        .group_by(limpos.c.chave)
        .subquery()
    )
    q = (
        select(
            limpos.c.chave,
            limpos.c.fonte,
            limpos.c.tipo,
            limpos.c.dados,
            func.coalesce(
                limpos.c.referencia_em, brutos.c.capturado_em, brutos.c.recebido_em
            ).label("publicado_em"),
            brutos.c.historico,
            limpos.c.script,
        )
        .join(brutos, brutos.c.id == limpos.c.bruto_id)
        .join(ultimas, and_(ultimas.c.chave == limpos.c.chave, ultimas.c.versao == limpos.c.versao))
    )
    if (escopo := escopo_limpos(cliente)) is not None:
        q = q.where(escopo)
    linhas = (await conn.execute(q)).all()
    if not linhas and (cliente is None or await na_visao(conn, entidade, cliente)):
        from . import guardados as fora  # ele lê os registros daqui

        return [
            Registro(
                **{k: r[k] for k in ("chave", "fonte", "tipo", "dados", "publicado_em")},
                externo=str(r["script"] or "").startswith(EXTERNO),
                historico=bool(r["historico"]),
            )
            for r in await fora.registros(conn, entidade)
        ]
    return [
        Registro(
            r.chave,
            r.fonte,
            r.tipo,
            r.dados,
            r.publicado_em,
            externo=str(r.script or "").startswith(EXTERNO),
            historico=bool(r.historico),
        )
        for r in linhas
    ]


async def texto_do_arquivo(
    conn: AsyncConnection, entidade: str, arquivo: str
) -> dict[str, Any] | None:
    """O texto guardado de um arquivo da ficha (D-151). Vindo de duas fontes, o mais completo."""
    achados = []
    for r in await registros_atuais(conn, entidade):
        dados = r.dados if isinstance(r.dados, dict) else {}
        for a in dados.get("arquivos") or []:
            texto = a.get("texto") or dados.get("texto")
            if a.get("id") == arquivo and texto:
                achados.append(
                    {
                        "texto": texto,
                        "fonte": r.fonte,
                        "paginas": a.get("paginas"),
                        "truncado": bool(dados.get("truncado"))
                        or (a.get("caracteres") or 0) > len(texto),
                        "caracteres_originais": a.get("caracteres")
                        or dados.get("caracteres_originais")
                        or len(texto),
                    }
                )
    return max(achados, key=lambda a: len(a["texto"]), default=None)


async def resolucoes_de(conn: AsyncConnection, entidade: str) -> dict[str, dict[str, Any]]:
    linhas = (await conn.execute(select(resolucoes).where(resolucoes.c.entidade == entidade))).all()
    return {r.campo: dict(r._mapping) for r in linhas}


async def consolidar_entidade(
    conn: AsyncConnection, entidade: str, bib: Biblioteca, cliente: str | None = None
) -> dict[str, Any]:
    """Cálculo na hora (para o leitor, que só pode ver o consolidado do que lhe é liberado)."""
    registros = await registros_atuais(conn, entidade, cliente)
    return consolidar(registros, bib, await resolucoes_de(conn, entidade))


async def anotacoes_atuais(conn: AsyncConnection, entidade: str) -> list[dict[str, Any]]:
    linhas = (
        await conn.execute(
            select(anotacoes).where(
                anotacoes.c.entidade == entidade, anotacoes.c.substituida_em.is_(None)
            )
        )
    ).all()
    return [dict(r._mapping) for r in linhas]


async def _enderecos(conn: AsyncConnection, entidade: str, consolidado: dict[str, Any]) -> None:
    await conn.execute(delete(enderecos).where(enderecos.c.entidade == entidade))
    linhas = {
        (str(a["sistema"]), str(a["id_interno"])): None
        for a in consolidado["listas"].get("acessos", [])
        if a.get("sistema") and a.get("id_interno")
    }
    if linhas:
        stmt = inserir(conn, enderecos)
        await conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["sistema", "id_interno"],
                set_={"entidade": stmt.excluded.entidade},
            ),
            [{"sistema": s, "id_interno": i, "entidade": entidade} for s, i in linhas],
        )


def resumo_com_agenda(consolidado: dict[str, Any], bib: Biblioteca) -> dict[str, Any]:
    """O resumo com as intimações e as audiências: é dele que sai o que mudou (D-66)."""
    res = resumo(consolidado, bib)
    movimentos, publicacoes = (
        consolidado["listas"].get(k, []) for k in ("movimentos", "publicacoes")
    )
    if intimacoes := prazos.intimacoes(publicacoes):
        res["intimacoes"] = intimacoes
    # Sempre presente: a ficha que ainda não tinha a agenda não gera aviso de audiência antiga.
    res["audiencias"] = audiencias.montar(movimentos, publicacoes)
    return res


async def atualizar_entidade(
    conn: AsyncConnection,
    entidade: str,
    bib: Biblioteca,
    *,
    historico_em: float | None = None,
    silencioso: bool = False,
) -> None:
    """Recalcula e grava a visão materializada. Chamado na mesma transação da publicação.

    Entidade só com anotações (nada capturado ainda) também existe: a ficha começa por fora.
    ``silencioso``: o que mudou não é notícia do processo e não vira webhook (D-214)."""
    from . import guardados as fora

    await fora.desguardar(conn, entidade)
    registros = await registros_atuais(conn, entidade)
    notas = await anotacoes_atuais(conn, entidade)
    from . import eventos, faltas, inicial, ligacoes, textos  # leem o escopo e os registros daqui
    from .pessoas import gravar as gravar_vinculos  # pessoas lê as visões daqui

    antes = (
        await conn.execute(
            select(
                entidades.c.consolidado_sha,
                entidades.c.atualizado_em,
                entidades.c.mudou_em,
                entidades.c.minima_desde,
                entidades.c.enriquecida_em,
                entidades.c.resumo,
            ).where(entidades.c.entidade == entidade)
        )
    ).first()
    pessoas_antes = await eventos.pessoas_do_processo(conn, entidade)
    if not registros and not notas:
        await conn.execute(delete(entidades).where(entidades.c.entidade == entidade))
        await conn.execute(delete(enderecos).where(enderecos.c.entidade == entidade))
        await faltas.gravar(conn, entidade, None, [])
        await gravar_vinculos(conn, entidade, None)
        await ligacoes.gravar(conn, entidade, None)
        await textos.indexar(conn, entidade, None, [])
        if antes is not None:
            await eventos.gravar(
                conn,
                eventos.derivar(entidade, antes.resumo or {}, None, pessoas_antes, set()),
                silencioso=silencioso,
            )
        return
    consolidado = consolidar(registros, bib, await resolucoes_de(conn, entidade), notas)
    await _enderecos(conn, entidade, consolidado)
    await faltas.gravar(conn, entidade, consolidado, sorted({r.tipo for r in registros}))
    await gravar_vinculos(conn, entidade, consolidado, registros)
    await ligacoes.gravar(conn, entidade, consolidado)
    await textos.indexar(conn, entidade, consolidado, registros)
    res = resumo_com_agenda(consolidado, bib)
    if conferida := conferencia.conferir(registros):
        res["conferencia"] = conferida
    res["inicial"] = inicial.situacao(((r.tipo, r.dados) for r in registros), consolidado["listas"])
    sha = hashlib.sha256(
        json.dumps(consolidado, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()[:16]
    agora = time.time() if historico_em is None else historico_em
    mudou = antes is None or antes.consolidado_sha != sha or antes.mudou_em is None
    # Ficha mínima (D-56): nasce só com fonte provisória; enriquece quando chega captura.
    fontes = consolidado["fontes"]
    minima = bool(fontes) and all(f in bib.provisorias for f in fontes)
    minima_desde = antes.minima_desde if antes is not None else None
    enriquecida_em = antes.enriquecida_em if antes is not None else None
    if minima and minima_desde is None and antes is None:
        minima_desde = agora
    if not minima and minima_desde is not None and enriquecida_em is None:
        enriquecida_em = agora
    valores = {
        "consolidado": consolidado,
        "fontes": consolidado["fontes"],
        "tipos": sorted({r.tipo for r in registros}),
        "registros": len(registros),
        "conflitos": len(consolidado["conflitos"]),
        "busca": texto_busca(consolidado),
        "regras_sha": bib.regras_sha,
        "atualizado_em": max(agora, antes.atualizado_em)
        if antes and historico_em is not None
        else agora,
        "resumo": res,
        "ultimo_evento": ultimo_evento(res),
        "consolidado_sha": sha,
        # Regra nova que muda o consolidado também conta como mudança: o que se lê mudou.
        # É a hora do relógio até no acervo antigo: quem segue o que mudou passa por aqui (D-336).
        "mudou_em": time.time() if mudou or antes is None else antes.mudou_em,
        "minima_desde": minima_desde,
        "enriquecida_em": enriquecida_em,
    }
    stmt = inserir(conn, entidades).values(entidade=entidade, **valores)
    await conn.execute(stmt.on_conflict_do_update(index_elements=["entidade"], set_=valores))
    # Trilha (D-66): só quando o que se lê mudou, e só a diferença.
    pessoas_depois = await eventos.pessoas_do_processo(conn, entidade)
    if historico_em is None and (mudou or pessoas_depois != pessoas_antes):
        await eventos.gravar(
            conn,
            eventos.derivar(
                entidade,
                None if antes is None else (antes.resumo or {}),
                res,
                pessoas_antes,
                pessoas_depois,
                enriquecida=enriquecida_em == agora,
            ),
            agora,
            silencioso=silencioso,
        )


def de_outra_regra(bib: Biblioteca) -> ColumnElement[bool]:
    """As fichas a refazer. A guardada na base auxiliar espera: é refeita quando voltar (D-304)."""
    return and_(
        or_(entidades.c.regras_sha != bib.regras_sha, entidades.c.resumo.is_(None)),
        entidades.c.entidade.not_in(select(guardados.c.entidade)),
    )


async def quantas_de_outra_regra(conn: AsyncConnection, bib: Biblioteca) -> int:
    return (
        await conn.scalar(select(func.count(entidades.c.entidade)).where(de_outra_regra(bib))) or 0
    )


async def reconsolidar(
    db: Database, bib: Biblioteca, lote: int = 3, feitas: Callable[[int], None] | None = None
) -> int:
    """Entidades calculadas com regras antigas (outro ``regras_sha``) são recalculadas.

    Em lotes curtos, cada um na sua transação e do começo ao fim. Com 3 fichas, quem envia espera
    20 ms, e com 25 esperava 290, sem acabar mais cedo. O lote seguinte não procura de novo por
    onde já passou (D-298).
    """
    total, ultima = 0, ""

    async def proximas(conn: AsyncConnection) -> list[str]:
        q = select(entidades.c.entidade).where(entidades.c.entidade > ultima, de_outra_regra(bib))
        return list(await conn.scalars(q.order_by(entidades.c.entidade).limit(lote)))

    async def refazer(nomes: list[str]) -> int:
        async def gravar(conn: AsyncConnection) -> None:
            for nome in nomes:
                await atualizar_entidade(conn, nome, bib, silencioso=True)

        try:
            await db.gravar_num_passo(gravar, fundo=True)
        except Exception:
            # Uma ficha estranha não pode impedir as outras: ela fica como está, e no registro.
            if len(nomes) == 1:
                log.exception("não consegui refazer uma ficha com as regras de agora")
                return 0
            return sum([await refazer([nome]) for nome in nomes])
        return len(nomes)

    while nomes := await db.num_passo(proximas, fundo=True):
        total, ultima = total + await refazer(nomes), nomes[-1]
        if feitas:
            feitas(len(nomes))
    return total


# --- Etiquetas e visões -----------------------------------------------------------------------


async def retirados_de(conn: AsyncConnection, nomes: Iterable[str]) -> dict[str, str]:
    """Os que saíram da base a pedido (D-276) e o que dizer a quem os manda de novo."""
    lista, saida = sorted(set(nomes)), dict[str, str]()
    for i in range(0, len(lista), 500):
        achados = select(retirados.c.entidade, retirados.c.quando).where(
            retirados.c.entidade.in_(lista[i : i + 500])
        )
        for r in await conn.execute(achados):
            dia = time.strftime("%d/%m/%Y", time.localtime(r.quando))
            saida[r.entidade] = (
                f"{r.entidade} foi retirado da base a pedido em {dia} e não entra de novo. "
                "Só o curador libera, na Auditoria. Não tente outra vez"
            )
    return saida


async def etiquetar(
    conn: AsyncConnection,
    entidades_alvo: Iterable[str],
    etiquetas_alvo: Iterable[str],
    autor: str,
    em: float | None = None,
) -> int:
    """``em``: a hora da ação na auditoria, por onde se desfaz (D-253)."""
    alvo = sorted(set(entidades_alvo))
    rotulos = sorted({normalizar_etiqueta(e) for e in etiquetas_alvo})
    if not alvo or not rotulos:
        return 0
    if fora := await retirados_de(conn, alvo):
        alvo = [e for e in alvo if e not in fora]
        if not alvo:
            return 0
    agora = time.time() if em is None else em
    linhas = [
        {"entidade": e, "etiqueta": r, "autor": autor, "criado_em": agora}
        for e in alvo
        for r in rotulos
    ]
    res = await conn.execute(inserir(conn, etiquetas).on_conflict_do_nothing(), linhas)
    return res.rowcount or 0


async def em_segredo(conn: AsyncConnection, entidade: str) -> bool:
    """Alguma fonte diz que o processo corre em segredo de justiça."""
    q = select(func.json_extract(entidades.c.resumo, "$.campos.segredo_justica"))
    return bool(await conn.scalar(q.where(entidades.c.entidade == entidade)))


async def tem_ficha(conn: AsyncConnection, entidade: str) -> bool:
    """A base tem dado de verdade, e não só o número que uma busca achou (D-114)."""
    tipos = await conn.scalar(select(entidades.c.tipos).where(entidades.c.entidade == entidade))
    return any(t != "descoberta" for t in tipos or [])


async def etiquetas_de(conn: AsyncConnection, nomes: list[str]) -> dict[str, list[str]]:
    saida: dict[str, list[str]] = {n: [] for n in nomes}
    if not nomes:
        return saida
    linhas = await conn.execute(
        select(etiquetas.c.entidade, etiquetas.c.etiqueta)
        .where(etiquetas.c.entidade.in_(nomes))
        .order_by(etiquetas.c.etiqueta)
    )
    for e, r in linhas.all():
        saida[e].append(r)
    return saida


async def contar_etiquetas(
    conn: AsyncConnection, limite: int = 500, depois_de: str = "", so: str | None = None
) -> dict[str, Any]:
    quais = etiquetas.c.etiqueta > depois_de
    if so is not None:
        quais = etiquetas.c.etiqueta == normalizar_etiqueta(so)
    linhas = (
        await conn.execute(
            select(etiquetas.c.etiqueta, func.count().label("entidades"))
            .where(quais)
            .group_by(etiquetas.c.etiqueta)
            .order_by(etiquetas.c.etiqueta)
            .limit(limite + 1)
        )
    ).all()
    clientes: dict[str, list[str]] = {}
    for c, r in (await conn.execute(select(visoes.c.cliente, visoes.c.etiqueta))).all():
        clientes.setdefault(r, []).append(c)
    itens = [
        {
            "etiqueta": r.etiqueta,
            "entidades": r.entidades,
            "clientes": sorted(clientes.get(r.etiqueta, [])),
        }
        for r in linhas[:limite]
    ]
    return {"etiquetas": itens, "proximo": itens[-1]["etiqueta"] if len(linhas) > limite else None}


async def definir_visao(conn: AsyncConnection, cliente: str, etiqueta: str, ativa: bool) -> bool:
    """Diz se mudou alguma coisa."""
    if etiqueta != GERAL:
        etiqueta = normalizar_etiqueta(etiqueta)
    if ativa:
        r = await conn.execute(
            inserir(conn, visoes)
            .values(cliente=cliente, etiqueta=etiqueta, criado_em=time.time())
            .on_conflict_do_nothing()
        )
    else:
        r = await conn.execute(
            delete(visoes).where(visoes.c.cliente == cliente, visoes.c.etiqueta == etiqueta)
        )
    return r.rowcount > 0


# --- Resoluções -------------------------------------------------------------------------------


async def resolver(
    conn: AsyncConnection,
    bib: Biblioteca,
    entidade: str,
    campo: str,
    valor: Any,
    autor: str,
    motivo: str | None,
) -> dict[str, Any]:
    """Fixa o valor de um campo. Guarda os valores que as fontes traziam na hora: se aparecer
    um valor novo depois, o conflito volta para a fila em vez de ficar escondido."""
    if campo.startswith(DA_PUBLICACAO):
        vistos = [await correcoes.conferir(conn, bib, entidade, campo, valor)]
        return await _fixar(conn, bib, entidade, campo, valor, vistos, autor, motivo)
    registros = await registros_atuais(conn, entidade)
    atual = consolidar(registros, bib)
    info = atual["campos"].get(campo)
    if campo.startswith(INDICADOR):  # o que a regra leu errado no texto (D-152)
        aceitos = valores_de_indicador(bib).get(campo.removeprefix(INDICADOR), [])
        if not any(type(v) is type(valor) and v == valor for v in aceitos):
            ditos = ", ".join(map(str, aceitos)) or "nenhum, o indicador não existe"
            raise ValueError(f"{campo}: valores aceitos: {ditos}")
        info = {"valor": valor, "alternativas": []}
    sugerido = any(p["campo"] == campo for p in atual.get("classificacao", []))
    if info is None and not (sugerido and campo in campos_aceitos(bib)):
        raise ValueError(f"o campo {campo!r} não existe na visão consolidada desta entidade")
    vistos = (
        sorted({comparavel(info["valor"])} | {comparavel(a["valor"]) for a in info["alternativas"]})
        if info
        else []
    )
    return await _fixar(conn, bib, entidade, campo, valor, vistos, autor, motivo)


async def _fixar(
    conn: AsyncConnection,
    bib: Biblioteca,
    entidade: str,
    campo: str,
    valor: Any,
    vistos: list[str],
    autor: str,
    motivo: str | None,
) -> dict[str, Any]:
    valores = {
        "valor": valor,
        "valores_vistos": vistos,
        "autor": autor,
        "motivo": motivo,
        "criado_em": time.time(),
    }
    stmt = inserir(conn, resolucoes).values(entidade=entidade, campo=campo, **valores)
    await conn.execute(
        stmt.on_conflict_do_update(index_elements=["entidade", "campo"], set_=valores)
    )
    await correcoes.decididas(conn, entidade, campo, valor, autor)
    await atualizar_entidade(conn, entidade, bib)
    return {"entidade": entidade, "campo": campo, "valor": valor}


async def desfazer_resolucao(
    conn: AsyncConnection, bib: Biblioteca, entidade: str, campo: str
) -> None:
    await conn.execute(
        delete(resolucoes).where(resolucoes.c.entidade == entidade, resolucoes.c.campo == campo)
    )
    await correcoes.reabrir(conn, entidade, campo)
    await atualizar_entidade(conn, entidade, bib)


# --- Anotações externas (D-32) --------------------------------------------------------------

CAMPO_ANOTACAO = re.compile(r"^[a-z][a-z0-9_]{0,79}$")


async def anotar(
    conn: AsyncConnection, bib: Biblioteca, itens: list[dict[str, Any]], autor: str
) -> dict[str, int]:
    """Grava anotações; a do mesmo (entidade, campo, fonte, documento) com outro valor aposenta
    a anterior (fica no histórico); com o mesmo valor, nada muda. Reconsolida as entidades."""
    agora = time.time()
    if fora := await retirados_de(conn, (i["entidade"] for i in itens)):
        raise Conflito(next(iter(fora.values())))
    novas = iguais = 0
    tocadas: set[str] = set()
    for item in itens:
        chave = (
            anotacoes.c.entidade == item["entidade"],
            anotacoes.c.campo == item["campo"],
            anotacoes.c.fonte == item["fonte"],
            anotacoes.c.documento == (item.get("documento") or ""),
            anotacoes.c.substituida_em.is_(None),
        )
        atual = (await conn.execute(select(anotacoes).where(*chave))).first()
        if (
            atual is not None
            and comparavel(atual.valor) == comparavel(item["valor"])
            and all(
                getattr(atual, k) == item.get(k) for k in ("categoria", "evidencia", "confianca")
            )
        ):
            iguais += 1
            continue
        if atual is not None:
            await conn.execute(update(anotacoes).where(*chave).values(substituida_em=agora))
        await conn.execute(
            insert(anotacoes).values(
                **{**item, "documento": item.get("documento") or ""},
                autor=autor,
                criado_em=agora,
            )
        )
        novas += 1
        tocadas.add(item["entidade"])
    for nome in sorted(tocadas):
        await atualizar_entidade(conn, nome, bib)
    return {"gravadas": novas, "sem_mudanca": iguais, "entidades": len(tocadas)}


async def retirar_anotacao(conn: AsyncConnection, bib: Biblioteca, anotacao_id: int) -> str:
    """Retira uma anotação (fica no histórico como substituída, sem sucessora)."""
    linha = (await conn.execute(select(anotacoes).where(anotacoes.c.id == anotacao_id))).first()
    if linha is None or linha.substituida_em is not None:
        raise LookupError("anotação não encontrada ou já substituída")
    await conn.execute(
        update(anotacoes).where(anotacoes.c.id == anotacao_id).values(substituida_em=time.time())
    )
    await atualizar_entidade(conn, linha.entidade, bib)
    return str(linha.entidade)


async def historico_anotacoes(
    conn: AsyncConnection, entidade: str, todas: bool
) -> list[dict[str, Any]]:
    q = select(anotacoes).where(anotacoes.c.entidade == entidade)
    if not todas:
        q = q.where(anotacoes.c.substituida_em.is_(None))
    linhas = (await conn.execute(q.order_by(anotacoes.c.campo, anotacoes.c.id.desc()))).all()
    itens = [dict(r._mapping) for r in linhas]
    ativos: dict[str, set[str]] = {}
    for item in itens:
        if item["substituida_em"] is None:
            ativos.setdefault(item["campo"], set()).add(comparavel(item["valor"]))
    for item in itens:
        item["divergente"] = item["substituida_em"] is None and len(ativos[item["campo"]]) > 1
    return itens


async def localizar(conn: AsyncConnection, sistema: str, id_interno: str) -> str | None:
    linha = (
        await conn.execute(
            select(enderecos.c.entidade).where(
                enderecos.c.sistema == sistema.strip().lower(),
                enderecos.c.id_interno == id_interno.strip(),
            )
        )
    ).first()
    return None if linha is None else str(linha.entidade)
