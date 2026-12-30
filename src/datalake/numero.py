# /// script
# requires-python = ">=3.12"
# ///
"""O que o número do processo diz sozinho: tribunal, UF, ano e onde o processo nasceu (D-319).

Serve quando ainda não há ficha. Não consulta nada na rede e não precisa de nada instalado: é o
mesmo arquivo no serviço e na sua máquina.

    uv run https://SEU-DATALAKE/numero.py lista.csv                # uma linha por processo
    uv run https://SEU-DATALAKE/numero.py lista.csv --uf RN        # só os do estado
    uv run https://SEU-DATALAKE/numero.py lista.csv --contar tribunal

Na pasta ligada: ``uv run .datalake/datalake.py numeros lista.csv``. No Jupyter:

    import sys; sys.path.insert(0, ".datalake")
    from numero import analisar, analisar_dataframe
    analisar("0801234-12.2024.8.20.0001")
    df = analisar_dataframe(df, "processo", tribunal="TJRN")

O número é NNNNNNN-DD.AAAA.J.TR.OOOO (Resolução CNJ 65/2008): J é o ramo da Justiça, TR o tribunal
e OOOO a unidade de origem. Ele diz onde o processo **nasceu**, e não onde está: o que subiu em
recurso continua com o número do 1º grau.
"""

import argparse
import csv
import re
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# A ordem dos estados no número único.
ESTADOS = (
    *("AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA"),
    *("PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SE", "SP", "TO"),
)
# Os TRTs, do 1 ao 24. Quatro atendem dois estados, e o número não separa um do outro.
_TRTS = (
    *("RJ", "SP", "MG", "RS", "BA", "PE", "CE", "PA ou AP", "PR", "DF ou TO", "AM ou RR", "SC"),
    *("PB", "RO ou AC", "SP", "MA", "ES", "GO", "AL", "SE", "RN", "PI", "MT", "MS"),
)
# Na Justiça Federal, os dois primeiros algarismos da origem são a seção judiciária.
SECOES = {
    **{"30": "AC", "31": "AP", "32": "AM", "33": "BA", "34": "DF", "35": "GO", "36": "MT"},
    **{"37": "MA", "38": "MG", "39": "PA", "40": "PI", "41": "RO", "42": "RR", "43": "TO"},
    **{"50": "ES", "51": "RJ", "60": "MS", "61": "SP", "62": "MS", "63": "SP"},
    **{"70": "PR", "71": "RS", "72": "SC"},
    **{"80": "AL", "81": "CE", "82": "PB", "83": "PE", "84": "RN", "85": "SE"},
}
_SEDES = {"1.00": "STF", "2.00": "CNJ", "3.00": "STJ", "5.00": "TST", "6.00": "TSE", "7.00": "STM"}
_SEDES |= {"4.90": "CJF", "5.90": "CSJT"}


def _tribunais() -> dict[str, str]:
    saida = dict(_SEDES)
    saida |= {f"4.{n:02}": f"TRF{n}" for n in range(1, 7)}
    saida |= {f"5.{n:02}": f"TRT{n}" for n in range(1, 25)}
    for n, uf in enumerate(ESTADOS, 1):
        saida[f"6.{n:02}"] = f"TRE-{uf}"
        saida[f"8.{n:02}"] = "TJDFT" if uf == "DF" else f"TJ{uf}"
    # Só estes três estados têm Tribunal de Justiça Militar.
    saida |= {"9.13": "TJMMG", "9.21": "TJMRS", "9.26": "TJMSP"}
    return saida


def _ufs() -> dict[str, str]:
    saida = {"4.06": "MG"} | {f"5.{n:02}": uf for n, uf in enumerate(_TRTS, 1)}
    for n, uf in enumerate(ESTADOS, 1):
        saida |= {f"{ramo}.{n:02}": uf for ramo in "689"}
    return saida


TRIBUNAIS = _tribunais()  # J.TR -> sigla
UFS_DO_TRIBUNAL = _ufs()  # J.TR -> UF, onde o tribunal já diz
VALORES_DE_UF = tuple(sorted({*UFS_DO_TRIBUNAL.values(), *SECOES.values()}))
SUPERIORES = frozenset(_SEDES)
INSTANCIAS = {1: "1ª instância", 2: "2ª instância", 3: "tribunal superior"}

_CNJ = re.compile(r"(?<!\d)(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})(?!\d)")


def partes(numero: str) -> tuple[int, str, str]:
    """``(ano, J.TR, origem)``, com ou sem máscara. Outra coisa: ``0, "", ""``."""
    m = _CNJ.fullmatch(numero.strip())
    return (int(m[3]), f"{m[4]}.{m[5]}", m[6]) if m else (0, "", "")


def tribunal(numero: str) -> str | None:
    """``8.20`` é o TJRN, ``4.05`` é o TRF5."""
    return TRIBUNAIS.get(partes(numero)[1])


def uf(numero: str) -> str | None:
    """O estado. ``"AM ou RR"`` no TRT que atende dois. ``None`` onde o número não diz: tribunal
    superior e o que nasceu no TRF de vários estados."""
    _, codigo, origem = partes(numero)
    if codigo in TRIBUNAIS and codigo[:2] == "4." and codigo not in {*UFS_DO_TRIBUNAL, "4.90"}:
        return SECOES.get(origem[:2])
    return UFS_DO_TRIBUNAL.get(codigo)


