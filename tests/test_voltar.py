"""Voltar à versão anterior leva junto o que chegou depois de atualizar (D-297)."""

from __future__ import annotations

import contextlib
import json
import shutil
import sqlite3
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest

from datalake import __version__, backup, cli, troca
from datalake.backup import BackupInvalido
from datalake.config import Settings
from datalake.db import current_revision, head_revision, migrate
from datalake.troca import Volta, atualizar, planejar_volta, voltar

from .conftest import ULTIMA
from .test_troca import do_terminal, retrato, sobras, velho

__all__ = ["do_terminal", "velho"]
Disco = namedtuple("Disco", "total used free")


def rodar(banco: Path, sql: str, *args: Any) -> None:
    with contextlib.closing(sqlite3.connect(banco)) as conn, conn:
        conn.execute(sql, args)


def subiu(arquivo: Path, versao: str, **detalhes: Any) -> None:
    sql = "INSERT INTO auditoria (quando, quem, acao, alvo, detalhes) VALUES (?, ?, ?, ?, ?)"
    rodar(arquivo, sql, 2.0, "sistema", "versao", versao, json.dumps(detalhes))


@pytest.fixture
def novo(settings: Settings, velho: Path) -> Path:
    """Atualizou, e depois disso chegaram capturas e o curador decidiu coisas."""
    atualizar(settings)
    subiu(velho, __version__, banco=head_revision(settings))
    for n in range(5):
        rodar(velho, "INSERT INTO etiquetas VALUES (?, 'cliente_novo', 'curador', 3.0)", f"e{n}")
        rodar(velho, _copiar(velho, "brutos", {"id": 1000 + n, "conteudo_hash": f"h{n}"}))
    return velho


def _copiar(banco: Path, tabela: str, troca_: dict[str, Any]) -> str:
    """O INSERT que repete a primeira linha com outros valores."""
    with contextlib.closing(sqlite3.connect(banco)) as conn:
        colunas = [c[1] for c in conn.execute(f"PRAGMA table_info({tabela})")]
    valores = [repr(troca_[c]) if c in troca_ else c for c in colunas]
    return (
        f"INSERT INTO {tabela} ({', '.join(colunas)}) SELECT {', '.join(valores)} "
        f"FROM {tabela} ORDER BY rowid LIMIT 1"
    )


def test_volta_com_o_que_chegou_depois(settings: Settings, novo: Path) -> None:
    antes = retrato(novo)
    plano = planejar_volta(settings)
    assert (plano.versao, plano.de, plano.para) == ("0.51.0", ULTIMA, "0036")
    guardado = voltar(settings, plano)
    assert current_revision(settings) == "0036" and backup.verificar(novo)["brutos"] == 45
    with contextlib.closing(sqlite3.connect(novo)) as conn:
        marcas = "SELECT count(*) FROM etiquetas WHERE etiqueta = 'cliente_novo'"
        assert conn.execute(marcas).fetchone() == (5,)
    assert guardado and retrato(Path(guardado)) == antes, "o de agora fica ao lado"
    assert len(troca.guardados(novo)) == 2, "e o de antes de atualizar também"
    # Atualizar de novo refaz o caminho, com tudo.
    atualizar(settings)
    assert current_revision(settings) == head_revision(settings)
    assert backup.verificar(novo)["brutos"] == 45


def test_versao_que_nao_mudou_o_banco(settings: Settings, novo: Path) -> None:
    subiu(novo, "9.9.0", banco=ULTIMA)
    antes = retrato(novo)
    plano = planejar_volta(settings)
    assert plano == Volta("9.9.0", ULTIMA, ULTIMA, {}) and not plano.muda
    assert voltar(settings, plano) is None and retrato(novo) == antes
    assert planejar_volta(settings, "v0.54.0").para == "0037", "de antes de a auditoria anotar"


def test_diz_o_que_a_versao_anterior_nao_guarda(settings: Settings, novo: Path) -> None:
    rodar(novo, "INSERT INTO retirados VALUES ('x', 'pedido', 'curador', 1.0)")
    sai = planejar_volta(settings, "0035").sai
    assert sai["retirados"] == 1
    voltar(settings, planejar_volta(settings, "0035"))
    assert current_revision(settings) == "0035" and backup.verificar(novo)["brutos"] == 45


def test_volta_de_todas_as_revisoes_que_ainda_se_usam(settings: Settings, novo: Path) -> None:
    """O caminho de volta das migrações recentes não perde captura, ficha nem etiqueta."""
    voltar(settings, planejar_volta(settings, "0030"))
    with contextlib.closing(sqlite3.connect(novo)) as conn:
        conta = [
            conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("brutos", "entidades", "etiquetas")
        ]
    assert conta == [45, 20, 5]
    atualizar(settings)
    assert backup.verificar(novo)["brutos"] == 45


