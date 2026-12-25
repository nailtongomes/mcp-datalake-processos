"""Memória do serviço contra o limite do contêiner (D-223)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from datalake import memoria, telemetria

from .conftest import Cliente

GB = 1024**3


def _proc(raiz: Path) -> Path:
    (raiz / "self").mkdir(parents=True)
    (raiz / "self" / "status").write_text("Name:\tpython\nVmRSS:\t  204800 kB\n")
    (raiz / "meminfo").write_text("MemTotal:        8388608 kB\nMemFree: 1 kB\n")
    return raiz


def _v2(raiz: Path, limite: str, uso: int, cache: int, mortos: int = 0) -> Path:
    raiz.mkdir()
    (raiz / "memory.max").write_text(limite + "\n")
    (raiz / "memory.current").write_text(f"{uso}\n")
    (raiz / "memory.stat").write_text(
        f"anon 1\ninactive_file {cache // 2}\nactive_file {cache // 2}\nslab_reclaimable 0\n"
    )
    (raiz / "memory.events").write_text(f"low 0\noom 1\noom_kill {mortos}\n")
    return raiz


def test_cache_de_arquivos_nao_conta(tmp_path: Path) -> None:
    """Um banco grande enche o cache até o limite. Isso não é falta de memória."""
    proc = _proc(tmp_path / "proc")
    m = memoria.medir(_v2(tmp_path / "c", str(2 * GB), 2 * GB - 4096, GB + GB // 2), proc)
    assert m["processo_bytes"] == 200 * 1024**2
    assert m["limite_bytes"] == 2 * GB and m["usada_pct"] == 25.0
    assert telemetria._memoria({"memoria": m}) is None


def test_cgroup_antigo_e_sem_limite(tmp_path: Path) -> None:
    proc = _proc(tmp_path / "proc")
    v1 = tmp_path / "v1" / "memory"
    v1.mkdir(parents=True)
    (v1 / "memory.limit_in_bytes").write_text(f"{GB}\n")
    (v1 / "memory.usage_in_bytes").write_text(f"{GB}\n")
    (v1 / "memory.stat").write_text("total_inactive_file 0\ntotal_active_file 107374182\n")
    (v1 / "memory.oom_control").write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 2\n")
    m = memoria.medir(v1.parent, proc)
    assert m["usada_pct"] == 90.0 and m["encerrados_por_falta"] == 2
    (v1 / "memory.limit_in_bytes").write_text("9223372036854771712\n")
    assert memoria.medir(v1.parent, proc)["limite_bytes"] is None
    solto = memoria.medir(_v2(tmp_path / "s", "max", GB, 0), proc)
    assert solto["limite_bytes"] is None and solto["usada_pct"] is None


def test_fora_de_conteiner_nao_quebra(tmp_path: Path) -> None:
    m = memoria.medir(tmp_path / "nada", tmp_path / "nada")
    assert m == {
        "processo_bytes": None,
        "usada_bytes": None,
        "limite_bytes": None,
        "usada_pct": None,
        "encerrados_por_falta": 0,
    }
    assert telemetria._memoria({"memoria": m}) is None
    assert telemetria._memoria({}) is None


@pytest.mark.parametrize(
    ("pct", "mortos", "gravidade"),
    [(79.9, 0, None), (80.0, 0, "media"), (92.0, 0, "alta"), (10.0, 1, "alta"), (None, 1, "alta")],
)
def test_quando_avisa(pct: float | None, mortos: int, gravidade: str | None) -> None:
    m = {"usada_pct": pct, "limite_bytes": 2 * GB, "encerrados_por_falta": mortos}
    aviso = telemetria._memoria({"memoria": m})
    assert (aviso and aviso["gravidade"]) == gravidade
    if aviso:
        assert "DATALAKE_MEMORIA" in aviso["acao"]


def test_aparece_na_telemetria_e_em_hoje(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    cheia: dict[str, Any] = {
        "processo_bytes": GB,
        "usada_bytes": int(1.9 * GB),
        "limite_bytes": 2 * GB,
        "usada_pct": 95.0,
        "encerrados_por_falta": 0,
    }
    monkeypatch.setattr(memoria, "medir", lambda: cheia)
    r = cliente.get("/v1/telemetria", "curador").json()
    assert r["infra"]["memoria"]["usada_pct"] == 95.0 and r["estado"] == "critico"
    assert (
        "95.0% de 2.0 GB" in next(m for m in r["melhorias"] if m["codigo"] == "memoria")["titulo"]
    )
    texto = cliente.get("/v1/telemetria.md", "curador").text
    assert "Memória: 1946 MB de 2048 MB (95.0%)" in texto
    assert "Memória do contêiner em 95.0%" in cliente.get("/v1/curadoria/hoje", "curador").text
