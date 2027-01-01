"""Fila de pedidos aos robôs (D-35): "processo X, capa"; "processo Y, petição inicial".

Ciclo de um pedido::

    aberto ─> reservado ─> atendido         (chegou pela esteira a captura que o atende)
      ^           │──────> sem_acesso       (segredo de justiça, sigilo: resposta do robô)
      │           │──────> inexistente      (a peça não existe no processo)
      │           │──────> nao_localizado   (nenhum sistema candidato achou o processo)
      └───────────┘  nao_encontrado (passa ao próximo sistema), erro, reserva vencida,
                     fora_do_ar e login_vencido (a fonte pausa, D-177), devolvido
    aberto ─> falhou (tentativas esgotadas) | expirado (passou da validade) | cancelado

O robô não precisa avisar que atendeu: a captura que chega pelo ``POST /v1/brutos`` (mesmo
repetida, sem mudança) fecha os pedidos do processo cuja peça ela traz. Assim o envio continua
"envia e esquece" (D-16) e a fila não depende de o robô lembrar de responder.

Roteamento (onde procurar): o sistema pedido explicitamente; senão os sistemas onde o processo
já foi visto (``enderecos``, D-31); senão o catálogo do pacote pelo tribunal do número CNJ. O
sistema e a instância onde ele tramita hoje passam na frente, e o que ele deixou vai para o fim
(D-274). Sem nada disso, a fila fica "aberta" a qualquer worker que diga atender aquele tribunal.
Cada "não está aqui" descarta o sistema e passa ao próximo; o endereço que o robô envia depois
corrige a rota dos outros pedidos do processo.
"""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import atendimento, coletores, cotas, estados, eventos, numero, pausas, tramitacao
from .biblioteca import NOME_SISTEMA, Biblioteca, Peca, Schema
from .chaves import FONTE_USUARIO
from .conhecimento import retirados_de
from .erros import Conflito
from .schema import ANO, brutos, enderecos, entidades, indexado, limpos, pedidos, solicitacoes

ABERTO = "aberto"
RESERVADO = "reservado"
ATENDIDO = "atendido"
SEM_ACESSO = "sem_acesso"
INEXISTENTE = "inexistente"
NAO_LOCALIZADO = "nao_localizado"
FALHOU = "falhou"
EXPIRADO = "expirado"
CANCELADO = "cancelado"
EM_ABERTO = (ABERTO, RESERVADO)
# Como o pedido terminou, em palavras de cliente (D-104, D-108).
DESFECHOS = {
    ATENDIDO: "capturado",
    SEM_ACESSO: "sem acesso (sigilo ou segredo de justiça)",
    INEXISTENTE: "não existe neste processo",
    NAO_LOCALIZADO: "processo não localizado nos sistemas",
    FALHOU: "não foi possível capturar",
    EXPIRADO: "não foi possível capturar",
    CANCELADO: "cancelado pela equipe",
}
ESTADOS = (
    ABERTO,
    RESERVADO,
    ATENDIDO,
    SEM_ACESSO,
    INEXISTENTE,
    NAO_LOCALIZADO,
    FALHOU,
    EXPIRADO,
    CANCELADO,
)
RESPOSTAS = (
    "nao_encontrado",
    "sem_acesso",
    "inexistente",
    "erro",
    *pausas.MOTIVOS,
    "devolvido",  # quem pegou não vai fazer: volta para a fila sem gastar tentativa
)
ROTAS = ("pedido", "endereco", "catalogo", "aberta")
LOTE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,79}$")
RESERVA_SEGUNDOS = 15 * 60  # o robô tem esse prazo para capturar ou responder
TENTATIVAS = 3  # erros e reservas vencidas; depois, "falhou"
LOTE_CONSULTA = 500  # entidades por consulta na criação em massa


class PedidoInvalido(ValueError):
    """Pedido mal formado (vira 422)."""


class EstadoInvalido(ValueError):
    """Resposta a um pedido que já não está em aberto (vira 409)."""


class Sinal:
    """Acorda quem espera por pedido novo (espera longa do worker, sem consultar em laço)."""

    def __init__(self) -> None:
        self._evento = asyncio.Event()

    def atual(self) -> asyncio.Event:
        return self._evento

    def avisar(self) -> None:
        evento, self._evento = self._evento, asyncio.Event()
        evento.set()


# --- Roteamento -----------------------------------------------------------------------------


def tribunal_de(entidade: str) -> tuple[str, int, str]:
    """``NNNNNNN-DD.AAAA.J.TR.OOOO`` -> ("J.TR", ano, origem). Outra entidade: ("", 0, "")."""
    ano, tribunal, origem = numero.partes(entidade)
    return tribunal, ano, origem


def do_catalogo(bib: Biblioteca, entidade: str) -> list[str]:
    tribunal, ano, origem = tribunal_de(entidade)
    rotas = bib.tribunais.get(tribunal, [])
    return list(dict.fromkeys(r.sistema for r in rotas if r.serve(ano, origem)))


async def sem_pedido(
    conn: AsyncConnection, filtro: Any, pecas: list[str], limite: int = 5000
) -> tuple[list[str], int]:
    """Os processos do filtro que ainda não têm estas peças pedidas, e quantos passam do limite.
    Repetir a chamada segue de onde parou."""
    p = pedidos.c
    ja = select(p.entidade).where(p.estado.in_(EM_ABERTO), p.peca.in_(pecas))
    alvo = filtro.aplicar(select(entidades.c.entidade)).where(
        entidades.c.entidade.not_in(ja), indexado(ANO).is_not(None)
    )
    total = await conn.scalar(select(func.count()).select_from(alvo.subquery())) or 0
    nomes = await conn.scalars(alvo.order_by(entidades.c.entidade).limit(limite))
    achados = list(nomes)
    return achados, total - len(achados)


