"""Vigiar OAB, CPF, CNPJ ou nome (D-136): quem acompanhar, e o que a busca trouxe.

O serviço não busca nada: diz o que está na hora de buscar, com qual coletor e com o comando
pronto, junto do que falta capturar (D-131). Quem roda devolve os números achados; cada processo
ganha a etiqueta da vigia e, se ainda não existia, a ficha mínima (D-56).

O cliente também vigia, dentro da carteira dele (D-144): algumas sem pedir licença, e o que
passar do limite, em vigias ou em processos trazidos, espera a aprovação do curador.

Cada uma diz o que entregar e onde pesquisar (D-347): um coletor, com comando, ou um lugar que se
consulta à mão, como o site de certidões de um tribunal.

Cada cliente tem a sua vigia, e ela para quando ele perde o último acesso ou no dia combinado
(D-357). A busca é uma só para todas as do mesmo alvo, e o que ela acha chega a cada uma (D-358).

A de acervo traz a lista inteira toda vez e compara com a anterior, sem pedir captura (D-362). A que
é para rodar uma vez termina sozinha quando a busca dá certo em cada lugar (D-364).
"""

from __future__ import annotations

import re
import time
from collections.abc import Collection, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import case, delete, func, literal, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import acervo, coletores, cotas, pedidos
from .acentos import sem_acento
from .biblioteca import Biblioteca
from .chaves import chave_pessoa
from .db import inserir
from .erros import Conflito
from .leitura import VELHA_DIAS
from .pausas import BRASIL
from .schema import etiquetas, roteiros, vigias, vinculos
from .versionados import NOME
from .webhooks import com_acesso

DIA = 86_400
POR = ("oab", "cpf", "cnpj", "nome")
# O diário publica com atraso, e uma volta pode falhar no meio: a busca recua um pouco.
RECUO_DIAS = 3
DESDE_PADRAO_DIAS = 30
FOLGA = 2 * 3_600  # rodar às 8h01 num dia e às 8h00 no outro ainda é "todo dia"
# O nome vai para uma linha de comando, entre aspas: nada que o terminal interprete (D-131).
_NOME = re.compile(r"\w[\w .&/,'()+-]{4,119}")


REPRESENTANTE = "representante"
_PAPEL = re.compile(r"(?i)(?:(cpf|nome)[_ ])?(parte|representante|advogad[oa])")
_DITO = {
    "oab": "OAB",
    "cpf": "CPF",
    "cnpj": "CNPJ",
    "nome": "nome",
    "cpf_representante": "CPF do representante",
    "nome_representante": "nome do representante",
}
ATIVA, EM_ANALISE, RECUSADA, PARADA = "ativa", "em_analise", "recusada", "parada"
PAUSADA = "pausada"  # volta com um clique, sem perder as buscas feitas
# Estas duas não ficam gravadas: saem do acesso e da data, e a vigia volta sozinha (D-357).
ENCERRADA, SEM_ACESSO = "encerrada", "sem_acesso"
AVISA_ANTES_DIAS = 7
CHEGADA, ACERVO = "chegada", "acervo"
# O que o cliente recebe de cada processo achado: as peças pedidas quando ele chega (D-347).
ENTREGAS: dict[str, tuple[str, ...]] = {
    CHEGADA: (),
    "andamentos": ("capa", "movimentos"),
    "inicial": ("capa", "movimentos", "peticao_inicial"),
    ACERVO: (),
}
# O acervo sem data de começo é tudo o que a fonte tem: a opção de data sai do comando.
DESDE_SEMPRE = "1900-01-01"
_OPCAO_DESDE = re.compile(r"\s+--?[\w-]+[= ]\{desde\}")
HISTORICO = 10  # por lugar pesquisado
MAX_FONTES = 10
SEMPRE = 100 * 365 * DIA  # a inicial não muda: a que já existe serve
MAX_ESPERANDO = 20  # por cliente: a fila do curador não é lugar para uma lista inteira


class VigiaInvalida(ValueError):
    pass


class LimiteAtingido(Exception):
    """Pedidos demais esperando decisão (vira 429 na API)."""


