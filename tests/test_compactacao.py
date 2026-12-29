"""Compactação do que está parado (D-210) e dos backups (D-211): ocupa menos, lê-se igual."""

from __future__ import annotations

import gzip
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event

from datalake import backup, compactado, manutencao
from datalake.cli import main
from datalake.config import DIA, Settings, get_settings

from .conftest import Cliente, cabecalho
from .test_descoberta import _capa
from .test_esteira import CAPA, CNJ, HTML, _cnj

A = _cnj("0800002", "2024.8.20.0001")
JUSBR = f"jusbr:{A}:captura"
LEITURAS = (
    f"/v1/entidades/{CNJ}",
    f"/v1/entidades/{A}",
    f"/v1/entidades/{A}?formato=md",
    f"/v1/entidades/{A}/andamentos",
    f"/v1/entidades/{A}/ab2l",
    f"/v1/chaves/{CAPA}/versoes",
    "/v1/entidades",
    "/v1/conflitos",
    "/v1/analises/itens?lista=partes&gzip=false",
    "/v1/analises/itens?lista=marcos&gzip=false",
    "/v1/analises/fichas?gzip=false",
)
CONSULTAS = (
    "SELECT cnj, assunto, ficha FROM processos ORDER BY cnj",
    "SELECT cnj, lista, item FROM itens ORDER BY 1, 2, 3",
)


def _banco(settings: Settings, sql: str, *valores: Any) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(str(settings.arquivo_banco))) as conn, conn:
        return conn.execute(sql, valores).fetchall()


def _formatos(settings: Settings) -> tuple[set[str], set[str]]:
    fichas = _banco(settings, "SELECT typeof(consolidado) FROM entidades")
    # O dado pequeno fica em texto: compactar não compensa.
    dados = _banco(
        settings,
        "SELECT typeof(dados) FROM limpos WHERE typeof(dados) = 'blob' OR length(dados) > 511",
    )
    return {f for (f,) in fichas}, {f for (f,) in dados}


def _ler_tudo(c: Cliente) -> dict[str, str]:
    saida = {}
    for rota in LEITURAS:
        r = c.get(rota)
        assert r.status_code == 200, (rota, r.text)
        saida[rota] = r.text
    for sql in CONSULTAS:
        r = c.post("/v1/consultas:sql", "curador", json={"sql": sql})
        assert r.status_code == 200, r.text
        saida[sql] = json.dumps([r.json()["colunas"], r.json()["linhas"]])
        assert r.json()["linhas"]
    return saida


def _compactar(c: Cliente, dias: float = 91) -> dict[str, int]:
    feito: dict[str, int] = c.http.portal.call(  # type: ignore[union-attr]
        manutencao.compactar, c.servicos.db, time.time() + dias * DIA
    )
    return feito


@pytest.fixture
def base(cliente: Cliente) -> Cliente:
    cliente.enviar(CAPA, HTML)
    cliente.enviar(JUSBR, _capa(A))
    cliente.processar()
    return cliente


def test_ida_e_volta() -> None:
    texto = json.dumps({"ação": ["é", "ç"] * 200}, ensure_ascii=False)
    guardado = compactado.compactar(texto)
    assert isinstance(guardado, bytes) and len(guardado) < len(texto) / 5
    assert compactado.abrir(guardado) == texto
    assert compactado.compactar(guardado) is guardado
    assert compactado.compactar("curto") == "curto" and compactado.compactar(None) is None


def test_compactada_se_le_igual(base: Cliente, settings: Settings) -> None:
    # Banco vindo da versão anterior: os dados das capturas também estão em texto.
    for id_, dados in _banco(settings, "SELECT id, dados FROM limpos"):
        _banco(settings, "UPDATE limpos SET dados = ? WHERE id = ?", compactado.abrir(dados), id_)
    assert _formatos(settings) == ({"text"}, {"text"})
    antes = _ler_tudo(base)

    assert _compactar(base, dias=13) == {"dados_compactados": 2, "fichas_compactadas": 0}
    assert _compactar(base) == {"dados_compactados": 0, "fichas_compactadas": 2}
    assert _formatos(settings) == ({"blob"}, {"blob"})
    assert _ler_tudo(base) == antes
    assert _compactar(base) == {"dados_compactados": 0, "fichas_compactadas": 0}  # nada a refazer


def test_novidade_traz_a_ficha_de_volta(base: Cliente, settings: Settings) -> None:
    _compactar(base)
    base.enviar(f"djen:{CNJ}:publicacao", "texto qualquer de publicação")
    base.enviar(CAPA, HTML.replace("</body>", "<p>mudou</p></body>"))
    base.enviar(f"tjrn-pje-1g:{A}:capa", HTML.replace(CNJ, A))
    base.processar()
    formatos = dict(_banco(settings, "SELECT entidade, typeof(consolidado) FROM entidades"))
    assert formatos[A] == "text"  # ganhou uma fonte
    assert len(base.get(f"/v1/entidades/{A}").json()["consolidado"]["fontes"]) == 2