async def _enderecos_de(conn: AsyncConnection, nomes: Iterable[str]) -> dict[str, list[str]]:
    saida: dict[str, list[str]] = {}
    lista = list(nomes)
    for i in range(0, len(lista), LOTE_CONSULTA):
        linhas = await conn.execute(
            select(enderecos.c.entidade, enderecos.c.sistema)
            .where(enderecos.c.entidade.in_(lista[i : i + LOTE_CONSULTA]))
            .order_by(enderecos.c.sistema)
        )
        for e, s in linhas.all():
            if s not in saida.setdefault(e, []):
                saida[e].append(s)
    return saida


async def _onde_tramitam(conn: AsyncConnection, nomes: Iterable[str]) -> dict[str, Any]:
    saida: dict[str, Any] = {}
    lista = list(nomes)
    onde = func.json_extract(entidades.c.resumo, "$.tramitacao")
    for i in range(0, len(lista), LOTE_CONSULTA):
        linhas = await conn.execute(
            select(entidades.c.entidade, onde).where(
                entidades.c.entidade.in_(lista[i : i + LOTE_CONSULTA])
            )
        )
        saida.update({e: json.loads(t) for e, t in linhas.all() if t})
    return saida


@dataclass
class Rota:
    rota: str
    candidatos: list[str]
    sistema: str | None
    estado: str = ABERTO


def rotear(
    bib: Biblioteca,
    entidade: str,
    explicito: str | None,
    conhecidos: list[str],
    descartados: list[str],
    onde: dict[str, Any] | None = None,
    peca: str = "",
) -> Rota:
    """Para onde o pedido vai agora, pulando os sistemas que já disseram "não está aqui"."""
    tribunal = tribunal_de(entidade)[0]
    catalogo = do_catalogo(bib, entidade)
    if explicito:
        opcoes = [("pedido", [explicito])]
    else:
        # Onde ele tramita hoje; depois, endereço conhecido, na ordem do catálogo, se ele os cita.
        ordem = {s: i for i, s in enumerate(catalogo)}
        conhecidos = [
            s for s in conhecidos if s in ordem or not tramitacao.do_catalogo(s, catalogo)
        ]
        hoje = tramitacao.ordem(onde, peca, entidade)
        todos = sorted(
            {*conhecidos, *catalogo},
            key=lambda s: (hoje(s), s not in conhecidos, ordem.get(s, len(ordem)), s),
        )
        livre = next((s for s in todos if s not in descartados), None)
        rota = "endereco" if livre in conhecidos else "catalogo"
        opcoes = [(rota, [s for s in todos if (s in conhecidos) == (livre in conhecidos)])]
    for rota, candidatos in opcoes:
        restantes = [c for c in candidatos if c not in descartados]
        if restantes:
            return Rota(rota, candidatos, restantes[0])
    if explicito or (tribunal and tribunal in bib.tribunais):
        # Todos os sistemas possíveis já disseram que o processo não está lá.
        return Rota("pedido" if explicito else "catalogo", [], None, NAO_LOCALIZADO)
    return Rota("aberta", [], None)


# --- Atendimento: a captura que chega fecha o pedido ---------------------------------------


def _itens(dados: Any, schema: Schema | None) -> list[dict[str, Any]]:
    if schema is not None and schema.colecao is not None and isinstance(dados, dict):
        itens = dados.get(schema.colecao.campo)
        return [i for i in itens if isinstance(i, dict)] if isinstance(itens, list) else []
    return [dados] if isinstance(dados, dict) else []


def solto(valor: Any) -> str:
    """Sem acento, caixa nem espaço sobrando: "PETIÇÃO INICIAL" é "Petição inicial"."""
    sem = unicodedata.normalize("NFKD", str(valor)).encode("ascii", "ignore").decode()
    return " ".join(sem.casefold().split())


INICIAL = "Petição inicial"


def peca_do_arquivo(arquivo: dict[str, Any]) -> str:
    if arquivo.get("escopo") == "integral":
        return "copia_integral"
    if solto(arquivo.get("nome")) == solto(INICIAL):
        return "peticao_inicial"
    return "documento" if arquivo.get("escopo") == "documento" else "dados"


def casa(
    peca: Peca, alvo: str, tipo: str, dados: Any, schema: Schema | None, fonte: str = ""
) -> bool:
    """A captura (um fragmento ``tipo``/``dados`` da ``fonte``) traz a peça pedida?"""
    if tipo not in peca.tipos or fonte in peca.exceto_fontes or fonte == FONTE_USUARIO:
        return False
    exigido = peca.exigido(tipo)
    if not exigido and not peca.alvo:
        return True
    for item in _itens(dados, schema):
        if any(solto(item.get(c)) != solto(v) for c, v in exigido):
            continue
        if peca.alvo and str(item.get(peca.alvo) or "") != alvo:
            continue
        return True
    return False


