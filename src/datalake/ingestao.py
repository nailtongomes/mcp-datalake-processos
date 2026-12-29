"""Recebimento dos brutos (D-01, D-04, D-05, D-11).

O robô envia e esquece. A resposta (``novo``, ``repetido``, ``nova_versao``) existe para quem
quiser olhar, mas nada depende dela: a classificação é assíncrona.
"""

from __future__ import annotations

import asyncio
import json
import time
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import coletores, estados, guardados, profundidade
from .biblioteca import Biblioteca
from .chaves import Chave, parse_chave
from .config import Settings
from .conhecimento import etiquetar, etiquetas_da_captura, retirados_de
from .db import Database
from .formatos import Formato, assinatura, detectar, trecho
from .hashing import hash_bruto
from .pedidos import atender_repetido
from .schema import acessos, brutos, conteudos
from .volta import PRAZO

FOLGA_RELOGIO = 600  # segundos: relógio do robô um pouco adiantado (D-193)


class ItemInvalido(ValueError):
    pass


@dataclass
class Entrada:
    chave: str
    conteudo: str | dict[str, Any] | list[Any]
    origem: str | None = None
    motor: str | None = None
    formato: Formato | None = None
    clientes: list[str] = field(default_factory=list)
    etiquetas: str | list[str] = field(default_factory=list)
    metadados: dict[str, Any] | None = None
    capturado_em: datetime | None = None
    historico: bool = False
    coletor: str | None = None  # nome, nome@versao ou nome#digital (D-130)
    coletor_versao: int | None = None
    envio: str | None = None  # a remessa (D-187)


@dataclass
class Preparado:
    chave: Chave
    entrada: Entrada
    corpo: bytes
    formato: Formato
    hash: str
    assinatura: str
    trecho: str
    etiquetas_ignoradas: list[str] = field(default_factory=list)
    truncado_de: int | None = None  # bytes originais, quando o texto passou do limite


def _conferir_data(entrada: Entrada) -> None:
    """A captura mais nova vence as outras: com a data no futuro, venceria todas as seguintes e a
    ficha pararia no tempo sem erro nenhum (D-193)."""
    if entrada.capturado_em is None:
        return
    try:
        instante = entrada.capturado_em.timestamp()
    except (OverflowError, OSError) as exc:  # ano 1 ou 9999 com fuso
        raise ItemInvalido("capturado_em fora do calendário: confira a data") from exc
    agora = time.time()
    if instante > agora + FOLGA_RELOGIO:
        raise ItemInvalido(
            f"capturado_em no futuro ({entrada.capturado_em.isoformat()}): confira o relógio e o "
            "fuso de quem captura, ou omita o campo"
        )
    if instante > agora:
        entrada.capturado_em = datetime.fromtimestamp(agora, UTC)


def preparar(
    entrada: Entrada,
    settings: Settings,
    cache: dict[tuple[str, str], tuple[str, str]] | None = None,
) -> Preparado:
    """Parte de CPU (hash, parse do HTML): roda fora do loop e fora do lock de escrita."""
    if entrada.historico and (
        entrada.capturado_em is None
        or entrada.capturado_em.utcoffset() is None
        or entrada.capturado_em.timestamp() > time.time()
    ):
        raise ItemInvalido("carga histórica exige capturado_em passado com fuso")
    _conferir_data(entrada)
    chave = parse_chave(entrada.chave)
    validas, ignoradas = etiquetas_da_captura(entrada.etiquetas)
    entrada.etiquetas = validas
    if isinstance(entrada.conteudo, str):
        texto = entrada.conteudo
    else:
        texto = json.dumps(entrada.conteudo, ensure_ascii=False)
    # Dado corrompido não derruba a captura (D-46): nulo sai, surrogate solto vira "?".
    texto = texto.replace("\x00", "")
    corpo = texto.encode("utf-8", "replace")
    if not corpo.strip():
        raise ItemInvalido("conteúdo vazio")
    truncado_de = None
    if len(corpo) > settings.max_bruto_bytes:
        e_json = not isinstance(entrada.conteudo, str) or entrada.formato == "json"
        if e_json or texto.lstrip()[:1] in ("{", "["):
            raise ItemInvalido(
                f"JSON maior que {settings.max_bruto_bytes} bytes não pode ser cortado: "
                "envie em partes (um fragmento por tipo) ou só o trecho útil"
            )
        # HTML/texto: guarda o começo (onde fica a capa) e registra o corte.
        truncado_de = len(corpo)
        texto = corpo[: settings.max_bruto_bytes].decode("utf-8", "ignore")
        corpo = texto.encode("utf-8")
        entrada.metadados = {**(entrada.metadados or {}), "truncado_de_bytes": truncado_de}
    else:
        texto = corpo.decode("utf-8")
    if (entrada.formato == "json" or texto.lstrip()[:1] in ("{", "[")) and profundidade.excessiva(
        corpo
    ):
        raise ItemInvalido(profundidade.MENSAGEM)
    formato = entrada.formato or detectar(texto)
    digest = hash_bruto(corpo)
    chave_cache = (digest, formato)
    resumo = cache.get(chave_cache) if cache is not None else None
    if resumo is None:
        resumo = (assinatura(texto, formato), trecho(texto, formato))
        if cache is not None:
            cache[chave_cache] = resumo
    return Preparado(
        chave=chave,
        entrada=entrada,
        corpo=corpo,
        formato=formato,
        hash=digest,
        assinatura=resumo[0],
        trecho=resumo[1],
        etiquetas_ignoradas=ignoradas,
        truncado_de=truncado_de,
    )


