"""Montagem do serviço: banco, biblioteca, executor e pipeline."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import time
from pathlib import Path
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from . import (
    atualizacao,
    conhecimento,
    guardados,
    propostas,
    regras,
    releitura,
    sobreposicao,
    troca,
)
from .backup import BackupInvalido
from .biblioteca import DEFEITO, LIXO, Biblioteca, BibliotecaInvalida, carregar
from .chaves import normalizar_entidade
from .config import Settings
from .conhecimento import quantas_de_outra_regra, reconsolidar
from .consulta_sql import ConsultaSql
from .crescimento import Leituras
from .db import COMO_VOLTAR, Database, com_defeito
from .esperar import Esperar
from .executor import Executor
from .fora_do_mcp import ForaDoMcp
from .pedidos import Sinal
from .pipeline import Conflito, NaoEncontrado, Pipeline
from .ritmo import Ritmo
from .saude import Copia
from .schema import auditoria, scripts
from .schema import propostas as tabela_propostas
from .travas import Travas
from .webhooks import Despachante

log = logging.getLogger(__name__)
ESPERA_FICHAS = 20.0  # segundos que uma troca de regra espera as fichas ficarem prontas
ESPERA_AO_SUBIR = 3.0  # a base grande continua a ser refeita com o serviço já no ar (D-298)


async def registrar_scripts(conn: AsyncConnection, bib: Biblioteca) -> list[str]:
    """Guarda um retrato de cada versão nova (D-08).

    A mesma ``VERSAO`` com código diferente é recusada: o registro limpo diz qual script e
    versão o gerou, e essa informação só vale se a versão não mudar de significado depois.
    """
    novos: list[str] = []
    existentes = {
        (linha.nome, linha.versao): linha.sha
        for linha in (
            await conn.execute(select(scripts.c.nome, scripts.c.versao, scripts.c.sha))
        ).all()
    }
    agora = time.time()
    for s in bib.scripts.values():
        sha = existentes.get((s.nome, s.versao))
        if sha is None:
            await conn.execute(
                insert(scripts).values(
                    nome=s.nome,
                    versao=s.versao,
                    sha=s.sha,
                    tipo=s.tipo,
                    pacote=s.pacote,
                    codigo=s.codigo,
                    registrado_em=agora,
                )
            )
            novos.append(f"{s.nome}@{s.versao}")
        elif sha != s.sha:
            raise BibliotecaInvalida(
                f"script {s.nome}: o código mudou e VERSAO continua {s.versao}; "
                "aumente VERSAO para publicar a mudança"
            )
    if novos:
        await conn.execute(
            insert(auditoria).values(
                quando=agora, quem="sistema", acao="scripts_registrados", detalhes=novos
            )
        )
    return novos


def _com_defeito(bib: Biblioteca) -> list[dict[str, Any]]:
    return [x for x in bib.locais if x["situacao"] == DEFEITO]


def _de_lixo(bib: Biblioteca, novos: list[str]) -> list[str]:
    """Os parsers de lixo, quando um deles é novo: o que eles descartaram é julgado de novo."""
    nomes = [s.nome for s in bib.scripts.values() if s.tipo == LIXO]
    return nomes if any(n.split("@")[0] in nomes for n in novos) else []


class Servicos:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings)
        self.biblioteca = Biblioteca()
        self.executor = Executor(settings.executor_processos, settings.script_timeout_seconds)
        self.pipeline = Pipeline(self.db, self.biblioteca, self.executor)
        self.trocas: dict[str, dict[str, Any]] = {}  # regras de indicador em produção (D-125)
        self._refazendo: asyncio.Task[int] | None = None
        self.faltam = 0  # fichas a refazer com as regras e os parsers de agora (D-298)
        self._relendo: asyncio.Task[dict[str, int]] | None = None  # parser novo (D-149)
        self.webhooks = Despachante(self.db, settings)
        self.travas = Travas(self.db, settings.processos_por_dia)
        self.fora_do_mcp = ForaDoMcp(self.db)
        self.ritmo = Ritmo(settings.limite_por_minuto)
        self.copia = Copia(settings)  # a que a IA da saúde pede (D-367)
        self.leituras = Leituras()
        self.esperar = Esperar()
        self.sinal_pedidos = Sinal()  # acorda workers em espera longa (D-35)
        self.consulta_sql = ConsultaSql(
            settings.arquivo_banco,
            settings.consulta_sql_linhas,
            settings.consulta_sql_segundos,
            settings.consulta_sql_por_dia,
        )

    async def iniciar(self) -> dict[str, Any]:
        try:
            return await self._iniciar()
        except DBAPIError as exc:
            if com_defeito(exc):
                raise BackupInvalido(f"a base está com defeito. {COMO_VOLTAR}") from exc
            raise

    async def _iniciar(self) -> dict[str, Any]:
        await asyncio.to_thread(troca.atualizar, self.settings)
        await guardados.conferir_arquivo(self.db)
        await self.recuperar_publicacao()
        await self.travas.carregar()
        await self.fora_do_mcp.carregar()
        async with self.db.escrita() as conn:
            await atualizacao.registrar(conn)
        return await self.recarregar_biblioteca()

    async def trazer(self, nome: str, cliente: str | None) -> None:
        """Alguém abriu um processo que estava na base auxiliar: ele volta para o banco, refeito com
        as regras de agora (D-304). Só para quem o enxerga."""
        nome = normalizar_entidade(nome)
        self.db.auxiliar.lendo(nome)
        if not self.db.auxiliar.tem:
            return

        async def procurar(conn: AsyncConnection) -> bool:
            esta = await guardados.esta(conn, nome)
            return esta and (cliente is None or await conhecimento.na_visao(conn, nome, cliente))

        async def refazer(conn: AsyncConnection) -> None:
            # Como acervo antigo: abrir não muda a data da ficha nem é notícia do processo.
            await conhecimento.atualizar_entidade(conn, nome, self.biblioteca, historico_em=0.0)

        if await self.db.num_passo(procurar):
            await self.db.gravar_num_passo(refazer)

    async def arquivar_parados(self, agora: float | None = None) -> list[str]:
        """O script local que a imagem superou já não faz nada: sai de cena sozinho, um dia depois
        de a versão subir. Antes disso não, porque quem volta à versão anterior ainda precisa dele.
        O arquivo fica em ``arquivados`` (D-293)."""
        async with self.db.leitura() as conn:
            subiu = await atualizacao.ultima(conn)
        cedo = subiu is None or subiu.quando > (time.time() if agora is None else agora) - 86_400
        if cedo or self.diario.exists():
            return []
        feitos = []
        for x in [x for x in self.biblioteca.locais if x["situacao"] == "ignorado"]:
            caminho = self.settings.pacote_local / "scripts" / f"{x['script']}.py"
            try:
                destino = self._guardar(caminho, x["versao"])
            except OSError as exc:  # volume só de leitura: continua parado, com o aviso
                log.warning("não deu para arquivar %s: %s", caminho.name, exc)
                continue
            for lista in (self.biblioteca.locais, self.biblioteca.sobreposicoes):
                lista[:] = [
                    y for y in lista if y["script"] != x["script"] or y["situacao"] != "ignorado"
                ]
            log.info("script local %s arquivado: a imagem traz %s", caminho.name, x["com"])
            await self._auditar_arquivado("sistema", x["script"], x["versao"], x["com"], destino)
            feitos.append(x["script"])
        return feitos

    def _guardar(self, caminho: Path, versao: int | None) -> Path:
        pasta = self.settings.pacote_local / "arquivados"
        pasta.mkdir(parents=True, exist_ok=True)
        marca = f"{caminho.stem}@{versao or DEFEITO}"
        destino = pasta / f"{marca}.py"
        if destino.exists():
            destino = pasta / f"{marca}-{int(time.time())}.py"
        return caminho.rename(destino)

    async def _auditar_arquivado(
        self, quem: str, nome: str, versao: Any, com: str | None, destino: Path
    ) -> None:
        async with self.db.escrita() as conn:
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=quem,
                    acao="arquivar_script_local",
                    alvo=f"{nome}@{versao}",
                    detalhes={"passa_a_valer": com, "arquivo": destino.name},
                )
            )

    def _carregar(self) -> Biblioteca:
        bib = carregar(self.settings.pacotes, self.settings.pacote_local)
        return regras.aplicar(bib, self.trocas)

    async def _parar_de_refazer(self) -> None:
        """Duas regras refazendo fichas ao mesmo tempo desfariam uma o trabalho da outra."""
        for tarefa in (self._relendo, self._refazendo):
            if tarefa is not None and not tarefa.done():
                tarefa.cancel()
                await asyncio.gather(tarefa, return_exceptions=True)

    @property
    def relendo(self) -> bool:
        return any(t is not None and not t.done() for t in (self._refazendo, self._relendo))

    def _feitas(self, n: int) -> None:
        self.faltam = max(self.faltam - n, 0)

    def refazer(self) -> asyncio.Task[int]:
        """Monta de novo, em segundo plano, as fichas de outra regra (D-20), se a amostra deixar."""

        async def rodar(bib: Biblioteca) -> int:
            self.faltam = await self.db.num_passo(
                lambda conn: quantas_de_outra_regra(conn, bib), fundo=True
            )
            amostra = functools.partial(releitura.amostra_das_regras, self.db, bib)
            if not self.faltam or not await releitura.pode_seguir(self.db, bib, "regras", amostra):
                self.faltam = 0
                return 0
            return await reconsolidar(self.db, bib, feitas=self._feitas)

        self._refazendo = asyncio.create_task(rodar(self.biblioteca))
        return self._refazendo

    def reler(self) -> asyncio.Task[dict[str, int]] | None:
        """Relê em segundo plano as fichas de parsers antigos. Interrompida, recomeça de onde
        parou: a ficha já relida não está mais defasada."""

        async def rodar(bib: Biblioteca) -> dict[str, int]:
            if self._refazendo is not None:  # primeiro as regras: cada ficha é gravada uma vez
                await asyncio.wait({self._refazendo})
            return await releitura.reler(self.db, bib, self.executor, self._relidas)

        if self.settings.reler_fichas and (self._relendo is None or self._relendo.done()):
            self._relendo = asyncio.create_task(rodar(self.biblioteca))
        return self._relendo

    def _relidas(self, faltam: int) -> None:
        self.faltam = faltam

    async def decidir_parada(self, *, seguir: bool, motivo: str, quem: str) -> None:
        await releitura.decidir_parada(
            self.db, self.biblioteca, seguir=seguir, motivo=motivo, quem=quem
        )
        if seguir:
            await self._parar_de_refazer()
            self.refazer()
            self.reler()

    async def recarregar_biblioteca(self) -> dict[str, Any]:
        if self.diario.exists():
            raise Conflito("reinicie para recuperar a publicação interrompida")
        async with self.db.leitura() as conn:
            self.trocas = await regras.ativas(conn)
        bib = await asyncio.to_thread(self._carregar)
        if self.biblioteca.schemas:  # já no ar: o defeito que acabou de entrar é recusado
            conhecidos = {x["script"] for x in _com_defeito(self.biblioteca)}
            for x in _com_defeito(bib):
                if x["script"] not in conhecidos:
                    raise BibliotecaInvalida(x["com"])
        async with self.db.escrita() as conn:
            novos = await registrar_scripts(conn, bib)
        await self._parar_de_refazer()
        self.biblioteca = bib
        self.pipeline.biblioteca = bib
        recuperados = await self.pipeline.recuperar()
        # Script novo: os pendentes voltam para a fila sozinhos (passo 7 da esteira, D-14).
        reprocessados = (
            await self.pipeline.reprocessar_pendentes(lixo=_de_lixo(bib, novos)) if novos else 0
        )
        if novos:
            log.info("scripts novos: %s; %d pendentes de volta à fila", novos, reprocessados)
        # Regras da visão consolidada mudaram (x-entidade, prioridade): recalcula (D-20).
        refazendo = self.refazer()
        prontas, _ = await asyncio.wait({refazendo}, timeout=ESPERA_AO_SUBIR)
        await sobreposicao.conferir(bib, self.executor)
        self.reler()
        return {
            "reconsolidadas": refazendo.result() if prontas else None,  # ainda em andamento
            "scripts_novos": novos,
            "reprocessados": reprocessados,
            "recuperados": recuperados,
            "tipos": sorted(bib.schemas),
            "scripts": sorted(bib.scripts),
        }

    async def trocar_regra(
        self, quem: str, *, codigo: int | None = None, voltar: str | None = None
    ) -> dict[str, Any]:
        """Aprova (ou retoma) as regras ``codigo``, ou volta o indicador ``voltar`` ao pacote, e
        refaz as fichas. Base grande: a resposta não espera a última, e um reinício continua."""
        async with self.db.escrita() as conn:
            if await releitura.parada(conn, self.biblioteca):
                raise Conflito(
                    "há fichas paradas: decida em Hoje se seguem, e troque a regra depois"
                )
            if voltar is not None:
                feito = await regras.voltar_ao_pacote(conn, voltar)
            else:
                assert codigo is not None
                feito = await regras.ativar(conn, self.biblioteca, codigo, quem)
            trocas = await regras.ativas(conn)
        self.trocas = trocas
        bib = await asyncio.to_thread(self._carregar)
        await self._parar_de_refazer()
        bib.sobreposicoes = self.biblioteca.sobreposicoes
        self.biblioteca = self.pipeline.biblioteca = bib
        self._refazendo = asyncio.create_task(reconsolidar(self.db, bib))
        prontas, _ = await asyncio.wait({self._refazendo}, timeout=ESPERA_FICHAS)
        self.reler()
        return {**feito, "fichas_refeitas": self._refazendo.result() if prontas else None}

    async def arquivar_local(self, nome: str, quem: str, *, aplicar: bool) -> dict[str, Any]:
        """Tira de uso um script do pacote local. O arquivo vai para ``arquivados``, não some."""
        local = self.settings.pacote_local
        caminho = local / "scripts" / f"{nome}.py"
        ativo = self.biblioteca.scripts.get(nome)
        aviso = next((x for x in self.biblioteca.locais if x["script"] == nome), None)
        if "/" in nome or not caminho.is_file() or (ativo is None and aviso is None):
            raise NaoEncontrado(f"não há script local {nome!r}: veja a lista")
        e_local = ativo is not None and ativo.caminho == caminho
        versao = ativo.versao if ativo and e_local else (aviso or {}).get("versao")
        saida: dict[str, Any] = {
            "script": nome,
            "versao": versao,
            "situacao": aviso["situacao"] if aviso else "so_local",
            "passa_a_valer": (aviso["com"] if aviso else None),
            "disputa": [
                x["com"]
                for x in self.biblioteca.sobreposicoes
                if x["script"] == nome and x["situacao"] == "concorre"
            ],
            "aplicado": aplicar,
        }
        if not aplicar:
            return saida
        if self.diario.exists():
            raise Conflito("reinicie para recuperar a publicação interrompida")
        destino = self._guardar(caminho, versao)
        try:
            await self.recarregar_biblioteca()
        except BaseException:
            destino.rename(caminho)
            raise
        await self._auditar_arquivado(quem, nome, versao, saida["passa_a_valer"], destino)
        return {**saida, "arquivo": str(destino)}

    async def fechar(self) -> None:
        await self._parar_de_refazer()
        self.executor.fechar()
        await self.db.close()

    @property
    def diario(self) -> Path:
        return self.settings.pacote_local / ".publicacao.json"

    def _instalar(self, nome: str, codigo: str | None) -> None:
        if codigo is None:
            (self.settings.pacote_local / "scripts" / f"{nome}.py").unlink(missing_ok=True)
        else:
            propostas.gravar_no_pacote_local(self.settings, nome, codigo)

    async def recuperar_publicacao(self) -> None:
        """Antes de carregar scripts, confira se a transação chegou ao commit."""
        if not self.diario.exists():
            return
        registro = json.loads(self.diario.read_text(encoding="utf-8"))
        async with self.db.leitura() as conn:
            p = await propostas.obter(conn, registro["id"])
        ativa = p["estado"] == propostas.APROVADA and not p["avaliacao"].get("reversao")
        if ativa == registro["reverter"]:
            self._instalar(p["nome"], registro["antes"])
        self.diario.unlink()

    async def publicar(
        self,
        p: dict[str, Any],
        quem: str,
        motivo: str | None,
        revisao: dict[str, Any] | None,
        *,
        reprocessar: bool = True,
    ) -> dict[str, Any]:
        if self.diario.exists():
            raise Conflito("reinicie para recuperar a publicação interrompida")
        nome, pid = p["nome"], p["id"]
        local = self.settings.pacote_local
        caminho = local / "scripts" / f"{nome}.py"
        anterior = self.biblioteca.scripts.get(nome)
        avaliacao = p["avaliacao"]
        reverter = revisao is None
        if revisao is None:
            origem = avaliacao.get("reavaliacao", {}).get("anterior")
            if (
                p["estado"] != propostas.APROVADA
                or origem is None
                or "reversao" in avaliacao
                or not anterior
                or anterior.sha != p["sha"]
                or anterior.caminho != caminho
            ):
                raise Conflito(
                    "a proposta não é a publicação local vigente ou não possui histórico"
                )
            codigo = None
            if origem["local"]:
                async with self.db.leitura() as conn:
                    codigo = (
                        await conn.execute(
                            select(scripts.c.codigo).where(
                                scripts.c.nome == nome, scripts.c.sha == origem["sha"]
                            )
                        )
                    ).scalar_one()
            esperado = origem["sha"]
        else:
            revisao["anterior"] = {
                "sha": anterior.sha if anterior else None,
                "versao": anterior.versao if anterior else None,
                "local": bool(anterior and anterior.caminho == caminho),
            }
            codigo = p["codigo"]
            esperado = p["sha"]

        disco = await asyncio.to_thread(self._carregar)
        # Uma tentativa interrompida pode deixar apenas a pasta local vazia.
        if dataclasses.replace(disco, pastas=self.biblioteca.pastas) != self.biblioteca:
            raise Conflito("biblioteca alterada em disco, recarregue antes de decidir")
        antes = caminho.read_text(encoding="utf-8") if caminho.exists() else None
        local.mkdir(parents=True, exist_ok=True)
        tmp = self.diario.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"id": pid, "antes": antes, "reverter": reverter}), encoding="utf-8"
        )
        tmp.replace(self.diario)
        await self._parar_de_refazer()
        try:
            self._instalar(nome, codigo)
            bib = await asyncio.to_thread(self._carregar)
            ativo = bib.scripts.get(nome)
            outros = dict(bib.scripts)
            outros.pop(nome, None)
            if anterior:
                outros[nome] = anterior
            if (ativo.sha if ativo else None) != esperado or dataclasses.replace(
                bib, scripts=outros, pastas=disco.pastas
            ) != disco:
                raise Conflito("a biblioteca resultante diverge da versão prevista")
            async with self.db.escrita() as conn:
                novos = await registrar_scripts(conn, bib)
                n = 0
                if revisao is not None:
                    await propostas.decidir(
                        conn, pid, propostas.APROVADA, quem, motivo, reavaliacao=revisao
                    )
                else:
                    avaliacao["reversao"] = {"quando": time.time(), "quem": quem, "motivo": motivo}
                    await conn.execute(
                        tabela_propostas.update()
                        .where(tabela_propostas.c.id == pid)
                        .values(avaliacao=avaliacao)
                    )
                if reprocessar:  # também ao voltar: o que só o anterior lia sai da pendência
                    n = await self.pipeline.enfileirar_pendentes(conn, lixo=_de_lixo(bib, [nome]))
                await conn.execute(
                    insert(auditoria).values(
                        quando=time.time(),
                        quem=quem,
                        acao="reverter_proposta" if reverter else "aprovar_proposta",
                        alvo=f"proposta:{pid}",
                        detalhes={
                            "script": f"{nome}@{p['versao']}",
                            "forcado": False,
                            "sha_ativo": esperado,
                            # O que o curador aceitou deixar de trazer (D-150).
                            **(
                                {"perda_aceita": revisao["backtest"]["perde"]}
                                if revisao and not revisao["aprovavel"]
                                else {}
                            ),
                        },
                    )
                )
        except BaseException:
            await self.recuperar_publicacao()
            raise
        self.biblioteca = self.pipeline.biblioteca = bib
        if n:
            self.pipeline.acordar.set()
        self.diario.unlink()
        await sobreposicao.conferir(bib, self.executor)
        self.reler()
        return {
            "id": pid,
            "estado": propostas.APROVADA,
            "arquivo": str(caminho),
            "reprocessados": n,
            "scripts_novos": novos,
            "revertida": reverter,
            "sha_ativo": esperado,
        }