async def atender(
    conn: AsyncConnection,
    bib: Biblioteca,
    entidade: str,
    recebido_em: float,
    origem: str,
    fragmentos: list[tuple[str, Any, str]],
    agora: float,
) -> int:
    """Fecha os pedidos em aberto da entidade que a captura atende. Pedido criado depois da
    captura não conta: quem pediu quer algo mais novo do que já havia. ``fragmentos``: tipo,
    dados e fonte."""
    tipos = {t for t, _, _ in fragmentos}
    pecas = [n for n, p in bib.pecas.items() if tipos & set(p.tipos)]
    if not pecas:
        return 0
    abertos = (
        await conn.execute(
            select(pedidos.c.id, pedidos.c.peca, pedidos.c.alvo).where(
                pedidos.c.entidade == entidade,
                pedidos.c.estado.in_(EM_ABERTO),
                pedidos.c.peca.in_(pecas),
                pedidos.c.criado_em <= recebido_em,
            )
        )
    ).all()
    ids = [
        p.id
        for p in abertos
        if any(
            casa(bib.pecas[p.peca], p.alvo, t, d, bib.schemas.get(t), fonte)
            for t, d, fonte in fragmentos
        )
    ]
    if ids:
        await avisar_solicitantes(conn, ids, ATENDIDO)
        # Entregou: a fonte está no ar e o login vale.
        fontes = await conn.scalars(
            select(func.coalesce(pedidos.c.reservado_sistema, pedidos.c.sistema)).where(
                pedidos.c.id.in_(ids)
            )
        )
        no_ar = {s for s in fontes if s}
        await pausas.retomar(conn, sorted(no_ar))
        await atendimento.marcar(conn, sorted(no_ar), "entrega", agora=agora)
        await conn.execute(
            update(pedidos)
            .where(pedidos.c.id.in_(ids))
            .values(
                estado=ATENDIDO,
                atendido_em=agora,
                atendido_por=origem[:300],
                reservado_ate=None,
                atualizado_em=agora,
            )
        )
    return len(ids)


async def avisar_solicitantes(conn: AsyncConnection, ids: Iterable[int], estado: str) -> None:
    """O pedido acabou: cada cliente que o solicitou ganha um evento só dele (D-108). Diz o que
    aconteceu com a captura, não que o processo está na carteira."""
    s = solicitacoes.c
    lista = list(ids)
    if estado not in DESFECHOS:
        return
    for i in range(0, len(lista), LOTE_CONSULTA):  # o SQLite limita as variáveis por consulta
        linhas = await conn.execute(
            select(s.id, s.cliente, s.numero, s.peca)
            .where(s.pedido_id.in_(lista[i : i + LOTE_CONSULTA]))
            .order_by(s.id)
        )
        await eventos.gravar(
            conn,
            [
                {
                    "tipo": "pedido_concluido",
                    "entidade": r.numero,
                    "cliente": r.cliente,
                    "detalhes": {
                        "solicitacao": r.id,
                        "peca": r.peca,
                        "resultado": DESFECHOS[estado],
                    },
                }
                for r in linhas
            ],
        )


def nada_publicado(fonte: str) -> list[tuple[str, Any, str]]:
    """O diário respondeu que não há publicação: o pedido foi atendido, e não fica na fila para
    sempre (D-360)."""
    return [("publicacao", {}, fonte)] if fonte == "djen" else []


async def atender_repetido(conn: AsyncConnection, bib: Biblioteca, bruto: Any, agora: float) -> int:
    """Captura idêntica à anterior (``repetido``): não passa de novo pela esteira, mas confirma
    o que já está publicado daquela fonte. Ainda não processada: a esteira atende depois."""
    # Tudo o que esta chave já publicou (um envelope publica fragmentos com outra fonte).
    ultimas = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .where(
            limpos.c.entidade == bruto.entidade,
            limpos.c.bruto_id.in_(select(brutos.c.id).where(brutos.c.chave == bruto.chave)),
        )
        .group_by(limpos.c.chave)
        .subquery()
    )
    linhas = await conn.execute(
        select(limpos.c.tipo, limpos.c.dados, limpos.c.fonte).join(
            ultimas, and_(ultimas.c.chave == limpos.c.chave, ultimas.c.versao == limpos.c.versao)
        )
    )
    fragmentos = [(r.tipo, r.dados, r.fonte) for r in linhas.all()]
    if not fragmentos and bruto.estado == estados.SEM_MUDANCA:
        fragmentos = nada_publicado(bruto.fonte)
    if not fragmentos:
        return 0
    return await atender(conn, bib, bruto.entidade, agora, bruto.chave, fragmentos, agora)


async def reavaliar_rotas(conn: AsyncConnection, bib: Biblioteca, entidade: str) -> int:
    """O processo ganhou endereço (D-31) ou mudou de sistema ou de instância (D-274): pedido ainda
    não reservado vai direto para lá."""
    c = pedidos.c
    linhas = (
        await conn.execute(
            select(c.id, c.peca, c.descartados, c.sistema, c.rota).where(
                c.entidade == entidade, c.estado == ABERTO, c.rota != "pedido"
            )
        )
    ).all()
    if not linhas:
        return 0
    conhecidos = (await _enderecos_de(conn, [entidade])).get(entidade, [])
    onde = (await _onde_tramitam(conn, [entidade])).get(entidade)
    n = 0
    for p in linhas:
        r = rotear(bib, entidade, None, conhecidos, list(p.descartados or []), onde, p.peca)
        if r.sistema and (r.sistema, r.rota) != (p.sistema, p.rota):
            await conn.execute(
                update(pedidos)
                .where(pedidos.c.id == p.id)
                .values(
                    rota=r.rota,
                    candidatos=r.candidatos,
                    sistema=r.sistema,
                    atualizado_em=time.time(),
                )
            )
            n += 1
    return n


