# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""DataJud (CNJ): metadados e andamentos de processos, pela API pública.

    uv run datajud.py 0801234-12.2024.8.20.0001 0805678-90.2023.8.20.0001 > capturas.jsonl
    uv run datajud.py --arquivo numeros.txt > capturas.jsonl

Cada linha da saída é uma captura pronta. Para o Datalake receber, rode por ele:

    uv run .datalake/datalake.py coletar datajud 0801234-12.2024.8.20.0001 --enviar

DATAJUD_API_KEY, no ambiente, é opcional: sem ela, usa a chave pública vigente, lida na página do
CNJ.

O DataJud não traz nome de parte nem processo em segredo de justiça.
"""

import argparse
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = "https://api-publica.datajud.cnj.jus.br/api_publica_{}/_search"
PAGINA_DA_CHAVE = "https://datajud-wiki.cnj.jus.br/api-publica/acesso/"
CNJ = re.compile(r"\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}")
TENTATIVAS = 4
# Na ordem do código TR (01 a 27) da numeração do CNJ.
ESTADOS = "ac,al,ap,am,ba,ce,df,es,go,ma,mt,ms,mg,pa,pb,pr,pe,pi,rj,rn,rs,ro,rr,sc,se,sp,to"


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


def chave_publica(http: httpx.Client) -> str:
    """A chave muda sem aviso; a vigente está sempre na página do CNJ."""
    if chave := os.environ.get("DATAJUD_API_KEY"):
        return chave
    pagina = html.unescape(re.sub(r"<[^>]*>", " ", chamar(http, "GET", PAGINA_DA_CHAVE).text))
    achada = re.search(r"APIKey\s+([A-Za-z0-9+/_-]{40,}={0,2})", pagina)
    if not achada:
        sys.exit(f"Não achei a chave em {PAGINA_DA_CHAVE}: copie de lá para DATAJUD_API_KEY.")
    return achada[1]


def tribunal(numero: str) -> str:
    """O pedaço ``J.TR`` do número diz qual índice consultar."""
    digitos = re.sub(r"\D", "", numero)
    ramo, tr = digitos[13], int(digitos[14:16])
    ufs = ESTADOS.split(",")
    if ramo == "8" and 1 <= tr <= len(ufs):
        uf = ufs[tr - 1]
        return "tjdft" if uf == "df" else f"tj{uf}"
    if ramo == "6" and 1 <= tr <= len(ufs):
        return f"tre-{'dft' if ufs[tr - 1] == 'df' else ufs[tr - 1]}"
    if ramo == "4" and tr:
        return f"trf{tr}"
    if ramo == "5":
        return f"trt{tr}" if tr else "tst"
    if ramo == "9" and tr in (13, 21, 26):
        return {13: "tjmmg", 21: "tjmrs", 26: "tjmsp"}[tr]
    if ramo in "367" and not tr:
        return {"3": "stj", "6": "tse", "7": "stm"}[ramo]
    raise ValueError(f"o DataJud não tem o tribunal de {numero}")


def consultar(http: httpx.Client, chave: str, numero: str) -> dict[str, Any] | None:
    """A resposta do CNJ como veio, ou ``None`` se o processo não está lá."""
    url = API.format(tribunal(numero))
    digitos = re.sub(r"\D", "", numero)
    resposta: dict[str, Any] = chamar(
        http,
        "POST",
        url,
        json={"size": 20, "query": {"match": {"numeroProcesso": digitos}}},
        headers={"Authorization": f"APIKey {chave}"},
    ).json()
    if not resposta["hits"]["hits"]:
        return None
    return {
        "fonte": "datajud",
        "entidade": numero,
        "tipo": "captura",
        "motor": "datajud",
        "origem": url,
        "conteudo": resposta["hits"],
    }


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Consulta processos no DataJud.")
    parser.add_argument("numeros", nargs="*", help="números CNJ, com ou sem pontuação")
    parser.add_argument("--arquivo", type=Path, help="texto ou CSV: usa todo CNJ que achar")
    args = parser.parse_args(argv)
    texto = " ".join(args.numeros)
    if args.arquivo:
        texto += "\n" + args.arquivo.read_text(encoding="utf-8")
    numeros = list(dict.fromkeys(CNJ.findall(texto)))
    if not numeros:
        parser.error("nenhum número CNJ")
    erros = 0
    with http or httpx.Client(timeout=60) as cliente:  # a API do CNJ leva segundos por consulta
        chave = chave_publica(cliente)
        for numero in numeros:
            try:
                item = consultar(cliente, chave, numero)
            except (ValueError, httpx.HTTPError) as exc:
                erros += 1
                print(f"{numero}: {exc}", file=sys.stderr)
                continue
            if item is None:
                print(f"{numero}: não está no DataJud", file=sys.stderr)
                continue
            print(json.dumps(item, ensure_ascii=False), flush=True)
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
