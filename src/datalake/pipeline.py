"""Classificação: escolhe o script, valida a saída, publica ou manda para pendências."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import CursorResult, and_, func, insert, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from . import arquivo_frio, controles, estados, guardados, higiene, pedidos, plausibilidade
from .biblioteca import LIXO, Biblioteca, Colecao, Schema, ler_caminho
from .chaves import (
    FONTE_USUARIO,
    ChaveInvalida,
    normalizar_entidade,
    parse_chave,
    problema_cnj,
)
from .conhecimento import EXTERNO, atualizar_entidade, em_segredo, etiquetar, retirados_de
from .consolidacao import _unir_lista, identidade
from .db import Database, disco_cheio
from .erros import Conflito as Conflito
from .erros import NaoEncontrado as NaoEncontrado
from .executor import Executor
from .hashing import hash_limpo
from .ingestao import (
    Entrada,
    Preparado,
    de_contribuicao,
    descomprimir,
    gravar,
    preparar,
    visto_de_novo,
)
from .schema import acessos, auditoria, brutos, conteudos, entidades, grupos, limpos

log = logging.getLogger(__name__)
LOTE = 32  # capturas por volta do classificador
INTERVALO_SEGUNDOS = 2.0  # entre uma olhada e outra na fila parada
TROPECOS = 3  # publicações que falham antes de a captura virar pendência


@dataclass
class Fragmento:
    """Um pedaço publicável: o próprio item, ou um fragmento de um envelope (D-18)."""

    tipo: str
    fonte: str | None  # None: a fonte da chave do bruto
    dados: Any
    schema: Schema
    sugerida: str | None = None  # pelo formato; vale se o bruto veio por um transporte (D-50)


E_LIXO = "lixo"  # motivo de quem não vira pendência: a captura é descartada (D-249)
ROTULO_DO_LIXO = {
    "vazia": "página vazia",
    "login": "página de login ou sessão expirada",
    "captcha": "página de captcha",
    "erro_do_site": "página de erro do site",
    "nao_encontrado": "a fonte não encontrou o processo",
}


@dataclass
class Resultado:
    """Saída de uma classificação, já validada (ou com o motivo da pendência)."""

    motivo: str | None  # None: ok
    erro: str | None = None
    dados: Any = None
    script: str | None = None
    script_versao: int | None = None
    script_sha: str | None = None
    fragmentos: list[Fragmento] | None = None
    avisos: list[str] = field(default_factory=list)  # higiene e itens descartados (D-37, D-38)


def novo_id(resultado: CursorResult[Any]) -> int:
    chave = resultado.inserted_primary_key
    if not chave or chave[0] is None:
        raise RuntimeError("o banco não devolveu o id da linha inserida")
    return int(chave[0])


def chave_grupo(fonte: str, tipo: str, formato: str, assinatura: str) -> str:
    return hashlib.sha256(f"{fonte}|{tipo}|{formato}|{assinatura}".encode()).hexdigest()[:32]


def validar(
    schemas: dict[str, Schema],
    tipo: str,
    saida: dict[str, Any],
    entidade: str | None = None,
    *,
    entrada: str | None = None,
    minimo: bool = True,
) -> Resultado:
    """Valida a saída de um script (ou de um agente externo) contra o schema do tipo.
    ``minimo=False``: dado que a pessoa tem, de fonte dela, pode vir incompleto (D-188).

    Envelope (``x-desmembra``): cada fragmento passa pelo schema do seu tipo. Com ``entidade``,
    um número de processo nos dados diferente do da chave é recusado (``entidade_divergente``):
    melhor parar do que misturar dois processos na mesma nota.
    """
    status = saida["status"]
    if status != "ok":
        return Resultado(
            motivo=status,
            erro=saida.get("erro"),
            script=saida.get("script"),
            script_versao=saida.get("versao"),
        )
    base = {"script": saida["script"], "script_versao": saida["versao"], "script_sha": saida["sha"]}
    dados = saida["dados"]
    if saida["sha"] and tipo != LIXO and isinstance(dados, dict) and set(dados) == {"lixo"}:
        rotulo = ROTULO_DO_LIXO.get(str(dados["lixo"]), "página sem processo")
        return Resultado(motivo=E_LIXO, erro=rotulo, **base)
    problema = problema_cnj(entidade) if entidade else None
    if problema:
        return Resultado(motivo="cnj_invalido", erro=problema, **base)
    schema = schemas.get(tipo)
    if schema is None:
        return Resultado(motivo="sem_schema", erro=f"tipo {tipo!r} sem schema", **base)
    # Higiene antes do schema (D-37): o que se valida e publica é o texto já limpo.
    dados, avisos = higiene.limpar(saida["dados"])
    if dados == {"sem_efeito": True} and tipo in ("captura", "publicacao"):
        return Resultado(motivo=None, dados=dados, fragmentos=[], avisos=avisos, **base)
    erros = schema.erros(dados, minimo=minimo)
    if erros:
        return Resultado(motivo="schema_invalido", erro="; ".join(erros), **base)

    fragmentos: list[Fragmento] = []
    if schema.desmembra:
        vistos: set[tuple[str | None, str]] = set()
        for i, f in enumerate(dados["fragmentos"]):
            onde = f"fragmentos[{i}] ({f['tipo']})"
            sub = schemas.get(f["tipo"])
            if sub is None:
                return Resultado(motivo="sem_schema", erro=f"{onde}: tipo sem schema", **base)
            if sub.desmembra:
                return Resultado(
                    motivo="schema_invalido", erro=f"{onde}: envelope dentro de envelope", **base
                )
            if erros := sub.erros(f["dados"]):
                return Resultado(
                    motivo="schema_invalido", erro=f"{onde}: {'; '.join(erros)}", **base
                )
            alvo = (f.get("fonte"), f["tipo"])
            if alvo in vistos:
                return Resultado(
                    motivo="schema_invalido", erro=f"{onde}: fonte e tipo repetidos", **base
                )
            vistos.add(alvo)
            fragmentos.append(
                Fragmento(f["tipo"], f.get("fonte"), f["dados"], sub, f.get("fonte_sugerida"))
            )
    else:
        fragmentos.append(Fragmento(tipo, None, dados, schema))

    # Plausibilidade (D-38): lixo que passa no schema vai para a quarentena.
    implausiveis: list[str] = []
    for f in fragmentos:
        mensagens = f.schema.documento.get("x-ruido-html")
        if mensagens and entrada and len(entrada) <= 4096 and entrada.lstrip().startswith("<"):
            # Não descartar HTML pequeno válido só pelo tamanho.
            visivel = " ".join(re.sub(r"<[^>]*>", " ", entrada).casefold().split())
            if any(msg in visivel for msg in mensagens):
                return Resultado(
                    motivo="implausivel", erro="página curta de erro ou sessão expirada", **base
                )
        if f.schema.documento.get("x-advogados"):
            if "outras_instancias" in f.dados:
                return Resultado(
                    motivo="schema_invalido",
                    erro="outras_instancias é reservado à consolidação",
                    **base,
                )
            for parte in f.dados.get("partes", []):
                for adv in parte.get("advogados", []):
                    uf = adv.get("uf") or adv.get("uf_oab") or adv.get("ufOab")
                    if uf and (adv.get("oab") or "")[:1].isdigit():
                        adv["oab"] = uf + adv["oab"]
        v = plausibilidade.verificar(f.dados, f.schema.plausivel)
        prefixo = f"{f.tipo}: " if schema.desmembra else ""
        implausiveis.extend(prefixo + e for e in v.erros)
        avisos.extend(prefixo + a for a in v.avisos)
    if implausiveis:
        return Resultado(motivo="implausivel", erro="; ".join(implausiveis[:5]), **base)

    if entidade is not None:
        for f in fragmentos:
            campo = f.schema.campos.get("numero")
            numero = ler_caminho(f.dados, campo.caminho) if campo and not campo.lista else None
            if isinstance(numero, str) and numero and normalizar_entidade(numero) != entidade:
                return Resultado(
                    motivo="entidade_divergente",
                    erro=f"{f.tipo}: os dados são do processo {numero}, a chave é de {entidade}",
                    **base,
                )
    return Resultado(motivo=None, dados=dados, fragmentos=fragmentos, avisos=avisos, **base)


def fonte_do_fragmento(f: Fragmento, fonte_envio: str, bib: Biblioteca) -> str:
    """Fonte fixa do fragmento (outro sistema: djen, autos) > fonte do envio > a que o script
    deduz do formato, quando o envio veio só por um transporte, como o n8n (D-50). O anexo de um
    usuário continua sendo dele, seja o que for que a página diga (D-233)."""
    if fonte_envio == FONTE_USUARIO:
        return fonte_envio
    if f.fonte:
        return f.fonte
    if f.sugerida and fonte_envio in bib.transportes:
        return f.sugerida
    return fonte_envio


def _vazio(valor: Any) -> bool:
    return valor is None or valor == "" or valor == [] or valor == {}


def _origem(item: dict[str, Any], c: Colecao) -> tuple[str, str] | None:
    """O id da fonte com a data do item: a mesma publicação lida por duas versões do parser."""
    valor, data = item.get(c.origem or ""), item.get(c.ordem or "")
    return (str(valor), str(data)) if valor and data else None


def _mesclar(anterior: dict[str, Any], novo: dict[str, Any], schema: Schema) -> dict[str, Any]:
    """Coleção (D-19): a lista da versão nova é a união com a anterior, pelo ``id`` do item.

    Com ``unico`` (D-51), um item novo de id desconhecido mas com a mesma identidade de um
    anterior ("Distribuído por sorteio" e "Distribuido por sorteio.", no mesmo segundo) completa
    o anterior em vez de duplicar. A n-ésima ocorrência casa com a n-ésima: o mesmo andamento
    duas vezes no mesmo segundo continua valendo duas."""
    if schema.documento.get("x-acumular"):
        eixo = schema.documento.get("x-instancia")
        outras = dict(anterior.get("outras_instancias", {}))
        if eixo and anterior.get(eixo) and novo.get(eixo) and anterior[eixo] != novo[eixo]:
            outras[anterior[eixo]] = {k: v for k, v in anterior.items() if k != "outras_instancias"}
            anterior = {**anterior, **outras.pop(novo[eixo], {})}
            for k in schema.documento["x-por-instancia"]:
                if anterior.get(eixo) != novo[eixo]:
                    anterior.pop(k, None)
        resultado = dict(anterior)
        if outras:
            resultado["outras_instancias"] = outras
        for campo, valor in novo.items():
            if isinstance(valor, list):
                antes = anterior.get(campo) or []
                # Duas buscas que se alternam todo dia não podem trocar a ordem e virar uma versão
                # por dia (D-114). Nos demais esquemas, a captura nova vem na frente.
                estavel = schema.documento.get("x-ordem-estavel")
                resultado[campo] = (
                    _unir_lista(antes, valor) if estavel else _unir_lista(valor, antes)
                )
            elif (
                not _vazio(valor)
                or campo not in anterior
                # Fala desta captura, não do processo: nulo dito pelo script apaga o de antes.
                or campo in schema.documento.get("x-transitorio", ())
            ):
                resultado[campo] = valor
        return resultado
    assert schema.colecao is not None
    c = schema.colecao

    def chave_item(item: dict[str, Any]) -> Any:
        return (
            (item.get(c.id), item.get("grau"))
            if schema.documento.get("x-minuto")
            else item.get(c.id)
        )

    def ident_item(item: dict[str, Any]) -> str | None:
        ident = identidade(item, c.unico) if c.unico else None
        if ident and schema.documento.get("x-minuto"):
            return f"{ident}|{item.get('grau') or ''}"
        return ident

    itens: dict[Any, Any] = {}
    livres: dict[str, list[Any]] = {}  # identidade -> ids anteriores ainda não casados
    for item in anterior.get(c.campo) or []:
        itens[chave_item(item)] = dict(item)
        ident = ident_item(item)
        if ident is not None:
            livres.setdefault(ident, []).append(chave_item(item))
    # O id que a fonte deu vale quando o texto e o id calculado mudaram com o parser (D-123).
    de_origem: dict[Any, Any] = {o: k for k, item in itens.items() if (o := _origem(item, c))}
    novos = [x for x in novo.get(c.campo) or [] if isinstance(x, dict)]
    # Migração de captura antiga sem grau para o mesmo id com instância explícita.
    if schema.documento.get("x-minuto"):
        for item in novos:
            chave = chave_item(item)
            antiga = (item.get(c.id), None)
            if item.get("grau") and chave not in itens and antiga in itens:
                itens[chave] = itens.pop(antiga)
                anterior_id = ident_item(itens[chave])
                if anterior_id and antiga in livres.get(anterior_id, []):
                    livres[anterior_id].remove(antiga)
    # Primeiro quem chegou com um id já conhecido: esse id não fica livre para outro casar.
    for item in novos:
        ident = ident_item(item)
        if ident is not None and chave_item(item) in livres.get(ident, []):
            livres[ident].remove(chave_item(item))
    resolvidas: dict[Any, Any] = {}  # id que veio -> id em que ficou guardado
    for item in novos:
        chave = chave_item(item)
        ident = ident_item(item)
        repetido = chave in resolvidas  # duas vezes na mesma captura: uma completa a outra
        if repetido:
            chave = resolvidas[chave]
        elif ident is not None and chave not in itens and livres.get(ident):
            chave = livres[ident].pop(0)
        elif chave not in itens and (origem := _origem(item, c)) in de_origem:
            chave = de_origem[origem]
        resolvidas[chave_item(item)] = chave
        # Mesmo id: a captura mais nova completa a anterior, mas vazio não apaga o que se sabia.
        # Sem isso, uma fonte pobre e uma rica se alternariam criando versões sem fim.
        atual = itens.get(chave, {})
        completo = {**atual, **{k: v for k, v in item.items() if not _vazio(v)}}
        for k in ("ids", "links"):  # uma captura sem o id do PDPJ não apaga o que já se tinha
            if isinstance(atual.get(k), dict) and isinstance(item.get(k), dict):
                completo[k] = {**atual[k], **item[k]}
        if repetido and c.origem:
            for k, v in item.items():
                if isinstance(v, list) and isinstance(atual.get(k), list):
                    completo[k] = [*atual[k], *(x for x in v if x not in atual[k])]
        if (
            atual
            and schema.documento.get("x-vincular")
            and any(atual.get(k) != item.get(k) for k in ("sha256", "local", "gerado_em", "indice"))
        ):
            anterior_arquivo = {k: v for k, v in atual.items() if k not in ("texto", "historico")}
            completo = {**item, "historico": [*atual.get("historico", []), anterior_arquivo]}
        if atual:
            completo[c.id] = atual[c.id]  # o id que já circulou continua valendo
        itens[chave] = completo
    lista = sorted(
        itens.values(),
        key=lambda x: (str(x.get(c.ordem) or "") if c.ordem else "", str(x.get(c.id))),
    )
    mesclado = {**anterior, **{k: v for k, v in novo.items() if not _vazio(v)}}
    mesclado[c.campo] = lista
    return mesclado


async def _fechar_grupo_se_vazio(conn: AsyncConnection, grupo_id: int, agora: float) -> None:
    restantes = (
        await conn.execute(
            select(func.count()).where(
                brutos.c.grupo_id == grupo_id,
                brutos.c.estado.in_((*estados.PENDENTES, estados.RECEBIDO, estados.CLASSIFICANDO)),
            )
        )
    ).scalar_one()
    if not restantes:
        await conn.execute(
            update(grupos)
            .where(grupos.c.id == grupo_id, grupos.c.estado == estados.GRUPO_ABERTO)
            .values(estado=estados.GRUPO_RESOLVIDO, resolvido_em=agora)
        )


async def _publicar_fragmento(
    conn: AsyncConnection,
    bruto: Any,
    chave: str,
    fonte: str,
    f: Fragmento,
    r: Resultado,
    agora: float,
) -> tuple[str, int | None]:
    ultimo = (
        await conn.execute(
            select(
                limpos.c.id,
                limpos.c.versao,
                limpos.c.hash_limpo,
                limpos.c.bruto_id,
                limpos.c.dados,
                func.coalesce(
                    limpos.c.referencia_em, brutos.c.capturado_em, brutos.c.recebido_em
                ).label("instante"),
            )
            .join(brutos, brutos.c.id == limpos.c.bruto_id)
            .where(limpos.c.chave == chave)
            .order_by(limpos.c.versao.desc())
            .limit(1)
        )
    ).first()
    if not bruto.historico:
        await controles.anotar(conn, fonte, bruto.entidade, f.tipo, f.dados, agora)
    dados = f.dados
    instante = bruto.capturado_em if bruto.capturado_em is not None else bruto.recebido_em
    referencia = instante
    if ultimo and (instante, bruto.id) < (ultimo.instante, ultimo.bruto_id):
        if not (f.schema.colecao or (bruto.historico and f.schema.documento.get("x-acumular"))):
            return estados.SUPERADO, None
        dados = _mesclar(dados, ultimo.dados, f.schema)
        referencia = ultimo.instante
    elif f.schema.colecao is not None:
        # Coleção não volta no tempo: só acumula. Uma captura antiga ainda pode trazer itens.
        # Mesmo a primeira versão passa pela mescla, para a ordem dos itens ser sempre a mesma.
        dados = _mesclar(ultimo.dados if ultimo is not None else {}, dados, f.schema)
    elif ultimo is not None and f.schema.documento.get("x-acumular"):
        dados = _mesclar(ultimo.dados, dados, f.schema)
    hl = hash_limpo(dados, f.schema.volateis)
    if ultimo is not None and ultimo.hash_limpo == hl:
        return estados.SEM_MUDANCA, ultimo.id
    res = await conn.execute(
        insert(limpos).values(
            chave=chave,
            fonte=fonte,
            entidade=bruto.entidade,
            tipo=f.tipo,
            versao=(ultimo.versao + 1) if ultimo else 1,
            schema_versao=f.schema.versao,
            dados=dados,
            hash_limpo=hl,
            script=r.script,
            script_versao=r.script_versao,
            script_sha=r.script_sha,
            bruto_id=bruto.id,
            publicado_em=agora,
            referencia_em=referencia,
        )
    )
    return estados.LIMPO, novo_id(res)


async def _herdar_acessos(conn: AsyncConnection, origem: str, destino: str) -> None:
    """Fragmento publicado em outra chave: quem lia a chave do envelope lê o fragmento (D-11)."""
    clientes = (
        await conn.execute(select(acessos.c.cliente).where(acessos.c.chave == origem))
    ).scalars()
    for cliente in list(clientes):
        existe = (
            await conn.execute(
                select(func.count()).where(acessos.c.chave == destino, acessos.c.cliente == cliente)
            )
        ).scalar_one()
        if not existe:
            await conn.execute(
                insert(acessos).values(chave=destino, cliente=cliente, concedido_em=time.time())
            )


async def _publicar(
    conn: AsyncConnection,
    itens: list[tuple[Any, Resultado]],
    bib: Biblioteca,
    agora: float,
    automatico: bool,
) -> list[dict[str, Any]]:
    """Publica capturas do **mesmo processo**, na ordem em que chegaram, e junta a ficha uma vez
    só no fim (D-200). Quem lê nunca vê o meio: é tudo na mesma transação."""
    saidas = []
    # Normalmente já voltou ao receber a captura. Sem isto, com a base auxiliar fora do ar, a versão
    # nova tomaria o lugar da antiga (D-304).
    await guardados.desguardar(conn, itens[0][0].entidade)
    # O histórico grava datas do passado e não gera novidade: não se mistura com o que é de hoje.
    for historico, grupo in groupby(itens, key=lambda x: bool(x[0].historico)):
        parte = list(grupo)
        novas = []
        for bruto, r in parte:
            saida, publicou = await _publicar_limpos(conn, bruto, r, bib, agora, automatico)
            saidas.append(saida)
            if publicou:
                novas.append((bruto, r))
        if novas:
            datas = [b.capturado_em for b, _ in novas if historico and b.capturado_em is not None]
            em = max(datas, default=None)
            # Remessa é carga, não notícia: o cliente não recebe um webhook por processo (D-214).
            # A de um software cliente é o que ele viu hoje, e avisa (D-232).
            await atualizar_entidade(
                conn,
                novas[0][0].entidade,
                bib,
                historico_em=em,
                silencioso=all(b.envio and not de_contribuicao(b.envio) for b, _ in novas),
            )
            if not historico:
                await pedidos.reavaliar_rotas(conn, bib, novas[0][0].entidade)
        for bruto, r in parte:
            await _encerrar(conn, bruto, r, bib, agora)
    await _por_na_carteira(conn, itens)
    return saidas


def diz_segredo(r: Resultado) -> bool:
    """A própria página informa que o processo corre em segredo de justiça."""
    dados = [f.dados for f in r.fragmentos or []]
    return any(isinstance(d, dict) and d.get("segredo_justica") is True for d in dados)


async def _por_na_carteira(conn: AsyncConnection, vieram: list[tuple[Any, Resultado]]) -> None:
    """O processo entra na carteira do software que contribuiu, já com a ficha pronta: só então se
    sabe que não corre em segredo (D-233)."""
    for b, r in vieram:
        if not de_contribuicao(b.envio) or not b.rotulos_pendentes:
            continue
        if not diz_segredo(r) and not await em_segredo(conn, b.entidade):
            for rotulo, autor in b.rotulos_pendentes.items():
                await etiquetar(conn, [b.entidade], [rotulo], autor)
        await conn.execute(update(brutos).where(brutos.c.id == b.id).values(rotulos_pendentes=None))


async def _publicar_limpos(
    conn: AsyncConnection,
    bruto: Any,
    r: Resultado,
    bib: Biblioteca,
    agora: float,
    automatico: bool,
) -> tuple[dict[str, Any], bool]:
    """As versões limpas de uma captura e o destino dela. Diz também se algo mudou."""
    assert r.fragmentos is not None
    if bruto.rotulos_pendentes and not de_contribuicao(bruto.envio):
        for rotulo, autor in bruto.rotulos_pendentes.items():
            await etiquetar(conn, [bruto.entidade], [rotulo], autor)
        await conn.execute(
            update(brutos).where(brutos.c.id == bruto.id).values(rotulos_pendentes=None)
        )
    resultados: list[dict[str, Any]] = []
    for f in r.fragmentos:
        fonte = fonte_do_fragmento(f, bruto.fonte, bib)
        try:
            chave = parse_chave(f"{fonte}:{bruto.entidade}:{f.tipo}").texto
        except ChaveInvalida as exc:
            raise ValueError(f"fragmento {f.tipo}: {exc}") from exc
        estado, limpo_id = await _publicar_fragmento(conn, bruto, chave, fonte, f, r, agora)
        if chave != bruto.chave:
            await _herdar_acessos(conn, bruto.chave, chave)
        resultados.append({"chave": chave, "estado": estado, "limpo_id": limpo_id})

    publicados = [x for x in resultados if x["estado"] == estados.LIMPO]
    if publicados:
        estado, limpo_id = estados.LIMPO, publicados[0]["limpo_id"]
    elif resultados and all(x["estado"] == estados.SUPERADO for x in resultados):
        estado, limpo_id = estados.SUPERADO, None
    else:
        estado = estados.SEM_MUDANCA
        limpo_id = next((x["limpo_id"] for x in resultados if x["limpo_id"]), None)
    await conn.execute(
        update(brutos)
        .where(brutos.c.id == bruto.id)
        .values(
            estado=estado,
            erro=None,
            limpo_id=limpo_id,
            script=r.script,
            script_versao=r.script_versao,
            processado_em=agora,
            reservado_ate=None,
            reservado_por=None,
            primeira_passagem=1 if automatico and bruto.tentativas <= 1 else 0,
        )
    )
    if r.avisos:
        await conn.execute(
            auditoria.insert().values(
                quando=agora,
                quem="sistema",
                acao="higiene",
                alvo=bruto.chave,
                detalhes={
                    "bruto_id": bruto.id,
                    "avisos": r.avisos[: higiene.MAX_AVISOS + higiene.MAX_SUSPEITOS],
                },
            )
        )
    # Suspeita de instrução injetada tem registro próprio (D-54), fácil de filtrar e de alertar.
    if suspeitos := [a for a in r.avisos if "suspeito:" in a]:
        await conn.execute(
            auditoria.insert().values(
                quando=agora,
                quem="sistema",
                acao="suspeito",
                alvo=bruto.chave,
                detalhes={"bruto_id": bruto.id, "onde": suspeitos},
            )
        )
    saida = {"id": bruto.id, "estado": estado, "limpo_id": limpo_id, "fragmentos": resultados}
    return saida, bool(publicados)


async def _encerrar(
    conn: AsyncConnection, bruto: Any, r: Resultado, bib: Biblioteca, agora: float
) -> None:
    """Com a ficha pronta: fecha os pedidos que a captura atende e o grupo pendente que esvaziou."""
    # A captura atende os pedidos do processo (D-35), mesmo sem mudança: a peça foi buscada.
    if not bruto.historico:
        externo = str(r.script or "").startswith(EXTERNO)
        recebido = (
            await conn.execute(select(brutos.c.ultimo_recebimento).where(brutos.c.id == bruto.id))
        ).scalar_one()
        await pedidos.atender(
            conn,
            bib,
            bruto.entidade,
            recebido,
            bruto.chave,
            [
                (f.tipo, f.dados, fonte_do_fragmento(f, bruto.fonte, bib))
                for f in r.fragmentos or []
                # Dado incompleto da pessoa completa a ficha e não encerra o pedido (D-188).
                if not (externo and f.schema.sem_minimo(f.dados))
            ]
            or (pedidos.nada_publicado(bruto.fonte) if r.fragmentos == [] else []),
            agora,
        )
    if bruto.grupo_id is not None:
        await _fechar_grupo_se_vazio(conn, bruto.grupo_id, agora)


async def _pendenciar(conn: AsyncConnection, bruto: Any, r: Resultado, agora: float) -> None:
    assert r.motivo is not None
    cg = chave_grupo(bruto.fonte, bruto.tipo, bruto.formato, bruto.assinatura)
    grupo = (
        await conn.execute(select(grupos.c.id, grupos.c.estado).where(grupos.c.chave_grupo == cg))
    ).first()
    if grupo is None:
        res = await conn.execute(
            insert(grupos).values(
                chave_grupo=cg,
                tipo=bruto.tipo,
                fonte=bruto.fonte,
                motor=bruto.motor,
                formato=bruto.formato,
                assinatura=bruto.assinatura,
                motivo=r.motivo,
                ultimo_erro=r.erro,
                estado=estados.GRUPO_ABERTO,
                primeiro_visto=agora,
                ultimo_visto=agora,
            )
        )
        grupo_id = novo_id(res)
    else:
        grupo_id = grupo.id
        valores: dict[str, Any] = {"motivo": r.motivo, "ultimo_erro": r.erro, "ultimo_visto": agora}
        if grupo.estado == estados.GRUPO_RESOLVIDO:
            # Reabre: o relógio do "tempo até resolver" recomeça (D-13).
            valores |= {
                "estado": estados.GRUPO_ABERTO,
                "primeiro_visto": agora,
                "resolvido_em": None,
                "reaberturas": grupos.c.reaberturas + 1,
            }
        await conn.execute(update(grupos).where(grupos.c.id == grupo_id).values(**valores))
    await conn.execute(
        update(brutos)
        .where(brutos.c.id == bruto.id)
        .values(
            estado=estados.SEM_SCRIPT if r.motivo == "sem_script" else estados.FALHOU,
            erro=f"{r.motivo}: {r.erro}" if r.erro else r.motivo,
            grupo_id=grupo_id,
            script=r.script,
            script_versao=r.script_versao,
            processado_em=agora,
            primeira_passagem=0,
        )
    )


_COLUNAS_BRUTO = (
    brutos.c.historico,
    brutos.c.capturado_em,
    brutos.c.recebido_em,
    brutos.c.id,
    brutos.c.chave,
    brutos.c.fonte,
    brutos.c.entidade,
    brutos.c.tipo,
    brutos.c.formato,
    brutos.c.motor,
    brutos.c.assinatura,
    brutos.c.hash_bruto,
    brutos.c.grupo_id,
    brutos.c.tentativas,
    brutos.c.rotulos_pendentes,
    brutos.c.estado,
    brutos.c.envio,
)


async def _descartar_lixo(conn: AsyncConnection, bruto: Any, r: Resultado, agora: float) -> None:
    await conn.execute(
        update(brutos)
        .where(brutos.c.id == bruto.id)
        .values(
            estado=estados.DESCARTADO,
            erro=f"descartado: {r.erro}",
            script=r.script,
            script_versao=r.script_versao,
            processado_em=agora,
            primeira_passagem=0,
        )
    )
    if bruto.grupo_id is not None:
        await _fechar_grupo_se_vazio(conn, bruto.grupo_id, agora)
    await conn.execute(
        insert(auditoria).values(
            quando=agora,
            quem="sistema",
            acao="descartar_lixo",
            alvo=f"bruto:{bruto.id}",
            detalhes={"fonte": bruto.fonte, "tipo": bruto.tipo, "motivo": r.erro},
        )
    )


async def _corpo_no_banco(conn: AsyncConnection, hash_: str) -> str | None:
    linha = (
        await conn.execute(
            select(conteudos.c.corpo, conteudos.c.compressao).where(conteudos.c.hash == hash_)
        )
    ).first()
    return None if linha is None else descomprimir(linha.corpo, linha.compressao).decode("utf-8")


async def carregar_corpo(conn: AsyncConnection, hash_: str) -> str | None:
    if (texto := await _corpo_no_banco(conn, hash_)) is not None:
        return texto
    # Saiu do banco pela retenção: o arquivo frio (D-68), se houver, ainda tem.
    if (base := conn.info.get("arquivo_frio")) is None:
        return None
    achado = await asyncio.to_thread(arquivo_frio.ler, Path(base), hash_)
    return None if achado is None else descomprimir(*achado).decode("utf-8")


# Ninguém está lendo: a esteira marca a dela antes de começar.
_DA_PARA_LER = (estados.RECEBIDO, *estados.PENDENTES)


async def _ja_veio(conn: AsyncConnection, p: Preparado, r: Resultado, quem: str) -> Any:
    """A mesma captura que já está aqui. Página volta a ser o que era, e por isso só a última
    conta; publicação só se acumula, e quem abre o processo de novo manda as mesmas (D-232)."""
    b = brutos.c
    mesma = select(b.id, b.chave, b.fonte, b.entidade, b.estado, b.hash_bruto, b.envio, b.robo)
    mesma = mesma.where(b.chave == p.chave.texto, b.historico == 0).order_by(b.id.desc()).limit(1)
    achada = (await conn.execute(mesma)).first()
    if achada is None:
        return None
    if achada.hash_bruto != p.hash:
        tipos = {f.tipo for f in r.fragmentos or []}
        if r.motivo is None and not {"publicacao"} <= tipos <= {"capa", "publicacao"}:
            return None
        achada = (await conn.execute(mesma.where(b.hash_bruto == p.hash))).first()
        if achada is None:
            return None
    # Do mesmo acesso, passa à remessa nova. De outro, deixa de ser de uma só: desfazer não a tira.
    envio = p.entrada.envio if achada.envio and achada.robo == quem else None
    await conn.execute(
        update(brutos)
        .where(b.id == achada.id)
        .values(
            repeticoes=b.repeticoes + 1,
            ultimo_recebimento=(agora := time.time()),
            visto_em=visto_de_novo(p.entrada, agora),
            envio=envio,
        )
    )
    return achada


class Pipeline:
    def __init__(self, db: Database, biblioteca: Biblioteca, executor: Executor) -> None:
        self.db = db
        self.biblioteca = biblioteca
        self.executor = executor
        self.acordar = asyncio.Event()
        self._devolver: set[int] = set()  # reservados que não foram gravados (D-194)
        self._tropecos: Counter[int] = Counter()

    async def recuperar(self) -> int:
        """Itens que ficaram em ``classificando`` numa queda voltam para a fila, e os que viraram
        pendência só porque o pool de processos estava morto (até a 0.44.0, D-257)."""
        async with self.db.escrita() as conn:
            res = await conn.execute(
                update(brutos)
                .where(
                    or_(
                        brutos.c.estado == estados.CLASSIFICANDO,
                        and_(
                            brutos.c.estado.in_(estados.PENDENTES),
                            brutos.c.erro.contains("BrokenProcessPool"),
                        ),
                    )
                )
                .values(estado=estados.RECEBIDO)
            )
            return res.rowcount or 0

    async def _reservar(self, limite: int) -> list[Any]:
        async with self.db.escrita(fundo=True) as conn:
            fila = select(*_COLUNAS_BRUTO).where(brutos.c.estado == estados.RECEBIDO)
            linhas = list((await conn.execute(fila.order_by(brutos.c.id).limit(limite))).all())
            if len(linhas) == limite:
                # Fila cheia: vem junto o que falta destes mesmos processos (D-200).
                # Pelo índice do processo: pelo do estado, leria a fila inteira.
                mais = (
                    select(*_COLUNAS_BRUTO)
                    .where(
                        brutos.c.entidade.in_({b.entidade for b in linhas}),
                        brutos.c.estado.concat("") == estados.RECEBIDO,
                        brutos.c.id.not_in([b.id for b in linhas]),
                    )
                    .limit(limite)
                )
                linhas += (await conn.execute(mais)).all()
                linhas.sort(key=lambda b: b.id)
            if linhas:
                await conn.execute(
                    update(brutos)
                    .where(brutos.c.id.in_([b.id for b in linhas]))
                    .values(estado=estados.CLASSIFICANDO, tentativas=brutos.c.tentativas + 1)
                )
        return linhas

    async def _classificar(self, bruto: Any) -> Resultado:
        """O que a captura diz."""
        texto = await self.db.num_passo(
            lambda conn: _corpo_no_banco(conn, bruto.hash_bruto), fundo=True
        )
        if texto is None:
            async with self.db.leitura() as conn:
                texto = await carregar_corpo(conn, bruto.hash_bruto)
        if texto is None:  # não deveria acontecer: só se descarta o corpo de incorporados
            return Resultado(motivo="excecao", erro="corpo do bruto não está mais disponível")
        candidatos = self.biblioteca.candidatos(bruto.tipo, bruto.formato, bruto.motor)
        saida = await self.executor.executar(texto, candidatos)
        r = await asyncio.to_thread(
            validar, self.biblioteca.schemas, bruto.tipo, saida, bruto.entidade, entrada=texto
        )
        if r.motivo == E_LIXO and bruto.historico:  # acervo antigo não se captura de novo
            return Resultado(motivo="sem_script", erro=r.erro)
        return r

    async def _gravar(self, lidos: list[tuple[Any, Resultado]]) -> None:
        """O destino de capturas do mesmo processo, tudo ou nada."""
        agora = time.time()

        async def gravar(conn: AsyncConnection) -> None:
            prontos = []
            for bruto, r in lidos:
                atual = SimpleNamespace(**{**bruto._asdict(), "tentativas": bruto.tentativas + 1})
                if r.motivo == E_LIXO:
                    await _descartar_lixo(conn, atual, r, agora)
                elif r.motivo is None:
                    prontos.append((atual, r))
                else:
                    await _pendenciar(conn, atual, r, agora)
            if prontos:
                await _publicar(conn, prontos, self.biblioteca, agora, automatico=True)

        await self.db.gravar_num_passo(gravar, fundo=True)

    async def _processar(self, linhas: list[Any]) -> list[tuple[Any, BaseException]]:
        """As capturas de um processo. Devolve as que falharam, com o motivo."""
        saidas = await asyncio.gather(
            *(self._classificar(b) for b in linhas), return_exceptions=True
        )
        falhas: list[tuple[Any, BaseException]] = []
        lidos = []
        for bruto, s in zip(linhas, saidas, strict=True):
            if isinstance(s, BaseException):
                falhas.append((bruto, s))
            else:
                lidos.append((bruto, s))
        try:
            if lidos:
                await self._gravar(lidos)
        except DBAPIError as exc:
            falhas += [(b, exc) for b, _ in lidos]
        except Exception:
            # Uma delas derrubou as outras: uma por vez, só ela fica para trás.
            for bruto, s in lidos:
                try:
                    await self._gravar([(bruto, s)])
                except Exception as exc:
                    falhas.append((bruto, exc))
        return falhas

    async def processar_lote(self) -> int:
        await self._devolver_presos()
        linhas = await self._reservar(LOTE)
        por_processo: dict[str, list[Any]] = {}
        for b in linhas:
            por_processo.setdefault(b.entidade, []).append(b)
        saidas = await asyncio.gather(*(self._processar(bs) for bs in por_processo.values()))
        falhas = [f for s in saidas for f in s]
        if falhas:
            self._devolver.update(b.id for b, _ in falhas)
            await self._desistir(falhas)
            raise falhas[0][1]
        return len(linhas)

    async def _devolver_presos(self) -> None:
        """Sem isto, a captura que pegou o disco cheio ficava presa até o serviço reiniciar."""
        if not self._devolver:
            return
        async with self.db.escrita(fundo=True) as conn:
            await conn.execute(
                update(brutos)
                .where(brutos.c.id.in_(self._devolver), brutos.c.estado == estados.CLASSIFICANDO)
                .values(estado=estados.RECEBIDO)
            )
        self._devolver.clear()

    async def _desistir(self, falhas: list[tuple[Any, BaseException]]) -> None:
        """Captura que derruba a publicação toda vez vira pendência, com o motivo, em vez de
        voltar para sempre. Falha do banco não conta: a culpa não é dela."""
        for bruto, exc in falhas:
            if isinstance(exc, DBAPIError | asyncio.CancelledError):
                continue
            self._tropecos[bruto.id] += 1
            if self._tropecos[bruto.id] < TROPECOS:
                continue
            r = Resultado(motivo="excecao", erro=f"publicação: {type(exc).__name__}: {exc}"[:2000])
            async with self.db.escrita(fundo=True) as conn:
                await _pendenciar(conn, bruto, r, time.time())
            self._devolver.discard(bruto.id)
            del self._tropecos[bruto.id]

    async def processar_tudo(self) -> int:
        """Esvazia a fila (testes e CLI)."""
        total = 0
        while n := await self.processar_lote():
            total += n
        return total

    async def rodar(self, parar: asyncio.Event) -> None:
        intervalo = normal = INTERVALO_SEGUNDOS
        while not parar.is_set():
            try:
                n = await self.processar_lote()
                intervalo = normal
            except Exception as exc:
                n = 0
                if disco_cheio(exc):
                    log.error("sem espaço em disco: a fila espera e continua sozinha")
                else:
                    log.exception("falha no lote de classificação")
                intervalo = min(max(intervalo, 1) * 2, 60)
            if n:
                continue
            self.acordar.clear()
            espera = asyncio.ensure_future(self.acordar.wait())
            fim = asyncio.ensure_future(parar.wait())
            await asyncio.wait({espera, fim}, timeout=intervalo, return_when="FIRST_COMPLETED")
            espera.cancel()
            fim.cancel()

    # --- Reprocesso e ações sobre pendências ------------------------------------------------

    async def reprocessar_pendentes(
        self,
        grupo_id: int | None = None,
        limite: int | None = None,
        lixo: Sequence[str] = (),
    ) -> int:
        """Pendentes voltam para a fila (D-14). Itens reservados por um agente ficam de fora.
        ``lixo``: os parsers que descartam; o que eles descartaram volta, para o novo julgar."""
        async with self.db.escrita() as conn:
            n = await self.enfileirar_pendentes(conn, grupo_id, limite, lixo)
        if n:
            self.acordar.set()
        return n

    @staticmethod
    async def enfileirar_pendentes(
        conn: AsyncConnection,
        grupo_id: int | None = None,
        limite: int | None = None,
        lixo: Sequence[str] = (),
    ) -> int:
        agora = time.time()
        condicoes = [
            brutos.c.estado.in_(estados.PENDENTES),
            or_(brutos.c.reservado_ate.is_(None), brutos.c.reservado_ate < agora),
        ]
        if grupo_id is not None:
            condicoes.append(brutos.c.grupo_id == grupo_id)
        if limite is not None:
            ids = select(brutos.c.id).where(*condicoes).order_by(brutos.c.id).limit(limite)
            condicoes = [brutos.c.id.in_(ids)]
        res = await conn.execute(
            update(brutos).where(and_(*condicoes)).values(estado=estados.RECEBIDO)
        )
        n = res.rowcount or 0
        if lixo:
            b = brutos.c
            res = await conn.execute(
                update(brutos)
                .where(
                    b.estado == estados.DESCARTADO,
                    b.script.in_(lixo),
                    b.corpo_descartado_em.is_(None),
                )
                .values(estado=estados.RECEBIDO)
            )
            n += res.rowcount or 0
        return n

    async def reservar_externo(self, grupo_id: int, n: int, quem: str) -> list[dict[str, Any]]:
        """Entrega um bloco do grupo para tratamento fora da API (IA, n8n): D-12."""
        agora = time.time()
        ate = agora + self.db.settings.reserva_externa_seconds
        async with self.db.escrita() as conn:
            grupo = (await conn.execute(select(grupos).where(grupos.c.id == grupo_id))).first()
            if grupo is None:
                raise NaoEncontrado("grupo não encontrado")
            linhas = (
                await conn.execute(
                    select(
                        brutos.c.id,
                        brutos.c.chave,
                        brutos.c.tipo,
                        brutos.c.formato,
                        brutos.c.origem,
                        brutos.c.motor,
                        brutos.c.erro,
                        brutos.c.hash_bruto,
                    )
                    .where(
                        brutos.c.grupo_id == grupo_id,
                        brutos.c.estado.in_(estados.PENDENTES),
                        or_(brutos.c.reservado_ate.is_(None), brutos.c.reservado_ate < agora),
                    )
                    .order_by(brutos.c.id)
                    .limit(n)
                )
            ).all()
            if linhas:
                await conn.execute(
                    update(brutos)
                    .where(brutos.c.id.in_([b.id for b in linhas]))
                    .values(reservado_ate=ate, reservado_por=quem)
                )
            itens = []
            for b in linhas:
                itens.append(
                    {
                        "id": b.id,
                        "chave": b.chave,
                        "tipo": b.tipo,
                        "formato": b.formato,
                        "origem": b.origem,
                        "motor": b.motor,
                        "erro": b.erro,
                        "conteudo": await carregar_corpo(conn, b.hash_bruto),
                    }
                )
        return itens

    async def classificacao_externa(
        self, bruto_id: int, dados: dict[str, Any], autor: str
    ) -> dict[str, Any]:
        """Recebe o resultado de um agente externo e publica, se passar no schema."""
        async with self.db.escrita() as conn:
            bruto = (
                await conn.execute(
                    select(*_COLUNAS_BRUTO, brutos.c.tamanho).where(brutos.c.id == bruto_id)
                )
            ).first()
            if bruto is None:
                raise NaoEncontrado("bruto não encontrado")
            if bruto.estado not in estados.PENDENTES:
                raise Conflito(f"o item está em {bruto.estado}; só pendentes aceitam classificação")
            schema = self.biblioteca.schemas.get(bruto.tipo)
            if schema is None:
                raise Conflito(f"tipo {bruto.tipo!r} não tem schema; publique o schema antes")
            saida = {"status": "ok", "script": f"{EXTERNO}{autor}", "versao": 0, "sha": None}
            r = validar(
                self.biblioteca.schemas,
                bruto.tipo,
                {**saida, "dados": dados},
                bruto.entidade,
                entrada=await carregar_corpo(conn, bruto.hash_bruto)
                if bruto.tamanho <= 16384
                else None,
            )
            if r.motivo is not None:
                raise ValueError(
                    f"não passou no schema {bruto.tipo}.v{schema.versao}: {r.motivo}: {r.erro}"
                )
            [saida] = await _publicar(
                conn, [(bruto, r)], self.biblioteca, time.time(), automatico=False
            )
            return saida

    async def contribuir(
        self, itens: list[tuple[Preparado, Resultado]], quem: str, rotulos: list[str]
    ) -> list[int]:
        """O que um software mandou de **um processo**, já lido: grava, publica o que deu certo e
        deixa o resto como pendência, tudo na mesma transação (D-232). Devolve o id de cada item;
        o destino está no estado dele. ``rotulos``: as etiquetas de quem mandou."""
        ids: list[int] = []
        async with self.db.escrita() as conn:
            agora = time.time()
            prontos = []
            for p, r in itens:
                igual = await _ja_veio(conn, p, r, quem)
                agora_le = igual and r.motivo is None and igual.estado in _DA_PARA_LER
                if igual is not None and not agora_le:
                    if igual.estado in estados.TRATADOS:
                        await pedidos.atender_repetido(conn, self.biblioteca, igual, agora)
                    ids.append(igual.id)
                    continue
                # A que falhou ou esperava na fila, e agora foi lida, é publicada e não deixa
                # pendência para trás.
                codigo = (
                    igual.id
                    if igual is not None
                    else (await gravar(conn, p, quem, agora, estados.CLASSIFICANDO))["id"]
                )
                alvo = brutos.c.id == codigo
                # A que já estava aqui pode ser de outro, com as etiquetas dele: a nossa vai no fim.
                if rotulos and igual is None:
                    await conn.execute(
                        update(brutos)
                        .where(alvo)
                        .values(rotulos_pendentes=dict.fromkeys(rotulos, quem))
                    )
                linha = (await conn.execute(select(*_COLUNAS_BRUTO).where(alvo))).one()
                bruto = SimpleNamespace(**{**linha._asdict(), "tentativas": 1})
                ids.append(bruto.id)
                if r.motivo is None:
                    prontos.append((bruto, r))
                elif r.motivo == E_LIXO:
                    await _descartar_lixo(conn, bruto, r, agora)
                else:
                    await _pendenciar(conn, bruto, r, agora)
            if prontos:
                await _publicar(conn, prontos, self.biblioteca, agora, automatico=True)
            nome = itens[0][0].chave.entidade
            existe = select(entidades.c.entidade).where(entidades.c.entidade == nome)
            aberto = not any(diz_segredo(r) for _, r in itens) and not await em_segredo(conn, nome)
            if rotulos and aberto and await conn.scalar(existe):  # o que veio igual não publica
                await etiquetar(conn, [nome], rotulos, quem)
        return ids

    async def publicar_classificados(
        self, itens: list[tuple[Entrada, dict[str, Any]]], autor: str
    ) -> list[dict[str, Any]]:
        """Dado já classificado por um serviço de IA externo (D-65): ``(entrada, dados)``.

        Cada item passa pelo schema do tipo, pela higiene e pela validação do CNJ, como uma
        devolução externa (D-12); o que passa vira um bruto (o ``dados`` como JSON, para a
        trilha) já publicado, sem passar por script. O que não passa volta recusado e não
        grava nada: quem classificou corrige e reenvia."""
        settings = self.db.settings

        def preparar_todos() -> list[Preparado | str]:
            saida: list[Preparado | str] = []
            for entrada, _ in itens:
                try:
                    saida.append(preparar(entrada, settings))
                except ValueError as exc:
                    saida.append(str(exc))
            return saida

        preparados = await asyncio.to_thread(preparar_todos)
        resultados: list[dict[str, Any]] = []
        script = f"{EXTERNO}{autor}"
        async with self.db.escrita() as conn:
            agora = time.time()
            for (entrada, dados), p in zip(itens, preparados, strict=True):
                if isinstance(p, str):
                    resultados.append({"chave": entrada.chave, "status": "recusado", "erro": p})
                    continue
                if fora := (await retirados_de(conn, [p.chave.entidade])).get(p.chave.entidade):
                    resultados.append({"chave": p.chave.texto, "status": "recusado", "erro": fora})
                    continue
                tipo = p.chave.tipo
                schema = self.biblioteca.schemas.get(tipo)
                if schema is None:
                    resultados.append(
                        {
                            "chave": p.chave.texto,
                            "status": "recusado",
                            "erro": f"tipo {tipo!r} sem schema",
                        }
                    )
                    continue
                saida = {"status": "ok", "script": script, "versao": 0, "sha": None, "dados": dados}
                r = validar(
                    self.biblioteca.schemas,
                    tipo,
                    saida,
                    p.chave.entidade,
                    entrada=p.corpo.decode("utf-8", errors="replace")
                    if len(p.corpo) <= 16384
                    else None,
                    minimo=self.biblioteca.oficial(p.chave.fonte),
                )
                if r.motivo is not None:
                    resultados.append(
                        {
                            "chave": p.chave.texto,
                            "status": "recusado",
                            "erro": f"{tipo}.v{schema.versao}: {r.motivo}: {r.erro}",
                        }
                    )
                    continue
                gravado = await gravar(conn, p, autor, agora, estados.CLASSIFICANDO)
                if gravado["status"] == "repetido":
                    resultados.append(gravado)
                    continue
                bruto = (
                    await conn.execute(select(*_COLUNAS_BRUTO).where(brutos.c.id == gravado["id"]))
                ).one()
                [publicado] = await _publicar(
                    conn, [(bruto, r)], self.biblioteca, agora, automatico=False
                )
                resultados.append({**gravado, "estado": publicado.get("estado")})
                if p.entrada.etiquetas:
                    await etiquetar(conn, [p.chave.entidade], list(p.entrada.etiquetas), autor)
        return resultados

    async def descartar(
        self, bruto_id: int | None, motivo: str, quem: str, grupo_id: int | None = None
    ) -> int:
        if len(motivo.strip()) < 3 or (bruto_id is None) == (grupo_id is None):
            raise ValueError("informe motivo e um único alvo")
        agora = time.time()
        b = brutos.c
        async with self.db.escrita() as conn:
            alvo = f"grupo:{grupo_id}"
            filtro = b.grupo_id == grupo_id
            if bruto_id is not None:
                alvo = f"bruto:{bruto_id}"
                filtro = b.id == bruto_id
                linha = (await conn.execute(select(b.grupo_id).where(filtro))).first()
                if not linha:
                    raise NaoEncontrado("bruto não encontrado")
                grupo_id = linha.grupo_id
            ids = list(
                (
                    await conn.execute(
                        update(brutos)
                        .where(
                            filtro,
                            b.estado.in_(estados.PENDENTES),
                            (b.reservado_ate.is_(None)) | (b.reservado_ate <= agora),
                        )
                        .values(
                            estado=estados.DESCARTADO,
                            erro=f"descartado: {motivo}",
                            processado_em=agora,
                        )
                        .returning(b.id)
                    )
                ).scalars()
            )
            if not ids:
                raise Conflito("nenhum pendente livre para descartar")
            if grupo_id is not None:
                await _fechar_grupo_se_vazio(conn, grupo_id, agora)
            await conn.execute(
                insert(auditoria).values(
                    quando=agora,
                    quem=quem,
                    acao="descartar",
                    alvo=alvo,
                    detalhes={"motivo": motivo, "ids": ids, "volta": True},
                )
            )
            return len(ids)