def ler_alvo(texto: str) -> tuple[str, str, str | None]:
    """``RN1234``, ``cnpj:11.222.333/0001-81``, ``FULANO DE TAL`` ou ``representante:FULANA`` ->
    (por, valor, papel). Sem dizer, CPF e nome são da parte (D-345)."""
    texto = " ".join(texto.split())
    quem, dois_pontos, resto = texto.partition(":")
    if dois_pontos and (m := _PAPEL.fullmatch(quem.strip())):
        por, valor, _ = ler_alvo(f"{m[1]}:{resto.strip()}" if m[1] else resto)
        if m[2].lower() == "parte" or por == "oab":  # a OAB já é de quem representa
            return por, valor, None
        if por == "cnpj":
            raise VigiaInvalida("representante é pessoa: diga o CPF, o nome ou a OAB")
        return por, valor, REPRESENTANTE
    prefixo, dois_pontos, resto = texto.partition(":")
    prefixo = prefixo.lower() if dois_pontos else ""
    if prefixo != "nome":
        if chave := chave_pessoa(texto):
            por, _, valor = chave.partition(":")
            return por, valor, None
        if prefixo in POR or not re.search(r"[^\W\d_]{3}", texto):
            raise VigiaInvalida("CPF ou CNPJ com dígito errado, ou OAB sem a UF (ex.: RN1234)")
    nome = resto.strip() if prefixo == "nome" else texto
    if not _NOME.fullmatch(nome):
        raise VigiaInvalida(
            "nome: de 5 a 120 letras, números, espaço e . & / , ' ( ) + - (sem aspas nem $)"
        )
    return "nome", nome, None


def ler_fontes(ditas: list[str] | None) -> list[str] | None:
    """Onde pesquisar: o nome de um coletor ou de um lugar. "Certidão do TJRN" vira
    ``certidao_do_tjrn``. ``None``: não mudar; vazia: todo coletor que sabe."""
    if ditas is None:
        return None
    nomes = [re.sub(r"[^a-z0-9-]+", "_", sem_acento(d).lower()).strip("_-") for d in ditas]
    if ruins := [d for d, n in zip(ditas, nomes, strict=True) if not NOME.fullmatch(n)]:
        raise VigiaInvalida(f"onde pesquisar: diga um coletor ou o nome do lugar ({ruins[0]!r})")
    return list(dict.fromkeys(nomes))[:MAX_FONTES]


def ler_empresa(nome: str | None, por: str) -> str | None:
    """A razão social, que só faz sentido junto do CNPJ."""
    if not (nome or "").strip():
        return None
    if por != "cnpj":
        raise VigiaInvalida("empresa é a razão social de um CNPJ: neste alvo, não se usa")
    return ler_alvo(f"nome:{nome}")[1]


def hoje(agora: float | None = None) -> str:
    return (
        datetime.fromtimestamp(time.time() if agora is None else agora, BRASIL).date().isoformat()
    )


def conferir_fim(ate: date | None) -> None:
    if ate is not None and ate.isoformat() < hoje():
        raise VigiaInvalida("a data de término já passou")


def _pedido(
    entrega: str | None, fontes: list[str] | None, fim: dict[str, Any] | None = None
) -> dict[str, Any]:
    """O que mudar na linha: só o que foi dito. ``fim``: ``ate`` e ``empresa``, quando vieram."""
    dito_: dict[str, Any] = dict(fim or {})
    if entrega is not None:
        dito_["entrega"] = None if entrega == CHEGADA else entrega
    if fontes is not None:
        dito_["fontes"] = fontes or None
    return dito_


async def definir(
    conn: AsyncConnection,
    *,
    por: str,
    valor: str,
    papel: str | None,
    etiqueta: str,
    dias: int,
    desde: date | None,
    autor: str,
    entrega: str | None = None,
    fontes: list[str] | None = None,
    fim: dict[str, Any] | None = None,
    uma_vez: bool = False,
) -> int:
    """Da equipe. Uma por alvo: enviar de novo muda o que for dito, sem esquecer as buscas."""
    agora = time.time()
    mudaveis: dict[str, Any] = {"etiqueta": etiqueta, "dias": dias, "autor": autor}
    mudaveis |= _pedido(entrega, fontes, fim) | {"unica_em": agora if uma_vez else None}
    if desde is not None:
        mudaveis["desde"] = desde.isoformat()
        mudaveis["buscas"] = {}  # voltar no tempo é buscar tudo de novo
    codigo = await conn.scalar(
        inserir(conn, vigias)
        .values(
            alvo=_alvo(por, valor, papel, entrega),
            papel=papel,
            por=por,
            valor=valor,
            cliente="",
            criado_em=agora,
            estado=ATIVA,
            trazidos=0,
            mudou_em=agora,
            **{"desde": _inicio(entrega), "buscas": {}, **mudaveis},
        )
        .on_conflict_do_update(index_elements=["cliente", "alvo"], set_=_ao_repetir(mudaveis))
        .returning(vigias.c.id)
    )
    assert codigo is not None
    if desde is not None:  # outro recorte, outro ponto de partida
        await acervo.esquecer(conn, codigo)
    return int(codigo)