def comprimir(corpo: bytes) -> bytes:
    return zlib.compress(corpo, 6)


def descomprimir(corpo: bytes, compressao: str) -> bytes:
    if compressao != "zlib":
        raise ValueError(f"compressão desconhecida: {compressao}")
    return zlib.decompress(corpo)


CONTRIBUICAO = "c-"  # começo do código da remessa de um software cliente (D-232)


def de_contribuicao(envio: str | None) -> bool:
    """É notícia do dia, e não carga: avisa quem acompanha o processo, como a captura do robô."""
    return bool(envio and envio.startswith(CONTRIBUICAO))


async def _conceder(conn: AsyncConnection, chave: str, clientes: list[str], agora: float) -> None:
    if not clientes:
        return
    existentes = set(
        (
            await conn.execute(
                select(acessos.c.cliente).where(
                    acessos.c.chave == chave, acessos.c.cliente.in_(clientes)
                )
            )
        ).scalars()
    )
    novos = [
        {"chave": chave, "cliente": c, "concedido_em": agora}
        for c in dict.fromkeys(clientes)
        if c not in existentes
    ]
    if novos:
        await conn.execute(insert(acessos), novos)


def visto_de_novo(entrada: Entrada, agora: float) -> Any:
    """A captura igual confirma a que existe, na data dela: a mais antiga não troca a mais nova."""
    quando = entrada.capturado_em.timestamp() if entrada.capturado_em else agora
    return func.max(func.coalesce(brutos.c.visto_em, 0), quando)


async def gravar(
    conn: AsyncConnection,
    p: Preparado,
    robo: str | None,
    agora: float,
    estado: str = estados.RECEBIDO,
) -> dict[str, Any]:
    chave = p.chave.texto
    # Repetida: a versão que a trouxe agora também funciona.
    quem: dict[str, Any] = {}
    if p.entrada.coletor:
        quem = {"coletor": p.entrada.coletor, "coletor_versao": p.entrada.coletor_versao}
    ultimo = (
        await conn.execute(
            select(
                *(brutos.c.id, brutos.c.hash_bruto, brutos.c.envio),
                *(brutos.c.estado, brutos.c.erro, brutos.c.processado_em),
            )
            .where(brutos.c.chave == chave, brutos.c.historico == int(p.entrada.historico))
            .order_by(brutos.c.id.desc())
            .limit(1)
        )
    ).first()
    await _conceder(conn, chave, p.entrada.clientes, agora)
    # O descarte vale enquanto dá para voltar atrás; depois, o mesmo arquivo entra como novo.
    if (
        ultimo is not None
        and ultimo.hash_bruto == p.hash
        and not (
            ultimo.estado == estados.DESCARTADO and (ultimo.processado_em or 0) < agora - PRAZO
        )
    ):
        if ultimo.envio:
            # Outro entregou o mesmo: a captura não é mais só daquela remessa, e desfazê-la não a
            # tira. A que já estava aqui antes nunca passa a ser de uma remessa.
            quem["envio"] = p.entrada.envio
        await conn.execute(
            update(brutos)
            .where(brutos.c.id == ultimo.id)
            .values(
                repeticoes=brutos.c.repeticoes + 1,
                ultimo_recebimento=agora,
                visto_em=visto_de_novo(p.entrada, agora),
                **quem,
            )
        )
        r = {"chave": chave, "status": "repetido", "id": ultimo.id}
        if ultimo.estado == estados.DESCARTADO:
            dia = time.strftime("%d/%m/%Y", time.localtime(ultimo.processado_em or agora))
            r["aviso"] = (
                f"este mesmo arquivo já veio e foi {ultimo.erro or 'descartado'} (em {dia}). "
                "Foi engano? O curador traz de volta na Auditoria"
            )
        return r

    tem_corpo = (
        await conn.execute(select(func.count()).where(conteudos.c.hash == p.hash))
    ).scalar_one()
    if not tem_corpo:
        await conn.execute(
            insert(conteudos).values(
                hash=p.hash,
                compressao="zlib",
                tamanho=len(p.corpo),
                corpo=comprimir(p.corpo),
                criado_em=agora,
            )
        )
    e = p.entrada
    resultado = await conn.execute(
        insert(brutos).values(
            chave=chave,
            fonte=p.chave.fonte,
            entidade=p.chave.entidade,
            tipo=p.chave.tipo,
            origem=e.origem,
            motor=e.motor,
            formato=p.formato,
            hash_bruto=p.hash,
            assinatura=p.assinatura,
            trecho=p.trecho,
            tamanho=len(p.corpo),
            historico=int(e.historico),
            metadados=e.metadados,
            estado=estado,
            capturado_em=e.capturado_em.timestamp() if e.capturado_em else None,
            recebido_em=agora,
            ultimo_recebimento=agora,
            visto_em=e.capturado_em.timestamp() if e.capturado_em else agora,
            robo=robo,
            envio=e.envio,
            **quem,
        )
    )
    return {
        "chave": chave,
        "status": "novo" if ultimo is None else "nova_versao",
        "id": resultado.inserted_primary_key[0] if resultado.inserted_primary_key else None,
    }


