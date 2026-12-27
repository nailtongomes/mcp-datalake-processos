"""O que cai enquanto o serviço funciona, e volta sozinho (D-257)."""

from __future__ import annotations

import contextlib
import os
import signal
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import select, update

from datalake import estados
from datalake.pipeline import TROPECOS
from datalake.schema import brutos

from .conftest import Cliente
from .test_autonomia import _cnj
from .test_contribuir import item, mandar, software
from .test_esteira import CNJ, HTML, SCRIPT_NOVO, _script

# Morre como quem o sistema mata por falta de memória: sem exceção, sem aviso.
MATADOR = SCRIPT_NOVO.replace("""'class="capa"' in item""", "'MATA' in item").replace(
    "def extrai(item):\n", "def extrai(item):\n    import os\n    os._exit(9)\n"
)


def mandar_capas(cliente: Cliente, *numeros: int) -> None:
    for n in numeros:
        cliente.enviar(f"tjrn-pje-1g:{_cnj(n)}:capa", HTML.replace(CNJ, _cnj(n)))


def capturas(cliente: Cliente) -> list[Any]:
    async def ler() -> list[Any]:
        async with cliente.servicos.db.leitura() as conn:
            q = await conn.execute(select(brutos.c.entidade, brutos.c.estado, brutos.c.erro))
            return list(q.all())

    return cliente.http.portal.call(ler)  # type: ignore[union-attr, no-any-return]


def matar_os_processos(cliente: Cliente) -> None:
    pool = cliente.servicos.executor._pool
    assert pool is not None
    filhos = list(pool._processes.values())
    assert filhos
    for p in filhos:
        assert p.pid
        os.kill(p.pid, signal.SIGKILL)
        p.join(10)


def test_processo_de_parser_morto_nao_para_a_leitura(cliente: Cliente) -> None:
    mandar_capas(cliente, 1)
    cliente.processar()
    matar_os_processos(cliente)
    mandar_capas(cliente, *range(2, 10))
    cliente.processar()
    assert Counter(c.estado for c in capturas(cliente)) == {estados.LIMPO: 9}


def test_so_o_parser_que_derruba_leva_a_culpa(cliente: Cliente, pacote: Path) -> None:
    _script(pacote, "capa_matadora", MATADOR)
    cliente.post("/v1/biblioteca/recarregar")
    mandar_capas(cliente, *range(1, 7))
    culpada = _cnj(50)
    cliente.enviar(f"tjrn-pje-1g:{culpada}:capa", f"<html>MATA {culpada}</html>")
    mandar_capas(cliente, *range(7, 13))
    cliente.processar()
    presas = [c for c in capturas(cliente) if c.estado != estados.LIMPO]
    assert [c.entidade for c in presas] == [culpada]
    assert presas[0].erro == "excecao: o parser derrubou o processo: ele morreu"


def test_software_que_manda_com_o_processo_morto_recebe_a_ficha(cliente: Cliente) -> None:
    mandar_capas(cliente, 1)
    cliente.processar()
    matar_os_processos(cliente)
    r = mandar(cliente, software(cliente), item(tipo="capa"))
    assert r["contagem"] == {"na_ficha": 1} and r["processos"][0]["ficha"]


def test_o_que_falhou_por_isso_volta_a_fila_ao_subir(cliente: Cliente) -> None:
    """A versão anterior deixou pendências com o nome do erro do Python. Outras ficam onde estão."""
    mandar_capas(cliente, 1)
    cliente.enviar(f"tjrn-pje-1g:{_cnj(2)}:capa", "<html>formato que ninguém conhece</html>")

    async def morto(*_: Any, **__: Any) -> dict[str, Any]:
        raise RuntimeError("BrokenProcessPool: A child process terminated abruptly")

    normal = cliente.servicos.executor.executar
    cliente.servicos.executor.executar = morto  # type: ignore[method-assign]
    for _ in range(TROPECOS):
        with contextlib.suppress(RuntimeError):
            cliente.processar()
    cliente.servicos.executor.executar = normal  # type: ignore[method-assign]

    async def outra() -> None:
        async with cliente.servicos.db.escrita() as conn:
            alvo = brutos.c.entidade == _cnj(2)
            await conn.execute(update(brutos).where(alvo).values(erro="nenhum parser reconhece"))

    cliente.http.portal.call(outra)  # type: ignore[union-attr]
    assert {c.estado for c in capturas(cliente)} == {estados.FALHOU}

    cliente.http.portal.call(cliente.servicos.recarregar_biblioteca)  # type: ignore[union-attr]
    cliente.processar()
    assert {c.entidade: c.estado for c in capturas(cliente)} == {
        _cnj(1): estados.LIMPO,
        _cnj(2): estados.FALHOU,
    }