# --- Criação -------------------------------------------------------------------------------


@dataclass
class Novo:
    entidade: str
    peca: str
    alvo: str = ""
    sistema: str | None = None
    prioridade: int = 0


def validar_novo(bib: Biblioteca, n: Novo) -> Novo:
    peca = bib.pecas.get(n.peca)
    if peca is None:
        raise PedidoInvalido(
            f"peça desconhecida: {n.peca!r} (use {', '.join(sorted(bib.pecas)) or 'nenhuma'})"
        )
    alvo = (n.alvo or "").strip()
    if peca.alvo and not alvo:
        raise PedidoInvalido(f"a peça {n.peca} precisa de alvo ({peca.alvo})")
    if not peca.alvo and alvo:
        raise PedidoInvalido(f"a peça {n.peca} não aceita alvo")
    sistema = (n.sistema or "").strip().lower() or None
    if sistema and not NOME_SISTEMA.match(sistema):
        raise PedidoInvalido(f"sistema inválido: {sistema!r} (use [a-z0-9._-])")
    return Novo(n.entidade, n.peca, alvo[:160], sistema, n.prioridade)


async def _recentes(
    conn: AsyncConnection,
    bib: Biblioteca,
    novos: list[Novo],
    limite: float,
) -> set[tuple[str, str, str]]:
    """(entidade, peça, alvo) que a base já tem desde ``limite``: atendido por pedido ou
    capturado (e publicado no tipo, com o item pedido)."""
    saida: set[tuple[str, str, str]] = set()
    nomes = sorted({n.entidade for n in novos})
    pecas_usadas = {n.peca for n in novos}
    tipos = sorted({t for p in pecas_usadas for t in bib.pecas[p].tipos})
    precisa_dados = any(
        bib.pecas[p].item or bib.pecas[p].alvo or bib.pecas[p].por_tipo for p in pecas_usadas
    )
    publicados: dict[str, list[tuple[str, Any, str]]] = {}
    for i in range(0, len(nomes), LOTE_CONSULTA):
        bloco = nomes[i : i + LOTE_CONSULTA]
        atendidos = await conn.execute(
            select(pedidos.c.entidade, pedidos.c.peca, pedidos.c.alvo).where(
                pedidos.c.entidade.in_(bloco),
                pedidos.c.estado == ATENDIDO,
                pedidos.c.atendido_em >= limite,
            )
        )
        saida.update((e, p, a) for e, p, a in atendidos.all())
        colunas = [limpos.c.entidade, limpos.c.tipo, limpos.c.fonte]
        if precisa_dados:
            colunas.append(limpos.c.dados)
        # Vale quando o tribunal foi visto, e não quando foi publicado (D-115): captura que
        # chegou igual confirma a que existe; reanálise e acervo antigo não deixam nada em dia.
        origem, vista = brutos.alias("origem"), brutos.alias("vista")
        confirmada = (
            select(vista.c.id)
            .where(
                vista.c.chave == origem.c.chave,
                vista.c.historico == 0,
                vista.c.estado.in_(estados.TRATADOS),
                vista.c.visto_em >= limite,
            )
            .exists()
        )
        linhas = await conn.execute(
            select(*colunas)
            .join(origem, origem.c.id == limpos.c.bruto_id)
            .where(
                limpos.c.entidade.in_(bloco),
                limpos.c.tipo.in_(tipos),
                confirmada,
            )
        )
        for r in linhas.all():
            publicados.setdefault(r.entidade, []).append(
                (r.tipo, r.dados if precisa_dados else None, r.fonte)
            )
    for n in novos:
        peca = bib.pecas[n.peca]
        for tipo, dados, fonte in publicados.get(n.entidade, []):
            if casa(peca, n.alvo, tipo, dados, bib.schemas.get(tipo), fonte):
                saida.add((n.entidade, n.peca, n.alvo))
                break
    return saida


async def vencidos(
    conn: AsyncConnection, bib: Biblioteca, novos: list[Novo], desde: float
) -> list[Novo]:
    """Os que a base não tem desde então: o que ainda vale a pena pedir."""
    tem = await _recentes(conn, bib, novos, desde)
    return [n for n in novos if (n.entidade, n.peca, n.alvo) not in tem]