async def ingerir(
    db: Database,
    entradas: list[Entrada],
    robo: str | None = None,
    bib: Biblioteca | None = None,
) -> list[dict[str, Any]]:
    """Grava um lote numa transação. Um item inválido não derruba os outros.

    Captura repetida de um item já tratado atende os pedidos em aberto (D-35): sem ``bib``
    (uso interno), não atende."""
    settings = db.settings

    def preparar_todos() -> list[Preparado | str]:
        saida: list[Preparado | str] = []
        cache: dict[tuple[str, str], tuple[str, str]] = {}
        for entrada in entradas:
            try:
                saida.append(preparar(entrada, settings, cache))
            except ValueError as exc:
                saida.append(str(exc))
        return saida

    preparados = await asyncio.to_thread(preparar_todos)
    resultados: list[dict[str, Any]] = []
    async with db.escrita() as conn:
        agora = time.time()
        fora = await retirados_de(
            conn, (p.chave.entidade for p in preparados if not isinstance(p, str))
        )
        await guardados.chegou(
            conn, sorted({p.chave.entidade for p in preparados if not isinstance(p, str)})
        )
        origens = await coletores.procedencia(conn, (e.coletor for e in entradas if e.coletor))
        for entrada, p in zip(entradas, preparados, strict=True):
            if isinstance(p, str):
                resultados.append({"chave": entrada.chave, "status": "invalido", "erro": p})
            elif p.chave.entidade in fora:
                erro = fora[p.chave.entidade]
                resultados.append({"chave": p.chave.texto, "status": "invalido", "erro": erro})
            else:
                aviso = None
                if origem := origens.get(entrada.coletor or ""):
                    entrada.coletor, entrada.coletor_versao, _ = origem
                    aviso = coletores.aviso_de_versao(*origem)
                gravado = await gravar(conn, p, robo, agora)
                if aviso:
                    gravado.setdefault("aviso", aviso)
                if p.etiquetas_ignoradas:
                    gravado["etiquetas_ignoradas"] = p.etiquetas_ignoradas
                if p.truncado_de:
                    gravado["truncado_de_bytes"] = p.truncado_de
                resultados.append(gravado)
                if gravado["status"] == "repetido" and bib is not None and not entrada.historico:
                    anterior = (
                        await conn.execute(
                            select(
                                brutos.c.entidade, brutos.c.fonte, brutos.c.chave, brutos.c.estado
                            ).where(brutos.c.id == gravado["id"])
                        )
                    ).first()
                    if anterior is not None and anterior.estado in estados.TRATADOS:
                        await atender_repetido(conn, bib, anterior, agora)
                if p.entrada.etiquetas:
                    etiquetas = list(p.entrada.etiquetas)
                    alvo = brutos.c.id == gravado["id"]
                    linha = (
                        await conn.execute(
                            select(brutos.c.estado, brutos.c.rotulos_pendentes).where(alvo)
                        )
                    ).one()
                    if linha.estado in estados.TRATADOS:
                        await etiquetar(conn, [p.chave.entidade], etiquetas, robo or "robo")
                    else:
                        rotulos = dict(linha.rotulos_pendentes or {})
                        for etiqueta in etiquetas:
                            rotulos.setdefault(etiqueta, robo or "robo")
                        await conn.execute(
                            update(brutos).where(alvo).values(rotulos_pendentes=rotulos)
                        )
    return resultados