def _inicio(entrega: str | None) -> str:
    if entrega == ACERVO:
        return DESDE_SEMPRE
    return (datetime.now(UTC).date() - timedelta(days=DESDE_PADRAO_DIAS)).isoformat()


def _ao_repetir(mudaveis: dict[str, Any]) -> dict[str, Any]:
    """Pedir de novo a que já terminou é querer que ela volte; trocar a razão social é outra busca,
    que começa do início."""
    v = vigias.c
    extra: dict[str, Any] = {}
    if "ate" not in mudaveis:
        extra["ate"] = case((v.ate < hoje(), None), else_=v.ate)
    if mudaveis.get("empresa") and "buscas" not in mudaveis:
        extra["buscas"] = case(
            (or_(v.empresa.is_(None), v.empresa == mudaveis["empresa"]), v.buscas),
            else_=literal({}, v.buscas.type),
        )
    return mudaveis | extra


PEDE_CAPTURA = "pede a captura de tudo o que chegar"


def _custa_mais(nova: str | None, antes: str | None) -> bool:
    """Cada processo achado vira captura, que gasta a cota da equipe: quem decide é ela."""
    return nova is not None and len(ENTREGAS[nova]) > len(ENTREGAS[antes or CHEGADA])


async def do_cliente(
    conn: AsyncConnection,
    *,
    cliente: str,
    por: str,
    valor: str,
    papel: str | None,
    etiqueta: str,
    dias: int,
    desde: date | None,
    autor: str,
    livres: int,
    teto: int,
    revisar: bool,
    entrega: str | None = None,
    fim: dict[str, Any] | None = None,
    uma_vez: bool = False,
) -> int:
    """A vigia que o cliente pede. Até ``livres`` começam na hora; o resto espera o curador."""
    v = vigias.c
    agora = time.time()
    alvo = _alvo(por, valor, papel, entrega)
    mudaveis: dict[str, Any] = {"etiqueta": etiqueta, "dias": dias, "autor": autor}
    mudaveis |= _pedido(entrega, None, fim) | {"unica_em": agora if uma_vez else None}
    if desde is not None:
        mudaveis |= {"desde": desde.isoformat(), "buscas": {}}
    meu = (
        (await conn.execute(select(vigias).where(v.cliente == cliente, v.alvo == alvo)))
        .mappings()
        .first()
    )
    if meu is not None and meu["estado"] == RECUSADA:
        raise Conflito("a equipe recusou esta vigia: fale com quem forneceu o acesso")
    if meu is not None and desde is not None:
        await acervo.esquecer(conn, meu["id"])
    if meu is not None and (meu["estado"] in (ATIVA, EM_ANALISE) or meu["teto"] is None):
        # Já decidida, ou aprovada antes e parada pelo cliente: volta como estava.
        estado = ATIVA if meu["estado"] == PARADA else meu["estado"]
        mudou: dict[str, Any] = {}
        if _custa_mais(mudaveis.get("entrega"), meu["entrega"]):
            estado, mudou = EM_ANALISE, {"motivo": PEDE_CAPTURA}
        if estado != meu["estado"]:
            mudou |= {"estado": estado, "mudou_em": agora}
        valores = _ao_repetir(mudaveis) | mudou | {"mantida": None}
        await conn.execute(update(vigias).where(v.id == meu["id"]).values(**valores))
        return int(meu["id"])
    # Parar e trocar o alvo não abre vaga na hora: senão o limite não limitaria nada.
    contam = await conn.execute(
        select(v.buscas, v.unica_em).where(
            v.cliente == cliente,
            v.alvo != alvo,
            v.teto.is_not(None),
            or_(
                (v.estado == ATIVA) & or_(v.ate.is_(None), v.ate >= hoje(agora)),
                (v.estado == PARADA) & (v.mudou_em > agora - DIA),
            ),
        )
    )
    # A de uma vez só, já feita, também abre vaga no dia seguinte.
    ocupadas = sum(
        not (r["unica_em"] and r["unica_em"] <= (_ultima(r) or 0) <= agora - DIA)
        for r in contam.mappings()
    )
    motivo = None
    if revisar:
        motivo = "os pedidos deste acesso passam pela equipe"
    elif ocupadas >= livres:
        motivo = f"acima das {livres} vigias sem aprovação"
    elif _custa_mais(mudaveis.get("entrega"), meu["entrega"] if meu else None):
        motivo = PEDE_CAPTURA
    if motivo:
        esperando = await conn.scalar(
            select(func.count()).where(v.cliente == cliente, v.estado == EM_ANALISE)
        )
        if (esperando or 0) >= MAX_ESPERANDO:
            raise LimiteAtingido(f"já há {esperando} vigias suas esperando a aprovação da equipe")
    estados = {"estado": EM_ANALISE if motivo else ATIVA, "motivo": motivo, "mudou_em": agora}
    if meu is not None:
        valores = _ao_repetir(mudaveis) | estados | {"mantida": None}
        await conn.execute(update(vigias).where(v.id == meu["id"]).values(**valores))
        return int(meu["id"])
    codigo = await conn.scalar(
        inserir(conn, vigias)
        .values(
            alvo=alvo,
            cliente=cliente,
            por=por,
            papel=papel,
            valor=valor,
            criado_em=agora,
            trazidos=0,
            teto=teto,
            **{"desde": _inicio(entrega), "buscas": {}, **mudaveis, **estados},
        )
        .returning(v.id)
    )
    assert codigo is not None
    return int(codigo)


