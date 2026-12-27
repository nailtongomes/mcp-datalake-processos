# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""Modelo para API privada: credencial no ``.env`` local, consulta por processo.

Copie, escreva ``consultar``, experimente e salve no Datalake com outro nome:

    uv run --env-file .env minha_api.py 0801234-12.2024.8.20.0001

O coletor só captura: uma linha em JSON por captura. Quem lê o ``.env``, cuida do ritmo e entrega é
o programa do Datalake:

    uv run .datalake/datalake.py coletar minha_api 0801234-12.2024.8.20.0001 --enviar

MINHA_API_TOKEN é a credencial da API: fica no ``.env``, nunca neste arquivo.
"""

import argparse
import json
import os
import sys
import time
from typing import Any

import httpx

API = "https://api.exemplo.com.br/v1/processos/"
FONTE = "minha-api"  # de onde veio: minúsculas, números, ponto e hífen
TIPO = "captura"  # captura serve para tudo; capa, movimentacao e publicacao são os específicos
TENTATIVAS = 4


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


def consultar(http: httpx.Client, numero: str) -> Any:
    """ESCREVA AQUI. Devolva a resposta como veio: quem a entende é o Datalake."""
    token = os.environ.get("MINHA_API_TOKEN") or sys.exit("falta MINHA_API_TOKEN no .env")
    return chamar(http, "GET", API + numero, headers={"Authorization": f"Bearer {token}"}).json()


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("numeros", nargs="+", help="números CNJ")
    args = parser.parse_args(argv)
    erros = 0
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
                "origem": API + numero,
                "conteudo": conteudo,
            }
            print(json.dumps(item, ensure_ascii=False), flush=True)
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
