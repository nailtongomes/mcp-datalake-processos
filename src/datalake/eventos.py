"""Trilha de eventos de negócio (D-66): o que mudou, em linhas pequenas e append-only.

A consolidação compara o resumo de antes com o de agora (e as pessoas do processo) e grava só
a diferença: processo novo, ficha mínima que virou completa, campo que mudou, marco novo, itens
novos numa lista (andamentos, publicações, documentos), conflito novo, pessoa que entrou ou
saiu. Contatos e varreduras por CPF/CNPJ/OAB também viram evento, presos à pessoa.

Por que assim, e não guardar cada versão da ficha: o evento custa poucas centenas de bytes,
sobrevive ao descarte do bruto (D-05) e à poda de versões (D-69), e responde à pergunta que
robô e agente fazem ("o que mudou desde ontem?") sem baixar 30 KB de ficha.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, desc, func, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import entender
from .conhecimento import entidades_da_visao, entidades_do_cliente, ve_tudo
from .schema import etiquetas, eventos, vinculos

TIPOS = (
    "processo_novo",
    "processo_removido",
    "ficha_enriquecida",
    "campo_mudou",
    "marco_novo",
    "audiencia",
    "itens_novos",
    "conflito_novo",
    "pessoa_entrou",
    "pessoa_saiu",
    "contato_novo",
    "varredura",
    "pedido_concluido",
)
MAX_POR_CONSOLIDACAO = 60  # reconsolidar por regra nova não pode inundar a trilha
_TEXTO = 300


def _curto(valor: Any) -> Any:
    if isinstance(valor, str) and len(valor) > _TEXTO:
        return valor[:_TEXTO] + "…"
    return valor


def _ignorado(campo: str) -> bool:
    # Carimbo de coleta muda a cada captura e não é fato do processo.
    return campo.endswith("_em") or campo in ("versao", "numero")


def derivar(
    entidade: str,
    antes: dict[str, Any] | None,
    depois: dict[str, Any] | None,
    pessoas_antes: set[tuple[str, str]],
    pessoas_depois: set[tuple[str, str]],
    *,
    enriquecida: bool = False,
) -> list[dict[str, Any]]:
    """Eventos de uma consolidação. ``antes``/``depois`` são o resumo materializado (D-28);
    pessoas são pares (chave forte, papel)."""
    linhas: list[dict[str, Any]] = []

    def ev(tipo: str, pessoa: str | None = None, **detalhes: Any) -> None:
        linhas.append({"tipo": tipo, "entidade": entidade, "pessoa": pessoa, "detalhes": detalhes})

    if depois is None:
        if antes is not None:
            ev("processo_removido")
    elif antes is None:
        campos = depois.get("campos", {})
        ev(
            "processo_novo",
            fontes=depois.get("fontes", []),
            classe=_curto(campos.get("classe")),
            tribunal=campos.get("tribunal"),
            data_distribuicao=campos.get("data_distribuicao"),
        )
    else:
        if enriquecida:
            ev("ficha_enriquecida", fontes=depois.get("fontes", []))
        ca, cd = antes.get("campos", {}), depois.get("campos", {})
        for campo in sorted(set(ca) | set(cd)):
            if not _ignorado(campo) and ca.get(campo) != cd.get(campo):
                ev(
                    "campo_mudou",
                    campo=campo,
                    antes=_curto(ca.get(campo)),
                    depois=_curto(cd.get(campo)),
                )
        ia, id_ = antes.get("indicadores", {}), depois.get("indicadores", {})
        # A fase e a situação calculadas pela primeira vez, ou com outra lista de fases (a ficha
        # de antes não tinha situação), não são mudança do processo (D-330).
        for campo in ("fase", "situacao") if ("situacao" in ia) == ("situacao" in id_) else ():
            fa, fd = ((i.get(campo) or {}).get("valor") for i in (ia, id_))
            if fa and fd and fa != fd:
                ev("campo_mudou", campo=campo, antes=fa, depois=fd)
        ta, td = antes.get("tramitacao") or {}, depois.get("tramitacao") or {}
        for campo, chave in (("sistema", "nome"), ("instancia", "instancia")):
            if ta.get(chave) and td.get(chave) and ta[chave] != td[chave]:
                ev("campo_mudou", campo=campo, antes=ta[chave], depois=td[chave])
        ma, md = antes.get("ultimo_marco"), depois.get("ultimo_marco")
        if md and md != ma:
            ev(
                "marco_novo",
                marco=md.get("marco"),
                data=md.get("data"),
                anterior=(ma or {}).get("marco"),
            )
        for a in _audiencias_novas(antes, depois):
            linhas.append({"tipo": "audiencia", "entidade": entidade, "pessoa": None})
            linhas[-1]["detalhes"] = a
        na, nd = antes.get("contagens", {}), depois.get("contagens", {})
        for lista in sorted(nd):
            if nd[lista] > na.get(lista, 0):
                ultimo = depois.get("ultimos", {}).get(lista) or {}
                com_prazo = _prazos_novos(antes, depois) if lista == "publicacoes" else []
                ev(
                    "itens_novos",
                    lista=lista,
                    novos=nd[lista] - na.get(lista, 0),
                    total=nd[lista],
                    ultimo=_curto(ultimo.get("texto")),
                    data=ultimo.get("data"),
                    prazos=com_prazo or None,
                )
        novos_conflitos = sorted(set(depois.get("conflitos", [])) - set(antes.get("conflitos", [])))
        if novos_conflitos:
            ev("conflito_novo", campos=novos_conflitos)
    for chave, papel in sorted(pessoas_depois - pessoas_antes):
        ev("pessoa_entrou", chave, papel=papel)
    for chave, papel in sorted(pessoas_antes - pessoas_depois):
        ev("pessoa_saiu", chave, papel=papel)
    if len(linhas) > MAX_POR_CONSOLIDACAO:
        resto = len(linhas) - MAX_POR_CONSOLIDACAO + 1
        linhas = linhas[: MAX_POR_CONSOLIDACAO - 1]
        ev("campo_mudou", campo="...", omitidos=resto)
    return linhas


def _prazos_novos(antes: dict[str, Any], depois: dict[str, Any]) -> list[str]:
    """ "15 dias, para parte autora": o que as publicações que acabaram de chegar pedem (D-157)."""
    vistas = {(i.get("data"), i.get("id")) for i in antes.get("intimacoes", [])}
    return [
        p["prazo"] + (f", para {p['para']}" if p.get("para") else "")
        for i in depois.get("intimacoes", [])
        if (i.get("data"), i.get("id")) not in vistas
        for p in i["prazos"]
    ][:4]


def _audiencias_novas(antes: dict[str, Any], depois: dict[str, Any]) -> list[dict[str, Any]]:
    """A de hoje em diante que foi marcada, remarcada ou cancelada (D-170). Ficha de antes da
    agenda não tem a chave: nada nela é novidade."""
    if "audiencias" not in antes:
        return []
    # Um dia de folga: em UTC, a noite daqui já é amanhã.
    hoje = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    era = {(a["data"], a.get("hora")): a["situacao"] for a in antes["audiencias"]}
    return [
        {k: a[k] for k in ("situacao", "data", "hora", "tipo", "local", "era", "para") if k in a}
        for a in depois.get("audiencias", [])
        if a["data"] >= hoje
        and a["situacao"] in ("marcada", "remarcada", "cancelada")
        and era.get((a["data"], a.get("hora"))) != a["situacao"]
        # A que saiu e a que entrou são a mesma notícia.
        and not (a["situacao"] == "remarcada" and str(a.get("para", ""))[:10] >= hoje)
    ][:4]


async def pessoas_do_processo(conn: AsyncConnection, entidade: str) -> set[tuple[str, str]]:
    linhas = await conn.execute(
        select(vinculos.c.chave, vinculos.c.papel).where(
            vinculos.c.entidade == entidade,
            vinculos.c.chave.is_not(None),
            vinculos.c.papel != "busca",
            vinculos.c.chave.not_like("adv:%"),  # o código do CPF liga, e não é notícia (D-315)
        )
    )
    return {(r.chave, r.papel) for r in linhas}


async def gravar(
    conn: AsyncConnection,
    linhas: Iterable[dict[str, Any]],
    quando: float | None = None,
    *,
    silencioso: bool = False,
) -> int:
    """``silencioso``: fica na trilha, mas não vira webhook (D-214)."""
    agora = time.time() if quando is None else quando
    comum = {"quando": agora, "silencioso": 1 if silencioso else None}
    valores = [{**comum, **linha} for linha in linhas]
    for v in valores:
        v.setdefault("entidade", None)
        v.setdefault("pessoa", None)
        v.setdefault("cliente", None)
    if valores:
        await conn.execute(insert(eventos), valores)
    return len(valores)


def _desde_data(texto: str) -> float:
    try:
        data = datetime.fromisoformat(entender.dia(texto))
    except ValueError as exc:
        raise ValueError("desde_data: use AAAA-MM-DD, DD/MM/AAAA ou AAAA-MM-DDTHH:MM") from exc
    entender.ja_chegou("desde_data", data.isoformat())
    if data.tzinfo is None:
        data = data.replace(tzinfo=UTC)
    return data.timestamp()


def desde_data_ou(desde_data: str | None, horas: int) -> float:
    return _desde_data(desde_data) if desde_data else time.time() - horas * 3600


def _escopo(cliente: str) -> Any:
    """Leitor: eventos dos processos que enxerga; os de pessoa (contato, varredura) quando a
    pessoa aparece num processo da carteira dele; e os que são só dele (D-108)."""
    da_carteira = or_(
        eventos.c.entidade.in_(entidades_do_cliente(cliente)),
        eventos.c.entidade.in_(entidades_da_visao(cliente)),
    )
    pessoas_da_carteira = select(vinculos.c.chave).where(
        vinculos.c.entidade.in_(entidades_da_visao(cliente))
    )
    return or_(
        da_carteira,
        and_(eventos.c.entidade.is_(None), eventos.c.pessoa.in_(pessoas_da_carteira)),
        eventos.c.cliente == cliente,
    )


FOLGA = 3_600  # quem espera a vez de gravar data o evento antes de receber o número


def _a_partir_de(q: Any, quando: float) -> Any:
    """Eventos de ``quando`` em diante. O número do evento cresce com a data, então basta achar o
    último de antes do período (índice de data) e ler dali: sem isso, com um tipo pedido, o
    SQLite lia o histórico inteiro daquele tipo (D-222)."""
    antes = (
        select(eventos.c.id)
        .where(eventos.c.quando < quando - FOLGA)
        .order_by(eventos.c.quando.desc())
        .limit(1)
        .scalar_subquery()
    )
    return q.where(eventos.c.id > func.coalesce(antes, 0), eventos.c.quando >= quando)


def recorte(
    q: Any,
    *,
    cliente: str | None,
    desde_data: str | None = None,
    tipos: list[str] | None = None,
    entidade: str | None = None,
    pessoa: str | list[str] | None = None,
    etiqueta: str | None = None,
) -> Any:
    if desde_data:
        q = _a_partir_de(q, _desde_data(desde_data))
    if tipos:
        q = q.where(eventos.c.tipo.in_(tipos))
    if entidade:
        q = q.where(eventos.c.entidade == entidade)
    if pessoa:
        q = q.where(eventos.c.pessoa.in_([pessoa] if isinstance(pessoa, str) else pessoa))
    if etiqueta:
        q = q.where(
            eventos.c.entidade.in_(
                select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == etiqueta)
            )
        )
    if cliente is not None:
        # Pedido de outro cliente não aparece nem para quem vê o mesmo processo.
        q = q.where(or_(eventos.c.cliente.is_(None), eventos.c.cliente == cliente))
        if not ve_tudo(cliente):
            q = q.where(_escopo(cliente))
    return q


async def listar(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    depois_de: int = 0,
    desde_data: str | None = None,
    tipos: list[str] | None = None,
    entidade: str | None = None,
    pessoa: str | list[str] | None = None,
    etiqueta: str | None = None,
    limite: int = 200,
    recentes: bool = False,
) -> dict[str, Any]:
    """Feed incremental: guarde ``proximo`` e peça ``depois_de=proximo`` na próxima vez. Com
    ``recentes``, do mais novo para o mais antigo, até ``proximo`` vir nulo (D-221, D-239)."""
    q = recorte(
        select(eventos),
        cliente=cliente,
        desde_data=desde_data,
        tipos=tipos,
        entidade=entidade,
        pessoa=pessoa,
        etiqueta=etiqueta,
    )
    if depois_de:
        q = q.where(eventos.c.id < depois_de if recentes else eventos.c.id > depois_de)
    q = q.order_by(desc(eventos.c.id) if recentes else eventos.c.id).limit(limite + recentes)
    itens = [dict(r._mapping) for r in (await conn.execute(q)).all()]
    ha_mais, itens = len(itens) > limite, itens[:limite]
    for i in itens:
        i.pop("silencioso")
        if (dono := i.pop("cliente")) and cliente is None:
            i["cliente"] = dono
    ultimo = itens[-1]["id"] if itens else depois_de
    return {"itens": itens, "proximo": None if recentes and not ha_mais else ultimo}


# Do que pede atenção primeiro ao que só enriquece a ficha (D-156).
GRUPOS = {
    "audiencias": "Audiências marcadas ou alteradas",
    "decisoes": "Decisões e marcos",
    "pedidos": "Pedidos que terminaram",
    "publicacoes": "Publicações novas",
    "conflitos": "Fontes que discordam",
    "processos_novos": "Entraram na base",
    "andamentos": "Andamentos novos",
    "dados": "Dados que mudaram",
    "outros": "Documentos, contatos e buscas",
}
_ORDEM = {g: i for i, g in enumerate(GRUPOS)}
_NOMES = {
    "movimentos": "andamento",
    "publicacoes": "publicação",
    "publicacoes_canceladas": "publicação cancelada",
    "documentos": "documento",
}
_PLURAL = {
    "movimentos": "andamentos",
    "publicacoes": "publicações",
    "publicacoes_canceladas": "publicações canceladas",
    "documentos": "documentos",
}
LIDOS_NO_RESUMO = 20_000
PRIMEIRA_CAPTURA = 3600  # segundos: as fontes de um processo novo chegam uma depois da outra


def assunto(e: dict[str, Any]) -> str:
    d = e["detalhes"] or {}
    if e["tipo"] == "itens_novos":
        return {
            "publicacoes": "publicacoes",
            "publicacoes_canceladas": "publicacoes",
            "movimentos": "andamentos",
        }.get(d["lista"], "outros")
    if e["tipo"] == "campo_mudou" and d.get("campo") in ("fase", "situacao", "instancia"):
        return "decisoes"
    return {
        "audiencia": "audiencias",
        "marco_novo": "decisoes",
        "pedido_concluido": "pedidos",
        "conflito_novo": "conflitos",
        "processo_novo": "processos_novos",
        "contato_novo": "outros",
        "varredura": "outros",
    }.get(e["tipo"], "dados")


def em_frases(vistos: list[dict[str, Any]]) -> list[str]:
    """O que aconteceu num processo, em frases curtas; do mesmo assunto, só o estado final."""
    frases: dict[tuple[int, str], str] = {}
    antes: dict[str, Any] = {}
    novos: Counter[str] = Counter()
    if chegou := next((e for e in vistos if e["tipo"] == "processo_novo"), None):
        # Tudo o que veio junto é a primeira captura, não novidade de cada item.
        d = chegou["detalhes"]
        dados = ", ".join(str(d[k]) for k in ("classe", "tribunal") if d.get(k))
        frases[_ORDEM["processos_novos"], ""] = "entrou na base" + (f": {dados}" if dados else "")
        vistos = [e for e in vistos if e["quando"] > chegou["quando"] + PRIMEIRA_CAPTURA]
    for e in vistos:
        d, ordem = e["detalhes"] or {}, _ORDEM[assunto(e)]
        match e["tipo"]:
            case "marco_novo":
                data = f" ({str(d['data'])[:10]})" if d.get("data") else ""
                frases[ordem, f"marco:{d.get('marco')}"] = f"{d.get('marco')}{data}"
            case "audiencia":
                hora = f" às {d['hora']}" if d.get("hora") else ""
                era = f" (era {d['era']})" if d.get("era") else ""
                frases[ordem, f"audiencia:{d['data']}{hora}"] = (
                    f"audiência {'remarcada' if era else d['situacao']}: {d['data']}{hora}{era}"
                )
            case "itens_novos":
                lista = d["lista"]
                novos[lista] += d.get("novos") or 0
                nome = (_NOMES if novos[lista] == 1 else _PLURAL).get(lista, lista)
                if d.get("prazos"):
                    frases[ordem, "prazo"] = "prazo escrito: " + "; ".join(d["prazos"])
                ultimo = f": {str(d['ultimo'])[:160]}" if d.get("ultimo") else ""
                frases[ordem, lista] = f"{novos[lista]} {nome}{ultimo}"
            case "campo_mudou":
                campo = str(d.get("campo"))
                if campo == "...":
                    frases[ordem, campo] = f"mais {d.get('omitidos')} mudanças"
                    continue
                de = antes.setdefault(campo, d.get("antes"))
                if de == d.get("depois"):
                    frases.pop((ordem, campo), None)  # mudou e voltou
                    continue
                nome = campo.replace("_", " ")
                para = "saiu da ficha" if d.get("depois") is None else str(d["depois"])[:120]
                frases[ordem, campo] = f"{nome}: " + (
                    para if de is None else f"{str(de)[:120]} -> {para}"
                )
            case "conflito_novo":
                campos = ", ".join(c.replace("_", " ") for c in d.get("campos") or [])
                frases[ordem, "conflito"] = f"fontes discordam em {campos}"
            case "ficha_enriquecida":
                frases[ordem, "rica"] = "a ficha mínima foi completada"
            case "processo_removido":
                frases[ordem, "removido"] = "saiu da base"
            case "pedido_concluido":
                frases[ordem, str(d.get("peca"))] = (
                    f"pedido de {str(d.get('peca') or 'captura').replace('_', ' ')} terminou"
                )
            case tipo:
                novos[tipo] += 1
                nome = {
                    "pessoa_entrou": "parte ou advogado a mais",
                    "pessoa_saiu": "parte ou advogado a menos",
                    "contato_novo": "contato novo",
                    "varredura": "busca feita",
                }.get(tipo, tipo)
                frases[ordem, tipo] = f"{nome} ({novos[tipo]})"
    return [frases[k] for k in sorted(frases, key=lambda k: k[0])]


async def resumir(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    desde_data: str | None = None,
    horas: int = 24,
    etiqueta: str | None = None,
    entidade: str | None = None,
    tipos: list[str] | None = None,
    limite: int = 20,
    agora: float | None = None,
) -> dict[str, Any]:
    """O que mudou no período, um processo por linha, no grupo da novidade mais importante dele."""
    agora = time.time() if agora is None else agora
    inicio = _desde_data(desde_data) if desde_data else agora - horas * 3600
    q = recorte(
        _a_partir_de(select(eventos), inicio),
        cliente=cliente,
        etiqueta=etiqueta,
        entidade=entidade,
        tipos=tipos,
    )
    # Os mais novos primeiro: se o período for grande demais, o que fica de fora é o mais velho.
    q = q.order_by(desc(eventos.c.id)).limit(LIDOS_NO_RESUMO + 1)
    lidos = [dict(r._mapping) for r in (await conn.execute(q)).all()]
    cortado = len(lidos) > LIDOS_NO_RESUMO
    por_alvo: dict[str, list[dict[str, Any]]] = {}
    for e in reversed(lidos[:LIDOS_NO_RESUMO]):
        if alvo := e["entidade"] or e["pessoa"]:
            por_alvo.setdefault(alvo, []).append(e)
    grupos: dict[str, list[dict[str, Any]]] = {g: [] for g in GRUPOS}
    for alvo, vistos in por_alvo.items():
        if not (o_que := em_frases(vistos)):
            continue
        novo = any(e["tipo"] == "processo_novo" for e in vistos)
        grupo = "processos_novos" if novo else min(map(assunto, vistos), key=_ORDEM.__getitem__)
        grupos[grupo].append({"alvo": alvo, "quando": vistos[-1]["quando"], "o_que": o_que})
    return {
        "desde": inicio,
        "ate": agora,
        "total": sum(map(len, grupos.values())),
        "cortado": cortado,
        "grupos": [
            {
                "grupo": g,
                "titulo": GRUPOS[g],
                "total": len(itens),
                "itens": sorted(itens, key=lambda i: -i["quando"])[:limite],
            }
            for g, itens in grupos.items()
            if itens
        ],
        # Para seguir daqui sem perder nada: GET /v1/eventos?desde=.
        "proximo": max((e["id"] for e in lidos), default=0),
    }