async def remover(conn: AsyncConnection, codigo: int, cliente: str | None = None) -> str | None:
    """``cliente``: só a dele, e a que já rodou fica parada, para o limite continuar valendo."""
    v = vigias.c
    if cliente is None:
        await acervo.esquecer(conn, codigo)
        q = delete(vigias).where(v.id == codigo).returning(v.alvo)
        alvo: str | None = await conn.scalar(q)
        return alvo
    minha = (v.id == codigo) & (v.cliente == cliente)
    apagada: str | None = await conn.scalar(
        delete(vigias).where(minha, v.estado == EM_ANALISE, v.trazidos == 0).returning(v.alvo)
    )
    if apagada:
        await acervo.esquecer(conn, codigo)
    parada: str | None = await conn.scalar(
        update(vigias)
        .where(minha, v.estado.in_((ATIVA, PAUSADA, EM_ANALISE)))
        .values(estado=PARADA, mudou_em=time.time())
        .returning(v.alvo)
    )
    return apagada or parada


async def decidir(
    conn: AsyncConnection, codigo: int, aprovar: bool, motivo: str | None
) -> dict[str, Any] | None:
    """Aprovar tira o teto e refaz a busca, porque o que ela trouxe a mais não foi gravado."""
    valores: dict[str, Any] = (
        {"estado": ATIVA, "motivo": None, "teto": None, "buscas": {}}
        if aprovar
        else {"estado": RECUSADA, "motivo": motivo}
    )
    r = (
        await conn.execute(
            update(vigias)
            .where(vigias.c.id == codigo, vigias.c.cliente != "", vigias.c.estado != PARADA)
            .values(**valores, mudou_em=time.time())
            .returning(vigias.c.id, vigias.c.cliente, vigias.c.estado)
        )
    ).first()
    return dict(r._mapping) if r else None


async def mudar(
    conn: AsyncConnection,
    codigo: int,
    *,
    pausar: bool | None = None,
    entrega: str | None = None,
    fontes: list[str] | None = None,
    dias: int | None = None,
    fim: dict[str, Any] | None = None,
    fixos: Collection[str] = (),
) -> bool:
    """Da equipe, em qualquer vigia. Pausar só vale para a que está ativa, e voltar, para a que
    parou: a pausada, a que terminou e a do cliente que perdeu o acesso. A que espera aprovação tem
    a decisão dela."""
    v = vigias.c
    q = update(vigias).where(v.id == codigo, v.estado != PARADA)
    valores = _pedido(entrega, fontes, fim)
    if dias is not None:  # de quanto em quanto tempo: deixa de ser uma vez só
        valores |= {"dias": dias, "unica_em": None}
    if valores.get("empresa"):
        valores["buscas"] = _ao_repetir(valores)["buscas"]
    if pausar is not None:
        q = q.where(v.estado.in_((ATIVA, PAUSADA)))
        valores |= {"estado": PAUSADA if pausar else ATIVA, "mudou_em": time.time()}
        valores["mantida"] = None
        if not pausar:
            if "unica_em" not in valores:  # a que já rodou a sua vez roda outra
                valores["unica_em"] = case((v.unica_em.is_not(None), time.time()), else_=None)
            dono = await conn.scalar(select(v.cliente).where(v.id == codigo))
            if dono and dono not in await com_acesso(conn, set(fixos)):
                valores["mantida"] = 1
            valores["ate"] = valores.get("ate") or _ao_repetir({})["ate"]
    return (await conn.execute(q.values(**(valores or {"id": codigo})))).rowcount > 0


