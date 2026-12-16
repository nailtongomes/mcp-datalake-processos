"""Classificação: escolhe o script, valida a saída, publica ou manda para pendências."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from sqlalchemy import CursorResult, and_, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados
from .biblioteca import Biblioteca, Schema
from .db import Database
from .executor import Executor
from .hashing import hash_limpo
from .ingestao import descomprimir
from .schema import brutos, conteudos, grupos, limpos

log = logging.getLogger(__name__)


class Conflito(ValueError):
    """Ação que não cabe no estado atual do item (vira 409 na API)."""


class NaoEncontrado(LookupError):
    pass


@dataclass
class Resultado:
    """Saída de uma classificação, já validada (ou com o motivo da pendência)."""

    motivo: str | None  # None: ok
    erro: str | None = None
    dados: Any = None
    script: str | None = None
    script_versao: int | None = None
    script_sha: str | None = None


def novo_id(resultado: CursorResult[Any]) -> int:
    chave = resultado.inserted_primary_key
    if not chave or chave[0] is None:
        raise RuntimeError("o banco não devolveu o id da linha inserida")
    return int(chave[0])


def chave_grupo(fonte: str, tipo: str, formato: str, assinatura: str) -> str:
    return hashlib.sha256(f"{fonte}|{tipo}|{formato}|{assinatura}".encode()).hexdigest()[:32]


def validar(schema: Schema | None, tipo: str, saida: dict[str, Any]) -> Resultado:
    status = saida["status"]
    if status != "ok":
        motivo = "excecao" if status == "interrompido" else status
        return Resultado(
            motivo=motivo,
            erro=saida.get("erro"),
            script=saida.get("script"),
            script_versao=saida.get("versao"),
        )
    base = {"script": saida["script"], "script_versao": saida["versao"], "script_sha": saida["sha"]}
    if schema is None:
        return Resultado(motivo="sem_schema", erro=f"tipo {tipo!r} sem schema", **base)
    erros = schema.erros(saida["dados"])
    if erros:
        return Resultado(motivo="schema_invalido", erro="; ".join(erros), **base)
    return Resultado(motivo=None, dados=saida["dados"], **base)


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


async def _publicar(
    conn: AsyncConnection,
    bruto: Any,
    r: Resultado,
    schema: Schema,
    agora: float,
    automatico: bool,
) -> dict[str, Any]:
    hl = hash_limpo(r.dados, schema.volateis)
    ultimo = (
        await conn.execute(
            select(limpos.c.id, limpos.c.versao, limpos.c.hash_limpo, limpos.c.bruto_id)
            .where(limpos.c.chave == bruto.chave)
            .order_by(limpos.c.versao.desc())
            .limit(1)
        )
    ).first()
    limpo_id: int | None
    if ultimo is not None and ultimo.bruto_id > bruto.id:
        # Reprocesso de uma captura antiga depois que uma mais nova já foi publicada: não
        # pode voltar no tempo.
        estado, limpo_id = estados.SUPERADO, None
    elif ultimo is not None and ultimo.hash_limpo == hl:
        estado, limpo_id = estados.SEM_MUDANCA, ultimo.id
    else:
        res = await conn.execute(
            insert(limpos).values(
                chave=bruto.chave,
                fonte=bruto.fonte,
                entidade=bruto.entidade,
                tipo=bruto.tipo,
                versao=(ultimo.versao + 1) if ultimo else 1,
                schema_versao=schema.versao,
                dados=r.dados,
                hash_limpo=hl,
                script=r.script,
                script_versao=r.script_versao,
                script_sha=r.script_sha,
                bruto_id=bruto.id,
                publicado_em=agora,
            )
        )
        estado, limpo_id = estados.LIMPO, novo_id(res)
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
    if bruto.grupo_id is not None:
        await _fechar_grupo_se_vazio(conn, bruto.grupo_id, agora)
    return {"id": bruto.id, "estado": estado, "limpo_id": limpo_id}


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
    brutos.c.estado,
)


async def carregar_corpo(conn: AsyncConnection, hash_: str) -> str | None:
    linha = (
        await conn.execute(
            select(conteudos.c.corpo, conteudos.c.compressao).where(conteudos.c.hash == hash_)
        )
    ).first()
    if linha is None:
        return None
    return descomprimir(linha.corpo, linha.compressao).decode("utf-8")


class Pipeline:
    def __init__(self, db: Database, biblioteca: Biblioteca, executor: Executor) -> None:
        self.db = db
        self.biblioteca = biblioteca
        self.executor = executor
        self.acordar = asyncio.Event()

    async def recuperar(self) -> int:
        """Itens que ficaram em ``classificando`` numa queda voltam para a fila."""
        async with self.db.escrita() as conn:
            res = await conn.execute(
                update(brutos)
                .where(brutos.c.estado == estados.CLASSIFICANDO)
                .values(estado=estados.RECEBIDO)
            )
            return res.rowcount or 0

    async def _reservar(self, limite: int) -> list[Any]:
        async with self.db.escrita() as conn:
            linhas = (
                await conn.execute(
                    select(*_COLUNAS_BRUTO)
                    .where(brutos.c.estado == estados.RECEBIDO)
                    .order_by(brutos.c.id)
                    .limit(limite)
                )
            ).all()
            if linhas:
                await conn.execute(
                    update(brutos)
                    .where(brutos.c.id.in_([b.id for b in linhas]))
                    .values(estado=estados.CLASSIFICANDO, tentativas=brutos.c.tentativas + 1)
                )
        return list(linhas)

    async def _classificar(self, bruto: Any) -> None:
        async with self.db.leitura() as conn:
            texto = await carregar_corpo(conn, bruto.hash_bruto)
        tentativas = bruto.tentativas + 1
        if texto is None:  # não deveria acontecer: só se descarta o corpo de incorporados
            r = Resultado(motivo="excecao", erro="corpo do bruto não está mais disponível")
        else:
            candidatos = self.biblioteca.candidatos(bruto.tipo, bruto.formato, bruto.motor)
            saida = await self.executor.executar(texto, candidatos)
            if saida["status"] == "interrompido":
                async with self.db.escrita() as conn:
                    await conn.execute(
                        update(brutos)
                        .where(brutos.c.id == bruto.id)
                        .values(estado=estados.RECEBIDO, tentativas=brutos.c.tentativas - 1)
                    )
                return
            r = validar(self.biblioteca.schemas.get(bruto.tipo), bruto.tipo, saida)
        agora = time.time()
        atual = SimpleNamespace(**{**bruto._asdict(), "tentativas": tentativas})
        async with self.db.escrita() as conn:
            if r.motivo is None:
                await _publicar(
                    conn, atual, r, self.biblioteca.schemas[bruto.tipo], agora, automatico=True
                )
            else:
                await _pendenciar(conn, atual, r, agora)

    async def processar_lote(self) -> int:
        linhas = await self._reservar(self.db.settings.worker_lote)
        if linhas:
            await asyncio.gather(*(self._classificar(b) for b in linhas))
        return len(linhas)

    async def processar_tudo(self) -> int:
        """Esvazia a fila (testes e CLI)."""
        total = 0
        while n := await self.processar_lote():
            total += n
        return total

    async def rodar(self, parar: asyncio.Event) -> None:
        intervalo = self.db.settings.worker_intervalo_seconds
        while not parar.is_set():
            try:
                n = await self.processar_lote()
            except Exception:
                log.exception("falha no lote de classificação")
                n = 0
            if n:
                continue
            self.acordar.clear()
            espera = asyncio.ensure_future(self.acordar.wait())
            fim = asyncio.ensure_future(parar.wait())
            await asyncio.wait({espera, fim}, timeout=intervalo, return_when="FIRST_COMPLETED")
            espera.cancel()
            fim.cancel()

    # --- Reprocesso e ações sobre pendências ------------------------------------------------

    async def reprocessar_pendentes(self, grupo_id: int | None = None) -> int:
        """Pendentes voltam para a fila (D-14). Itens reservados por um agente ficam de fora."""
        agora = time.time()
        condicoes = [
            brutos.c.estado.in_(estados.PENDENTES),
            or_(brutos.c.reservado_ate.is_(None), brutos.c.reservado_ate < agora),
        ]
        if grupo_id is not None:
            condicoes.append(brutos.c.grupo_id == grupo_id)
        async with self.db.escrita() as conn:
            res = await conn.execute(
                update(brutos).where(and_(*condicoes)).values(estado=estados.RECEBIDO)
            )
            n = res.rowcount or 0
        if n:
            self.acordar.set()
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
                await conn.execute(select(*_COLUNAS_BRUTO).where(brutos.c.id == bruto_id))
            ).first()
            if bruto is None:
                raise NaoEncontrado("bruto não encontrado")
            if bruto.estado not in estados.PENDENTES:
                raise Conflito(f"o item está em {bruto.estado}; só pendentes aceitam classificação")
            schema = self.biblioteca.schemas.get(bruto.tipo)
            if schema is None:
                raise Conflito(f"tipo {bruto.tipo!r} não tem schema; publique o schema antes")
            saida = {"status": "ok", "script": f"externo:{autor}", "versao": 0, "sha": None}
            r = validar(schema, bruto.tipo, {**saida, "dados": dados})
            if r.motivo is not None:
                raise ValueError(f"não passou no schema {bruto.tipo}.v{schema.versao}: {r.erro}")
            return await _publicar(conn, bruto, r, schema, time.time(), automatico=False)

    async def descartar(self, bruto_id: int, motivo: str) -> None:
        agora = time.time()
        async with self.db.escrita() as conn:
            bruto = (
                await conn.execute(
                    select(brutos.c.estado, brutos.c.grupo_id).where(brutos.c.id == bruto_id)
                )
            ).first()
            if bruto is None:
                raise NaoEncontrado("bruto não encontrado")
            if bruto.estado not in estados.PENDENTES:
                raise Conflito(f"o item está em {bruto.estado}; só pendentes podem ser descartados")
            await conn.execute(
                update(brutos)
                .where(brutos.c.id == bruto_id)
                .values(
                    estado=estados.DESCARTADO, erro=f"descartado: {motivo}", processado_em=agora
                )
            )
            if bruto.grupo_id is not None:
                await _fechar_grupo_se_vazio(conn, bruto.grupo_id, agora)
