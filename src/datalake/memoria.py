"""Quanta memória o serviço usa e quanto falta para o limite do contêiner (D-223).

O número que o contêiner dá inclui o cache de arquivos, que cresce até o limite com qualquer banco
grande e é devolvido na hora em que alguém precisa. Aqui ele fica de fora: conta só o que, se
faltar, faz o sistema encerrar um processo.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

CGROUP = Path("/sys/fs/cgroup")
PROC = Path("/proc")


def _numero(caminho: Path) -> int | None:
    try:
        return int(caminho.read_text().strip())
    except (OSError, ValueError):  # não existe, ou "max": sem limite
        return None


def _pares(caminho: Path) -> dict[str, int]:
    """Arquivos do kernel com uma chave e um número por linha."""
    try:
        linhas = [x.replace(":", " ").split() for x in caminho.read_text().splitlines()]
    except OSError:
        return {}
    return {x[0]: int(x[1]) for x in linhas if len(x) > 1 and x[1].isdigit()}


def _do_conteiner(cgroup: Path) -> tuple[int | None, int | None, int]:
    """Limite, uso e processos encerrados por falta de memória. Aceita as duas versões do cgroup."""
    if (cgroup / "memory.stat").exists():
        contas = _pares(cgroup / "memory.stat")
        limite, bruto = _numero(cgroup / "memory.max"), _numero(cgroup / "memory.current")
        cache = contas.get("active_file", 0) + contas.get("inactive_file", 0)
        cache += contas.get("slab_reclaimable", 0)
        mortos = _pares(cgroup / "memory.events").get("oom_kill", 0)
    else:
        v1 = cgroup / "memory"
        contas = _pares(v1 / "memory.stat")
        limite = _numero(v1 / "memory.limit_in_bytes")
        bruto = _numero(v1 / "memory.usage_in_bytes")
        cache = contas.get("total_active_file", 0) + contas.get("total_inactive_file", 0)
        mortos = _pares(v1 / "memory.oom_control").get("oom_kill", 0)
    return limite, None if bruto is None else max(0, bruto - cache), mortos


def medir(cgroup: Path = CGROUP, proc: Path = PROC) -> dict[str, Any]:
    """``limite_bytes`` é nulo fora de contêiner, ou num contêiner sem limite."""
    kb = _pares(proc / "self" / "status")
    maquina = _pares(proc / "meminfo").get("MemTotal", 0) * 1024
    limite, usada, mortos = _do_conteiner(cgroup)
    if limite is not None and maquina and limite >= maquina:
        limite = None  # o cgroup v1 escreve um número enorme no lugar de "sem limite"
    return {
        "processo_bytes": kb["VmRSS"] * 1024 if "VmRSS" in kb else None,
        "usada_bytes": usada,
        "limite_bytes": limite,
        "usada_pct": round(100 * usada / limite, 1) if limite and usada is not None else None,
        "encerrados_por_falta": mortos,
    }