async def suspender(conn: AsyncConnection, codigo: int, motivo: str) -> None:
    await conn.execute(
        update(vigias)
        .where(vigias.c.id == codigo)
        .values(estado=EM_ANALISE, motivo=motivo, mudou_em=time.time())
    )


def parou(v: Any, valendo: Collection[str], dia: str) -> str | None:
    """Por que a vigia ativa não busca: passou do último dia, ou o cliente ficou sem acesso."""
    if v["ate"] and v["ate"] < dia:
        return ENCERRADA
    if v["cliente"] and not v["mantida"] and v["cliente"] not in valendo:
        return SEM_ACESSO
    return None


async def _rodando(conn: AsyncConnection, fixos: Collection[str], agora: float) -> list[Any]:
    """As que buscam hoje. ``fixos``: os clientes com código no ``DATALAKE_TOKENS``."""
    ativas = select(vigias).where(vigias.c.estado == ATIVA).order_by(vigias.c.id)
    linhas = (await conn.execute(ativas)).mappings().all()
    valendo = await com_acesso(conn, set(fixos)) if any(v["cliente"] for v in linhas) else set()
    return [v for v in linhas if parou(v, valendo, hoje(agora)) is None]


def _ultima(v: Any) -> float | None:
    return max((b["em"] for b in v["buscas"].values() if b.get("em")), default=None)


def busca_de(v: Any) -> str:
    """O nome da busca que o coletor declara: ``cpf`` ou ``cpf_representante``."""
    return f"{v['por']}_{v['papel']}" if v["papel"] else str(v["por"])


def dito(v: Any) -> str:
    return _DITO[busca_de(v)]


def _alvo(por: str, valor: str, papel: str | None, entrega: str | None) -> str:
    """O acervo e a vigia de processo novo do mesmo alvo são dois pedidos, e convivem."""
    alvo = f"{busca_de({'por': por, 'papel': papel})}:{valor.casefold()}"
    return f"{ACERVO}:{alvo}" if entrega == ACERVO else alvo


def _como(v: Any, c: dict[str, Any]) -> tuple[str, str] | None:
    """(busca, valor) com que este coletor atende a vigia. O CNPJ vai pela razão social onde só se
    busca por nome (D-359)."""
    sabe = c["buscas"] or {}
    if sabe.get(busca_de(v)):
        return busca_de(v), v["valor"]
    return ("nome", v["empresa"]) if v["empresa"] and sabe.get("nome") else None


def _servem(v: Any, disponiveis: list[dict[str, Any]]) -> list[dict[str, Any]]:
    servem = [c for c in disponiveis if _como(v, c)]
    if v["fontes"]:
        return [c for c in servem if c["nome"] in v["fontes"]]
    if v["entrega"] == ACERVO:  # o diário diz o que foi publicado, e não o que a pessoa tem
        return [c for c in servem if c["pecas"] != ["publicacoes"]]
    return servem


def _a_mao(v: Any, disponiveis: list[dict[str, Any]]) -> list[str]:
    """Os lugares escolhidos que não são coletor: alguém consulta e registra o que achou."""
    nomes = {c["nome"] for c in disponiveis}
    return [f for f in v["fontes"] or [] if f not in nomes]


def _venceu(v: Any, onde: str, agora: float) -> bool:
    feita = (v["buscas"].get(onde) or {}).get("em")
    if feita is not None and v["unica_em"]:
        return bool(feita < v["unica_em"])
    return feita is None or agora - feita >= v["dias"] * DIA - FOLGA


def _so_na_vez(v: Any) -> bool:
    """A de acervo e a de uma vez não recebem a busca que a frequência de outra puxou."""
    return bool(v["unica_em"]) or v["entrega"] == ACERVO


def _desde(v: Any, onde: str) -> str:
    feita = (v["buscas"].get(onde) or {}).get("em")
    if feita is None or v["entrega"] == ACERVO:
        return str(v["desde"])
    return (datetime.fromtimestamp(feita, UTC).date() - timedelta(days=RECUO_DIAS)).isoformat()


