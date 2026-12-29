"""A versão que muda o banco trabalha numa cópia (D-294): o banco em uso nunca paga por um erro."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections import namedtuple
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from datalake import backup, cli, db, troca
from datalake.config import Settings, get_settings
from datalake.db import current_revision, head_revision, migrate
from datalake.troca import atualizar, conferir

from .test_sucessor import _banco

ANTES = "0036"  # a última antes da que preenche ``visto_em``
Mudar = Callable[[str], None]


@pytest.fixture
def velho(settings: Settings) -> Path:
    """Um banco com dados, na revisão da versão anterior."""
    migrate(settings, ANTES)
    banco = _banco(settings, 40)
    with contextlib.closing(sqlite3.connect(banco)) as conn, conn:
        ficha = {"campos": {"classe": {"valor": "Ação"}}, "listas": {"partes": [1, 2]}}
        conn.executemany(
            "INSERT INTO entidades (entidade, registros, conflitos, regras_sha, atualizado_em, "
            "fontes, tipos, busca, consolidado) VALUES (?, 1, 0, 'r', 1.0, '[]', '[]', ?, ?)",
            [(f"e{n}", f"parte {n}", json.dumps(ficha)) for n in range(20)],
        )
        conn.execute(
            "INSERT INTO auditoria (quando, quem, acao, alvo, detalhes) "
            "VALUES (1.0, 'sistema', 'versao', '0.51.0', '{}')"
        )
    return banco


@pytest.fixture
def na_mudanca(monkeypatch: pytest.MonkeyPatch) -> Mudar:
    """Faz a migração desta versão rodar também o comando dado, como uma escrita com defeito."""

    def armar(sql: str) -> None:
        def com_defeito(s: Settings, *a: Any, **kw: Any) -> None:
            migrate(s, *a, **kw)
            with contextlib.closing(sqlite3.connect(str(s.arquivo_banco))) as conn, conn:
                conn.execute(sql)

        monkeypatch.setattr(troca, "migrate", com_defeito)

    return armar


def retrato(banco: Path) -> list[str]:
    """Tudo o que há dentro, em texto."""
    with contextlib.closing(sqlite3.connect(f"file:{banco}?mode=ro", uri=True)) as conn:
        return list(conn.iterdump())


def sobras(banco: Path) -> set[str]:
    """O que ficou ao lado do banco, sem contar o próprio e os arquivos que o SQLite usa."""
    return {
        p.name.removeprefix(banco.name).partition("-")[0]
        for p in banco.parent.glob(f"{banco.name}.*")
    }


def test_muda_uma_copia_e_guarda_o_de_antes(settings: Settings, velho: Path) -> None:
    antes = retrato(velho)
    guardado = atualizar(settings)
    assert guardado is not None and retrato(Path(guardado)) == antes
    assert current_revision(settings) == head_revision(settings)
    assert backup.verificar(velho)["brutos"] == 40 and sobras(velho) == {".anterior"}
    assert atualizar(settings) is None, "a segunda subida não faz nada"
    assert troca.guardados(velho) == [Path(guardado)]


def test_banco_novo_e_banco_em_dia_nao_fazem_copia(settings: Settings) -> None:
    banco = settings.arquivo_banco
    assert banco is not None and atualizar(settings) is None
    assert current_revision(settings) == head_revision(settings) and sobras(banco) == set()


@pytest.mark.parametrize(
    ("defeito", "motivo"),
    [
        ("DELETE FROM brutos WHERE id % 10 = 0", "brutos tinha 40 linhas e ficou com 36"),
        ("DROP TABLE anotacoes", "a tabela anotacoes sumiu"),
        ("ALTER TABLE brutos DROP COLUMN motor", "a coluna brutos.motor sumiu"),
        ("UPDATE entidades SET busca = ''", "entidades: 20 da amostra perderam busca"),
        ("UPDATE brutos SET chave = 'x' || id", None),  # mudar valor é o trabalho dela
        (
            'UPDATE entidades SET consolidado = \'{"campos": {}, "listas": {}}\'',
            "perderam consolidado, classe; entidades: 20 da amostra perderam consolidado, partes",
        ),
        ("UPDATE entidades SET entidade = 'z' || entidade", "perderam uma linha inteira"),
        ("isto não é SQL", "a mudança do banco falhou (OperationalError"),
    ],
)
def test_perda_ou_falha_recusa_e_nao_toca_no_banco(
    settings: Settings, velho: Path, na_mudanca: Mudar, defeito: str, motivo: str | None
) -> None:
    antes = retrato(velho)
    na_mudanca(defeito)
    if motivo is None:
        assert atualizar(settings)
        return
    with pytest.raises(backup.BackupInvalido) as erro:
        atualizar(settings)
    dito = str(erro.value)
    assert motivo in dito and "O banco não foi tocado" in dito
    assert "DATALAKE_TAG=0.51.0 docker compose" in dito, "diz a versão que estava no ar"
    assert retrato(velho) == antes and current_revision(settings) == ANTES
    assert sobras(velho) == {".recusada"}


def test_o_que_a_migracao_declara_pode_sair(
    settings: Settings, velho: Path, na_mudanca: Mudar, monkeypatch: pytest.MonkeyPatch
) -> None:
    na_mudanca("ALTER TABLE brutos DROP COLUMN motor")
    monkeypatch.setattr(troca, "declarado", lambda *_: {"brutos.motor"})
    assert atualizar(settings)


def test_recusada_nao_se_repete_a_cada_reinicio(
    settings: Settings, velho: Path, na_mudanca: Mudar, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O contêiner reinicia sozinho: refazer a cópia de um banco grande a cada volta acabaria com o
    disco. Outra versão tenta de novo, e ``datalake migrate`` também."""
    na_mudanca("DROP TABLE anotacoes")
    with pytest.raises(backup.BackupInvalido) as primeira:
        atualizar(settings)
    monkeypatch.setattr(troca, "_trocar", lambda *_: pytest.fail("copiou de novo"))
    with pytest.raises(backup.BackupInvalido) as segunda:
        atualizar(settings)
    assert str(segunda.value) == str(primeira.value)
    monkeypatch.undo()
    assert atualizar(settings, insistir=True) and sobras(velho) == {".anterior"}


