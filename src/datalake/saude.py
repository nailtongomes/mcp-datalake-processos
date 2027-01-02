"""O que a IA que cuida do serviço vê, e a cópia que ela pode pedir (D-367).

Ela não vê processo, pessoa nem texto escrito por outros: uma frase plantada numa página não chega a
quem sugere comando para o servidor. Por isso aqui se escolhe o que **entra**, item por item. Campo
novo na telemetria ou em Hoje não passa sozinho.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import backup, remoto
from .config import Settings
from .erros import Conflito
from .schema import sinais
from .sinais import ABERTO, SISTEMA

log = logging.getLogger(__name__)
HORA = 3600
ENTRE_COPIAS = HORA
ENTRE_TESTES = 6 * HORA  # o teste baixa a cópia inteira
MAX_ANOTADOS = 20
Acao = Literal["fazer", "testar_fora"]

# De Hoje, só o que é do serviço leva o título. Do resto vai a conta: o título pode citar alguém.
DO_SERVICO = {
    "configuracao",
    "fichas_pararam",
    "fonte_fora_do_ar",
    "login_vencido",
    "pedidos_parados",
    "releituras",
    "tokens_vencendo",
    "vigias_atrasadas",
    "webhooks",
}
_COMPOSE = "docker compose -f compose.producao.yaml"
_CONFERIR = f"{_COMPOSE} run --rm datalake verificar-config"
# O que o dono cola no servidor, em /opt/datalake/deploy. A IA sugere; não roda.
COMANDOS = {
    "backup_atrasado": f"{_COMPOSE} exec datalake datalake backup",
    "backup_remoto": f"{_COMPOSE} exec datalake datalake backup-remoto enviar",
    "configuracao": _CONFERIR,
    "worker_atrasado": f"{_COMPOSE} logs --tail 100 datalake",
    "erro_interno": f"{_COMPOSE} logs --tail 200 datalake",
    "disco": "df -h && docker system df",
}


class Copia:
    """A última cópia pedida. Uma por vez, em segundo plano: leva minutos numa base grande."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ultima: dict[str, Any] | None = None
        self._tarefa: asyncio.Task[None] | None = None

    def pedir(self, acao: Acao) -> dict[str, Any]:
        if self._tarefa is not None and not self._tarefa.done():
            raise Conflito("já há uma cópia ou um teste em andamento: veja em saude_do_servico")
        self._conferir(acao)
        self.ultima = {"acao": acao, "situacao": "andando", "desde": time.time()}
        faz: Callable[[], dict[str, Any]] = (
            (lambda: backup.fazer(self.settings, backup.PEDIDA))
            if acao == "fazer"
            else (lambda: remoto.testar_e_anotar(self.settings))
        )
        self._tarefa = asyncio.create_task(self._rodar(self.ultima, faz))
        return self.ultima

    def _conferir(self, acao: Acao) -> None:
        s, agora = self.settings, time.time()
        if acao == "testar_fora":
            if not remoto.ligado(s):
                raise Conflito("a cópia fora do servidor está desligada: quem liga é o dono")
            d = remoto.ler_situacao(s)
            ja = max(d.get("testado_em") or 0, d.get("teste_tentado_em") or 0)
            if agora - ja < ENTRE_TESTES:
                raise Conflito(f"a cópia de fora foi testada há {_ha(agora - ja)}: espere 6 horas")
            return
        banco = s.arquivo_banco
        if banco is None:
            raise Conflito("backup só para SQLite em arquivo")
        ultima = backup.ultimo(s)
        if ultima is not None and ultima["idade_seconds"] < ENTRE_COPIAS:
            raise Conflito(f"já há uma cópia de {_ha(ultima['idade_seconds'])} atrás: não precisa")
        # A cópia aberta e a compactada existem juntas por um momento.
        if shutil.disk_usage(s.data_dir).free < 3 * banco.stat().st_size:
            raise Conflito("o disco não tem folga para mais uma cópia: avise o dono")

    async def _rodar(self, anotacao: dict[str, Any], faz: Callable[[], dict[str, Any]]) -> None:
        try:
            await asyncio.to_thread(faz)
            anotacao["situacao"] = "pronta"
        except Exception:
            log.exception("a cópia pedida falhou")
            anotacao["situacao"] = "falhou: o motivo está no log do serviço"
        anotacao["fim"] = time.time()


def _ha(segundos: float) -> str:
    minutos = round(segundos / 60)
    return f"{minutos} min" if minutos < 120 else f"{round(minutos / 60)} h"


async def anotados(conn: AsyncConnection) -> list[dict[str, Any]]:
    """O que o próprio serviço percebeu (D-229). O que gente e software escreveram fica de fora."""
    s = sinais.c
    q = select(s.id, s.categoria, s.texto, s.contexto, s.criado_em)
    dele = q.where(s.estado == ABERTO, s.papel == SISTEMA).order_by(s.id.desc())
    return [dict(r) for r in (await conn.execute(dele.limit(MAX_ANOTADOS))).mappings()]


def montar(
    retrato: dict[str, Any],
    fila: list[dict[str, Any]],
    percebidos: list[dict[str, Any]],
    copia: dict[str, Any] | None,
) -> dict[str, Any]:
    """``retrato``: a telemetria. ``fila``: os itens de Hoje."""
    infra, e = retrato["infra"], retrato["eficiencia"]
    local = infra["backup"]["ultimo"]
    return {
        "versao": retrato["servico"]["versao"],
        "estado": retrato["estado"],
        "frase": e["frase"],
        "sinais": [
            {k: s[k] for k in ("pergunta", "situacao", "texto", "meta")} for s in e["sinais"]
        ],
        "maquina": {
            "disco": infra["disco"],
            "memoria": infra["memoria"],
            "banco_bytes": infra["banco_bytes"],
            "crescimento": infra["crescimento"],
        },
        "copias": {
            "diaria_ligada": infra["backup"]["ativo"],
            "ultima_ha_seconds": local["idade_seconds"] if local else None,
            "fora_do_servidor": infra["backup"]["remoto"],
            "pedida": copia,
        },
        "melhorias": [
            {k: m[k] for k in ("codigo", "gravidade", "titulo", "acao")} | _comando(m["codigo"])
            for m in retrato["melhorias"]
        ],
        "hoje": [_de_hoje(i) for i in fila if i["tipo"] in DO_SERVICO],
        "hoje_outros": sum(i["tipo"] not in DO_SERVICO for i in fila),
        "rotas_com_erro": [
            {"rota": r["rota"], "erros": r["5xx"], "chamadas": r["n"]}
            for r in (retrato.get("http") or {}).get("rotas", [])
            if r.get("5xx")
        ],
        "percebidos": percebidos,
    }


def _comando(codigo: str) -> dict[str, str]:
    return {"comando": COMANDOS[codigo]} if codigo in COMANDOS else {}


def _de_hoje(item: dict[str, Any]) -> dict[str, Any]:
    saida = {k: item[k] for k in ("tipo", "prioridade", "titulo", "total", "quem_decide")}
    if item["tipo"] == "configuracao":  # aqui os exemplos são códigos do próprio serviço
        saida["codigos"] = [x["codigo"] for x in item["exemplos"]]
    return saida | _comando(item["tipo"])