def _mesma_busca(v: Any, onde: str, c: dict[str, Any] | None) -> tuple[str, ...]:
    """As vigias com a mesma chave cabem numa consulta só (D-358). A que nunca buscou ali só se
    junta a outra que começa no mesmo dia: senão, uma receberia o passado que a outra pediu."""
    como = _como(v, c) if c else None
    busca, valor = como or (busca_de(v), v["valor"])
    if v["entrega"] == ACERVO:
        nova = f"{ACERVO}:{v['desde']}"
    else:
        nova = "" if (v["buscas"].get(onde) or {}).get("em") else str(v["desde"])
    # O coletor que marca sozinho a etiqueta atende uma por vez.
    rotulo = v["etiqueta"] if c and como and "{etiqueta}" in c["buscas"][busca] else ""
    return onde, busca, valor.casefold(), nova, rotulo


async def da_mesma_busca(
    conn: AsyncConnection, v: dict[str, Any], onde: str, fixos: Collection[str]
) -> list[dict[str, Any]]:
    """Quem recebe o que a busca da vigia ``v`` trouxe: ela e as do mesmo alvo que pesquisam ali.
    Fica fora a que precisava de mais dias do que esta busca cobriu."""
    disponiveis = {c["nome"]: c for c in await coletores.listar(conn, rascunhos=False)}
    c = disponiveis.get(onde)
    saida, agora = [], time.time()
    for w in await _rodando(conn, fixos, agora):
        if w["id"] != v["id"]:
            pesquisa = bool(_servem(w, [c])) if c else onde in (w["fontes"] or [])
            if not pesquisa or _mesma_busca(w, onde, c) != _mesma_busca(v, onde, c):
                continue
            if _desde(w, onde) < _desde(v, onde):
                continue
            if _so_na_vez(w) and not _venceu(w, onde, agora):
                continue
        saida.append(dict(w))
    return saida


async def pesquisado(conn: AsyncConnection, v: dict[str, Any], onde: str) -> dict[str, str]:
    """O que se procurou de verdade naquele lugar: vai para a origem do processo."""
    c = next((c for c in await coletores.listar(conn, rascunhos=False) if c["nome"] == onde), None)
    como = _como(v, c) if c else None
    if como and como[0] == "nome" and v["por"] == "cnpj":
        return {"por": "nome", "valor": como[1]}
    return {"por": v["por"], "valor": v["valor"]}


async def _nomes_na_base(conn: AsyncConnection, cnpjs: list[str]) -> dict[str, str]:
    """A razão social que mais aparece nas fichas com cada CNPJ."""
    if not cnpjs:
        return {}
    n = func.count()
    linhas = await conn.execute(
        select(vinculos.c.chave, vinculos.c.nome, n)
        .where(vinculos.c.chave.in_([f"cnpj:{c}" for c in cnpjs]), vinculos.c.papel == "parte")
        .group_by(vinculos.c.chave, vinculos.c.nome)
        .order_by(n.desc(), vinculos.c.nome)
    )
    saida: dict[str, str] = {}
    for chave, nome, _ in linhas:
        if nome and _NOME.fullmatch(nome := " ".join(nome.split())):
            saida.setdefault(chave.removeprefix("cnpj:"), nome)
    return saida


def atrasada(v: Any, agora: float) -> bool:
    """Passou de dois prazos sem busca: alguém deixou de rodar."""
    referencia = max(_ultima(v) or v["criado_em"], v["unica_em"] or 0)
    return bool(agora - referencia > (2 * v["dias"]) * DIA + FOLGA)