def test_zero_dias_deixa_as_fichas_como_estao(base: Cliente, settings: Settings) -> None:
    settings.compactar_fichas_dias = 0
    assert _compactar(base, dias=9_999)["fichas_compactadas"] == 0
    assert _formatos(settings)[0] == {"text"}


def test_lotes_pequenos_alcancam_tudo(
    base: Cliente, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manutencao, "LOTE_BYTES", 1)
    monkeypatch.setattr(manutencao, "LOTE_COMPACTAR", 2)
    outros = [_cnj(f"08001{n:02}", "2024.8.20.0001") for n in range(5)]
    for numero in outros:
        base.enviar(f"jusbr:{numero}:captura", _capa(numero))
    base.processar()
    assert _compactar(base)["fichas_compactadas"] == 7
    assert _formatos(settings)[0] == {"blob"}


def test_a_rotina_do_dia_compacta(base: Cliente, settings: Settings) -> None:
    _banco(settings, "UPDATE entidades SET mudou_em = mudou_em - ?", 91 * DIA)
    r = base.http.post("/v1/manutencao", headers=cabecalho("curador"))
    assert r.status_code == 200 and r.json()["fichas_compactadas"] == 2


# --- Backup ------------------------------------------------------------------------------------


def test_backup_sai_compactado_e_volta(base: Cliente, settings: Settings) -> None:
    feito = backup.fazer(settings)
    arquivo = Path(feito["arquivo"])
    assert arquivo.name.endswith(".db.gz") and feito["bytes"] < feito["bytes_aberto"] / 3
    assert backup.tamanho(arquivo) == feito["bytes_aberto"]
    assert [p.name for p in settings.backup_dir.iterdir()] == [arquivo.name]  # nada provisório
    fichas = "SELECT entidade, consolidado FROM entidades ORDER BY 1"
    antes = _banco(settings, fichas)
    base.enviar(f"tjrn-pje-1g:{A}:capa", HTML.replace(CNJ, A))
    base.processar()
    assert _banco(settings, fichas) != antes
    base.http.portal.call(base.servicos.fechar)  # type: ignore[union-attr]
    assert backup.restaurar(settings, arquivo)["brutos"] == 2
    assert _banco(settings, fichas) == antes


def test_backup_da_versao_anterior_continua_valendo(base: Cliente, settings: Settings) -> None:
    novo = Path(backup.fazer(settings)["arquivo"])
    velho = settings.backup_dir / "datalake-20200101-000000-diario.db"
    backup.descompactar(novo, velho)
    assert backup.listar(settings) == [novo, velho]
    assert backup.verificar(velho) == backup.verificar(novo)
    settings.backup_manter = 1
    time.sleep(1.1)  # o nome tem segundos
    assert velho.name in backup.fazer(settings)["apagados"]


