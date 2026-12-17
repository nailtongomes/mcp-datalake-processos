"""Catálogo de sistemas por tribunal a partir do mapa mantido pelo operador (D-35).

Duas fontes, em JSON ``{"data": ...}`` (arquivo ou URL):

- sistemas: ``{"TJMA-1G-PJE": "https://pje.tjma.jus.br/pje/login.seam", ...}`` (link de login);
- sinônimos: ``{"8.10": ["TJMA-1G-PJE", "TJMA-2G-PJE"], ...}`` (J.TR do número CNJ -> sistemas,
  na ordem em que o robô deve tentar).

Vira ``pedidos.tribunais`` e ``pedidos.sistemas`` no ``pacote.json``. Os códigos ficam em
minúsculas, com espaço trocado por hífen (``TRE AC-2G-PJE`` -> ``tre-ac-2g-pje``): é o mesmo
nome que o robô usa no ``sistema`` da reserva e no endereço (D-31). Regras que o operador já
pôs à mão num sistema (``desde_ano``, ``ate_ano``, ``origens``) são mantidas.

Roda fora da API (``datalake catalogo``): a API não busca nada na rede.
"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path
from typing import Any

_TRIBUNAL = re.compile(r"^\d\.\d{2}$")
_SISTEMA = re.compile(r"^[a-z0-9._-]{1,60}$")


def codigo(nome: str) -> str:
    """``TRE AC-2G-PJE`` -> ``tre-ac-2g-pje``."""
    return re.sub(r"[^a-z0-9._-]+", "-", " ".join(str(nome).split()).lower()).strip("-")


def ler(origem: str) -> Any:
    """Arquivo ou URL http(s) com ``{"data": ...}`` (ou o próprio mapa)."""
    if re.match(r"^https?://", origem):
        pedido = urllib.request.Request(  # noqa: S310 - só http(s), conferido acima
            origem, headers={"User-Agent": "datalake-catalogo"}
        )
        with urllib.request.urlopen(pedido, timeout=30) as resposta:  # noqa: S310 - http(s)
            dados = json.loads(resposta.read().decode("utf-8"))
    else:
        dados = json.loads(Path(origem).read_text(encoding="utf-8"))
    return dados.get("data", dados) if isinstance(dados, dict) else dados


def montar(
    sistemas: dict[str, Any], sinonimos: dict[str, Any], atual: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``{"tribunais": ..., "sistemas": ...}`` para ``pacote.json`` > ``pedidos``.

    ``atual`` é o ``pedidos`` de hoje: as regras escritas à mão por sistema continuam."""
    atual = atual or {}
    regras: dict[tuple[str, str], dict[str, Any]] = {
        (t, r["sistema"]): {k: v for k, v in r.items() if k != "sistema"}
        for t, rotas in (atual.get("tribunais") or {}).items()
        for r in rotas
        if isinstance(r, dict) and "sistema" in r
    }
    tribunais: dict[str, list[dict[str, Any]]] = {}
    for tribunal, nomes in sorted(sinonimos.items()):
        if not _TRIBUNAL.match(tribunal) or not isinstance(nomes, list):
            raise ValueError(f"sinônimos: esperava 'J.TR': [sistemas], veio {tribunal!r}")
        rotas = []
        for nome in dict.fromkeys(codigo(n) for n in nomes):
            if not _SISTEMA.match(nome):
                raise ValueError(f"sinônimos: código de sistema inválido em {tribunal}: {nome!r}")
            rotas.append({"sistema": nome, **regras.get((tribunal, nome), {})})
        if rotas:
            tribunais[tribunal] = rotas
    logins = {}
    for nome, url in sorted(sistemas.items()):
        if isinstance(url, str) and re.match(r"^https?://", url):
            logins[codigo(nome)] = {"login": url}
    return {"tribunais": tribunais, "sistemas": logins}


def atualizar_pacote(pacote: Path, sistemas: str, sinonimos: str) -> dict[str, int]:
    config = pacote / "pacote.json"
    dados = json.loads(config.read_text(encoding="utf-8"))
    pedidos = dados.setdefault("pedidos", {})
    novo = montar(ler(sistemas), ler(sinonimos), pedidos)
    pedidos.update(novo)
    config.write_text(json.dumps(dados, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"tribunais": len(novo["tribunais"]), "sistemas": len(novo["sistemas"])}