async def listar(
    conn: AsyncConnection,
    agora: float | None = None,
    cliente: str | None = None,
    *,
    fixos: Collection[str],
) -> list[dict[str, Any]]:
    """``cliente``: só as dele, sem falar de coletor, que é assunto da equipe. O ``estado`` da que
    parou pela data ou por falta de acesso sai daqui, e não do banco."""
    agora = time.time() if agora is None else agora
    disponiveis = await coletores.listar(conn, rascunhos=False)
    saida = []
    q = select(vigias).where(vigias.c.estado != PARADA).order_by(vigias.c.id)
    if cliente is not None:
        q = q.where(vigias.c.cliente == cliente)
    linhas = (await conn.execute(q)).mappings().all()
    valendo = await com_acesso(conn, set(fixos)) if cliente is None and linhas else {cliente}
    sem_nome = [
        r["valor"]
        for r in linhas
        if cliente is None
        and r["por"] == "cnpj"
        and not r["empresa"]
        and not any((c["buscas"] or {}).get("cnpj") for c in disponiveis)
    ]
    sugeridos = await _nomes_na_base(conn, sem_nome)
    for r in linhas:
        fora: tuple[str, ...] = ("autor", "alvo", "mudou_em", "mantida", "unica_em")
        fora += ("cliente", "buscas", "teto") if cliente else ()
        v = {k: x for k, x in r.items() if k not in fora}
        v["entrega"] = r["entrega"] or CHEGADA
        v["uma_vez"] = r["unica_em"] is not None
        v["busca"] = dito(r)
        v["ultima_em"] = _ultima(r)
        if r["estado"] == ATIVA:
            v["estado"] = parou(r, valendo, hoje(agora)) or ATIVA  # type: ignore[arg-type]
        servem = [c["nome"] for c in _servem(r, disponiveis)]
        lugares = [*servem, *_a_mao(r, disponiveis)]
        falta = not lugares or any(_venceu(r, onde, agora) for onde in lugares)
        if v["estado"] == ATIVA and v["uma_vez"] and not falta:
            v["estado"] = ENCERRADA
        v["atrasada"] = v["estado"] == ATIVA and atrasada(r, agora)
        if cliente is None:
            v["coletores"], v["a_mao"] = servem, _a_mao(r, disponiveis)
            v["vencidas"] = [
                onde
                for onde in (*servem, *v["a_mao"])
                if v["estado"] == ATIVA and _venceu(r, onde, agora)
            ]
            if r["valor"] in sugeridos:
                v["empresa_sugerida"] = sugeridos[r["valor"]]
        else:
            v["busca_automatica"] = bool(servem)
            v.pop("fontes")
        saida.append(v)
    return saida


def _comando(c: dict[str, Any], v: Any, desde: str) -> str:
    como = _como(v, c)
    assert como is not None
    busca, valor = como
    modelo = str(c["buscas"][busca])
    if desde == DESDE_SEMPRE:
        modelo = _OPCAO_DESDE.sub("", modelo)
    if busca.startswith("nome"):
        valor = f'"{valor}"'
    return (
        modelo.replace("{desde}", desde)
        .replace("{vigia}", str(v["id"]))
        .replace("{etiqueta}", v["etiqueta"])
        .replace("{valor}", valor)
    )


def _identifica(v: Any) -> dict[str, Any]:
    return {k: v[k] for k in ("id", "por", "valor", "etiqueta")} | {"busca": dito(v)}


async def a_buscar(
    conn: AsyncConnection, agora: float | None = None, *, fixos: Collection[str]
) -> dict[str, Any]:
    """As buscas que venceram: uma por coletor que sabe fazê-la, as que são à mão e as que ninguém
    sabe. O coletor parado vem com o motivo, para ninguém insistir (D-348). As vigias do mesmo alvo
    saem juntas, na que precisa de mais dias; ``tambem`` diz as outras (D-358)."""
    agora = time.time() if agora is None else agora
    linhas = await _rodando(conn, fixos, agora)
    if not linhas:
        return {"buscas": [], "buscas_a_mao": [], "buscas_sem_coletor": []}
    disponiveis = await coletores.listar(conn, rascunhos=False)
    de_cada = await cotas.situacao(conn, agora)
    ensinados = set(await conn.scalars(select(roteiros.c.nome).where(roteiros.c.em_uso == 1)))
    sem = []
    juntas: dict[tuple[str, ...], list[Any]] = {}
    quem_faz: dict[tuple[str, ...], dict[str, Any] | None] = {}
    for v in linhas:
        onde_buscar: list[tuple[str, dict[str, Any] | None]] = [
            (c["nome"], c) for c in _servem(v, disponiveis)
        ]
        onde_buscar += [(site, None) for site in _a_mao(v, disponiveis)]
        if not onde_buscar:
            sem.append(_identifica(v) | {"campo": busca_de(v)})
        for onde, c in onde_buscar:
            if _so_na_vez(v) and not _venceu(v, onde, agora):
                continue
            chave = _mesma_busca(v, onde, c)
            juntas.setdefault(chave, []).append(v)
            quem_faz[chave] = c
    buscas, a_mao = [], []
    for chave, turma in juntas.items():
        onde, c = chave[0], quem_faz[chave]
        if not any(_venceu(v, onde, agora) for v in turma):
            continue
        da_vez = min(turma, key=lambda v: (_desde(v, onde), v["id"]))
        desde = _desde(da_vez, onde)
        item = {**_identifica(da_vez), "desde": None if desde == DESDE_SEMPRE else desde}
        item["entrega"] = da_vez["entrega"] or CHEGADA
        item["tambem"] = [
            {"id": v["id"], "etiqueta": v["etiqueta"]} for v in turma if v is not da_vez
        ]
        if c is None:
            a_mao.append({**item, "onde": onde, "roteiro": onde if onde in ensinados else None})
            continue
        if chave[1] != busca_de(da_vez):
            item["pelo_nome"] = da_vez["empresa"]
        coletor = coletores.para_rodar(c) | de_cada.get(onde, {})
        buscas.append({**item, "coletor": coletor, "comando": _comando(c, da_vez, desde)})
    buscas.sort(key=lambda b: (b["id"], b["coletor"]["nome"]))
    a_mao.sort(key=lambda b: (b["id"], b["onde"]))
    return {"buscas": buscas, "buscas_a_mao": a_mao, "buscas_sem_coletor": sem}


