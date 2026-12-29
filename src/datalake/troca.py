"""A versão que muda o banco trabalha numa cópia (D-294).

Ao subir, se há migração a fazer: copia o banco ao lado, migra a cópia, confere uma contra a outra
e só então troca. O banco de antes fica guardado com a data no nome. Uma falha, uma queda ou uma
migração que perca dado apaga a cópia, e o banco em uso continua como estava. Como a guarda mora
aqui dentro, vale para o ``deploy/atualizar.sh`` e para quem roda ``pull`` e ``up`` à mão.

A volta é o mesmo caminho ao contrário (D-297): a cópia do banco de **agora**, com tudo o que chegou
depois de atualizar, é desfeita até o formato da versão anterior, conferida e posta no lugar.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.engine import URL

from . import __version__
from .auxiliar import ao_lado
from .backup import BackupInvalido, livre, parado, verificar
from .compactado import abrir
from .config import DIA, Settings
from .db import (
    COMO_VOLTAR,
    ESPERA_SEGUNDOS,
    alembic_config,
    current_revision,
    head_revision,
    migrate,
)

log = logging.getLogger(__name__)
MB = 1024 * 1024
# A cópia, e o que ela cresce: refazer as duas maiores tabelas chegou a 1,6 vez o banco.
VEZES, FOLGA = 2, 256 * MB
NO_BANCO = 5  # o processo ocupa no banco umas quatro vezes o que ocupa na auxiliar (medido, D-303)
GUARDADO = 7 * DIA
AMOSTRA = 1_000  # linhas conferidas valor por valor em cada tabela
SEM_ANDAR = 600  # sem sinal por este tempo, a mudança travou
PASSOS, PAGINAS = 100_000, 4_096
EXEMPLOS = 5


class Andamento:
    """O arquivo que diz que a mudança está andando: o ``atualizar.sh`` espera enquanto ele anda."""

    def __init__(self, banco: Path) -> None:
        self.arquivo = banco.with_name(banco.name + ".andamento")
        self.visto = 0.0

    def etapa(self, texto: str) -> None:
        log.info("banco: %s", texto)
        with contextlib.suppress(OSError):  # é só um aviso
            self.arquivo.write_text(texto, encoding="utf-8")

    def __call__(self, *_: Any) -> int:
        if time.monotonic() - self.visto > 5:
            self.visto = time.monotonic()
            with contextlib.suppress(OSError):
                os.utime(self.arquivo)
        return 0  # outro valor interromperia o SQLite

    def agora(self) -> str | None:
        try:
            if self.arquivo.stat().st_mtime > time.time() - SEM_ANDAR:
                return self.arquivo.read_text(encoding="utf-8")
        except OSError:
            pass
        return None


# --- O que esta versão vai mudar ---------------------------------------------------------------


def arquivo(settings: Settings) -> Path | None:
    """O arquivo de verdade: trocar o atalho deixaria o banco novo em outro disco."""
    banco = settings.arquivo_banco
    return banco.resolve() if banco else None


def pendente(settings: Settings) -> tuple[str, str] | None:
    """De que revisão para qual. Nada, quando o banco é novo ou já está na desta versão."""
    from alembic.script import ScriptDirectory
    from alembic.util import CommandError

    banco = arquivo(settings)
    if banco is None or not banco.exists() or not banco.stat().st_size:
        return None
    de, para = current_revision(settings), head_revision(settings)
    if de is None or para is None or de == para:
        return None
    try:
        ScriptDirectory.from_config(alembic_config(settings)).get_revision(de)
    except CommandError as exc:
        raise BackupInvalido(
            f"o banco é de uma versão mais nova que esta (ele está na {de}, e esta vai até a "
            f"{para}). Suba a versão mais nova, ou volte uma cópia de antes dela. {COMO_VOLTAR}"
        ) from exc
    return de, para


def declarado(settings: Settings, de: str, para: str) -> set[str]:
    """O que as migrações do caminho dizem que apagam: ``tabela`` ou ``tabela.coluna``."""
    from alembic.script import ScriptDirectory

    pasta = ScriptDirectory.from_config(alembic_config(settings))
    return {x for r in pasta.iterate_revisions(para, de) for x in getattr(r.module, "apaga", ())}


def espaco(banco: Path, voltando: bool = False) -> tuple[int, int]:
    """Quanto a mudança precisa de disco, e quanto há. O resto de uma queda será apagado antes.
    Voltando, os processos da base auxiliar podem entrar de novo no banco (0039)."""
    usa, sobra = (
        sum(p.stat().st_size for fim in fins if (p := banco.with_name(banco.name + fim)).exists())
        for fins in (("", "-wal"), (".nova", ".nova-journal", ".nova-wal"))
    )
    if voltando and (auxiliar := ao_lado(banco)).exists():
        usa += NO_BANCO * auxiliar.stat().st_size
    return VEZES * usa + FOLGA, shutil.disk_usage(banco.parent).free + sobra


# --- Conferir a cópia --------------------------------------------------------------------------


def perdas_da_ficha(velha: dict[str, Any], nova: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Os campos e listas que sumiram, e as listas que encolheram."""
    agora = nova.get("campos", {})
    perdidos = [c for c in velha.get("campos", {}) if c not in agora]
    menores = []
    for lista, itens in velha.get("listas", {}).items():
        restam = len(nova.get("listas", {}).get(lista, []))
        if itens and not restam:
            perdidos.append(lista)
        elif restam < len(itens):
            menores.append(f"{lista}: {len(itens)} -> {restam}")
    return perdidos, menores


