"""O que mudou no contrato do cliente (``/openapi-cliente.json``) e quebra quem já o usa (D-272).

``quebras(antes, depois)`` lista cada uma numa linha que começa pelo endereço dela, como
``GET /v1/eventos resposta.proximo``. Acrescentar não quebra; tirar, trocar o tipo ou exigir mais,
sim. Quebra de propósito passa quando o endereço está escrito nas notas da versão, no trecho
``### Muda para o cliente``: o cliente fica sabendo no mesmo lugar em que o CI confere.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

METODOS = ("get", "put", "post", "delete", "patch")
# Limite de quem recebe o pedido: baixar o máximo ou subir o mínimo recusa o que era aceito.
TETOS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")
PISOS = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
Esquema = dict[str, Any]


class _Lado:
    """Um dos dois contratos, com os ``$ref`` e os ``anyOf`` já abertos."""

    def __init__(self, doc: Esquema) -> None:
        self.doc = doc
        self.modelos = doc.get("components", {}).get("schemas", {})

    def opcoes(self, e: Esquema) -> dict[str, Esquema]:
        """O que o valor pode ser, por tipo. Vazio: qualquer coisa."""
        if "$ref" in e:
            return self.opcoes(self.modelos[e["$ref"].rsplit("/", 1)[1]])
        juntas: dict[str, Esquema] = {}
        for parte in e.get("anyOf") or e.get("oneOf") or e.get("allOf") or ():
            juntas |= self.opcoes(parte)
        if juntas:
            return juntas
        if "const" in e:
            e = {"type": _tipo(e["const"]), "enum": [e["const"]], **e}
        tipo = e.get("type")
        tipos = tipo if isinstance(tipo, list) else [tipo] if tipo else []
        return {t: e for t in tipos}


def _tipo(valor: object) -> str:
    nomes = {str: "string", bool: "boolean", int: "integer", float: "number"}
    return nomes.get(type(valor), "null")


def _cabe(tipo: str, em: dict[str, Esquema]) -> bool:
    return not em or tipo in em or (tipo == "integer" and "number" in em)


class _Comparacao:
    def __init__(self, antes: Esquema, depois: Esquema) -> None:
        self.a, self.d = _Lado(antes), _Lado(depois)

    def valor(
        self, onde: str, a: Esquema, d: Esquema, entrada: bool, vistos: frozenset[str]
    ) -> Iterator[str]:
        """``entrada``: o cliente manda, e o que valia tem de continuar valendo. Senão ele lê, e
        não pode aparecer um tipo que ele não esperava."""
        if chave := "".join(str(x.get("$ref", "")) for x in (a, d)):
            if chave in vistos:
                return
            vistos |= {chave}
        antes, depois = self.a.opcoes(a), self.d.opcoes(d)
        de, para = (antes, depois) if entrada else (depois, antes)
        fora = [t for t in de if not _cabe(t, para)] if de or not para else ["qualquer"]
        if fora:
            nomes = (" ou ".join(sorted(x)) or "qualquer" for x in (antes, depois))
            yield f"{onde}: o tipo mudou de {' para '.join(nomes)}"
            return
        for tipo in antes.keys() & depois.keys():
            yield from self.mesmo_tipo(onde, antes[tipo], depois[tipo], entrada, vistos)

    def mesmo_tipo(
        self, onde: str, a: Esquema, d: Esquema, entrada: bool, vistos: frozenset[str]
    ) -> Iterator[str]:
        if "enum" in a and "enum" in d:
            for v in a["enum"]:
                if v not in d["enum"]:
                    yield f"{onde}: saiu o valor {v}"
        elif entrada and "enum" in d:
            yield f"{onde}: agora só aceita alguns valores"
        if entrada:
            for nome, sinal in [(n, 1) for n in TETOS] + [(n, -1) for n in PISOS]:
                if nome in d and (nome not in a or d[nome] * sinal < a[nome] * sinal):
                    yield f"{onde}: {nome} era {a.get(nome, 'livre')} e agora é {d[nome]}"
            if d.get("pattern") and d["pattern"] != a.get("pattern"):
                yield f"{onde}: o formato aceito mudou"
        campos_a, campos_d = a.get("properties", {}), d.get("properties", {})
        exige_a, exige_d = set(a.get("required", ())), set(d.get("required", ()))
        for nome, campo in campos_a.items():
            if nome not in campos_d:
                yield f"{onde}.{nome}: o campo saiu"
                continue
            yield from self.valor(f"{onde}.{nome}", campo, campos_d[nome], entrada, vistos)
        for nome in sorted(exige_d - exige_a if entrada else (exige_a - exige_d) & set(campos_d)):
            yield f"{onde}.{nome}: " + (
                "passou a ser obrigatório" if entrada else "deixou de vir sempre"
            )
        for sub, marca in (("items", "[]"), ("additionalProperties", ".*")):
            if isinstance(a.get(sub), dict) and isinstance(d.get(sub), dict):
                yield from self.valor(onde + marca, a[sub], d[sub], entrada, vistos)

    def operacao(self, onde: str, a: Esquema, d: Esquema) -> Iterator[str]:
        nada: frozenset[str] = frozenset()
        antes = {p["name"]: p for p in a.get("parameters", ())}
        depois = {p["name"]: p for p in d.get("parameters", ())}
        for nome, p in antes.items():
            if nome not in depois:
                yield f"{onde} {nome}: o parâmetro saiu"
            else:
                novo = depois[nome]
                yield from self.valor(f"{onde} {nome}", p["schema"], novo["schema"], True, nada)
        for nome, p in depois.items():
            if p.get("required") and not antes.get(nome, {}).get("required"):
                yield f"{onde} {nome}: o parâmetro passou a ser obrigatório"
        corpo_a, corpo_d = a.get("requestBody"), d.get("requestBody")
        if corpo_a and not corpo_d:
            yield f"{onde} corpo: deixou de ser aceito"
        elif corpo_d and corpo_d.get("required") and not (corpo_a or {}).get("required"):
            yield f"{onde} corpo: passou a ser obrigatório"
        if corpo_a and corpo_d:
            yield from self.conteudo(f"{onde} corpo", corpo_a, corpo_d, True)
        for codigo, r in a.get("responses", {}).items():
            if codigo in d.get("responses", {}):
                nome = f"{onde} resposta" + ("" if codigo.startswith("2") else f" {codigo}")
                yield from self.conteudo(nome, r, d["responses"][codigo], False)
            elif codigo.startswith("2"):
                yield f"{onde} resposta: o código {codigo} saiu"

    def conteudo(self, onde: str, a: Esquema, d: Esquema, entrada: bool) -> Iterator[str]:
        for midia, c in a.get("content", {}).items():
            if midia not in d.get("content", {}):
                yield f"{onde}: não é mais {midia}"
            else:
                novo = d["content"][midia]
                yield from self.valor(
                    onde, c.get("schema", {}), novo.get("schema", {}), entrada, frozenset()
                )


def quebras(antes: Esquema, depois: Esquema) -> list[str]:
    c = _Comparacao(antes, depois)
    achadas: list[str] = []
    for caminho, rotas in antes["paths"].items():
        for metodo in METODOS:
            if metodo not in rotas:
                continue
            onde = f"{metodo.upper()} {caminho}"
            if nova := depois["paths"].get(caminho, {}).get(metodo):
                achadas += c.operacao(onde, rotas[metodo], nova)
            else:
                achadas.append(f"{onde}: a rota saiu")
    return list(dict.fromkeys(achadas))


def avisadas(versoes: str) -> set[str]:
    """Os endereços entre crases em ``### Muda para o cliente`` da versão do topo."""
    topo = re.split(r"^## (?=\d)", versoes, flags=re.M)[1]
    trecho = re.search(r"^### Muda para o cliente$(.*?)(?=^#|\Z)", topo, re.M | re.S)
    return set(re.findall(r"^- `([^`]+)`", trecho[1], re.M)) if trecho else set()