async def criar(
    conn: AsyncConnection,
    bib: Biblioteca,
    itens: list[Novo],
    solicitante: str,
    lote: str | None = None,
    validade_seconds: float | None = None,
    se_mais_velho_que_seconds: float | None = None,
) -> dict[str, Any]:
    """Cria pedidos em massa. Pedido igual em aberto não duplica (a prioridade maior vale);
    com ``se_mais_velho_que`` não pede o que a base já tem, recente."""
    from . import guardados  # ele importa os estados daqui

    agora = time.time()
    novos = [validar_novo(bib, n) for n in itens]
    fora = await retirados_de(conn, (n.entidade for n in novos))
    if fora and all(n.entidade in fora for n in novos):
        raise Conflito(next(iter(fora.values())))
    novos = [n for n in novos if n.entidade not in fora]
    # O mesmo (entidade, peça, alvo) duas vezes no lote: fica um, com a maior prioridade.
    unicos: dict[tuple[str, str, str], Novo] = {}
    for n in novos:
        k = (n.entidade, n.peca, n.alvo)
        if k not in unicos or n.prioridade > unicos[k].prioridade:
            unicos[k] = n
    nomes = sorted({k[0] for k in unicos})
    await guardados.chegou(conn, nomes)  # o que está na base auxiliar também conta como "já tem"
    recentes = (
        await _recentes(conn, bib, list(unicos.values()), agora - se_mais_velho_que_seconds)
        if se_mais_velho_que_seconds is not None and unicos
        else set()
    )
    abertos: dict[tuple[str, str, str], Any] = {}
    for i in range(0, len(nomes), LOTE_CONSULTA):
        linhas = await conn.execute(
            select(
                pedidos.c.id,
                pedidos.c.entidade,
                pedidos.c.peca,
                pedidos.c.alvo,
                pedidos.c.prioridade,
            ).where(
                pedidos.c.entidade.in_(nomes[i : i + LOTE_CONSULTA]),
                pedidos.c.estado.in_(EM_ABERTO),
            )
        )
        abertos.update({(r.entidade, r.peca, r.alvo): r for r in linhas.all()})
    conhecidos = await _enderecos_de(conn, nomes)
    onde = await _onde_tramitam(conn, nomes)
    linhas_novas: list[dict[str, Any]] = []
    ja_abertos = 0
    rotas: dict[str, int] = {}
    for k, n in unicos.items():
        if k in recentes:
            continue
        if (aberto := abertos.get(k)) is not None:
            ja_abertos += 1
            if n.prioridade > aberto.prioridade:
                await conn.execute(
                    update(pedidos)
                    .where(pedidos.c.id == aberto.id)
                    .values(prioridade=n.prioridade, atualizado_em=agora)
                )
            continue
        vistos = conhecidos.get(n.entidade, [])
        r = rotear(bib, n.entidade, n.sistema, vistos, [], onde.get(n.entidade), n.peca)
        rotas[r.rota] = rotas.get(r.rota, 0) + 1
        linhas_novas.append(
            {
                "entidade": n.entidade,
                "peca": n.peca,
                "alvo": n.alvo,
                "tribunal": tribunal_de(n.entidade)[0],
                "sistema": r.sistema,
                "candidatos": r.candidatos,
                "descartados": [],
                "rota": r.rota,
                "estado": r.estado,
                "prioridade": n.prioridade,
                "lote": lote,
                "solicitante": solicitante,
                "criado_em": agora,
                "validade_ate": agora + validade_seconds if validade_seconds else None,
                "tentativas": 0,
                "atualizado_em": agora,
            }
        )
    ids: list[int] = []
    for i in range(0, len(linhas_novas), LOTE_CONSULTA):
        bloco = linhas_novas[i : i + LOTE_CONSULTA]
        res = await conn.execute(insert(pedidos).returning(pedidos.c.id), bloco)
        ids.extend(int(x) for x in res.scalars())
    return {
        "criados": len(linhas_novas),
        "ja_abertos": ja_abertos,
        "recentes": len(recentes),
        "repetidos_no_lote": len(novos) - len(unicos),
        "rotas": dict(sorted(rotas.items())),
        "ids": ids[:5000],
        **({"retirados": sorted(fora)[:100]} if fora else {}),
    }


# --- Varredura, reserva e resposta ---------------------------------------------------------


async def varrer(conn: AsyncConnection, agora: float) -> None:
    """Reserva vencida volta para a fila (conta como tentativa); tentativas esgotadas viram
    ``falhou``; validade vencida vira ``expirado``. Barato: usa o índice da fila."""
    await conn.execute(
        update(pedidos)
        .where(pedidos.c.estado == RESERVADO, pedidos.c.reservado_ate < agora)
        .values(
            estado=ABERTO,
            tentativas=pedidos.c.tentativas + 1,
            resposta="expirou",
            reservado_ate=None,
            atualizado_em=agora,
        )
    )
    falhos = await conn.scalars(
        update(pedidos)
        .where(pedidos.c.estado == ABERTO, pedidos.c.tentativas >= TENTATIVAS)
        .values(estado=FALHOU, atualizado_em=agora)
        .returning(pedidos.c.id)
    )
    await avisar_solicitantes(conn, falhos.all(), FALHOU)
    vencidos = await conn.scalars(
        update(pedidos)
        .where(
            pedidos.c.estado == ABERTO,
            pedidos.c.validade_ate.is_not(None),
            pedidos.c.validade_ate < agora,
        )
        .values(estado=EXPIRADO, atualizado_em=agora)
        .returning(pedidos.c.id)
    )
    await avisar_solicitantes(conn, vencidos.all(), EXPIRADO)


def tribunais_do_sistema(bib: Biblioteca, sistema: str) -> set[str]:
    return {t for t, rotas in bib.tribunais.items() if any(r.sistema == sistema for r in rotas)}


async def _contexto(
    conn: AsyncConnection, linhas: list[Any], sistema: str
) -> dict[str, dict[str, Any]]:
    """O que a base já sabe para o robô ir direto: endereço no sistema e o documento-alvo."""
    nomes = sorted({p.entidade for p in linhas})
    consolidados = {
        e: c
        for e, c in (
            await conn.execute(
                select(entidades.c.entidade, entidades.c.consolidado).where(
                    entidades.c.entidade.in_(nomes)
                )
            )
        ).all()
    }
    saida: dict[str, dict[str, Any]] = {}
    for e in nomes:
        listas = (consolidados.get(e) or {}).get("listas", {})
        acessos = [
            {k: a.get(k) for k in ("sistema", "grau", "id_interno", "url") if a.get(k)}
            for a in listas.get("acessos", [])
            if a.get("sistema") == sistema
        ]
        saida[e] = {"acessos": acessos, "documentos": listas.get("documentos", [])}
    return saida


