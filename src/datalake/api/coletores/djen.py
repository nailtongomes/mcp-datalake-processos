# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""DJEN (CNJ): publicações do Diário de Justiça Eletrônico Nacional, pela API pública.

    uv run djen.py --processo 0801234-12.2024.8.20.0001 > publicacoes.jsonl
    uv run djen.py --oab RN1234 --desde 2026-01-01 > publicacoes.jsonl
    uv run djen.py --parte "EMPRESA EXEMPLO LTDA" --tribunal TJRN --desde 2026-01-01

A saída tem uma captura por processo. Procurou um processo e não há publicação? Sai uma captura
vazia, que diz ao Datalake que a busca foi feita. Para ele receber, rode por ele:

    uv run .datalake/datalake.py coletar djen --oab RN1234 --desde 2026-01-01 --enviar

A consulta não pede chave, mas o CNJ recusa (403) acesso de fora do Brasil: rode de uma máquina no
país.
"""

import argparse
import json
import re
import sys
import time
from typing import Any

import httpx

API = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"
POR_PAGINA = 100
TENTATIVAS = 4
SO_NUMERO = "numeroProcesso"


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
            if r.status_code == 429:  # o DJEN não diz quanto: libera no minuto seguinte
                pausa = r.headers.get("retry-after", "")
                time.sleep(min(int(pausa), 120) if pausa.isdigit() else 60)
                continue
        time.sleep(2**tentativa)
    raise AssertionError


def buscar(http: httpx.Client, filtros: dict[str, Any], maximo: int) -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = []
    pagina = 1
    while True:
        r = chamar(
            http, "GET", API, params={**filtros, "pagina": pagina, "itensPorPagina": POR_PAGINA}
        ).json()
        novos = r.get("items") or []
        itens += novos
        if len(itens) > maximo:
            print(f"parei em {maximo} publicações: aperte o filtro ou use --max", file=sys.stderr)
            return itens[:maximo]
        if len(novos) < POR_PAGINA:
            return itens
        pagina += 1


def captura(numero: str, lista: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "fonte": "djen",
        "entidade": numero,
        "tipo": "publicacao" if lista else "captura",
        "motor": "djen",
        "origem": API,
        "conteudo": {"status": "success", "count": len(lista), "items": lista},
    }


def por_processo(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grupos: dict[str, list[dict[str, Any]]] = {}
    for i in itens:
        if numero := i.get("numeroprocessocommascara") or i.get("numero_processo"):
            grupos.setdefault(str(numero), []).append(i)
    return [captura(numero, lista) for numero, lista in grupos.items()]


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Busca publicações no DJEN.")
    parser.add_argument("--processo", help="número CNJ")
    parser.add_argument("--oab", help="UF e número: RN1234")
    parser.add_argument("--advogado", help="nome do advogado")
    parser.add_argument("--parte", help="nome da parte")
    parser.add_argument("--tribunal", help="sigla: TJRN, TRT21")
    parser.add_argument("--desde", help="disponibilizada a partir de AAAA-MM-DD")
    parser.add_argument("--ate", help="disponibilizada até AAAA-MM-DD")
    parser.add_argument("--max", type=int, default=2000, help="teto de publicações")
    args = parser.parse_args(argv)
    if not (args.processo or args.oab or args.advogado or args.parte):
        parser.error("informe --processo, --oab, --advogado ou --parte")
    filtros = {
        SO_NUMERO: re.sub(r"\D", "", args.processo or ""),
        "nomeAdvogado": args.advogado,
        "nomeParte": args.parte,
        "siglaTribunal": args.tribunal,
        "dataDisponibilizacaoInicio": args.desde,
        "dataDisponibilizacaoFim": args.ate,
    }
    if args.oab:
        oab = re.fullmatch(r"([A-Za-z]{2})[\s/-]*(\d+[A-Za-z]?)", args.oab.strip())
        if not oab:
            parser.error("--oab no formato RN1234")
        filtros |= {"ufOab": oab[1].upper(), "numeroOab": oab[2]}
    with http or httpx.Client(timeout=60) as cliente:
        try:
            achados = buscar(cliente, {k: v for k, v in filtros.items() if v}, args.max)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                sys.exit("O DJEN recusou (403): ele só atende acesso a partir do Brasil.")
            raise
        itens = por_processo(achados)
        if args.processo and not itens and [k for k, v in filtros.items() if v] == [SO_NUMERO]:
            itens = [captura(args.processo, [])]
        print(f"{len(achados)} publicação(ões) de {len(itens)} processo(s)", file=sys.stderr)
        for item in itens:
            print(json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
