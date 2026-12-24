# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""Modelo para API privada: credencial no ``.env`` local, consulta por processo.

Copie, escreva ``consultar`` e salve no Datalake com outro nome.

    uv run minha_api.py 0801234-12.2024.8.20.0001 > capturas.jsonl
    uv run minha_api.py 0801234-12.2024.8.20.0001 --enviar

Variáveis (no ambiente ou num ``.env`` da pasta atual):
- MINHA_API_TOKEN: a credencial da API. Nunca a escreva neste arquivo.
- DATALAKE_URL e DATALAKE_TOKEN: só para ``--enviar`` (token de papel robo).
"""

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

API = "https://api.exemplo.com.br/v1/processos/"
FONTE = "minha-api"  # de onde veio: minúsculas, números, ponto e hífen
TIPO = "captura"  # captura serve para tudo; capa, movimentacao e publicacao são os específicos
TENTATIVAS = 4
COLETOR = "modelo_privado"  # o nome com que você o salvar


def ler_env(caminho: Path = Path(".env")) -> None:
    """Põe no ambiente o que está no ``.env`` local; o que já estiver definido vale mais."""
    if caminho.is_file():
        for linha in caminho.read_text(encoding="utf-8").splitlines():
            nome, igual, valor = linha.strip().removeprefix("export ").partition("=")
            if igual and nome and not nome.startswith("#"):
                os.environ.setdefault(nome.strip(), valor.strip().strip("\"'"))


def chamar(http: httpx.Client, metodo: str, url: str, **kw: Any) -> httpx.Response:
    """Insiste em queda de rede, 429 e 5xx; outro erro sobe na hora."""
    for tentativa in range(1, TENTATIVAS + 1):
        try:
            r = http.request(metodo, url, **kw)
        except httpx.TransportError:
            if tentativa == TENTATIVAS:
                raise
        else:
            if (r.status_code != 429 and r.status_code < 500) or tentativa == TENTATIVAS:
                r.raise_for_status()
                return r
            pausa = r.headers.get("retry-after", "")
            if r.status_code == 429 and pausa.isdigit():  # antes disso não adianta insistir
                time.sleep(min(int(pausa), 120))
                continue
        time.sleep(2**tentativa)
    raise AssertionError


def identidade() -> str:
    """Nome e resumo deste arquivo: o Datalake descobre a versão e avisa se houver outra em uso."""
    try:
        codigo = Path(__file__).read_text(encoding="utf-8").strip()
    except (NameError, OSError):  # colado num notebook
        return COLETOR
    return f"{COLETOR}#{hashlib.sha256(codigo.encode()).hexdigest()[:12]}"


def lotes(itens: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """Até 250 capturas ou 20 MB por vez: pouca chamada, sem passar do teto do Datalake."""
    lote: list[dict[str, Any]] = []
    tamanho = 0
    for item in itens:
        peso = len(json.dumps(item))
        if lote and (len(lote) == 250 or tamanho + peso > 20_000_000):
            yield lote
            lote, tamanho = [], 0
        lote.append(item)
        tamanho += peso
    if lote:
        yield lote


def enviar(http: httpx.Client, itens: list[dict[str, Any]]) -> None:
    url, token = os.environ.get("DATALAKE_URL"), os.environ.get("DATALAKE_TOKEN")
    if not url or not token:
        sys.exit("--enviar precisa de DATALAKE_URL e DATALAKE_TOKEN no ambiente ou no .env")
    for lote in lotes(itens):
        r = chamar(
            http,
            "POST",
            url.rstrip("/") + "/v1/brutos:lote",
            json={"itens": lote},
            headers={"Authorization": f"Bearer {token}"},
        )
        for x in r.json()["resultados"]:
            print(x["chave"], x["status"], x.get("erro") or x.get("aviso") or "", file=sys.stderr)


def consultar(http: httpx.Client, numero: str) -> Any:
    """ESCREVA AQUI. Devolva a resposta como veio: quem a entende é o Datalake."""
    token = os.environ.get("MINHA_API_TOKEN") or sys.exit("falta MINHA_API_TOKEN no .env")
    return chamar(http, "GET", API + numero, headers={"Authorization": f"Bearer {token}"}).json()


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("numeros", nargs="+", help="números CNJ")
    parser.add_argument("--enviar", action="store_true", help="entrega ao Datalake")
    args = parser.parse_args(argv)
    ler_env()
    itens, erros = [], 0
    with http or httpx.Client(timeout=60) as cliente:
        for numero in args.numeros:
            try:
                conteudo = consultar(cliente, numero)
            except httpx.HTTPError as exc:
                erros += 1
                print(f"{numero}: {exc}", file=sys.stderr)
                continue
            item = {
                "fonte": FONTE,
                "entidade": numero,
                "tipo": TIPO,
                "motor": FONTE,
                "coletor": identidade(),
                "origem": API + numero,
                "conteudo": conteudo,
            }
            itens.append(item)
            if not args.enviar:
                print(json.dumps(item, ensure_ascii=False), flush=True)
        if args.enviar and itens:
            enviar(cliente, itens)
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
