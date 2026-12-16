"""Cliente mínimo para robôs: copie este arquivo para o projeto do robô (depende só de httpx).

Envia e esquece. Se o datalake estiver fora do ar, o item vai para um arquivo local
(``.datalake-pendentes.jsonl``) e segue no próximo ``enviar`` ou em ``reenviar_pendentes()``:
o robô nunca perde uma captura por causa da rede.

Uso::

    from cliente_robo import Datalake

    dl = Datalake("https://datalake.exemplo", token="...")
    await dl.enviar(
        "tjrn-pje-1g:0801234-56.2024.8.20.0001:capa",
        html,
        origem=url,
        motor="tjrn-pje-1g",
        clientes=["escritorio-a"],
    )
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx


class Indisponivel(Exception):
    """Rede ou datalake fora do ar (5xx): o item fica guardado localmente."""


class Datalake:
    def __init__(
        self,
        url: str,
        token: str,
        pendentes: Path = Path(".datalake-pendentes.jsonl"),
        tentativas: int = 3,
    ) -> None:
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}
        self.pendentes = pendentes
        self.tentativas = tentativas

    async def enviar(
        self,
        chave: str,
        conteudo: str | dict[str, Any] | list[Any],
        *,
        origem: str | None = None,
        motor: str | None = None,
        clientes: list[str] | None = None,
        etiquetas: list[str] | None = None,
        metadados: dict[str, Any] | None = None,
    ) -> str:
        """Devolve ``novo``, ``repetido``, ``nova_versao`` ou ``guardado`` (sem conexão)."""
        item = {
            "chave": chave,
            "conteudo": conteudo,
            "origem": origem,
            "motor": motor,
            "clientes": clientes or [],
            "etiquetas": etiquetas or [],
            "metadados": metadados,
            "capturado_em": datetime.now(UTC).isoformat(),
        }
        await self.reenviar_pendentes()
        try:
            resposta = await self._post("/v1/brutos", item)
        except Indisponivel:
            self._guardar(item)
            return "guardado"
        status: str = resposta["status"]
        return status

    async def reenviar_pendentes(self) -> int:
        if not self.pendentes.exists():
            return 0
        itens = [json.loads(linha) for linha in self.pendentes.read_text().splitlines() if linha]
        if not itens:
            return 0
        try:
            for i in range(0, len(itens), 200):
                await self._post("/v1/brutos:lote", {"itens": itens[i : i + 200]})
        except Indisponivel:
            return 0
        self.pendentes.unlink()
        return len(itens)

    async def _post(self, caminho: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """4xx sobe como ``httpx.HTTPStatusError``: é erro do robô, guardar não adianta."""
        async with httpx.AsyncClient(timeout=30) as http:
            for tentativa in range(self.tentativas):
                if tentativa:
                    await asyncio.sleep(2**tentativa)
                try:
                    r = await http.post(self.url + caminho, json=corpo, headers=self.headers)
                except httpx.TransportError:
                    continue
                if r.status_code >= 500:
                    continue
                r.raise_for_status()
                resultado: dict[str, Any] = r.json()
                return resultado
        raise Indisponivel(f"datalake indisponível após {self.tentativas} tentativas")

    def _guardar(self, item: dict[str, Any]) -> None:
        with self.pendentes.open("a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