def _documento(documentos: list[dict[str, Any]], alvo: str) -> dict[str, Any] | None:
    for d in documentos:
        ids = {str(d.get("id") or ""), *(str(v) for v in (d.get("ids") or {}).values())}
        if alvo in ids:
            return {
                k: d.get(k)
                for k in ("id", "nome", "tipo", "data_juntada", "ids", "links")
                if d.get(k)
            }
    return None


async def reservar(
    conn: AsyncConnection,
    bib: Biblioteca,
    sistema: str,
    worker: str,
    n: int,
    pecas: list[str] | None = None,
    tribunais: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Entrega até ``n`` pedidos para o worker logado em ``sistema``: os roteados para ele e os
    "abertos" dos tribunais que ele atende (do catálogo ou declarados), que ele ainda não
    descartou. Prioridade maior primeiro; depois os mais antigos. Fonte pausada não entrega nada
    (D-177)."""
    agora = time.time()
    await varrer(conn, agora)
    tw = tribunais_do_sistema(bib, sistema) | set(tribunais or [])
    await atendimento.marcar(conn, [sistema], worker, tw, agora)
    if any(p["sistema"] == sistema for p in await pausas.atuais(conn, agora)):
        return []
    destino = pedidos.c.sistema == sistema
    if tw:
        nao_descartou = text(
            "NOT EXISTS (SELECT 1 FROM json_each(pedidos.descartados) WHERE json_each.value = :s)"
        ).bindparams(s=sistema)
        destino = or_(
            destino,
            and_(pedidos.c.sistema.is_(None), pedidos.c.tribunal.in_(sorted(tw)), nao_descartou),
        )
    q = select(pedidos).where(pedidos.c.estado == ABERTO, destino)
    if pecas:
        q = q.where(pedidos.c.peca.in_(pecas))
    linhas = (
        await conn.execute(
            q.order_by(pedidos.c.prioridade.desc(), pedidos.c.criado_em, pedidos.c.id).limit(n)
        )
    ).all()
    if not linhas:
        return []
    ate = agora + RESERVA_SEGUNDOS
    await conn.execute(
        update(pedidos)
        .where(pedidos.c.id.in_([p.id for p in linhas]))
        .values(
            estado=RESERVADO,
            reservado_por=worker[:80],
            reservado_sistema=sistema,
            reservado_ate=ate,
            atualizado_em=agora,
        )
    )
    contexto = await _contexto(conn, list(linhas), sistema)
    disponiveis = await coletores.que_atendem(conn)
    saida = []
    for p in linhas:
        ctx = contexto.get(p.entidade, {})
        item: dict[str, Any] = {
            "id": p.id,
            "entidade": p.entidade,
            "peca": p.peca,
            "alvo": p.alvo or None,
            "prioridade": p.prioridade,
            "rota": p.rota,
            "tentativas": p.tentativas,
            "reservado_ate": ate,
            "acessos": ctx.get("acessos", []),
        }
        if p.alvo:
            item["documento"] = _documento(ctx.get("documentos", []), p.alvo)
        if c := coletores.escolher(disponiveis, p.peca, {sistema}, bib.complementares):
            item["coletor"] = {
                "nome": c["nome"],
                "versao": c["versao"],
                "comando": next(
                    iter(coletores.comandos(c, [(p.entidade, p.peca, p.alvo or None)])), None
                ),
            }
        saida.append(item)
    return saida


async def _iniciais(conn: AsyncConnection, numeros: list[str]) -> dict[str, str]:
    """O id do documento que é a petição inicial, dos processos em que a ficha já sabe."""
    dito = func.json_extract(entidades.c.resumo, "$.inicial.escolhido.id")
    achadas = await conn.execute(
        select(entidades.c.entidade, dito).where(
            entidades.c.entidade.in_(set(numeros)), dito.is_not(None)
        )
    )
    return {numero: str(codigo) for numero, codigo in achadas}


async def a_capturar(
    conn: AsyncConnection,
    bib: Biblioteca,
    *,
    sistema: str | None = None,
    peca: str | None = None,
    limite: int = 100,
    atende: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Os pedidos em aberto, já juntos pelo coletor que os traz e com o comando pronto (D-131).
    Só lê: quem rodar entrega pela API e o pedido fecha sozinho. ``atende``: só dos sistemas que
    passam por ela (o acesso de um agente)."""
    q = select(pedidos).where(pedidos.c.estado == ABERTO)
    if atende:
        q = q.where(pedidos.c.sistema.in_(await sistemas_na_fila(conn, atende)))
    if sistema:
        q = q.where(pedidos.c.sistema == sistema)
    if peca:
        q = q.where(pedidos.c.peca == peca)
    total = await conn.scalar(select(func.count()).select_from(q.subquery()))
    linhas = (
        await conn.execute(
            q.order_by(pedidos.c.prioridade.desc(), pedidos.c.criado_em, pedidos.c.id).limit(limite)
        )
    ).all()
    disponiveis = await coletores.que_atendem(conn)
    de_cada = await cotas.situacao(conn)
    grupos: dict[str, dict[str, Any]] = {}
    alvos: dict[str, list[tuple[str, str, str | None]]] = {}
    sem: dict[tuple[str, str], dict[str, Any]] = {}
    for p in linhas:
        sistemas = (
            {p.sistema} if p.sistema else {r.sistema for r in bib.tribunais.get(p.tribunal, [])}
        )
        item = {
            "id": p.id,
            "numero": p.entidade,
            "peca": p.peca,
            "alvo": p.alvo or None,
            "prioridade": p.prioridade,
            "tentativas": p.tentativas,
        }
        c = coletores.escolher(disponiveis, p.peca, sistemas, bib.complementares)
        if c is None:
            chave = (p.sistema or "sem sistema", p.peca)
            grupo = sem.setdefault(
                chave, {"sistema": p.sistema, "peca": p.peca, "total": 0, "exemplos": []}
            )
            grupo["total"] += 1
            grupo["exemplos"] = [*grupo["exemplos"], item][:5]
            continue
        g = grupos.setdefault(
            c["nome"],
            {
                "coletor": coletores.para_rodar(c) | de_cada.get(c["nome"], {}),
                "pedidos": [],
                "comandos": [],
            },
        )
        g["pedidos"].append(item)
        alvos.setdefault(c["nome"], []).append((p.entidade, p.peca, p.alvo or None))
    por_nome = {c["nome"]: c for c in disponiveis}
    iniciais = await _iniciais(
        conn,
        [
            numero
            for nome, ditos in alvos.items()
            if "{documento}" in por_nome[nome]["comando"]
            for numero, da_peca, _ in ditos
            if da_peca == "peticao_inicial"
        ],
    )
    for nome, g in grupos.items():
        g["comandos"] = coletores.comandos(por_nome[nome], alvos[nome], iniciais)
    return {
        "total": total or 0,
        "lidos": len(linhas),
        "grupos": sorted(grupos.values(), key=lambda g: -len(g["pedidos"])),
        "sem_coletor": sorted(sem.values(), key=lambda g: -g["total"]),
        "pausas": [p for p in await pausas.atuais(conn) if not atende or atende(p["sistema"])],
    }


async def sistemas_na_fila(conn: AsyncConnection, atende: Callable[[str], bool]) -> list[str]:
    q = select(pedidos.c.sistema).where(pedidos.c.estado == ABERTO, pedidos.c.sistema.is_not(None))
    return [s for s in await conn.scalars(q.distinct()) if atende(s)]


async def responder(
    conn: AsyncConnection,
    bib: Biblioteca,
    pedido_id: int,
    resultado: str,
    sistema: str | None,
    motivo: str | None,
    quem: str = "robo",
    so_de: str | None = None,
) -> dict[str, Any]:
    """O robô não conseguiu atender: diz por quê. (Atendeu? Basta enviar a captura.) O motivo decide
    o que acontece depois (D-177). ``so_de``: recusa o que outro reservou."""
    if resultado not in RESPOSTAS:
        raise PedidoInvalido(f"resultado deve ser um de: {', '.join(RESPOSTAS)}")
    p = (await conn.execute(select(pedidos).where(pedidos.c.id == pedido_id))).first()
    if p is None:
        raise LookupError("pedido não encontrado")
    if p.estado not in EM_ABERTO:
        raise EstadoInvalido(f"o pedido já está {p.estado}")
    if so_de is not None and (p.estado != RESERVADO or p.reservado_por != so_de):
        raise EstadoInvalido("este pedido não está mais com você: a reserva venceu")
    agora = time.time()
    sistema = (sistema or p.reservado_sistema or p.sistema or "").strip().lower() or None
    valores: dict[str, Any] = {
        "resposta": resultado,
        "motivo": (motivo or "")[:2000] or None,
        "reservado_ate": None,
        "atualizado_em": agora,
    }
    pausa = None
    if resultado == "nao_encontrado":
        if not sistema:
            raise PedidoInvalido("diga em que sistema o processo não foi encontrado")
        descartados = [*(p.descartados or []), sistema]
        descartados = list(dict.fromkeys(descartados))
        explicito = p.sistema if p.rota == "pedido" else None
        conhecidos = (
            [] if explicito else (await _enderecos_de(conn, [p.entidade])).get(p.entidade, [])
        )
        onde = (await _onde_tramitam(conn, [p.entidade])).get(p.entidade)
        r = rotear(bib, p.entidade, explicito, conhecidos, descartados, onde, p.peca)
        valores.update(
            descartados=descartados,
            rota=r.rota,
            candidatos=r.candidatos,
            sistema=r.sistema,
            estado=r.estado,
        )
    elif resultado in pausas.MOTIVOS:
        if not sistema:
            raise PedidoInvalido("diga em que sistema isto aconteceu")
        pausa = await pausas.pausar(conn, sistema, resultado, motivo, quem, agora)
        valores.update(estado=ABERTO, reservado_por=None)  # respondeu: não conta contra ele
    elif resultado == "devolvido":
        valores.update(estado=ABERTO, reservado_por=None)
    elif resultado == "erro":
        tentativas = p.tentativas + 1
        valores.update(tentativas=tentativas, estado=FALHOU if tentativas >= TENTATIVAS else ABERTO)
    else:
        valores["estado"] = SEM_ACESSO if resultado == "sem_acesso" else INEXISTENTE
    await conn.execute(update(pedidos).where(pedidos.c.id == pedido_id).values(**valores))
    await avisar_solicitantes(conn, [pedido_id], valores["estado"])
    return {
        "id": pedido_id,
        "estado": valores["estado"],
        "sistema": valores.get("sistema"),
        **({"pausa": pausa} if pausa else {}),
    }


async def cancelar(
    conn: AsyncConnection, ids: list[int] | None = None, lote: str | None = None
) -> int:
    if not ids and not lote:
        raise PedidoInvalido("informe ids ou lote")
    q = update(pedidos).where(pedidos.c.estado.in_(EM_ABERTO))
    q = q.where(pedidos.c.id.in_(ids)) if ids else q.where(pedidos.c.lote == lote)
    res = await conn.scalars(
        q.values(estado=CANCELADO, reservado_ate=None, atualizado_em=time.time()).returning(
            pedidos.c.id
        )
    )
    cancelados = res.all()
    await avisar_solicitantes(conn, cancelados, CANCELADO)
    return len(cancelados)


# --- Consulta -----------------------------------------------------------------------------


def _publico(p: Any) -> dict[str, Any]:
    d = dict(p._mapping)
    d["alvo"] = d["alvo"] or None
    return d


async def listar(
    conn: AsyncConnection,
    estado: str | None = None,
    sistema: str | None = None,
    entidade: str | None = None,
    peca: str | None = None,
    lote: str | None = None,
    depois_de: int = 0,
    limite: int = 100,
) -> dict[str, Any]:
    q = select(pedidos).where(pedidos.c.id > depois_de)
    if estado:
        q = q.where(pedidos.c.estado.in_(estado.split(",")))
    if sistema:
        q = q.where(pedidos.c.sistema.is_(None) if sistema == "-" else pedidos.c.sistema == sistema)
    if entidade:
        q = q.where(pedidos.c.entidade == entidade)
    if peca:
        q = q.where(pedidos.c.peca == peca)
    if lote:
        q = q.where(pedidos.c.lote == lote)
    linhas = (await conn.execute(q.order_by(pedidos.c.id).limit(limite + 1))).all()
    itens = [_publico(p) for p in linhas[:limite]]
    return {
        "pedidos": itens,
        "proximo": itens[-1]["id"] if len(linhas) > limite else None,
    }


def _percentil(valores: list[float], p: float) -> float | None:
    if not valores:
        return None
    ordenados = sorted(valores)
    return round(ordenados[min(len(ordenados) - 1, int(p * len(ordenados)))], 1)


async def resumo(conn: AsyncConnection, janela_seconds: float = 7 * 86_400) -> dict[str, Any]:
    """Saúde da fila: por estado, filas por sistema (idade do mais antigo) e tempo de
    atendimento na janela (mediana e p95), por rota e por peça."""
    agora = time.time()
    por_estado = {
        e: n
        for e, n in (
            await conn.execute(select(pedidos.c.estado, func.count()).group_by(pedidos.c.estado))
        ).all()
    }
    filas = []
    linhas = await conn.execute(
        select(
            pedidos.c.sistema,
            pedidos.c.tribunal,
            pedidos.c.estado,
            func.count().label("n"),
            func.min(pedidos.c.criado_em).label("mais_antigo"),
        )
        .where(pedidos.c.estado.in_(EM_ABERTO))
        .group_by(pedidos.c.sistema, pedidos.c.tribunal, pedidos.c.estado)
    )
    agrupado: dict[tuple[str, str], dict[str, Any]] = {}
    for r in linhas.all():
        k = (r.sistema or "(aberta)", r.tribunal if r.sistema is None else "")
        f = agrupado.setdefault(
            k,
            {"sistema": k[0], "tribunal": k[1] or None, ABERTO: 0, RESERVADO: 0, "_min": agora},
        )
        f[r.estado] += r.n
        f["_min"] = min(f["_min"], r.mais_antigo)
    for f in agrupado.values():
        f["mais_antigo_seconds"] = round(agora - f.pop("_min"), 1)
        filas.append(f)
    filas.sort(key=lambda f: (-f[ABERTO], f["sistema"]))
    atendidos = (
        await conn.execute(
            select(
                pedidos.c.rota, pedidos.c.peca, pedidos.c.criado_em, pedidos.c.atendido_em
            ).where(pedidos.c.estado == ATENDIDO, pedidos.c.atendido_em >= agora - janela_seconds)
        )
    ).all()
    tempos = [a.atendido_em - a.criado_em for a in atendidos]
    por_peca: dict[str, list[float]] = {}
    por_rota: dict[str, int] = {}
    for a in atendidos:
        por_peca.setdefault(a.peca, []).append(a.atendido_em - a.criado_em)
        por_rota[a.rota] = por_rota.get(a.rota, 0) + 1
    fechados = (
        await conn.execute(
            select(pedidos.c.estado, func.count())
            .where(
                pedidos.c.estado.not_in(EM_ABERTO),
                pedidos.c.atualizado_em >= agora - janela_seconds,
            )
            .group_by(pedidos.c.estado)
        )
    ).all()
    total_fechados = sum(n for _, n in fechados)
    return {
        "por_estado": {e: por_estado.get(e, 0) for e in ESTADOS},
        "filas": filas,
        "pausas": await pausas.atuais(conn, agora),
        "janela_dias": round(janela_seconds / 86_400, 1),
        "atendidos": {
            "total": len(atendidos),
            "fechados": total_fechados,
            "taxa": round(len(atendidos) / total_fechados, 3) if total_fechados else None,
            "mediana_seconds": round(statistics.median(tempos), 1) if tempos else None,
            "p95_seconds": _percentil(tempos, 0.95),
            "por_rota": dict(sorted(por_rota.items())),
            "por_peca": {
                p: {"total": len(v), "mediana_seconds": round(statistics.median(v), 1)}
                for p, v in sorted(por_peca.items())
            },
        },
    }
