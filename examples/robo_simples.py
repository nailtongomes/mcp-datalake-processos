"""O mínimo que um robô precisa: um ``requests.post`` por captura (D-40).

Copie a função ``enviar`` para o robô. Ela não levanta exceção por causa do datalake: se a rede
ou o serviço falharem, a captura vai para ``.datalake-pendentes.jsonl`` e é reenviada na próxima
chamada. O datalake classifica, consolida a ficha e registra o que deu errado; o robô só envia.

Uso::

    enviar("tjrn-pje-1g", "0801234-12.2024.8.20.0001", "capa", html, origem=url)
    enviar(..., etiquetas="novo_processo;cliente_kje;adv_fulano;servico_arquivamento")

O ``tipo`` diz o que a página é (capa, movimentacao, publicacao, documentos...). Se a
biblioteca ainda não tiver script para o formato, o item fica guardado num grupo de pendências
e aparece na telemetria como melhoria a fazer: nada se perde.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import requests

# Etiquetas: ``"a;b;c"`` ou lista. Marcam o processo (não a captura) e servem para montar bases
# e visões por cliente, advogado ou serviço depois (D-21, D-45). Etiqueta inválida é ignorada,
# nunca derruba a captura.
URL = os.environ.get("DATALAKE_URL", "http://127.0.0.1:8080")
TOKEN = os.environ.get("DATALAKE_TOKEN", "")
PENDENTES = Path(".datalake-pendentes.jsonl")


def _post(item: dict[str, Any]) -> bool:
    try:
        r = requests.post(
            f"{URL}/v1/brutos",
            json=item,
            headers={"Authorization": f"Bearer {TOKEN}"},
            timeout=30,
        )
    except requests.RequestException:
        return False
    if r.status_code >= 500:
        return False
    if r.status_code >= 400:  # erro do robô (token, chave, tamanho): guardar não adianta
        print(f"datalake recusou {item.get('entidade')}: {r.status_code} {r.text[:300]}")
    return True


def enviar(
    fonte: str,
    entidade: str,
    tipo: str,
    conteudo: str | dict[str, Any] | list[Any],
    *,
    origem: str | None = None,
    motor: str | None = None,
    etiquetas: str | list[str] | None = None,
) -> bool:
    """``True`` se chegou ao datalake; ``False`` se ficou guardada para reenviar."""
    item = {
        "fonte": fonte,
        "entidade": entidade,
        "tipo": tipo,
        "conteudo": conteudo,
        "origem": origem,
        "motor": motor or fonte,
        "etiquetas": etiquetas or [],
    }
    reenviar_pendentes()
    if _post(item):
        return True
    with PENDENTES.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")
    return False


def reenviar_pendentes() -> int:
    if not PENDENTES.exists():
        return 0
    linhas = [linha for linha in PENDENTES.read_text(encoding="utf-8").splitlines() if linha]
    enviados = 0
    for linha in linhas:  # para no primeiro erro: com o serviço fora, não insiste em cada item
        if not _post(json.loads(linha)):
            break
        enviados += 1
    restantes = linhas[enviados:]
    if restantes:
        PENDENTES.write_text("\n".join(restantes) + "\n", encoding="utf-8")
    else:
        PENDENTES.unlink()
    return enviados
