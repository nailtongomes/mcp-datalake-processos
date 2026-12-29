"""Base auxiliar: para onde vai o processo que ninguém usa (D-303 a D-305).

Um segundo arquivo SQLite, ao lado do banco, com um pacote compactado por processo: as capturas, as
versões limpas, a trilha, o que falta e a ficha inteira. No banco ficam o número, as partes, o
resumo, as etiquetas e as anotações: listar, filtrar e achar por nome não mudam.

Aqui fica só o arquivo; quem vai e quem volta está em ``guardados``. Nada se apaga na volta: a cópia
fica até o processo ser guardado de novo. Cair no meio, ou restaurar um banco mais velho, deixa
cópia repetida, e nunca um buraco.
"""

from __future__ import annotations

import asyncio
import json
import lzma
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

DEMAIS = 50_000  # processos antigos com as mesmas palavras: a busca pede uma palavra a mais
POR_PARTE = 512 * 1024**2  # bytes de pacotes em cada parte da cópia de fora
# Cada processo é pequeno: dicionário maior só gastaria memória.
FILTROS = [{"id": lzma.FILTER_LZMA2, "preset": 1, "dict_size": 1 << 20}]
ESQUEMA = """
CREATE TABLE IF NOT EXISTS processos (
    id INTEGER PRIMARY KEY, entidade TEXT NOT NULL UNIQUE, gravado_em REAL NOT NULL,
    envios TEXT NOT NULL, indexado INTEGER NOT NULL, pacote BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS ix_processos_envios ON processos (envios) WHERE envios != '';
CREATE INDEX IF NOT EXISTS ix_processos_gravado ON processos (gravado_em);
CREATE INDEX IF NOT EXISTS ix_processos_sem_indice ON processos (id) WHERE NOT indexado;
CREATE TABLE IF NOT EXISTS eventos (
    id INTEGER NOT NULL, quando REAL NOT NULL, entidade TEXT, gravado_em REAL NOT NULL,
    dados TEXT NOT NULL, PRIMARY KEY (id, quando)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_eventos_entidade ON eventos (entidade);
CREATE INDEX IF NOT EXISTS ix_eventos_gravado ON eventos (gravado_em);
CREATE TABLE IF NOT EXISTS mudou (n INTEGER NOT NULL);
INSERT INTO mudou SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM mudou);
"""
FTS = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS textos_fts USING fts5(publicacoes, andamentos, arquivos, "
    "content='', contentless_delete=1, tokenize='unicode61 remove_diacritics 2')"
)


def ao_lado(banco: Path) -> Path:
    """A cópia que a atualização prepara (``datalake.db.nova``) usa a mesma do banco."""
    return banco.with_name(f"{banco.name.split('.')[0]}-auxiliar.db")


class AuxiliarFora(RuntimeError):
    """O processo está na base auxiliar, e ela não abre."""

    def __init__(self, motivo: object) -> None:
        super().__init__(
            "a parte antiga deste processo está na base auxiliar, que não abriu agora. O resto da "
            f"base funciona. Avise quem cuida do Datalake ({motivo})"
        )