def test_backup_cortado_nao_toca_no_banco(base: Cliente, settings: Settings) -> None:
    arquivo = Path(backup.fazer(settings)["arquivo"])
    inteiro = arquivo.read_bytes()
    banco = settings.arquivo_banco
    assert banco is not None
    agora = _banco(settings, "SELECT count(*) FROM brutos")
    base.http.portal.call(base.servicos.fechar)  # type: ignore[union-attr]
    for ruim in (inteiro[: len(inteiro) // 2], b"isto nao e gzip", gzip.compress(b"nem banco")):
        arquivo.write_bytes(ruim)
        with pytest.raises(backup.BackupInvalido) as erro:
            backup.restaurar(settings, arquivo)
        assert "no ar" not in str(erro.value)
    assert _banco(settings, "SELECT count(*) FROM brutos") == agora
    assert not list(banco.parent.glob("*.restaurando"))


# --- Devolver o espaço -------------------------------------------------------------------------


def _pelo_comando(settings: Settings, monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    monkeypatch.setenv("DATALAKE_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("DATALAKE_DATABASE_URL", settings.database_url)
    monkeypatch.delenv("SQLITE_TMPDIR", raising=False)
    get_settings.cache_clear()
    try:
        return main(["compactar", *args])
    finally:
        get_settings.cache_clear()


def test_comando_encolhe_o_banco_com_o_servico_no_ar(
    base: Cliente,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _banco(settings, "UPDATE entidades SET mudou_em = mudou_em - ?", 91 * DIA)
    antes = _ler_tudo(base)
    _banco(settings, "CREATE TABLE sobra AS SELECT zeroblob(5000000) AS x")
    _banco(settings, "DROP TABLE sobra")
    assert _pelo_comando(settings, monkeypatch) == 0
    saida = capsys.readouterr().out
    assert "2 ficha(s) parada(s)" in saida and "MB ->" in saida
    assert _banco(settings, "PRAGMA freelist_count") == [(0,)]
    assert settings.arquivo_banco is not None and settings.arquivo_banco.stat().st_size < 3_000_000
    assert _ler_tudo(base) == antes
    base.enviar(f"tjrn-pje-1g:{A}:capa", HTML.replace(CNJ, A))
    assert base.processar() == 1


def test_comando_diz_por_que_nao_encolheu(
    base: Cliente,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(manutencao, "GRANDE", 1)
    assert _pelo_comando(settings, monkeypatch) == 1
    assert "--parado" in capsys.readouterr().err
    assert _pelo_comando(settings, monkeypatch, "--parado") == 0
    uso = shutil.disk_usage(settings.data_dir)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: uso._replace(free=0))
    assert _pelo_comando(settings, monkeypatch, "--parado") == 1
    assert "MB livres em disco" in capsys.readouterr().err


def test_backup_vai_ao_disco_aos_poucos(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Escrita inteira na memória e despejada de uma vez, a cópia segurava a captura que chegasse
    na hora (D-230). Nem a cópia, nem o pacote, nem o banco reaberto podem acumular."""
    banco = settings.arquivo_banco
    assert banco is not None
    with closing(sqlite3.connect(banco)) as conn:
        conn.execute("CREATE TABLE enchimento (x BLOB)")
        conn.executemany(
            "INSERT INTO enchimento VALUES (?)", [(os.urandom(3000),) for _ in range(4000)]
        )
        conn.commit()
    monkeypatch.setattr(backup, "PEDACO", 1024 * 1024)
    levados: dict[str, list[int]] = {}
    de_verdade = os.fsync

    def anotar(fd: int) -> None:
        nome = Path(os.readlink(f"/proc/self/fd/{fd}")).name
        levados.setdefault(nome.split(".", 1)[1], []).append(os.fstat(fd).st_size)
        de_verdade(fd)

    monkeypatch.setattr(os, "fsync", anotar)
    feito = backup.fazer(settings)
    backup.descompactar(Path(feito["arquivo"]), tmp_path / "x.reaberto")
    assert set(levados) == {"parcial", "parcial.gz", "reaberto"}
    for nome, tamanhos in levados.items():
        total = feito["bytes"] if nome == "parcial.gz" else feito["bytes_aberto"]
        passos = [b - a for a, b in zip([0, *tamanhos], [*tamanhos, total], strict=True)]
        assert max(passos) <= 4 * 1024 * 1024, (nome, passos)


def test_a_limpeza_grava_em_lotes(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    """Apagar tudo numa gravação só segurava a captura que chegasse na hora (D-231)."""
    banco = cliente.servicos.settings.arquivo_banco
    assert banco is not None
    monkeypatch.setattr(manutencao, "LOTE", 10)
    monkeypatch.setattr(manutencao, "LEVA", 20)
    cliente.enviar(CAPA, HTML)
    cliente.processar()
    with closing(sqlite3.connect(banco)) as conn:
        conn.row_factory = sqlite3.Row
        modelo = dict(conn.execute("SELECT * FROM brutos").fetchone())
        corpo = dict(conn.execute("SELECT * FROM conteudos").fetchone())
        evento = dict(conn.execute("SELECT * FROM eventos").fetchone())

        def por(tabela: str, linha: dict[str, Any]) -> None:
            campos = ", ".join(linha)
            conn.execute(
                f"INSERT INTO {tabela} ({campos}) VALUES ({', '.join('?' * len(linha))})",
                list(linha.values()),
            )

        for i in range(45):
            h = f"{i:064x}"
            por("conteudos", corpo | {"hash": h})
            por("brutos", modelo | {"id": 1000 + i, "hash_bruto": h, "processado_em": 1.0})
            por("eventos", evento | {"id": 1000 + i, "quando": 1.0})
        conn.commit()
    gravacoes: list[int] = []

    def contar(conn: Any, cursor: Any, comando: str, *_: Any) -> None:
        if comando.startswith(("DELETE", "UPDATE brutos")):
            gravacoes.append(cursor.rowcount)

    motor = cliente.servicos.db.engine.sync_engine
    event.listen(motor, "after_cursor_execute", contar)
    try:
        feito = cliente.http.portal.call(manutencao.descartar_corpos, cliente.servicos.db)
    finally:
        event.remove(motor, "after_cursor_execute", contar)
    assert (feito["brutos_marcados"], feito["corpos_apagados"], feito["eventos_arquivados"]) == (
        45,
        45,
        45,
    )
    assert max(gravacoes) <= 10 and sum(gravacoes) == 135
    # O que ainda é novo fica: a captura de hoje, com o corpo dela.
    with closing(sqlite3.connect(str(cliente.servicos.settings.arquivo_banco))) as conn:
        assert conn.execute("SELECT count(*) FROM conteudos").fetchone() == (1,)
