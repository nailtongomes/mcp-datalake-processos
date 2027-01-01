"""Os avisos de Hoje com que o curador aceita conviver (D-356).

O aceito sai da fila e fica numa lista, de onde volta com um clique. Ele também volta sozinho
quando cresce bem além do que foi aceito: aceitar 7 conflitos não é aceitar 70.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .db import inserir
from .schema import aceitos, auditoria

ACOES = ("aceitar", "voltar")
CONFIGURACAO = "configuracao."  # cada item de configuração se aceita sozinho, pelo código
# Só o que não atrasa ninguém nem perde dado. O que fica de fora pede ação: cliente esperando,
# erro, servidor em risco, login vencido, leitura que piorou.
ACEITAVEIS = {
    "conflitos": "Processos em que as fontes discordam",
    "parciais": "Fichas com captura parcial",
    "fontes_incompletas": "Capturas cortadas",
    "sem_captura": "Fichas de parser antigo sem a captura original",
    "sugestoes_ia": "Leituras de IA que não trocaram o valor da ficha",
    "regra_da_ia": "Leituras que a IA repete e poderiam virar regra",
    "scripts_fora_do_repositorio": "Parsers que só existem na produção",
    "scripts_locais_superados": "Scripts locais que a imagem já superou",
    "vigias_sem_acesso": "Vigias de clientes que ficaram sem acesso",
    "clientes_fora_do_ritmo": "Programas que passam do limite ou repetem a chamada",
}


def cresceu(total: int, aceito: int) -> bool:
    """Metade a mais, e pelo menos cinco: um caso novo por dia não traz o aviso de volta."""
    return total > max(aceito * 1.5, aceito + 4)


def titulo(tipo: str) -> str:
    return ACEITAVEIS.get(tipo) or f"Configuração: {tipo.removeprefix(CONFIGURACAO)}"


async def ler(conn: AsyncConnection) -> dict[str, dict[str, Any]]:
    linhas = await conn.execute(select(aceitos).order_by(aceitos.c.desde))
    return {r.tipo: {"total": r.total, "desde": r.desde, "por": r.por} for r in linhas}


async def decidir(
    conn: AsyncConnection, tipo: str, acao: str, total: int, token: str, quem: str
) -> bool:
    """Diz se mudou algo. Aceitar de novo vale: o total aceito passa a ser o de agora."""
    agora = time.time()
    if acao == "aceitar":
        valores = {"total": total, "desde": agora, "por": quem[:100]}
        q = inserir(conn, aceitos).values(tipo=tipo, **valores)
        await conn.execute(q.on_conflict_do_update(index_elements=["tipo"], set_=valores))
    elif not (await conn.execute(delete(aceitos).where(aceitos.c.tipo == tipo))).rowcount:
        return False
    await conn.execute(
        insert(auditoria).values(
            quando=agora,
            quem=token,
            acao="aceitar_aviso" if acao == "aceitar" else "voltar_aviso",
            alvo=tipo,
            detalhes={"total": total} if acao == "aceitar" else {},
        )
    )
    return True