class Auxiliar:
    """O arquivo. Uma conexão só, com trava: cada leitura leva uma fração de milissegundo."""

    def __init__(self, caminho: Path | None) -> None:
        self.caminho = caminho
        self._conn: sqlite3.Connection | None = None
        self._trava = threading.RLock()
        self.tem = True  # há processo guardado? ``False`` só depois de conferir: poupa a consulta
        self.faltam = 0  # guardados sem cópia aqui, na última conferência
        self.defeito: str | None = None  # da última leitura
        self.erro_da_copia: str | None = None
        self.vez = asyncio.Lock()  # uma rodada de guardar por vez
        self.em_leitura: set[str] | None = None  # abertos durante a leva: não vão nela

    def lendo(self, entidade: str) -> None:
        """A leitura só chega ao banco no minuto seguinte (D-301): a leva não espera por ela."""
        if self.em_leitura is not None:
            self.em_leitura.add(entidade)

    @property
    def existe(self) -> bool:
        return self._conn is not None or (self.caminho is not None and self.caminho.is_file())

    def _aberta(self, criar: bool = False) -> sqlite3.Connection:
        if self._conn is None:
            if self.caminho is None or not (criar or self.caminho.is_file()):
                raise FileNotFoundError("o arquivo não existe")
            conn = sqlite3.connect(self.caminho, timeout=30, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            if criar:
                conn.executescript(ESQUEMA)
                conn.execute(FTS)
            self._conn = conn
        return self._conn

    def _ler(self, sql: str, *valores: Any) -> list[Any]:
        try:
            with self._trava:
                lidas = self._aberta().execute(sql, valores).fetchall()
        except (sqlite3.Error, OSError) as exc:
            self.defeito = str(exc)
            raise AuxiliarFora(exc) from exc
        self.defeito = None
        return lidas

    def _gravar(self, passo: Callable[[sqlite3.Connection], Any]) -> None:
        with self._trava:
            conn = self._aberta(criar=True)
            with conn:
                passo(conn)
                conn.execute("UPDATE mudou SET n = n + 1")

    def close(self) -> None:
        with self._trava:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # --- Um processo ---------------------------------------------------------------------------

    def texto(self, entidade: str) -> str:
        """O pacote do processo, como foi guardado."""
        achado = self._ler("SELECT pacote FROM processos WHERE entidade = ?", entidade)
        if not achado:
            raise AuxiliarFora(f"não há cópia de {entidade}")
        try:
            return lzma.decompress(achado[0][0]).decode()
        except (lzma.LZMAError, UnicodeDecodeError) as exc:
            raise AuxiliarFora(exc) from exc

    def ficha(self, entidade: str) -> str:
        """O consolidado, para quem lê a coluna no banco e acha a marca."""
        consolidado: str = json.loads(self.texto(entidade))["consolidado"]
        return consolidado

    def eventos(self, entidade: str) -> list[dict[str, Any]]:
        """O que passou do prazo da trilha (D-66) e veio para cá."""
        lidas = self._ler("SELECT dados FROM eventos WHERE entidade = ? ORDER BY id", entidade)
        return [json.loads(d) for (d,) in lidas]

    def guardar(self, pacotes: dict[str, str], indices: dict[str, dict[str, str]]) -> None:
        agora = time.time()
        prontos = [
            (nome, agora, _envios(t), lzma.compress(t.encode(), filters=FILTROS))
            for nome, t in pacotes.items()
        ]

        def passo(conn: sqlite3.Connection) -> None:
            for nome, *resto in prontos:
                # Linha nova, e não a de antes: a cópia de fora leva só o que tem data nova.
                _tirar(conn, nome)
                cur = conn.execute(
                    "INSERT INTO processos (entidade, gravado_em, envios, indexado, pacote) "
                    "VALUES (?, ?, ?, 1, ?)",
                    (nome, *resto),
                )
                _indexar(conn, cur.lastrowid, indices[nome])

        self._gravar(passo)

    def guardar_eventos(self, linhas: Sequence[dict[str, Any]]) -> None:
        agora = time.time()
        valores = [
            (x["id"], x["quando"], x["entidade"], agora, json.dumps(x, ensure_ascii=False))
            for x in linhas
        ]
        sql = "INSERT OR REPLACE INTO eventos VALUES (?, ?, ?, ?, ?)"
        self._gravar(lambda conn: conn.executemany(sql, valores))

    def esquecer(self, entidade: str) -> None:
        """O processo retirado a pedido (D-276) sai daqui também."""

        def passo(conn: sqlite3.Connection) -> None:
            _tirar(conn, entidade)
            conn.execute("DELETE FROM eventos WHERE entidade = ?", (entidade,))

        if self.existe:
            self._gravar(passo)

    # --- Procurar ------------------------------------------------------------------------------

    def procurar(self, expressao: str) -> list[str]:
        """Os processos cujos textos têm as palavras. Só para juntar à busca de quem pediu."""
        if not self.existe:
            return []
        achados = self._ler(
            "SELECT entidade FROM processos WHERE id IN "
            "(SELECT rowid FROM textos_fts WHERE textos_fts MATCH ? LIMIT ?)",
            expressao,
            DEMAIS + 1,
        )
        if len(achados) > DEMAIS:
            raise ValueError(
                "essas palavras aparecem em processos antigos demais: acrescente uma palavra ou "
                "procure sem os antigos"
            )
        return [n for (n,) in achados]

    def da_remessa(self, codigo: str) -> list[str]:
        """Os processos guardados com captura desta remessa (D-187)."""
        if not self.existe:
            return []
        sql = "SELECT entidade FROM processos WHERE envios != '' AND instr(envios, ?)"
        return [n for (n,) in self._ler(sql, f" {codigo} ")]

    def sem_copia(self, nomes: Sequence[str]) -> list[str]:
        marcas = ",".join("?" * len(nomes))
        sql = f"SELECT entidade FROM processos WHERE entidade IN ({marcas})"  # noqa: S608
        tem = {n for (n,) in self._ler(sql, *nomes)}
        return [n for n in nomes if n not in tem]

    def indexar_atrasados(self, colunas: Callable[[dict[str, Any]], dict[str, str]]) -> int:
        """A cópia que voltou de fora vem sem o índice das palavras: ele é refeito aqui."""
        feitos = 0
        sem = "SELECT id, entidade FROM processos WHERE NOT indexado ORDER BY id LIMIT 200"
        while self.existe and (lidos := self._ler(sem)):
            indices = [(i, colunas(json.loads(self.texto(n)))) for i, n in lidos]

            def passo(conn: sqlite3.Connection, indices: list[Any] = indices) -> None:
                for i, colunas_dele in indices:
                    _indexar(conn, i, colunas_dele)
                    conn.execute("UPDATE processos SET indexado = 1 WHERE id = ?", (i,))

            self._gravar(passo)
            feitos += len(lidos)
        return feitos

    # --- Cópias --------------------------------------------------------------------------------

    @property
    def copia(self) -> Path | None:
        """A cópia local. Fica fora do nome das cópias do banco: tem regra própria."""
        return (
            None if self.caminho is None else self.caminho.with_name(self.caminho.name + ".copia")
        )

    def copiar(self) -> dict[str, Any] | None:
        """Refaz a cópia local, se algo mudou desde a última. Confere antes de trocar."""
        from .backup import PASSOS, AosPoucos

        if not self.existe or self.caminho is None or self.copia is None:
            return None
        inicio, agora = time.time(), self._ler("SELECT n FROM mudou")[0][0]
        if _mudou(self.copia) == agora:
            return None
        precisa = 1.1 * self.caminho.stat().st_size
        if shutil.disk_usage(self.copia.parent).free < precisa:
            raise OSError(f"faltam {precisa / 1e6:.0f} MB livres para copiar a base auxiliar")
        parcial = self.copia.with_name(self.copia.name + ".parcial")
        parcial.unlink(missing_ok=True)
        try:
            with closing(sqlite3.connect(self.caminho, timeout=30)) as conn:
                conn.set_progress_handler(AosPoucos(parcial), PASSOS)
                conn.execute("VACUUM INTO ?", (str(parcial),))
            conferir_arquivo(parcial)
            with parcial.open("rb+") as f:
                os.fsync(f.fileno())
            os.replace(parcial, self.copia)
        finally:
            parcial.unlink(missing_ok=True)
        return {
            "bytes": self.copia.stat().st_size,
            "segundos": round(time.time() - inicio, 2),
        }

    def repor(self) -> bool:
        """O arquivo sumiu e há cópia: ela volta ao lugar. Nunca passa por cima do que existe."""
        if self.existe or self.caminho is None or self.copia is None or not self.copia.is_file():
            return False
        conferir_arquivo(self.copia)
        parcial = self.caminho.with_name(self.caminho.name + ".parcial")
        shutil.copy2(self.copia, parcial)
        os.replace(parcial, self.caminho)
        return True

    def exportar(self, pasta: Path, desde: float) -> Iterator[Path]:
        """O que mudou depois de ``desde``, em partes, para a cópia de fora (D-138)."""
        if not self.existe:
            return
        novos = self._ler(
            "SELECT id, length(pacote) FROM processos WHERE gravado_em > ? ORDER BY gravado_em, id",
            desde,
        )
        parte = pasta / "auxiliar.db"
        ids: list[int] = []
        soma, primeira = 0, True
        for i, tamanho in [*novos, (None, 0)]:
            if i is None or soma + tamanho > POR_PARTE:
                if ids or (primeira and self._ler(NOVOS_EVENTOS, desde)):
                    self._exportar(parte, ids, desde if primeira else None)
                    yield parte
                ids, soma, primeira = [], 0, False
            if i is not None:
                ids.append(i)
                soma += tamanho

    def _exportar(self, parte: Path, ids: list[int], eventos_desde: float | None) -> None:
        parte.unlink(missing_ok=True)
        assert self.caminho is not None
        with closing(sqlite3.connect(parte, isolation_level=None)) as conn:
            conn.executescript(ESQUEMA)
            conn.execute("ATTACH ? AS de", (str(self.caminho),))
            conn.execute("BEGIN")
            for i in range(0, len(ids), 500):
                lote = ids[i : i + 500]
                conn.execute(
                    f"INSERT INTO processos SELECT id, entidade, gravado_em, envios, 0, pacote "  # noqa: S608
                    f"FROM de.processos WHERE id IN ({','.join('?' * len(lote))})",
                    lote,
                )
            if eventos_desde is not None:
                conn.execute(
                    "INSERT INTO eventos SELECT * FROM de.eventos WHERE gravado_em > ?",
                    (eventos_desde,),
                )
            conn.execute("COMMIT")
            conn.execute("DETACH de")

    def juntar(self, parte: Path) -> int:
        """Traz uma parte da cópia de fora. O que já está aqui e é mais novo fica."""
        conferir_arquivo(parte)
        with self._trava:
            conn = self._aberta(criar=True)
            conn.execute("ATTACH ? AS de", (str(parte),))
            try:
                with conn:
                    velhos = conn.execute(
                        "SELECT p.entidade FROM processos p JOIN de.processos d USING (entidade) "
                        "WHERE d.gravado_em > p.gravado_em"
                    ).fetchall()
                    for (nome,) in velhos:
                        _tirar(conn, nome)
                    juntos = conn.execute(
                        "INSERT OR IGNORE INTO processos "
                        "(entidade, gravado_em, envios, indexado, pacote) "
                        "SELECT entidade, gravado_em, envios, 0, pacote FROM de.processos"
                    ).rowcount
                    conn.execute("INSERT OR IGNORE INTO eventos SELECT * FROM de.eventos")
                    conn.execute("UPDATE mudou SET n = n + 1")
            finally:
                conn.execute("DETACH de")
        return juntos

    def situacao(self) -> dict[str, Any]:
        """Para a telemetria, que é pública: números e sim ou não. O motivo fica no log."""
        a = self.caminho
        arquivos = [a, a.with_name(a.name + "-wal")] if a else []
        return {
            "bytes": sum(p.stat().st_size for p in arquivos if p.exists()),
            "faltam": self.faltam,
            "com_defeito": self.defeito is not None,
            "copia_falhou": self.erro_da_copia is not None,
        }


NOVOS_EVENTOS = "SELECT 1 FROM eventos WHERE gravado_em > ? LIMIT 1"


def _tirar(conn: sqlite3.Connection, entidade: str) -> None:
    for (i,) in conn.execute("SELECT id FROM processos WHERE entidade = ?", (entidade,)).fetchall():
        conn.execute("DELETE FROM textos_fts WHERE rowid = ?", (i,))
        conn.execute("DELETE FROM processos WHERE id = ?", (i,))


def _indexar(conn: sqlite3.Connection, numero: int | None, colunas: dict[str, str]) -> None:
    conn.execute(
        "INSERT INTO textos_fts (rowid, publicacoes, andamentos, arquivos) VALUES (?, ?, ?, ?)",
        (numero, colunas["publicacoes"], colunas["andamentos"], colunas["arquivos"]),
    )


def _envios(pacote: str) -> str:
    codigos = sorted({b["envio"] for b in json.loads(pacote)["brutos"] if b["envio"]})
    return f" {' '.join(codigos)} " if codigos else ""


def _mudou(arquivo: Path) -> int | None:
    if not arquivo.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"file:{arquivo}?mode=ro", uri=True)) as conn:
            n: int = conn.execute("SELECT n FROM mudou").fetchone()[0]
            return n
    except sqlite3.Error:
        return None


def conferir_arquivo(arquivo: Path) -> None:
    with closing(sqlite3.connect(f"file:{arquivo}?mode=ro", uri=True)) as conn:
        dito = conn.execute("PRAGMA quick_check").fetchone()[0]
    if dito != "ok":
        raise sqlite3.DatabaseError(f"a cópia da base auxiliar tem defeito: {dito}")