def test_outra_versao_esquece_a_recusa(
    settings: Settings, velho: Path, na_mudanca: Mudar, monkeypatch: pytest.MonkeyPatch
) -> None:
    na_mudanca("DROP TABLE anotacoes")
    with pytest.raises(backup.BackupInvalido):
        atualizar(settings)
    monkeypatch.undo()
    monkeypatch.setattr(troca, "__version__", "99.0.0")
    assert atualizar(settings)


Disco = namedtuple("Disco", "total used free")


def test_resto_de_uma_queda_conta_como_livre(velho: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Disco(0, 0, 10))
    velho.with_name(velho.name + ".nova").write_bytes(b"x" * 1000)
    precisa, ha = troca.espaco(velho)
    assert ha == 1010 and precisa == 2 * velho.stat().st_size + troca.FOLGA


def test_sem_espaco_nem_comeca(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    antes = retrato(velho)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Disco(10**9, 0, 200 * troca.MB))
    with pytest.raises(backup.BackupInvalido, match=r"precisa de \d+ MB livres.*há 200 MB"):
        atualizar(settings)
    assert retrato(velho) == antes and sobras(velho) == set(), "nada a lembrar: basta liberar"
    monkeypatch.undo()
    assert atualizar(settings)


def test_falta_espaco_e_o_guardado_antigo_sai(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    antigo = velho.with_name(f"{velho.name}.anterior-20260101-000000")
    antigo.write_bytes(b"x")
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _: Disco(10**12, 0, 0 if antigo.exists() else 10**11),
    )
    guardado = atualizar(settings)
    assert guardado and troca.guardados(velho) == [Path(guardado)]


