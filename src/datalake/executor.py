"""Execução dos scripts fora do processo da API (D-08).

Cada item vai para um processo do pool (``spawn``), que recebe o código dos candidatos, chama
``reconhece`` na ordem de preferência e ``extrai`` no escolhido. O processo da API só valida a
saída. Assim um script lento, que trava ou que estoura memória não derruba a API nem o worker.

Limites do processo filho: tempo, memória, ambiente vazio e um audit hook que recusa rede,
gravação em arquivo, subprocesso e ``ctypes`` (D-48). Script é função pura de texto para dict
e não precisa de nada disso. O hook é defesa em profundidade, não um sandbox: o controle
principal de código proposto é o token ``ia`` e a aprovação do curador.
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import select
import signal
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict
from types import ModuleType
from typing import Any

from .biblioteca import Candidato
from .limpeza_html import limpar_html

_MEMORIA_BYTES = 512 * 1024 * 1024
SAIDA_BYTES = 8 * 1024 * 1024  # o dict que um script devolve, em JSON
_cache: dict[str, ModuleType] = {}

# Eventos de auditoria (PEP 578) que um script nunca precisa disparar.
_PROIBIDOS = frozenset(
    {
        "socket.connect",
        "socket.bind",
        "socket.sendto",
        "socket.sendmsg",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.fork",
        "os.forkpty",
        "os.kill",
        "os.killpg",
        "os.remove",
        "os.rename",
        "os.rmdir",
        "os.mkdir",
        "os.chmod",
        "os.chown",
        "os.link",
        "os.symlink",
        "os.truncate",
        "os.putenv",
        "shutil.rmtree",
        "ctypes.dlopen",
        "ctypes.dlsym",
        "ctypes.cdata",
        "sqlite3.connect",
        "urllib.Request",
        "webbrowser.open",
    }
)
_IMPORTS_PROIBIDOS = frozenset({"ctypes", "_ctypes", "cffi", "_posixsubprocess", "pty"})
_ESCRITA = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


class ScriptProibido(RuntimeError):
    pass


def _auditar(evento: str, args: tuple[Any, ...]) -> None:
    if evento in _PROIBIDOS:
        raise ScriptProibido(f"script não pode usar {evento}")
    if evento == "import" and args and str(args[0]).split(".")[0] in _IMPORTS_PROIBIDOS:
        raise ScriptProibido(f"script não pode importar {args[0]}")
    if evento == "open" and len(args) >= 3:
        modo, flags = args[1], args[2]
        if (isinstance(modo, str) and any(c in modo for c in "wax+")) or (
            isinstance(flags, int) and flags & _ESCRITA
        ):
            raise ScriptProibido("script não pode gravar arquivo")


def _morrer_com_o_pai() -> None:
    """Se o serviço for morto sem aviso (``kill -9``, falta de memória), o filho não fica para trás.

    O cano por onde o pai criou este processo fecha quando ele morre, por qualquer motivo. O
    kernel avisa com SIGIO, que encerra o processo na hora, mesmo com um script em laço."""
    pai = multiprocessing.parent_process()
    if pai is None or not hasattr(signal, "SIGIO"):  # pragma: no cover - Windows
        return
    import fcntl

    cano = pai.sentinel
    signal.signal(signal.SIGIO, signal.SIG_DFL)
    fcntl.fcntl(cano, fcntl.F_SETOWN, os.getpid())
    fcntl.fcntl(cano, fcntl.F_SETFL, fcntl.fcntl(cano, fcntl.F_GETFL) | os.O_ASYNC)
    if select.select([cano], [], [], 0)[0]:  # morreu antes, enquanto este processo abria
        os._exit(1)


def _iniciar_filho() -> None:
    _morrer_com_o_pai()
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (_MEMORIA_BYTES, _MEMORIA_BYTES))
    except (ImportError, ValueError, OSError):  # pragma: no cover - fora do Linux
        pass
    os.environ.clear()  # o script não vê tokens nem URLs do serviço
    # Import tardio de módulo sem .pyc tentaria gravar o cache: com o hook, isso viraria
    # ScriptProibido em ambiente limpo (imagem nova, venv sem bytecode). O filho não grava.
    sys.dont_write_bytecode = True
    sys.addaudithook(_auditar)  # depois disto, sem rede, escrita nem subprocesso (D-48)


def _modulo(nome: str, sha: str, codigo: str) -> ModuleType:
    mod = _cache.get(sha)
    if mod is None:
        mod = ModuleType(f"datalake_script_{nome}_{sha[:8]}")
        exec(compile(codigo, f"<script {nome}>", "exec"), mod.__dict__)  # noqa: S102
        _cache[sha] = mod
    return mod


def _erro(exc: BaseException) -> str:
    # Não consultar linecache (abre arquivos, proibido pelo seccomp).
    quadro = exc.__traceback__
    while quadro and quadro.tb_next:
        quadro = quadro.tb_next
    onde = f" (linha {quadro.tb_lineno})" if quadro else ""
    return f"{type(exc).__name__}: {exc}{onde}"[:2000]


def classificar(item: str, candidatos: list[dict[str, Any]]) -> dict[str, Any]:
    """Roda no processo filho. Devolve só tipos simples (JSON)."""
    item = limpar_html(item)
    reconheceram: list[dict[str, Any]] = []
    for c in candidatos:
        # Vêm do preferido para o último: quem está abaixo de quem já reconheceu não é tentado.
        if reconheceram and tuple(c["rank"]) != tuple(reconheceram[0]["rank"]):
            break
        try:
            mod = _modulo(c["nome"], c["sha"], c["codigo"])
            if mod.reconhece(item):
                reconheceram.append(c)
        except Exception as exc:
            return {
                "status": "excecao",
                "script": c["nome"],
                "versao": c["versao"],
                "erro": f"reconhece: {_erro(exc)}",
            }
    if not reconheceram:
        return {"status": "sem_script"}
    escolhido = reconheceram[0]
    if len(reconheceram) > 1:
        nomes = ", ".join(c["nome"] for c in reconheceram)
        return {"status": "ambiguo", "erro": "mais de um script reconhece: " + nomes}
    base = {"script": escolhido["nome"], "versao": escolhido["versao"], "sha": escolhido["sha"]}
    try:
        dados = _modulo(escolhido["nome"], escolhido["sha"], escolhido["codigo"]).extrai(item)
        # O limite vale aqui, antes de a saída atravessar para o processo da API (D-195).
        texto = json.dumps(dados, ensure_ascii=False)
        if len(texto.encode("utf-8", "surrogatepass")) > SAIDA_BYTES:
            raise MemoryError(f"a saída passou de {SAIDA_BYTES // 1024**2} MB")
    except Exception as exc:
        return {"status": "excecao", **base, "erro": f"extrai: {_erro(exc)}"}
    return {"status": "ok", **base, "dados": dados}


class Executor:
    def __init__(self, processos: int, timeout: float) -> None:
        self.processos = max(1, processos)
        self.timeout = timeout
        self._pool: ProcessPoolExecutor | None = None
        self._vagas = asyncio.Semaphore(self.processos)

    def _novo_pool(self, processos: int) -> ProcessPoolExecutor:
        # spawn: o filho não herda threads, conexões nem o estado do loop da API.
        ctx = multiprocessing.get_context("spawn" if sys.platform != "win32" else None)
        return ProcessPoolExecutor(processos, mp_context=ctx, initializer=_iniciar_filho)

    def _descartar(self, pool: ProcessPoolExecutor) -> None:
        if pool is self._pool:
            self._pool = None
        # Um filho preso num laço não termina sozinho: mata os processos antes de descartar o
        # pool. ``_processes`` é interno, mas é a única forma de interromper um ProcessPool.
        for proc in list((getattr(pool, "_processes", None) or {}).values()):
            proc.kill()
        pool.shutdown(wait=False)

    async def executar(self, item: str, candidatos: list[Candidato]) -> dict[str, Any]:
        if not candidatos:
            return {"status": "sem_script"}
        return await self.rodar(classificar, item, [asdict(c) for c in candidatos])

    async def rodar(self, funcao: Callable[..., dict[str, Any]], *args: Any) -> dict[str, Any]:
        """Uma função de topo de módulo no processo filho, com os mesmos limites dos scripts."""
        async with self._vagas:
            erro = ""
            # Morreu um processo do pool, o Python condena o pool inteiro, e quem estava nele cai
            # junto. Cada um tenta de novo sozinho, num processo só dele: aí a culpa fica clara.
            for sozinho in (False, True):
                if sozinho:
                    pool = self._novo_pool(1)
                else:
                    pool = self._pool = self._pool or self._novo_pool(self.processos)
                try:
                    # O envio também falha quando o processo morreu parado, entre dois itens.
                    futuro = asyncio.get_running_loop().run_in_executor(pool, funcao, *args)
                    return await asyncio.wait_for(futuro, self.timeout)
                except TimeoutError:
                    self._descartar(pool)
                    return {"status": "timeout", "erro": f"passou de {self.timeout:g} s"}
                except (BrokenProcessPool, MemoryError) as exc:
                    self._descartar(pool)
                    erro = "faltou memória" if isinstance(exc, MemoryError) else "ele morreu"
                finally:
                    if sozinho:
                        self._descartar(pool)
            return {"status": "excecao", "erro": f"o parser derrubou o processo: {erro}"}

    def fechar(self) -> None:
        if self._pool is not None:
            self._descartar(self._pool)
