"""Avaliação descartável de propostas em Linux. Apenas JSON pelos pipes (D-82)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import importlib
import json
import sys
from dataclasses import asdict
from typing import Any

from .biblioteca import Candidato
from .executor import _MEMORIA_BYTES, SAIDA_BYTES, _auditar, classificar


class AvaliacaoInterrompida(RuntimeError):
    pass


def _restringir() -> None:
    import resource

    # Carregar os parsers antes de fechar o acesso ao sistema de arquivos.
    for nome in (
        "selectolax.lexbor",
        "encodings.gbk",
        "encodings.cp1252",
        "html.parser",
        "unicodedata",
        "urllib.parse",
        "datetime",
        "decimal",
        "hashlib",
        "re",
        "json",
        "statistics",
    ):
        importlib.import_module(nome)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (_MEMORIA_BYTES, _MEMORIA_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    # SCMP_ACT_KILL_PROCESS por padrão. Sem open, rede, criação de processos ou exec.
    filtro = lib.seccomp_init(ctypes.c_uint32(0x80000000))
    if not filtro:
        raise RuntimeError("seccomp indisponível")
    for chamada in [
        "read",
        "write",
        "close",
        "brk",
        "mmap",
        "munmap",
        "mremap",
        "mprotect",
        "madvise",
        "futex",
        "clock_gettime",
        "getpid",
        "gettid",
        "getrandom",
        "rt_sigaction",
        "rt_sigprocmask",
        "rt_sigreturn",
        "sigaltstack",
        "exit",
        "exit_group",
    ]:
        numero = lib.seccomp_syscall_resolve_name(chamada.encode())
        if numero < 0 or lib.seccomp_rule_add(filtro, 0x7FFF0000, numero, 0):
            raise RuntimeError("regra seccomp indisponível")
    if lib.seccomp_load(filtro):
        raise RuntimeError("não foi possível ativar seccomp")


def _filho() -> None:
    entrada = sys.stdin.buffer
    saida = sys.stdout.buffer
    sys.stdout = sys.stderr
    _restringir()
    sys.addaudithook(_auditar)
    for linha in entrada:
        item, candidatos = json.loads(linha)
        resultado = classificar(item, candidatos)
        saida.write(json.dumps(resultado, ensure_ascii=False, allow_nan=False).encode() + b"\n")
        saida.flush()


class Isolado:
    """Um filho por avaliação, com tempo por entrada e limite de saída por mensagem."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.processo: asyncio.subprocess.Process | None = None

    async def executar(self, item: str, candidatos: list[Candidato]) -> dict[str, Any]:
        if not candidatos:
            return {"status": "sem_script"}
        try:
            async with asyncio.timeout(self.timeout):
                if self.processo is None:
                    self.processo = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-I",
                        "-B",
                        "-m",
                        "datalake.isolamento",
                        env={},
                        cwd="/",
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        limit=SAIDA_BYTES + 64 * 1024,  # a saída e o envelope
                    )
                proc = self.processo
                assert proc.stdin and proc.stdout
                dados = json.dumps([item, [asdict(c) for c in candidatos]], ensure_ascii=False)
                proc.stdin.write(dados.encode() + b"\n")
                await proc.stdin.drain()
                resposta = json.loads(await proc.stdout.readline())
                if not isinstance(resposta, dict) or not isinstance(resposta.get("status"), str):
                    raise ValueError("resposta inválida")
                if resposta["status"] not in ("ok", "sem_script", "excecao", "ambiguo"):
                    raise ValueError("estado inválido")
                if resposta["status"] == "excecao" and "MemoryError" in str(resposta.get("erro")):
                    # Repetir em cada amostra só ocuparia a vaga de avaliação (D-195).
                    raise AvaliacaoInterrompida(
                        "avaliação interrompida: o script passou do limite de memória ou de saída"
                    )
                if resposta["status"] == "ok" and (
                    "dados" not in resposta
                    or not any(
                        (resposta.get("script"), resposta.get("versao"), resposta.get("sha"))
                        == (c.nome, c.versao, c.sha)
                        for c in candidatos
                    )
                ):
                    raise ValueError("resultado sem identificação válida")
                return resposta
        except (OSError, ValueError, RecursionError) as exc:
            raise AvaliacaoInterrompida(
                "avaliação interrompida pelo isolamento ou limite de recursos"
            ) from exc

    async def fechar(self) -> None:
        proc = self.processo
        if proc is not None:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
            await proc.communicate()


if __name__ == "__main__":
    _filho()
