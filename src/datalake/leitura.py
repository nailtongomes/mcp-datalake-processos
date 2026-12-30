"""O que agentes e softwares leem em pedaços: confiança da ficha, andamentos em páginas e várias
fichas de uma vez (D-110).

Nada aqui decide quem enxerga o quê: a rota confere a carteira antes, como na ficha.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import __version__, atos, estados, prazos
from .chaves import CNJ_FORMATADO, FONTE_DESCOBERTA, FONTE_USUARIO
from .consolidacao import cem_vezes, normalizar
from .entender import reais
from .pedidos import EM_ABERTO
from .schema import ARQUIVADO, brutos, entidades, indexado, pedidos, solicitacoes

DIA = 86_400
VELHA_DIAS = 30  # o mesmo padrão de POST /v1/entidades:frescor
ARQUIVADA_DIAS = 180  # processo arquivado em definitivo quase não muda (D-291)
EM_DIA, CONFERIR, RECAPTURAR = "em_dia", "conferir", "recapturar"
# Chegam à ficha sem que o tribunal tenha sido visto: não deixam a ficha em dia (D-155).
SEM_CAPTURA = ("peticao-inicial", "arquivo", "classificacao")
ESSENCIAIS = {"capa": "a capa", "movimentacao": "os andamentos"}
RESTRITO = "restrito"  # segredo de justiça sem captura: pedir de novo não resolve (D-114)

# lista -> (nome no consolidado, campo da data, campos em que ``q`` procura)
LISTAS = {
    "andamentos": ("movimentos", "data_hora", ("descricao", "tipo")),
    "publicacoes": (
        "publicacoes",
        "data_disponibilizacao",
        ("texto", "orgao", "tipo_comunicacao", "tribunal"),
    ),
}


# --- Confiança ------------------------------------------------------------------------------


def captura_que_conta() -> tuple[Any, ...]:
    """As capturas que dizem que o tribunal foi visto. Quando, está em ``brutos.visto_em``: subir
    hoje um arquivo de 2020 não deixa a ficha em dia (D-279)."""
    b = brutos.c
    return (
        b.fonte.not_in((FONTE_DESCOBERTA, FONTE_USUARIO)),
        b.tipo.not_in(SEM_CAPTURA),
        b.estado.in_(estados.TRATADOS),
    )


def fora_da_descoberta() -> tuple[Any, ...]:
    """As fichas que são de captura: a mínima que ninguém enriqueceu fica de fora."""
    e = entidades.c
    return (e.minima_desde.is_(None) | e.enriquecida_em.is_not(None),)


def em_dia_desde(agora: float) -> Any:
    """A ficha foi vista no tribunal dentro do prazo dela (D-291)."""

    def vistas(dias: int) -> Any:
        b = brutos.c
        return entidades.c.entidade.in_(
            select(b.entidade).where(b.visto_em >= agora - dias * DIA, *captura_que_conta())
        )

    return or_(vistas(VELHA_DIAS), and_(indexado(ARQUIVADO), vistas(ARQUIVADA_DIAS)))


def arquivado(indicadores: dict[str, Any]) -> bool:
    """O mesmo que ``schema.ARQUIVADO``, na ficha já lida."""

    valores = {n: (i or {}).get("valor") for n, i in indicadores.items()}
    return bool(
        "Arquivado" in (valores.get("situacao"), valores.get("fase"))
        and valores.get("arquivamento") == "definitivo"
    )


def prazo_dias(esta_arquivado: bool) -> int:
    """Por quantos dias a captura vale."""
    return ARQUIVADA_DIAS if esta_arquivado else VELHA_DIAS


def sem_ver_desde(limite: float) -> Any:
    """``velha``, como em ``POST /v1/entidades:frescor``: a última captura é de antes de ``limite``,
    ou só chegou petição e nunca houve uma (D-329). A mínima fica de fora: tem o filtro dela."""
    b = brutos.c
    ultima = select(func.max(b.visto_em)).where(
        b.entidade == entidades.c.entidade, *captura_que_conta()
    )
    return and_(
        func.coalesce(ultima.correlate(entidades).scalar_subquery(), 0) < limite,
        func.json(entidades.c.fontes) != json.dumps([FONTE_DESCOBERTA]),
    )


async def ultimas_capturas(conn: AsyncConnection, nomes: list[str]) -> dict[str, float]:
    linhas = await conn.execute(
        select(brutos.c.entidade, func.max(brutos.c.visto_em).label("u"))
        .where(
            brutos.c.entidade.in_(nomes),
            *captura_que_conta(),
        )
        .group_by(brutos.c.entidade)
    )
    return {r.entidade: float(r.u) for r in linhas if r.u is not None}


async def pedidos_abertos(
    conn: AsyncConnection, nomes: list[str], cliente: str | None
) -> dict[str, list[str]]:
    """Peças já pedidas e ainda não entregues. O cliente vê só o que ele mesmo pediu: saber que
    outro pediu o processo é informação do outro (D-108)."""
    s, f = solicitacoes.c, pedidos.c
    if cliente is None:
        q = select(f.entidade.label("numero"), f.peca).where(
            f.entidade.in_(nomes), f.estado.in_(EM_ABERTO)
        )
    else:
        q = (
            select(s.numero, s.peca)
            .select_from(solicitacoes.outerjoin(pedidos, s.pedido_id == f.id))
            .where(
                s.cliente == cliente,
                s.numero.in_(nomes),
                (s.estado == "pendente") | ((s.estado == "encaminhada") & f.estado.in_(EM_ABERTO)),
            )
        )
    saida: dict[str, set[str]] = {}
    for r in await conn.execute(q):
        saida.setdefault(r.numero, set()).add(r.peca or "dados")
    return {nome: sorted(pecas) for nome, pecas in saida.items()}


def faltam(entidade: str, tipos: Iterable[str]) -> list[str]:
    """O que ainda não chegou para a ficha do processo estar completa: publicação ou petição
    inicial sozinha não diz a situação do processo."""
    if not CNJ_FORMATADO.fullmatch(entidade):
        return []
    vieram = set(tipos)
    return [nome for tipo, nome in ESSENCIAIS.items() if tipo not in vieram]


def confianca(
    *,
    fontes: Iterable[str],
    parcial: Any,
    conflitos: list[str],
    ultima_captura: float | None,
    pedidos_em_aberto: list[str] | None = None,
    segredo: bool = False,
    incompleta: list[str] | None = None,
    arquivada: bool = False,
    suspeitas: list[str] | None = None,
    agora: float | None = None,
) -> dict[str, Any]:
    """Dá para usar esta ficha agora? ``situacao`` responde e ``motivos`` explicam.

    ``recapturar``: falta dado (``incompleta``: a capa ou os andamentos) ou ele está velho: 30
    dias, ou 180 quando o processo está arquivado em definitivo (``arquivada``, D-291).
    ``conferir``: há conflito entre fontes e o valor mostrado é provisório; ``suspeitas`` dizem o
    que o conflito parece ser (D-328). ``restrito``: segredo
    de justiça, só se sabe o número e de onde ele veio. ``em_dia``: nada a apontar. Fala da
    captura, não do processo: andamento novo no tribunal só aparece depois de capturado."""
    agora = time.time() if agora is None else agora
    vieram = set(fontes)
    minima = vieram == {FONTE_DESCOBERTA}
    idade = None if ultima_captura is None else max(0.0, agora - ultima_captura) / DIA
    motivos = []
    if minima and segredo:
        motivos.append("segredo de justiça: só o número e a origem são conhecidos")
    elif minima:
        motivos.append("ficha mínima: só o que a descoberta achou, nada foi capturado")
    elif FONTE_USUARIO in vieram and vieram <= {FONTE_DESCOBERTA, FONTE_USUARIO}:
        motivos.append("só há arquivo enviado por usuário: nada foi capturado do tribunal")
    elif idade is None:
        motivos.append("nenhuma captura de tribunal nesta ficha")
    elif idade > (prazo := prazo_dias(arquivada)):
        motivos.append(f"a última captura tem mais de {prazo} dias")
    if incompleta and not minima and not segredo:
        verbo = "falta" if len(incompleta) == 1 and incompleta[0].startswith("a ") else "faltam"
        motivos.append(f"ficha incompleta: {verbo} {' e '.join(incompleta)}")
        parcial_na_ficha = True
    else:
        parcial_na_ficha = bool(parcial)
    if parcial:
        motivos.append(f"captura parcial: {parcial}")
    recapturar = bool(motivos)
    if conflitos:
        motivos.append(f"as fontes discordam em: {', '.join(conflitos)}")
    motivos += suspeitas or []
    if minima and segredo:
        situacao, passo = RESTRITO, None
    elif recapturar:
        situacao = RECAPTURAR
        passo = "aguardar_captura" if pedidos_em_aberto else "pedir_captura"
    elif conflitos:
        situacao, passo = CONFERIR, "conferir_conflitos"
    else:
        situacao, passo = EM_DIA, None
    return {
        "situacao": situacao,
        "motivos": motivos,
        "proximo_passo": passo,
        "ultima_captura": ultima_captura,
        "idade_dias": None if idade is None else round(idade, 1),
        "parcial": parcial_na_ficha,
        "minima": minima,
        "conflitos": conflitos,
        "pedido_em_aberto": pedidos_em_aberto or [],
    }


def virgulas_perdidas(conflitos: list[dict[str, Any]]) -> list[str]:
    return [
        f"{c['campo']}: {reais(cem[0])} é exatamente 100 vezes {reais(cem[1])}, "
        "parece vírgula perdida"
        for c in conflitos
        if (cem := cem_vezes(c))
    ]


async def confianca_da_nota(
    conn: AsyncConnection, nota: dict[str, Any], cliente: str | None
) -> dict[str, Any]:
    nome = nota["entidade"]
    c = nota["consolidado"]
    return confianca(
        fontes=nota["fontes"],
        parcial=(c["campos"].get("aviso_captura") or {}).get("valor"),
        conflitos=[x["campo"] for x in c["conflitos"]],
        ultima_captura=(await ultimas_capturas(conn, [nome])).get(nome),
        pedidos_em_aberto=(await pedidos_abertos(conn, [nome], cliente)).get(nome),
        segredo=(c["campos"].get("segredo_justica") or {}).get("valor") is True,
        incompleta=faltam(nome, nota["tipos"]),
        arquivada=arquivado(c.get("indicadores", {})),
        suspeitas=virgulas_perdidas(c["conflitos"]),
    )


# --- ETag -----------------------------------------------------------------------------------


def etag(conteudo: Any, *variante: str) -> str:
    """ETag fraco do que se lê. A idade da captura muda sozinha a cada segundo e fica de fora;
    quando ela passa a importar, ``situacao`` muda e o ETag também."""
    if isinstance(conteudo, dict) and "esperar" in conteudo:  # é da base, e muda todo dia (D-340)
        conteudo = {k: v for k, v in conteudo.items() if k != "esperar"}
    if isinstance(conteudo, dict) and isinstance(conteudo.get("confianca"), dict):
        fixa = {
            k: v
            for k, v in conteudo["confianca"].items()
            if k not in ("ultima_captura", "idade_dias")
        }
        conteudo = {**conteudo, "confianca": fixa}
    texto = json.dumps([__version__, *variante, conteudo], sort_keys=True, default=str)
    return f'W/"{hashlib.sha256(texto.encode()).hexdigest()[:24]}"'


def etag_confere(cabecalho: str | None, atual: str) -> bool:
    """``If-None-Match``: um, vários ou ``*``, com ou sem ``W/`` (comparação fraca)."""
    if not cabecalho:
        return False
    pedidos_ = [x.strip().removeprefix("W/") for x in cabecalho.split(",")]
    return "*" in pedidos_ or atual.removeprefix("W/") in pedidos_


# --- Andamentos e publicações em páginas ------------------------------------------------------


def andamentos(
    entidade: str,
    consolidado: dict[str, Any],
    *,
    lista: str = "andamentos",
    q: str | None = None,
    desde: str | None = None,
    ate: str | None = None,
    limite: int = 50,
    antes_de: int = 0,
) -> dict[str, Any]:
    """Do mais novo para o mais antigo. ``posicao`` conta a partir do mais antigo: o que chegar
    depois entra no topo e não desloca a página seguinte de quem já começou a ler."""
    nome, campo_data, campos_texto = LISTAS[lista]
    itens = consolidado.get("listas", {}).get(nome, [])
    palavras = normalizar(q).split() if q else []
    achados = []
    for posicao, item in enumerate(itens, 1):
        data = str(item.get(campo_data) or "")
        if desde and not data >= desde:
            continue
        if ate and (not data or data[: len(ate)] > ate):
            continue
        if palavras:
            texto = normalizar(" ".join(str(item.get(c) or "") for c in campos_texto))
            if not all(p in texto for p in palavras):
                continue
        achados.append({"posicao": posicao, **item})
    pagina = [i for i in reversed(achados) if not antes_de or i["posicao"] < antes_de]
    mais = len(pagina) > limite
    pagina = pagina[:limite]
    if lista == "publicacoes":
        for i in pagina:
            i["ato"] = atos.de(i)
            if achado := prazos.achar(i.get("texto")):
                i["prazos"] = achado
    return {
        "entidade": entidade,
        "lista": lista,
        "total": len(itens),
        "encontrados": len(achados),
        "itens": pagina,
        "proximo": pagina[-1]["posicao"] if mais else None,
    }


# --- Várias fichas --------------------------------------------------------------------------


async def resumos(
    conn: AsyncConnection, nomes: list[str], cliente: str | None
) -> dict[str, dict[str, Any]]:
    """A ficha em poucas linhas, do resumo materializado (D-28): não abre o consolidado."""
    linhas = (
        await conn.execute(
            select(
                entidades.c.entidade,
                entidades.c.fontes,
                entidades.c.tipos,
                entidades.c.resumo,
                entidades.c.ultimo_evento,
            ).where(entidades.c.entidade.in_(nomes))
        )
    ).all()
    capturas = await ultimas_capturas(conn, nomes)
    abertos = await pedidos_abertos(conn, nomes, cliente)
    saida = {}
    for r in linhas:
        res = r.resumo or {}
        campos = res.get("campos", {})
        saida[r.entidade] = {
            **{
                c: campos.get(c)
                for c in (
                    "tribunal",
                    "classe",
                    "orgao_julgador",
                    "data_distribuicao",
                    "valor_causa",
                )
            },
            "partes": [
                {"polo": p.get("polo"), "nome": p.get("nome")} for p in res.get("partes", [])
            ][:10],
            "ultimo_evento": r.ultimo_evento,
            "ultimos": res.get("ultimos", {}),
            "ultimo_marco": res.get("ultimo_marco"),
            "tramitacao": res.get("tramitacao"),
            "indicadores": {
                nome: {"valor": i.get("valor"), "data": i.get("data")}
                for nome, i in res.get("indicadores", {}).items()
            },
            "contagens": res.get("contagens", {}),
            "confianca": confianca(
                fontes=r.fontes or [],
                parcial=campos.get("aviso_captura"),
                conflitos=res.get("conflitos", []),
                ultima_captura=capturas.get(r.entidade),
                pedidos_em_aberto=abertos.get(r.entidade),
                segredo=campos.get("segredo_justica") is True,
                incompleta=faltam(r.entidade, r.tipos or []),
                arquivada=arquivado(res.get("indicadores", {})),
            ),
        }
    return saida