def test_disco_que_enche_no_meio_nao_marca_a_versao(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError

    def encher(*_: Any, **__: Any) -> None:
        raise OperationalError("x", {}, sqlite3.OperationalError("database or disk is full"))

    antes = retrato(velho)
    monkeypatch.setattr(troca, "migrate", encher)
    with pytest.raises(backup.BackupInvalido, match="o disco encheu no meio"):
        atualizar(settings)
    assert retrato(velho) == antes and sobras(velho) == set()


def test_copia_que_o_disco_nao_aceitou_tambem_nao_marca(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def encher(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "sem espaço")

    monkeypatch.setattr(shutil, "copymode", encher)
    with pytest.raises(backup.BackupInvalido, match="o disco encheu no meio"):
        atualizar(settings)
    assert sobras(velho) == set()


def test_banco_por_um_atalho_continua_no_lugar_dele(settings: Settings, velho: Path) -> None:
    outro = velho.parent / "outro-disco"
    outro.mkdir()
    velho.rename(outro / "base.db")
    velho.symlink_to(outro / "base.db")
    (outro / "base.db").chmod(0o640)
    guardado = Path(str(atualizar(settings)))
    assert velho.is_symlink() and guardado.parent == outro
    assert (outro / "base.db").stat().st_mode & 0o777 == 0o640
    assert backup.verificar(outro / "base.db")["revisao"] == head_revision(settings)


def test_base_com_defeito_nao_culpa_a_versao(settings: Settings, velho: Path) -> None:
    with contextlib.closing(sqlite3.connect(velho)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        raiz, tamanho = conn.execute(
            "SELECT rootpage, (SELECT page_size FROM pragma_page_size) FROM sqlite_master "
            "WHERE name = 'entidades'"
        ).fetchone()
    with velho.open("rb+") as f:
        f.seek((raiz - 1) * tamanho)
        f.write(b"\xff" * tamanho)
    with pytest.raises(backup.BackupInvalido, match=r"com defeito.*datalake restaurar"):
        atualizar(settings)
    assert sobras(velho) == set()


def test_recusa_com_o_servico_no_ar(settings: Settings, velho: Path) -> None:
    with contextlib.closing(sqlite3.connect(velho)) as outro:
        outro.execute("PRAGMA journal_mode=WAL")
        outro.execute("BEGIN")
        outro.execute("SELECT count(*) FROM brutos").fetchone()
        with pytest.raises(backup.BackupInvalido, match="outro programa está com ele aberto"):
            atualizar(settings)
    assert atualizar(settings)


def test_ninguem_grava_no_banco_durante_a_mudanca(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O que chegasse entre a cópia e a troca sumiria sem aviso nenhum."""
    tentou = []

    def migrar(*a: Any, **kw: Any) -> None:
        with contextlib.closing(sqlite3.connect(velho, timeout=0)) as intruso:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                intruso.execute("DELETE FROM brutos")
            tentou.append(True)
        migrate(*a, **kw)

    monkeypatch.setattr(troca, "migrate", migrar)
    assert atualizar(settings) and tentou and backup.verificar(velho)["brutos"] == 40


def test_o_que_estava_no_wal_vai_junto(settings: Settings, velho: Path) -> None:
    """O serviço que caiu deixa gravações fora do arquivo principal."""
    codigo = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute(\"UPDATE brutos SET motor = 'so no wal' WHERE id = 1\"); c.commit()\n"
        "os._exit(9)"
    )
    subprocess.run([sys.executable, "-c", codigo, str(velho)], check=False)
    assert velho.with_name(velho.name + "-wal").stat().st_size
    guardado = atualizar(settings)
    for banco in (velho, Path(str(guardado))):
        with contextlib.closing(sqlite3.connect(banco)) as conn:
            lido = conn.execute("SELECT motor FROM brutos WHERE id = 1").fetchone()
            assert lido == ("so no wal",)


@pytest.mark.parametrize("onde", ["backup", "migrate", "conferir", "link", "replace", "fsync"])
def test_queda_em_cada_passo(settings: Settings, velho: Path, onde: str) -> None:
    """Morto com ``kill -9`` em cada passo: a base abre, e a subida seguinte termina."""
    antes = retrato(velho)
    codigo = f"""
import os, sqlite3, signal, sys
from datalake import troca
from datalake.config import Settings
def morrer(*a, **k): os.kill(os.getpid(), signal.SIGKILL)
onde = {onde!r}
if onde in ("migrate", "conferir"): setattr(troca, onde, morrer)
elif onde == "backup": troca.Andamento.__call__ = morrer
elif onde == "fsync":
    real, vezes = os.fsync, []
    def fsync(f):
        vezes.append(f)
        if len(vezes) == 2: morrer()   # já trocou; falta só a pasta
        real(f)
    os.fsync = fsync
else: setattr(os, onde, morrer)
troca.atualizar(Settings(database_url=sys.argv[1], tokens=[]))
"""
    p = subprocess.run([sys.executable, "-c", codigo, settings.database_url], check=False)
    assert p.returncode == -signal.SIGKILL
    if onde != "fsync":
        assert retrato(velho) == antes and current_revision(settings) == ANTES
    atualizar(settings)
    assert current_revision(settings) == head_revision(settings)
    assert backup.verificar(velho)["brutos"] == 40
    [guardado] = troca.guardados(velho)
    assert retrato(guardado) == antes and not guardado.samefile(velho)
    assert sobras(velho) == {".anterior"}


def test_guardado_sai_depois_de_uma_semana(settings: Settings, velho: Path) -> None:
    guardado = Path(str(atualizar(settings)))
    assert troca.apagar_vencidos(settings, time.time() + 6 * 86_400) == []
    assert troca.apagar_vencidos(settings, time.time() + 8 * 86_400) == [guardado.name]
    assert not guardado.exists() and velho.exists()


def test_disco_sem_dois_nomes_para_o_arquivo(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    antes = retrato(velho)

    def recusar(*_: Any) -> None:
        raise OSError("não aceita")

    monkeypatch.setattr(os, "link", recusar)
    assert retrato(Path(str(atualizar(settings)))) == antes


def test_banco_de_versao_mais_nova_diz_o_que_fazer(settings: Settings, velho: Path) -> None:
    with contextlib.closing(sqlite3.connect(velho)) as conn, conn:
        conn.execute("UPDATE alembic_version SET version_num = '9999'")
    with pytest.raises(backup.BackupInvalido, match="versão mais nova que esta"):
        atualizar(settings)


def test_amostra_alcanca_o_comeco_e_o_fim(tmp_path: Path) -> None:
    """Tabela grande, com buracos na numeração e sem ``rowid``: nada disso pode derrubar."""
    antes, depois = tmp_path / "a.db", tmp_path / "d.db"
    with contextlib.closing(sqlite3.connect(antes)) as conn, conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v)")
        conn.execute("CREATE TABLE s (k TEXT PRIMARY KEY, v) WITHOUT ROWID")
        conn.execute("CREATE TABLE sem_chave (v)")
        conn.execute("CREATE TABLE vazia (v)")
        conn.executemany("INSERT INTO t VALUES (?, 'x')", [(n * n,) for n in range(1, 5000)])
        conn.executemany("INSERT INTO s VALUES (?, 'x')", [(f"{n}",) for n in range(500)])
        conn.executemany("INSERT INTO sem_chave VALUES (?)", [(n,) for n in range(50)])
        lidas = list(troca._amostra(conn, "t", "id", True))
        assert 100 < len(lidas) <= troca.AMOSTRA + 1 and lidas[0] == (1,)
        assert lidas[-1][0] > 4900 * 4900
    shutil.copy2(antes, depois)
    assert conferir(antes, depois) == []
    with contextlib.closing(sqlite3.connect(depois)) as conn, conn:
        conn.execute("UPDATE s SET v = NULL")
        conn.execute("UPDATE sem_chave SET v = '' WHERE v = 7")
    assert conferir(antes, depois) == [
        "s: 500 da amostra perderam v",
        "sem_chave: 1 da amostra perderam v",
    ]


# --- O que o atualizar.sh pergunta --------------------------------------------------------------


@pytest.fixture
def do_terminal(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    yield settings
    get_settings.cache_clear()


def test_o_terminal_diz_se_muda_e_se_cabe(
    do_terminal: Settings,
    velho: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert cli.main(["migrate", "--conferir"]) == 0
    saida = capsys.readouterr()
    assert saida.out == "muda\n" and "numa cópia: precisa de" in saida.err
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda _: Disco(1, 1, 0))
        assert cli.main(["migrate", "--conferir"]) == cli.NAO_CABE
    assert current_revision(do_terminal) == ANTES
    assert cli.main(["migrate", "--andamento"]) == 1
    troca.Andamento(velho).etapa("copiando")
    capsys.readouterr()
    assert cli.main(["migrate", "--andamento"]) == 0 and "copiando" in capsys.readouterr().out
    velho_demais = time.time() - troca.SEM_ANDAR - 1
    os.utime(troca.Andamento(velho).arquivo, (velho_demais, velho_demais))
    assert cli.main(["migrate", "--andamento"]) == 1, "parou de andar"
    assert cli.main(["migrate"]) == 0 and "o de antes está em" in capsys.readouterr().out
    assert cli.main(["migrate", "--conferir"]) == 0 and capsys.readouterr().out == "em-dia\n"
    assert cli.main(["migrate"]) == 0 and "em dia" in capsys.readouterr().out


def test_serve_recusa_em_uma_linha(
    do_terminal: Settings, velho: Path, na_mudanca: Mudar, capsys: pytest.CaptureFixture[str]
) -> None:
    na_mudanca("DROP TABLE anotacoes")
    assert cli.main(["serve"]) == 2
    dito = capsys.readouterr().err
    assert "Nada subiu: esta versão não subiu" in dito and "Traceback" not in dito
    assert cli.main(["migrate"]) == cli.NAO_CABE


def test_a_copia_nao_gasta_o_dobro_com_diario(
    settings: Settings, velho: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vistos = []

    def espiar(s: Settings, *a: Any, **kw: Any) -> None:
        migrate(s, *a, **kw)
        vistos.append({p.name for p in velho.parent.glob("*.nova*")})

    monkeypatch.setattr(troca, "migrate", espiar)
    atualizar(settings)
    assert vistos == [{f"{velho.name}.nova"}] and db.current_revision(settings)
