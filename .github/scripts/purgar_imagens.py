"""Apaga do GHCR as imagens que ninguém usa mais (D-119).

Ficam: ``latest``, as últimas versões (``0.11.0``), as últimas imagens de commit (``sha-…``) e
qualquer tag posta à mão. Cada imagem aponta para partes sem tag (a plataforma e o atestado);
apagar "tudo o que não tem tag" quebraria a ``latest``, então as partes do que fica também ficam.
Qualquer leitura que falhe interrompe antes de apagar a primeira.

    GITHUB_TOKEN=… python purgar_imagens.py dono/repositorio [--ensaio]
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

VERSOES = 5
COMMITS = 10
VERSAO = re.compile(r"\d+\.\d+\.\d+")
COMMIT = re.compile(r"sha-[0-9a-f]{7,40}")
INDICES = (
    "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)


def tags_de(v: dict[str, Any]) -> list[str]:
    return list(v["metadata"]["container"]["tags"])


def escolher(
    imagens: list[dict[str, Any]], partes: Callable[[str], Iterable[str]]
) -> list[dict[str, Any]]:
    """O que apagar. ``partes`` diz para quais digests uma imagem aponta."""
    todas = {t for v in imagens for t in tags_de(v)}
    if "latest" not in todas:
        raise RuntimeError("não achei a latest: nada foi apagado")
    versoes = sorted(
        (t for t in todas if VERSAO.fullmatch(t)), key=lambda t: [int(n) for n in t.split(".")]
    )
    de_commit = [
        v
        for v in sorted(imagens, key=lambda v: (v["created_at"], v["id"]))
        if any(COMMIT.fullmatch(t) for t in tags_de(v))
    ]
    recentes = {v["id"] for v in de_commit[-COMMITS:]}
    guardar = {t for t in todas if not (VERSAO.fullmatch(t) or COMMIT.fullmatch(t))} | set(
        versoes[-VERSOES:]
    )
    ficam = [v for v in imagens if v["id"] in recentes or guardar & set(tags_de(v))]
    digests = {v["name"] for v in ficam} | {d for v in ficam for d in partes(v["name"])}
    return [v for v in imagens if v["name"] not in digests]


def _abrir(url: str, metodo: str = "GET", **cabecalhos: str) -> Any:
    pedido = urllib.request.Request(url, method=metodo, headers=cabecalhos)  # noqa: S310
    with urllib.request.urlopen(pedido, timeout=30) as r:  # noqa: S310
        corpo = r.read()
    return json.loads(corpo) if corpo else None


def main() -> int:
    repo = sys.argv[1].lower()
    ensaio = "--ensaio" in sys.argv[2:]
    token = os.environ["GITHUB_TOKEN"]
    dono, nome = repo.split("/")
    api = f"https://api.github.com/users/{dono}/packages/container/{nome}/versions"
    cab = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    imagens: list[dict[str, Any]] = []
    pagina = 1
    while lote := _abrir(f"{api}?per_page=100&page={pagina}", **cab):
        imagens += lote
        pagina += 1

    basico = base64.b64encode(f"{dono}:{token}".encode()).decode()
    leitura = _abrir(
        f"https://ghcr.io/token?service=ghcr.io&scope=repository:{repo}:pull",
        Authorization=f"Basic {basico}",
    )["token"]

    def partes(digest: str) -> list[str]:
        m = _abrir(
            f"https://ghcr.io/v2/{repo}/manifests/{digest}",
            Authorization=f"Bearer {leitura}",
            Accept=INDICES,
        )
        return [p["digest"] for p in m.get("manifests", [])]

    apagar = escolher(imagens, partes)
    print(f"{len(imagens)} no registro, {len(apagar)} a apagar{' (ensaio)' if ensaio else ''}")
    falhas = 0
    # As que têm tag primeiro: se parar no meio, não sobra tag apontando para parte apagada.
    for v in sorted(apagar, key=lambda v: not tags_de(v)):
        print("-", ", ".join(tags_de(v)) or "parte sem tag", v["name"][:19], v["created_at"])
        if ensaio:
            continue
        try:
            _abrir(f"{api}/{v['id']}", "DELETE", **cab)
        except urllib.error.HTTPError as exc:
            falhas += 1
            print(f"::warning::não apagou {v['id']}: HTTP {exc.code}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
