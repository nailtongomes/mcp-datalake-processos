# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""DJEN (CNJ): publicações do Diário de Justiça Eletrônico Nacional, pela API pública.

    uv run djen.py --processo 0801234-12.2024.8.20.0001 > publicacoes.jsonl
    uv run djen.py --oab RN1234 --desde 2026-01-01 --enviar
    uv run djen.py --parte "EMPRESA EXEMPLO LTDA" --tribunal TJRN --desde 2026-01-01

Com ``--vigia N --enviar``, diz à vigia N do Datalake quais processos achou: eles ganham a
etiqueta dela.

A saída tem uma captura por processo, pronta para o Datalake. ``--enviar`` entrega direto.

Variáveis, só para ``--enviar`` (no ambiente ou num ``.env`` da pasta atual): DATALAKE_URL e
DATALAKE_TOKEN (papel robo). A consulta ao DJEN não pede chave, mas o CNJ recusa (403) acesso
de fora do Brasil: rode de uma máquina no país.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

API = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"
POR_PAGINA = 100
TENTATIVAS = 4
COLETOR = "djen"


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
            if r.status_code == 429:  # o DJEN não diz quanto: libera no minuto seguinte
                pausa = r.headers.get("retry-after", "")
                time.sleep(min(int(pausa), 120) if pausa.isdigit() else 60)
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


def informar_vigia(http: httpx.Client, vigia: int, numeros: list[str]) -> None:
    """Conta à vigia o que a busca achou, mesmo que nada: é o que diz que a busca foi feita."""
    r = chamar(
        http,
        "POST",
        f"{os.environ['DATALAKE_URL'].rstrip('/')}/v1/vigias/{vigia}/achados",
        json={"coletor": identidade(), "numeros": numeros},
        headers={"Authorization": f"Bearer {os.environ['DATALAKE_TOKEN']}"},
    )
    print(f"vigia {vigia}: {len(r.json()['novos'])} processo(s) novo(s)", file=sys.stderr)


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


def por_processo(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grupos: dict[str, list[dict[str, Any]]] = {}
    for i in itens:
        if numero := i.get("numeroprocessocommascara") or i.get("numero_processo"):
            grupos.setdefault(str(numero), []).append(i)
    return [
        {
            "fonte": "djen",
            "entidade": numero,
            "tipo": "publicacao",
            "motor": "djen",
            "coletor": identidade(),
            "origem": API,
            "conteudo": {"status": "success", "count": len(lista), "items": lista},
        }
        for numero, lista in grupos.items()
    ]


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
    parser.add_argument("--enviar", action="store_true", help="entrega ao Datalake")
    parser.add_argument("--vigia", type=int, help="com --enviar: a vigia que pediu a busca")
    args = parser.parse_args(argv)
    if not (args.processo or args.oab or args.advogado or args.parte):
        parser.error("informe --processo, --oab, --advogado ou --parte")
    filtros = {
        "numeroProcesso": re.sub(r"\D", "", args.processo or ""),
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
    ler_env()
    with http or httpx.Client(timeout=60) as cliente:
        try:
            achados = buscar(cliente, {k: v for k, v in filtros.items() if v}, args.max)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                sys.exit("O DJEN recusou (403): ele só atende acesso a partir do Brasil.")
            raise
        itens = por_processo(achados)
        print(f"{len(achados)} publicação(ões) de {len(itens)} processo(s)", file=sys.stderr)
        if args.enviar:
            enviar(cliente, itens)
            if args.vigia:
                informar_vigia(cliente, args.vigia, [i["entidade"] for i in itens])
        else:
            for item in itens:
                print(json.dumps(item, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
