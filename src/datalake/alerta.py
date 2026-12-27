"""Aviso ao dono quando o serviço para de fazer algo (D-260).

O painel já mostra, mas só a quem abre. Sai pelo mesmo mensageiro dos clientes (D-212), que
entrega e repete, para o endereço de ``DATALAKE_AVISO_URL``. Um aviso por problema por dia: a chave
traz o dia, e o mensageiro não entrega duas vezes a mesma, nem depois de um reinício.

Não cobre a queda do servidor inteiro. Para isso, um monitor de fora (examples/monitor).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from . import __version__
from .db import COMO_VOLTAR
from .servicos import Servicos
from .webhooks import Fora

log = logging.getLogger(__name__)

A_CADA = 600
# O que para o serviço, dos códigos de ``telemetria.melhorias``. O resto espera em Hoje.
PARADO = ("worker_atrasado", "backup_atrasado", "disco")
DIA = 86_400


async def problemas(
    servicos: Servicos, retrato: Callable[[], Awaitable[dict[str, Any]]]
) -> list[dict[str, str]]:
    try:
        achados = (await retrato())["melhorias"]
    except Exception:
        if not servicos.db.estragada:
            raise
        achados = []
    saida = [
        {"codigo": m["codigo"], "titulo": m["titulo"], "acao": m["acao"]}
        for m in achados
        if m["codigo"] in PARADO
    ]
    if servicos.db.estragada:
        titulo = "A base está com defeito: nada mais é gravado com segurança"
        saida.insert(0, {"codigo": "base_com_defeito", "titulo": titulo, "acao": COMO_VOLTAR})
    return saida


async def laco(
    servicos: Servicos,
    retrato: Callable[[], Awaitable[dict[str, Any]]],
    parar: asyncio.Event,
) -> None:
    # O primeiro diz que o caminho funciona, uma vez por versão.
    fila = [
        {
            "codigo": f"ligado_{__version__}",
            "titulo": f"Datalake {__version__} no ar",
            "acao": "Nada a fazer: se algo parar, o aviso chega por aqui.",
        }
    ]
    enviados: set[tuple[str, int]] = set()
    while not parar.is_set():
        dia = int(time.time() // DIA)
        try:
            for p in fila or await problemas(servicos, retrato):
                if (p["codigo"], dia) not in enviados:
                    await servicos.webhooks.avisar_dono(p, dia)
                    enviados.add((p["codigo"], dia))
            fila = []
        except Fora as exc:
            log.warning("aviso ao dono não saiu: %s", exc)
        except Exception:
            log.exception("falha ao conferir o que avisar ao dono")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), A_CADA)