async def obter(conn: AsyncConnection, codigo: int) -> dict[str, Any] | None:
    r = (await conn.execute(select(vigias).where(vigias.c.id == codigo))).mappings().first()
    return dict(r) if r else None


async def sem_a_etiqueta(conn: AsyncConnection, etiqueta: str, numeros: list[str]) -> list[str]:
    """Os que ainda não tinham a etiqueta: o que é novo para quem vigia."""
    tem: set[str] = set()
    for i in range(0, len(numeros), 500):
        tem.update(
            await conn.scalars(
                select(etiquetas.c.entidade).where(
                    etiquetas.c.etiqueta == etiqueta,
                    etiquetas.c.entidade.in_(numeros[i : i + 500]),
                )
            )
        )
    return [n for n in numeros if n not in tem]


async def registrar_busca(
    conn: AsyncConnection,
    codigo: int,
    onde: str,
    achados: int = 0,
    novos: int = 0,
    erro: str | None = None,
    lista: list[str] | None = None,
    situacoes: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    """O que a busca deu, com as últimas ``HISTORICO`` de cada lugar. A que falhou não conta como
    feita: continua na lista do dia. ``lista``: os números, que a de acervo guarda."""
    v = await obter(conn, codigo)
    if v is None:  # removida enquanto a busca rodava
        return
    agora = time.time()
    antes = v["buscas"].get(onde) or {}
    if erro is None:
        feita: dict[str, Any] = {"em": agora, "achados": achados, "novos": novos}
        atual = dict(feita)
    else:
        feita = {"em": agora, "erro": erro[:200]}
        atual = {k: antes[k] for k in ("em", "achados", "novos") if k in antes}
        atual |= {"erro": erro[:200], "erro_em": agora}
    atual["historico"] = [feita, *antes.get("historico", [])][:HISTORICO]
    await conn.execute(
        update(vigias)
        .where(vigias.c.id == codigo)
        .values(buscas={**v["buscas"], onde: atual}, trazidos=vigias.c.trazidos + novos)
    )
    if erro is None and v["entrega"] == ACERVO and lista is not None:
        await acervo.registrar(
            conn,
            codigo,
            onde,
            lista,
            situacoes or {},
            agora=agora,
            primeira="em" not in antes,
            cortada=len(lista) >= acervo.MAX_ACHADOS,
        )


async def pedir_capturas(
    conn: AsyncConnection, bib: Biblioteca, v: dict[str, Any], numeros: list[str]
) -> int:
    """O que a vigia promete de cada processo que chegou (D-347). O que a base já tem não é pedido:
    a capa e os andamentos do último mês, e a inicial de qualquer tempo."""
    pecas = [p for p in ENTREGAS[v["entrega"] or CHEGADA] if p in bib.pecas]
    if not pecas or not numeros:
        return 0
    criados = 0
    for prazo, quais in (
        (VELHA_DIAS * DIA, [p for p in pecas if p != "peticao_inicial"]),
        (SEMPRE, [p for p in pecas if p == "peticao_inicial"]),
    ):
        if novos := [pedidos.Novo(n, p) for n in numeros for p in quais]:
            r = await pedidos.criar(
                conn,
                bib,
                novos,
                f"vigia-{v['id']}",
                f"vigia-{v['id']}",
                se_mais_velho_que_seconds=prazo,
            )
            criados += r["criados"]
    return criados