def nasceu_em(numero: str) -> int | None:
    """1, 2 ou 3 (tribunal superior). Origem ``0000`` é do próprio tribunal, e começando com 9 é da
    turma recursal (na Justiça Federal, também o recurso que veio da Justiça do estado)."""
    _, codigo, origem = partes(numero)
    if not codigo:
        return None
    if codigo in SUPERIORES:
        return 3
    return 2 if origem == "0000" or origem[0] == "9" else 1


def valido(numero: str) -> bool:
    """O dígito verificador confere (módulo 97)?"""
    m = _CNJ.fullmatch(numero.strip())
    return m is not None and int(m[1] + m[3] + m[4] + m[5] + m[6] + m[2]) % 97 == 1


def ler(texto: Any) -> str | None:
    """O primeiro número de processo do texto, com a máscara."""
    m = _CNJ.search(str(texto if texto is not None else ""))
    return "{}-{}.{}.{}.{}.{}".format(*m.groups()) if m else None


def analisar(texto: Any) -> dict[str, Any]:
    """Tudo o que o número diz. Texto sem número volta com os campos vazios."""
    numero = ler(texto)
    ano, codigo, _ = partes(numero or "")
    return {
        "numero": numero,
        "ano": ano or None,
        "codigo_tribunal": codigo or None,
        "tribunal": tribunal(numero or ""),
        "uf": uf(numero or ""),
        "nasceu_em": nasceu_em(numero or ""),
        "valido": valido(numero) if numero else None,
    }


def _serve(item: dict[str, Any], sigla: str | None, estado: str | None) -> bool:
    if sigla and (item["tribunal"] or "").replace("-", "") != sigla.upper().replace("-", ""):
        return False
    return not estado or estado.upper() in (item["uf"] or "").split(" ou ")


def analisar_lista(
    textos: Iterable[Any], tribunal: str | None = None, uf: str | None = None
) -> list[dict[str, Any]]:
    """Uma linha por processo, do ano mais novo para o mais antigo. ``vezes``: quantas linhas da
    lista o citam."""
    lidos = [analisar(t) for t in textos]
    vezes = Counter(i["numero"] for i in lidos if i["numero"])
    unicos = {i["numero"]: {**i, "vezes": vezes[i["numero"]]} for i in lidos if i["numero"]}
    achados = [i for i in unicos.values() if _serve(i, tribunal, uf)]
    return sorted(achados, key=lambda i: -(i["ano"] or 0))


def analisar_dataframe(
    df: Any, coluna: str, tribunal: str | None = None, uf: str | None = None
) -> Any:
    """O mesmo DataFrame com as colunas novas, sem perder linha: a repetida fica, com ``vezes``."""
    lidos = [analisar(t) for t in df[coluna]]
    vezes = Counter(i["numero"] for i in lidos if i["numero"])
    novo = df.copy()
    for nome in ("numero", "ano", "codigo_tribunal", "tribunal", "uf", "nasceu_em", "valido"):
        novo[nome] = [i[nome] for i in lidos]
    novo["vezes"] = [vezes.get(i["numero"], 0) for i in lidos]
    if tribunal or uf:
        novo = novo[[_serve(i, tribunal, uf) for i in lidos]]
    return novo.sort_values("ano", ascending=False, kind="stable")


def main(argv: list[str] | None = None, _http: Any = None) -> int:
    p = argparse.ArgumentParser(description="O que o número do processo diz, sem consultar nada")
    p.add_argument("lista", help="arquivo de texto ou CSV; - lê da entrada")
    p.add_argument("--tribunal", help="só deste: TJRN, TRF5, TRE-RN")
    p.add_argument("--uf", help="só deste estado: RN")
    p.add_argument("--contar", choices=("tribunal", "uf", "ano", "nasceu_em"))
    a = p.parse_args(argv)
    if a.lista != "-" and Path(a.lista).suffix.lower() in (".xlsx", ".xls", ".pdf"):
        print("salve a planilha como CSV, ou use analisar_dataframe no Jupyter", file=sys.stderr)
        return 2
    dados = sys.stdin.buffer.read() if a.lista == "-" else Path(a.lista).read_bytes()
    texto = dados.decode("utf-8", errors="replace")
    citados = ["".join(m) for m in _CNJ.findall(texto)]
    itens = analisar_lista(citados, a.tribunal, a.uf)
    saida = csv.writer(sys.stdout, delimiter=";", lineterminator="\n")
    if a.contar:
        saida.writerow([a.contar, "processos"])
        contas = Counter("" if (v := i[a.contar]) is None else v for i in itens)
        saida.writerows(contas.most_common())
    elif itens:
        saida.writerow(itens[0])
        saida.writerows(["" if v is None else v for v in i.values()] for i in itens)
    errados = sum(not i["valido"] for i in itens)
    repetidos = sum(i["vezes"] > 1 for i in itens)
    print(
        f"{len(itens)} processo(s), {repetidos} repetido(s) na lista, {errados} com dígito errado",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