@pytest.mark.parametrize(
    ("pedida", "motivo"),
    [
        ("0.3.0", "não sei em que formato a versão 0.3.0"),
        ("0099", f"o banco está na {ULTIMA}, e a 0099 não vem antes dela"),
    ],
)
def test_pedido_que_nao_da(settings: Settings, novo: Path, pedida: str, motivo: str) -> None:
    with pytest.raises(BackupInvalido, match=motivo):
        planejar_volta(settings, pedida)


def test_sem_versao_anterior(settings: Settings) -> None:
    with pytest.raises(BackupInvalido, match="não há banco"):
        planejar_volta(settings)
    banco = settings.arquivo_banco
    assert banco is not None
    rodar(banco, "CREATE TABLE a (b)")
    with pytest.raises(BackupInvalido, match="vazio"):
        planejar_volta(settings)
    migrate(settings)
    with pytest.raises(BackupInvalido, match="diga qual"):
        planejar_volta(settings)


def test_volta_que_perderia_linha_e_recusada(
    settings: Settings, novo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plano, antes, ao_lado = planejar_volta(settings), retrato(novo), sobras(novo)

    def com_defeito(s: Settings, *a: Any, **kw: Any) -> None:
        migrate(s, *a, **kw)
        rodar(Path(str(s.arquivo_banco)), "DELETE FROM brutos WHERE id > 40")

    monkeypatch.setattr(troca, "migrate", com_defeito)
    with pytest.raises(BackupInvalido, match="brutos tinha 45 linhas e ficou com 40"):
        voltar(settings, plano)
    assert retrato(novo) == antes and sobras(novo) == ao_lado


def test_sem_espaco_nao_apaga_o_banco_guardado(
    settings: Settings, novo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Se o defeito foi da migração, o de antes dela é a única cópia limpa."""
    plano, guardados = planejar_volta(settings), troca.guardados(novo)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Disco(1, 1, 0))
    with pytest.raises(BackupInvalido, match="esta versão continua podendo subir"):
        voltar(settings, plano)
    assert troca.guardados(novo) == guardados and current_revision(settings) == ULTIMA


def test_com_o_servico_no_ar_recusa(settings: Settings, novo: Path) -> None:
    subiu(novo, "9.9.0", banco=ULTIMA)
    with contextlib.closing(sqlite3.connect(novo)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("SELECT count(*) FROM brutos").fetchone()
        for pedida in (None, "0036"):
            with pytest.raises(BackupInvalido, match="o serviço está no ar"):
                voltar(settings, planejar_volta(settings, pedida))
    assert current_revision(settings) == ULTIMA


def test_devolve_o_script_que_a_versao_nova_aposentou(settings: Settings, novo: Path) -> None:
    guardados = settings.pacote_local / "arquivados"
    guardados.mkdir(parents=True)
    scripts = settings.pacote_local / "scripts"
    scripts.mkdir(exist_ok=True)
    sql = "INSERT INTO auditoria (quando, quem, acao, alvo, detalhes) VALUES (?, ?, ?, ?, ?)"
    for quem, nome in (("sistema", "meu"), ("sistema", "outro"), ("curador", "a_mao")):
        (guardados / f"{nome}-v2.py").write_text(f"# {nome}")
        d = json.dumps({"arquivo": f"{nome}-v2.py"})
        rodar(novo, sql, 3.0, quem, "arquivar_script_local", f"{nome}@2", d)
    (scripts / "outro.py").write_text("# mais novo")
    voltar(settings, planejar_volta(settings))
    assert (scripts / "meu.py").read_text() == "# meu"
    assert (scripts / "outro.py").read_text() == "# mais novo", "não passa por cima"
    assert not (scripts / "a_mao.py").exists(), "o que a pessoa tirou fica tirado"


def test_pelo_terminal(
    do_terminal: Settings,
    novo: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rodar(novo, "INSERT INTO retirados VALUES ('x', 'pedido', 'curador', 1.0)")
    assert cli.main(["voltar", "0035", "--conferir"]) == 0
    saida = capsys.readouterr()
    assert saida.out == "muda\n" and "retirados (1)" in saida.err
    assert cli.main(["voltar"]) == 2 and "Nada mudou" in capsys.readouterr().err
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda _: Disco(1, 1, 0))
        assert cli.main(["voltar", "--conferir"]) == cli.NAO_CABE
        assert cli.main(["voltar", "--sim"]) == cli.NAO_CABE
    assert current_revision(do_terminal) == ULTIMA
    capsys.readouterr()
    assert cli.main(["voltar", "--sim"]) == 0
    saida = capsys.readouterr()
    assert "pronto para a versão 0.51.0" in saida.out and "brutos.visto_em (45)" in saida.err
    assert current_revision(do_terminal) == "0036"
    assert cli.main(["voltar", "0036", "--conferir"]) == 0 and capsys.readouterr().out == "em-dia\n"