def _so_leitura(banco: Path, andamento: Any = None) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{banco}?mode=ro", uri=True, timeout=ESPERA_SEGUNDOS)
    if andamento:
        conn.set_progress_handler(andamento, PASSOS)
    return conn


def _tabelas(conn: sqlite3.Connection) -> dict[str, bool]:
    """Nome e se tem ``rowid``. O índice de texto é refeito a partir das tabelas: fica de fora."""
    lidas = conn.execute(
        "SELECT name, wr FROM pragma_table_list WHERE schema = 'main' AND type = 'table' "
        "AND name NOT LIKE 'sqlite~_%' ESCAPE '~' AND name != 'alembic_version' ORDER BY name"
    )
    return {nome: not sem for nome, sem in lidas}


def _colunas(conn: sqlite3.Connection, tabela: str) -> tuple[list[str], list[str]]:
    """Todas, e as que identificam a linha."""
    lidas = conn.execute("SELECT name, pk FROM pragma_table_info(?)", (tabela,)).fetchall()
    return [n for n, _ in lidas], [n for n, pk in sorted(lidas, key=lambda x: x[1]) if pk]


def _amostra(
    conn: sqlite3.Connection, tabela: str, colunas: str, com_rowid: bool
) -> Iterator[tuple[Any, ...]]:
    """Linhas espalhadas do começo ao fim. Tabela pequena entra inteira."""
    if not com_rowid:
        yield from conn.execute(f'SELECT {colunas} FROM "{tabela}" LIMIT {AMOSTRA}')  # noqa: S608
        return
    lidos = conn.execute(f'SELECT min(rowid), max(rowid) FROM "{tabela}"')  # noqa: S608
    primeiro, fim = lidos.fetchone()
    if primeiro is None:
        return
    passo, proximo = max((fim - primeiro + 1) // AMOSTRA, 1), primeiro
    um = f'SELECT rowid, {colunas} FROM "{tabela}" WHERE rowid >= ? ORDER BY rowid LIMIT 1'  # noqa: S608
    while proximo <= fim:
        rowid, *linha = conn.execute(um, (proximo,)).fetchone()
        yield tuple(linha)
        proximo = max(proximo + passo, rowid + 1)


def conferir(
    antes: Path, depois: Path, apaga: set[str] | None = None, andamento: Any = None
) -> list[str]:
    """O que a mudança perdeu sem dizer que ia perder. Lista vazia: pode trocar.

    Todas as tabelas, colunas e contagens; e uma amostra de linhas, em que um valor não pode ter
    ficado vazio. O que muda de valor é o trabalho normal de uma migração."""
    apaga, faltas = apaga or set(), []
    with (
        closing(_so_leitura(antes, andamento)) as a,
        closing(_so_leitura(depois, andamento)) as d,
    ):
        novas = _tabelas(d)
        for tabela, com_rowid in _tabelas(a).items():
            if tabela in apaga:
                continue
            if tabela not in novas:
                faltas.append(f"a tabela {tabela} sumiu")
                continue
            contar = f'SELECT count(*) FROM "{tabela}"'  # noqa: S608
            havia, ha = (c.execute(contar).fetchone()[0] for c in (a, d))
            if ha < havia:
                faltas.append(f"{tabela} tinha {havia} linhas e ficou com {ha}")
                continue
            colunas, chave = _colunas(a, tabela)
            restam = set(_colunas(d, tabela)[0])
            for c in colunas:
                if c not in restam and f"{tabela}.{c}" not in apaga:
                    faltas.append(f"a coluna {tabela}.{c} sumiu")
            if any(c not in restam for c in chave):
                continue  # já dito acima, ou declarado
            faltas += _linhas(a, d, tabela, colunas, chave, restam, com_rowid, apaga)
    return faltas


def _linhas(
    a: sqlite3.Connection,
    d: sqlite3.Connection,
    tabela: str,
    colunas: list[str],
    chave: list[str],
    restam: set[str],
    com_rowid: bool,
    apaga: set[str],
) -> list[str]:
    ver = [c for c in colunas if c in restam and f"{tabela}.{c}" not in apaga]
    quem = chave or ["rowid"]
    nomes = ", ".join(f'"{c}"' if c != "rowid" else c for c in (*quem, *ver))
    onde = " AND ".join(f'"{c}" IS ?' if c != "rowid" else "rowid = ?" for c in quem)
    achar = f'SELECT {nomes} FROM "{tabela}" WHERE {onde}'  # noqa: S608
    vazios: Counter[str] = Counter()
    for linha in _amostra(a, tabela, nomes, com_rowid):
        nova = d.execute(achar, linha[: len(quem)]).fetchone()
        if nova is None:
            vazios["uma linha inteira"] += 1
            continue
        for c, era, ficou in zip(ver, linha[len(quem) :], nova[len(quem) :], strict=True):
            if era not in (None, "", b"") and ficou in (None, "", b""):
                vazios[c] += 1
            elif (tabela, c) == ("entidades", "consolidado") and era != ficou:
                for campo in perdas_da_ficha(*(json.loads(abrir(x)) or {} for x in (era, ficou)))[
                    0
                ]:
                    vazios[f"{c}, {campo}"] += 1
    return [f"{tabela}: {n} da amostra perderam {c}" for c, n in vazios.items()]


# --- A troca -----------------------------------------------------------------------------------


def guardados(banco: Path) -> list[Path]:
    """Os bancos de antes de cada mudança, do mais novo para o mais velho."""
    return sorted(banco.parent.glob(f"{banco.name}.anterior-*"), reverse=True)


def apagar_vencidos(settings: Settings, agora: float | None = None) -> list[str]:
    """O banco de antes ocupa o mesmo que o de agora: sai depois de uma semana."""
    banco = arquivo(settings)
    limite = (time.time() if agora is None else agora) - GUARDADO
    saem = [p for p in guardados(banco) if p.stat().st_ctime < limite] if banco else []
    for p in saem:
        p.unlink()
        log.info("banco de antes da atualização apagado, com uma semana: %s", p.name)
    return [p.name for p in saem]


def _apagar(banco: Path) -> None:
    for fim in ("", "-journal", "-wal", "-shm"):
        banco.with_name(banco.name + fim).unlink(missing_ok=True)


def _versao_de_antes(banco: Path) -> str | None:
    with contextlib.suppress(sqlite3.DatabaseError), closing(_so_leitura(banco)) as conn:
        sql = "SELECT alvo FROM auditoria WHERE acao = 'versao' ORDER BY id DESC LIMIT 1"
        linha = conn.execute(sql).fetchone()
        return linha[0] if linha else None
    return None


def _como_seguir(banco: Path, voltando: bool = False) -> str:
    if voltando:
        return "O banco não foi tocado: esta versão continua podendo subir"
    tag = _versao_de_antes(banco) or "a versão que estava no ar"
    return (
        "O banco não foi tocado. Para voltar à versão de antes, na pasta deploy: "
        f"`DATALAKE_TAG={tag} docker compose -f compose.producao.yaml up -d`"
    )


def atualizar(settings: Settings, insistir: bool = False) -> str | None:
    """Deixa o banco na revisão desta versão. Devolve onde o de antes ficou guardado, se mudou.

    A cópia recusada não é refeita a cada reinício do contêiner: ``insistir`` tenta de novo."""
    mudanca, banco = pendente(settings), arquivo(settings)
    if mudanca is None or banco is None:
        if banco is not None:  # caiu logo depois de trocar
            Andamento(banco).arquivo.unlink(missing_ok=True)
        migrate(settings)
        return None
    recusa = banco.with_name(banco.name + ".recusada")
    marca = {"versao": __version__, "de": mudanca[0], "para": mudanca[1]}
    if not insistir and recusa.exists():
        lida = json.loads(recusa.read_text(encoding="utf-8"))
        if {k: lida.get(k) for k in marca} == marca:
            raise BackupInvalido(lida["motivo"])
    recusa.unlink(missing_ok=True)
    andamento = Andamento(banco)
    nova = banco.with_name(banco.name + ".nova")
    try:
        return _trocar(settings, banco, nova, mudanca, andamento)
    except _Recusada as exc:
        motivo = f"esta versão não subiu: {exc}. {_como_seguir(banco)}"
        recusa.write_text(json.dumps(marca | {"motivo": motivo}, ensure_ascii=False), "utf-8")
        raise BackupInvalido(motivo) from exc
    finally:
        _apagar(nova)
        andamento.arquivo.unlink(missing_ok=True)


class _Recusada(RuntimeError):
    """A versão, e não a hora, é o problema: repetir daria no mesmo."""


def _trocar(
    settings: Settings,
    banco: Path,
    nova: Path,
    mudanca: tuple[str, str],
    andamento: Andamento,
    sai: set[str] | None = None,
) -> str:
    """``sai``: é uma volta, e isto é o que a versão anterior não guarda. O banco de antes da
    atualização fica: se o defeito foi da migração, só ele está limpo."""
    voltando = sai is not None
    inicio, (de, para) = time.monotonic(), mudanca
    _apagar(nova)  # resto de uma queda
    for p in guardados(banco):
        if p.samefile(banco):  # caiu entre guardar e trocar
            p.unlink()
    precisa, ha = espaco(banco, voltando)
    if ha < precisa and not voltando and (velhos := guardados(banco)):
        for p in velhos:
            p.unlink()
        log.warning("banco: apaguei o guardado da atualização anterior, para caber esta")
        precisa, ha = espaco(banco)
    if ha < precisa:
        raise BackupInvalido(
            f"mudar o banco precisa de {precisa / MB:.0f} MB livres em disco; há "
            f"{ha / MB:.0f} MB. Libere espaço e tente de novo. {_como_seguir(banco, voltando)}"
        )
    try:
        parado(banco)
    except BackupInvalido as exc:
        raise BackupInvalido(
            "esta versão muda o banco, e outro programa está com ele aberto: outro contêiner do "
            "datalake ou um comando rodando. Feche-o; o serviço tenta de novo sozinho"
            if not voltando
            else "o serviço está no ar: pare o datalake e repita"
        ) from exc
    # Daqui até a troca ninguém grava no banco: o que chegasse agora se perderia.
    with closing(sqlite3.connect(banco, timeout=ESPERA_SEGUNDOS, isolation_level=None)) as trava:
        trava.execute("BEGIN IMMEDIATE")
        tamanho = banco.stat().st_size / MB
        andamento.etapa(f"copiando {tamanho:.0f} MB antes de mudar da {de} para a {para}")
        try:
            with closing(_so_leitura(banco)) as era, closing(sqlite3.connect(nova)) as copia:
                copia.execute("PRAGMA synchronous=OFF")
                era.backup(copia, pages=PAGINAS, progress=andamento)
            shutil.copymode(banco, nova)
            andamento.etapa(f"mudando a cópia da {de} para a {para}")
            url = URL.create("sqlite+aiosqlite", database=str(nova)).render_as_string()
            copia_de = settings.model_copy(update={"database_url": url})
            migrate(copia_de, para, avulsa=andamento, descer=voltando)
            andamento.etapa("conferindo a cópia")
            verificar(nova, andamento)
            apaga = declarado(settings, de, para) if sai is None else sai
            faltas = conferir(banco, nova, apaga, andamento)
        except Exception as exc:
            if "disk is full" in str(exc) or getattr(exc, "errno", None) == errno.ENOSPC:
                raise BackupInvalido(
                    f"o disco encheu no meio. {_como_seguir(banco, voltando)}"
                ) from exc
            _sem_defeito(banco, andamento)
            nome = "" if isinstance(exc, BackupInvalido) else f"{type(exc).__name__}: "
            raise _Recusada(f"a mudança do banco falhou ({nome}{str(exc)[:500]})") from exc
        if faltas:
            resto = f" e mais {len(faltas) - EXEMPLOS}" if len(faltas) > EXEMPLOS else ""
            raise _Recusada(f"a mudança perderia dado: {'; '.join(faltas[:EXEMPLOS])}{resto}")
        with nova.open("rb+") as f:
            os.fsync(f.fileno())
        velhos = [] if voltando else guardados(banco)
        guardado = livre(banco, "anterior")
        try:
            os.link(banco, guardado)  # na hora, e sem instante nenhum sem banco
        except OSError:  # disco que não aceita dois nomes para o mesmo arquivo
            shutil.copy2(banco, guardado)
        os.replace(nova, banco)
        pasta = os.open(banco.parent, os.O_RDONLY)
        try:
            os.fsync(pasta)
        finally:
            os.close(pasta)
    for p in velhos:
        p.unlink(missing_ok=True)
    log.info(
        "banco: mudou da %s para a %s em %.0f s. O de antes está em %s, por uma semana",
        *(de, para, time.monotonic() - inicio, guardado.name),
    )
    return str(guardado)


def _sem_defeito(banco: Path, andamento: Andamento) -> None:
    """A culpa pode ser do banco, e não da versão: aí quem resolve é a cópia de segurança."""
    try:
        verificar(banco, andamento)
    except (BackupInvalido, sqlite3.DatabaseError) as exc:
        raise BackupInvalido(f"a base está com defeito. {COMO_VOLTAR}") from exc


# --- A volta (D-297) ---------------------------------------------------------------------------

# De antes de a versão anotar na auditoria em que formato deixou o banco.
SEM_ANOTAR = {"0.51.0": "0036", "0.52.0": "0037", "0.53.0": "0037", "0.54.0": "0037"}


@dataclass(frozen=True)
class Volta:
    versao: str | None  # nada, quando se pediu a revisão
    de: str
    para: str
    sai: dict[str, int]  # tabela ou coluna que a versão anterior não tem, e quantas linhas a usam

    @property
    def muda(self) -> bool:
        return self.de != self.para


def _registro(banco: Path) -> list[tuple[int, str, dict[str, Any]]]:
    """As versões que já subiram aqui, da mais nova para a mais velha."""
    sql = "SELECT id, alvo, detalhes FROM auditoria WHERE acao = 'versao' ORDER BY id DESC"
    with closing(_so_leitura(banco)) as conn:
        return [(i, v, json.loads(d or "{}")) for i, v, d in conn.execute(sql)]


def planejar_volta(settings: Settings, pedida: str | None = None) -> Volta:
    """Para onde o banco volta e o que não cabe lá. ``pedida``: a versão (``0.54.0``) ou a revisão
    (``0037``); sem ela, a versão que estava no ar antes desta. Só lê."""
    banco = arquivo(settings)
    if banco is None or not banco.exists():
        raise BackupInvalido("não há banco SQLite em arquivo para voltar")
    de = current_revision(settings)
    if de is None:
        raise BackupInvalido("o banco está vazio: não há o que voltar")
    versoes = _registro(banco)
    versao = (pedida or "").removeprefix("v") or next(
        (v for _, v, _ in versoes if v != __version__), None
    )
    if versao is None:
        raise BackupInvalido("não sei que versão estava no ar antes desta: diga qual")
    revisoes = {r.revision for r in _caminho(settings, de)}
    if re.fullmatch(r"\d{4}", versao):
        para, versao = versao, None
    else:
        anotada = next((d.get("banco") for _, v, d in versoes if v == versao), None)
        para = anotada or SEM_ANOTAR.get(versao, "")
    if not para:
        raise BackupInvalido(
            f"não sei em que formato a versão {versao} deixa o banco: ela não subiu aqui. Diga a "
            "revisão, que está na linha Banco das notas da versão"
        )
    if para not in revisoes:
        raise BackupInvalido(f"o banco está na {de}, e a {para} não vem antes dela")
    return Volta(versao, de, para, {} if de == para else _o_que_sai(settings, banco, para))


def _caminho(settings: Settings, ate: str) -> list[Any]:
    from alembic.script import ScriptDirectory

    return list(ScriptDirectory.from_config(alembic_config(settings)).iterate_revisions(ate, None))


def _o_que_sai(settings: Settings, banco: Path, para: str) -> dict[str, int]:
    """Compara com um banco vazio no formato de lá, e não com o que o ``downgrade`` diz que faz."""
    with tempfile.TemporaryDirectory(prefix="datalake-volta-") as pasta:
        vazio = Path(pasta) / "vazio.db"
        url = URL.create("sqlite+aiosqlite", database=str(vazio)).render_as_string()
        migrate(settings.model_copy(update={"database_url": url}), para)
        sai = {}
        with closing(_so_leitura(banco)) as a, closing(_so_leitura(vazio)) as v:
            la = _tabelas(v)
            for tabela in _tabelas(a):
                if tabela not in la:
                    contar = f'SELECT count(*) FROM "{tabela}"'  # noqa: S608
                    sai[tabela] = a.execute(contar).fetchone()[0]
                    continue
                restam = set(_colunas(v, tabela)[0])
                for c in (c for c in _colunas(a, tabela)[0] if c not in restam):
                    contar = f'SELECT count("{c}") FROM "{tabela}"'  # noqa: S608
                    sai[f"{tabela}.{c}"] = a.execute(contar).fetchone()[0]
    return sai


def voltar(settings: Settings, plano: Volta) -> str | None:
    """Põe o banco no formato da versão anterior, com o serviço parado. Devolve onde ficou o de
    agora, se mudou."""
    banco = arquivo(settings)
    assert banco is not None  # o plano já conferiu
    if not plano.muda:
        parado(banco)
        _devolver_scripts(settings, banco, plano.versao)
        return None
    andamento, nova = Andamento(banco), banco.with_name(banco.name + ".nova")
    try:
        guardado = _trocar(
            settings, banco, nova, (plano.de, plano.para), andamento, sai=set(plano.sai)
        )
    except _Recusada as exc:
        raise BackupInvalido(f"não voltei: {exc}. {_como_seguir(banco, voltando=True)}") from exc
    finally:
        _apagar(nova)
        andamento.arquivo.unlink(missing_ok=True)
    _devolver_scripts(settings, banco, plano.versao)
    return guardado


def _devolver_scripts(settings: Settings, banco: Path, versao: str | None) -> None:
    """O script local que a versão nova aposentou (D-293): a anterior ainda precisa dele."""
    subiu = [i for i, v, _ in _registro(banco) if v == versao]
    if not subiu:
        return
    sql = (
        "SELECT alvo, json_extract(detalhes, '$.arquivo') FROM auditoria WHERE quem = 'sistema' "
        "AND acao = 'arquivar_script_local' AND id > ? ORDER BY id DESC"
    )
    with closing(_so_leitura(banco)) as conn:
        arquivados = conn.execute(sql, (subiu[0],)).fetchall()
    for alvo, nome in arquivados:
        guardado = settings.pacote_local / "arquivados" / str(nome)
        lugar = settings.pacote_local / "scripts" / f"{alvo.partition('@')[0]}.py"
        if guardado.is_file() and not lugar.exists():
            shutil.copy2(guardado, lugar)
            log.info("script local %s devolvido: a versão anterior não o traz", lugar.name)
