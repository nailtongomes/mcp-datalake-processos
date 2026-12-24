"""``datalake ensaiar`` (D-202): a versão nova sobre o último backup, sem tocar na produção."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from datalake import backup, copia
from datalake.cli import main
from datalake.config import Settings, get_settings

from .conftest import Cliente
from .test_descoberta import _capa
from .test_esteira import CNJ, HTML, _cnj

A = _cnj("0800002", "2024.8.20.0001")


@pytest.fixture
def producao(cliente: Cliente, settings: Settings) -> Path:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    return Path(backup.fazer(settings)["arquivo"])


def _tudo(pasta: Path) -> dict[str, tuple[int, int]]:
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in pasta.rglob("*")}


def test_ensaio_aprova_e_nao_toca_na_producao(
    producao: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # O que a produção tem no ambiente não pode chegar à cópia: ela mandaria backup para fora.
    monkeypatch.setenv("DATALAKE_BACKUP_S3_BUCKET", "o-da-producao")
    monkeypatch.setenv("DATALAKE_TOKENS", "leitor@a:" + "x1y2z3w4" * 4)
    env = copia._ambiente(settings, tmp_path, 1, "t" * 5)
    assert "DATALAKE_BACKUP_S3_BUCKET" not in env and env["DATALAKE_TOKENS"] == "curador:ttttt"
    antes = _tudo(settings.data_dir)
    assert copia.ensaiar(settings, porta=18090)
    saida = capsys.readouterr().out
    assert producao.name in saida and "2 fichas conferidas, nenhuma perdeu campo" in saida
    assert "Pode atualizar." in saida and "FALHOU" not in saida
    assert _tudo(settings.data_dir) == antes


def test_base_vazia_nao_aprova(
    cliente: Cliente, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not copia.ensaiar(settings, porta=18092)
    assert "nada foi conferido" in capsys.readouterr().out


def test_versao_que_nao_sobe_reprova(
    producao: Path, settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    quebrado = tmp_path / "quebrado" / "schemas"
    quebrado.mkdir(parents=True)
    (quebrado / "capa.v1.json").write_text("{isto não é json")
    ruim = settings.model_copy(update={"pacotes": [quebrado.parent]})
    assert not copia.ensaiar(ruim, porta=18091)
    assert "não subiu" in capsys.readouterr().out


def test_comparar_aponta_o_que_sumiu(producao: Path, tmp_path: Path) -> None:
    antiga, nova = tmp_path / "antiga.db", tmp_path / "nova.db"
    backup.descompactar(producao, antiga)
    shutil.copy2(antiga, nova)
    assert copia.comparar(antiga, nova) == copia.Diferenca(fichas=2)
    with sqlite3.connect(nova) as conn:
        [texto] = conn.execute(
            "SELECT consolidado FROM entidades WHERE entidade = ?", (A,)
        ).fetchone()
        c = json.loads(texto)
        campo, outro = list(c["campos"])[:2]
        del c["campos"][campo]
        c["campos"][outro]["valor"] = "outra coisa"
        assert len(c["listas"]["partes"]) > 1
        c["listas"]["partes"].pop()
        conn.execute("UPDATE entidades SET consolidado = ? WHERE entidade = ?", (json.dumps(c), A))
        conn.execute("DELETE FROM entidades WHERE entidade = ?", (CNJ,))
        conn.execute("UPDATE entidades SET entidade = entidade")
    d = copia.comparar(antiga, nova)
    assert d.fichas == 2 and d.valores == 1
    assert d.perdidos == {A: [campo], CNJ: ["a ficha inteira"]}
    assert list(d.menores) == [A] and d.menores[A][0].startswith("partes: ")


def test_sem_condicoes_nem_comeca(
    producao: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(copia, "_memoria_livre", lambda: 100 * copia.MB)
    with pytest.raises(copia.SemEnsaio, match="memória"):
        copia.ensaiar(settings)
    monkeypatch.undo()
    producao.unlink()
    origem, rotulo = copia._origem(settings, None)  # sem backup: o banco em uso
    assert origem == settings.arquivo_banco and "em uso" in rotulo
    monkeypatch.setenv("DATALAKE_DATA_DIR", str(tmp_path / "nada"))
    monkeypatch.setenv("DATALAKE_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/nada/x.db")
    get_settings.cache_clear()
    try:
        assert main(["ensaiar"]) == 2
        lixo = tmp_path / "lixo.db"
        lixo.write_text("isto não é um banco")
        assert main(["ensaiar", str(lixo)]) == 2
    finally:
        get_settings.cache_clear()
    assert "ensaio não feito" in capsys.readouterr().err
