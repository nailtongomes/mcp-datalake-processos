"""O que uma IA de fora leu no processo, como mais uma fonte da ficha (D-152).

O motor de IA é sempre externo. Aqui só se decide, por regra, o que fazer com o que ele devolveu.
Cada valor vem com o trecho em que se apoia, e o trecho é procurado nos textos que a base tem:

- campo vazio: a IA completa, com a origem à vista; a primeira captura que trouxer o campo vence;
- fontes em conflito: a IA desempata se escolher um dos valores que as fontes deram, com confiança
  alta e trecho achado; senão, vira sugestão para o curador;
- valor que uma fonte já dá: nunca é trocado, vira sugestão;
- indicador lido por regra num texto corrido (``inferido``): trocado nas mesmas condições do
  desempate. O que veio de um andamento do tribunal não.

Funções puras: quem chama entrega os registros e as listas já consolidados.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator

if TYPE_CHECKING:
    from .biblioteca import Biblioteca
    from .consolidacao import Registro

CHAVE = "x-classificacao"
CONFIRMA, COMPLETOU, DESEMPATOU, CORRIGIU = "confirma", "completou", "desempatou", "corrigiu"
SUGESTAO, DECIDIDA, IGNORADA = "sugestao", "decidida", "ignorada"
APLICADAS = (COMPLETOU, DESEMPATOU, CORRIGIU)
OUTRO = "outro"  # a lista fechada não tem o que o texto diz (D-333)
INDICADOR = "indicador:"  # prefixo de indicador nas decisões do curador
RETICENCIAS = re.compile(r"\[?\s*(?:\.{3,}|…)\s*\]?")
_QUANTIA = re.compile(r"\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2}\b|\d+")
PEDACO = 12  # menos que isso aparece em qualquer texto
_TRECHO = 500


def tipos(bib: Biblioteca) -> set[str]:
    return {t for t, s in bib.schemas.items() if s.documento.get(CHAVE)}


def dos_registros(registros: list[Registro], bib: Biblioteca) -> list[Registro]:
    """As classificações, a mais nova primeiro."""
    meus = tipos(bib)
    return sorted((r for r in registros if r.tipo in meus), key=lambda r: -r.publicado_em)


def textos(registros: list[Registro], bib: Biblioteca, normalizar: Callable[[Any], str]) -> str:
    """Tudo o que a base tem de texto corrido, numa forma só, para achar o trecho citado."""
    meus = tipos(bib)
    achados: list[str] = []
    for r in registros:
        if r.tipo in meus or not isinstance(r.dados, dict):
            continue
        itens = [r.dados]
        if (schema := bib.schemas.get(r.tipo)) and schema.colecao:
            itens += [i for i in r.dados.get(schema.colecao.campo) or [] if isinstance(i, dict)]
        for item in itens:
            achados += [
                normalizar(item[c])
                for c in ("texto", "descricao")
                if isinstance(item.get(c), str) and item[c]
            ]
    return " | ".join(achados)


def _apoia(valor: Any, trecho: str, normalizar: Callable[[Any], str]) -> bool:
    """O trecho fala do valor? Número tem de estar escrito nele; texto, ao menos metade das
    palavras; sim/não não dá para conferir."""
    if isinstance(valor, bool):
        return True
    if isinstance(valor, int | float):
        lidos = (
            float(n.replace(".", "").replace(",", ".")) if "," in n else float(n)
            for n in _QUANTIA.findall(trecho)
        )
        return any(abs(n - float(valor)) < 0.005 for n in lidos)
    numeros = re.compile(r"\b(\d+)[aoº]\b")
    palavras = set(numeros.sub(r"\1", normalizar(valor)).split())
    ditas = set(numeros.sub(r"\1", normalizar(trecho)).split())
    return bool(palavras) and 2 * len(palavras & ditas) >= len(palavras)


def confere(valor: Any, trecho: Any, base: str, normalizar: Callable[[Any], str]) -> bool:
    """O trecho citado está mesmo num texto da base e fala do valor. Reticências separam pedaços."""
    if not isinstance(trecho, str):
        return False
    pedacos = [normalizar(p) for p in RETICENCIAS.split(trecho)]
    pedacos = [p for p in pedacos if p]
    return (
        any(len(p) >= PEDACO for p in pedacos)
        and all(p in base for p in pedacos)
        and _apoia(valor, trecho, normalizar)
    )


def campos_aceitos(bib: Biblioteca) -> dict[str, tuple[dict[str, Any] | None, list[Any]]]:
    """Campo da ficha -> (o que o schema aceita nele, regras de plausibilidade)."""
    saida: dict[str, tuple[dict[str, Any] | None, list[Any]]] = {}
    for tipo, schema in sorted(bib.schemas.items()):
        if schema.documento.get(CHAVE) or tipo == "descoberta":
            continue
        propriedades = schema.documento.get("properties", {})
        for nome, campo in schema.campos.items():
            if nome == "numero" or campo.lista:
                continue
            forma = propriedades.get(campo.caminho)
            regras = [r for r in schema.plausivel if r.caminho == campo.caminho]
            if nome not in saida or (saida[nome][0] is None and forma is not None):
                saida[nome] = (forma, regras)
    return saida


def valores_de_indicador(bib: Biblioteca) -> dict[str, list[Any]]:
    """Indicador -> os valores aceitos: a lista fechada e ``outro``, para o que não cabe nela
    (D-333). Sem lista, os que as regras usam (``true``: o fato aconteceu)."""
    saida: dict[str, list[Any]] = {}
    for r in bib.indicadores.regras if bib.indicadores else ():
        valor = True if r.valor is None else r.valor
        if valor not in saida.setdefault(r.indicador, []):
            saida[r.indicador].append(valor)
    for nome in saida:
        if tipos := bib.tipos_de(nome):
            saida[nome] = [*dict.fromkeys([*tipos, *saida[nome]]), OUTRO]
    return saida


def _recusa(
    campo: str, valor: Any, aceitos: dict[str, tuple[dict[str, Any] | None, list[Any]]]
) -> str | None:
    if campo not in aceitos:
        return "campo que a ficha não tem"
    forma, regras = aceitos[campo]
    if valor is None or valor == "" or valor == []:
        return "sem valor"
    if forma is not None and not Draft202012Validator(forma).is_valid(valor):
        return "valor fora do formato do campo"
    return next((m for r in regras if (m := r.falha(valor, date.today()))), None)


def _limpo(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if v not in (None, "")}


def itens(r: Registro, bib: Biblioteca) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(campos, indicadores)`` que esta classificação informa, na forma comum."""
    mapa = bib.schemas[r.tipo].documento[CHAVE]
    geral = r.dados.get(mapa.get("confianca", ""))
    quando = str(r.dados.get(mapa.get("quando", "")) or "") or (
        datetime.fromtimestamp(r.publicado_em, UTC).date().isoformat()
    )

    def comum(item: dict[str, Any], nome: str) -> dict[str, Any]:
        return {
            "campo": nome,
            "valor": item.get("valor"),
            "fonte": r.fonte,
            "trecho": str(item.get("trecho") or "")[:_TRECHO],
            "confianca": item.get("confianca") or geral,
            "motivo": item.get("motivo"),
            "documento": item.get("documento"),
            "data": item.get("data"),
            "lido_em": quando,
        }

    campos = [comum(i, str(i["campo"])) for i in r.dados.get(mapa.get("campos", "")) or []]
    ditos = {c["campo"] for c in campos}
    for nome, origem in (mapa.get("diretos") or {}).items():
        if r.dados.get(origem) is not None and nome not in ditos:
            campos.append(comum({"valor": r.dados[origem]}, nome))
    lidos = r.dados.get(mapa.get("indicadores", "")) or []
    return campos, [comum(i, str(i["indicador"])) for i in lidos]


def anotacoes(registros: list[Registro], bib: Biblioteca) -> list[dict[str, Any]]:
    """O que a classificação diz e não é campo da ficha (produto, valores do pedido)."""
    saida = []
    for r in dos_registros(registros, bib):
        mapa = bib.schemas[r.tipo].documento[CHAVE]
        for campo, regra in (mapa.get("anotacoes") or {}).items():
            if r.dados.get(campo) in (None, ""):
                continue
            saida.append(
                {
                    "campo": campo,
                    "valor": r.dados[campo],
                    "fonte": r.fonte,
                    "origem": "classificador",
                    "categoria": regra.get("categoria"),
                    "documento": r.dados.get(regra.get("documento", "")),
                    "evidencia": r.dados.get(regra.get("trecho", "")),
                    "confianca": r.dados.get(mapa.get("confianca", "")),
                    "gerado_em": r.dados.get(mapa.get("quando", ""))
                    or datetime.fromtimestamp(r.publicado_em, UTC).isoformat()[:19],
                    "criado_em": r.publicado_em,
                }
            )
    return saida


def _parecer(item: dict[str, Any], situacao: str, motivo: str = "", **mais: Any) -> dict[str, Any]:
    dito = item.pop("motivo", None)
    return _limpo({**item, "situacao": situacao, "por_que": motivo, "argumento": dito, **mais})


def nos_indicadores(
    lidos: list[dict[str, Any]],
    indicadores: dict[str, dict[str, Any]],
    decididos: set[str],
    bib: Biblioteca,
    achado: Callable[[Any, Any], bool],
    iguais: Callable[[Any, Any], bool],
) -> list[dict[str, Any]]:
    """Aplica em ``indicadores`` (no lugar) e diz o que foi feito com cada um."""
    valores = valores_de_indicador(bib)
    saida = []
    for item in lidos:
        nome, valor = item["campo"], item["valor"]
        item |= {"campo": INDICADOR + nome, "confere": achado(valor, item["trecho"])}
        atual = indicadores.get(nome)
        novo = {
            "valor": valor,
            "data": item["data"],
            "evidencia": item["trecho"],
            "lista": "classificacao",
            "ocorrencias": 1,
            "inferido": True,
            "origem": "ia",
            "fonte": item["fonte"],
        }
        if nome not in valores or not any(
            type(v) is type(valor) and v == valor for v in valores[nome]
        ):
            aceitos = ", ".join(str(v) for v in valores.get(nome, []))
            por_que = f"valores aceitos: {aceitos}" if aceitos else "indicador que não existe"
            saida.append(_parecer(item, IGNORADA, por_que))
        elif nome in decididos:
            saida.append(_parecer(item, DECIDIDA, "o curador já decidiu"))
        elif valor == OUTRO:
            saida.append(_parecer(item, SUGESTAO, "não cabe na lista: proponha um tipo novo"))
        elif item["confianca"] == "baixa" and atual is None:
            saida.append(_parecer(item, SUGESTAO, "confiança baixa"))
        elif atual is None:
            indicadores[nome] = novo
            saida.append(_parecer(item, COMPLETOU))
        elif iguais(atual["valor"], valor):
            saida.append(_parecer(item, CONFIRMA))
        elif not atual.get("inferido"):
            saida.append(
                _parecer(item, SUGESTAO, "um andamento diz outra coisa", atual=atual["valor"])
            )
        elif str(atual.get("data") or "")[:10] > str(item["data"] or item["lido_em"])[:10]:
            saida.append(_parecer(item, SUGESTAO, "há publicação mais nova", atual=atual["valor"]))
        elif item["confianca"] == "alta" and item["confere"]:
            indicadores[nome] = novo | {
                "data": item["data"] or atual.get("data"),
                "antes": {k: atual.get(k) for k in ("valor", "data", "evidencia")},
            }
            saida.append(_parecer(item, CORRIGIU, atual=atual["valor"]))
        else:
            saida.append(_parecer(item, SUGESTAO, _falta(item), atual=atual["valor"]))
    return saida


def _falta(item: dict[str, Any]) -> str:
    if item["confianca"] != "alta":
        return "só a confiança alta decide sozinha"
    if not item["trecho"]:
        return "sem o trecho que sustenta o valor"
    return "o trecho não foi achado nos textos da base, ou não fala do valor"


def nos_campos(
    lidos: list[dict[str, Any]],
    campos: dict[str, Any],
    decididos: set[str],
    bib: Biblioteca,
    achado: Callable[[Any, Any], bool],
    iguais: Callable[[str, Any, Any], bool],
) -> list[dict[str, Any]]:
    """Aplica em ``campos`` (no lugar) e diz o que foi feito com cada um."""
    aceitos = campos_aceitos(bib)
    saida = []
    for item in lidos:
        nome, valor = item["campo"], item["valor"]
        item["confere"] = achado(valor, item["trecho"])
        if por_que := _recusa(nome, valor, aceitos):
            saida.append(_parecer(item, IGNORADA, por_que))
            continue
        atual = campos.get(nome)
        prova = _limpo(
            {
                "evidencia": item["trecho"],
                "confianca": item["confianca"],
                "confere": item["confere"],
            }
        )
        if atual is None:
            if item["confianca"] == "baixa":
                saida.append(_parecer(item, SUGESTAO, "confiança baixa"))
                continue
            campos[nome] = {
                "valor": valor,
                "fonte": item["fonte"],
                "fontes": [item["fonte"]],
                "conflito": False,
                "alternativas": [],
                "origem": "ia",
                **prova,
            }
            saida.append(_parecer(item, COMPLETOU))
            continue
        if nome in decididos and not atual["conflito"]:
            saida.append(_parecer(item, DECIDIDA, "o curador já decidiu", atual=atual["valor"]))
        elif not atual["conflito"]:
            if iguais(nome, atual["valor"], valor):
                saida.append(_parecer(item, CONFIRMA))
            else:
                saida.append(
                    _parecer(item, SUGESTAO, "a fonte diz outro valor", atual=atual["valor"])
                )
        else:
            vivos = [
                {"valor": atual["valor"], "fontes": atual["fontes"]},
                *(a for a in atual["alternativas"] if not a.get("substituido_em")),
            ]
            escolha = next((v for v in vivos if iguais(nome, v["valor"], valor)), None)
            if escolha is None:
                saida.append(
                    _parecer(item, SUGESTAO, "nenhuma fonte deu este valor", atual=atual["valor"])
                )
            elif item["confianca"] == "alta" and item["confere"] and nome not in decididos:
                outros = [
                    v
                    for v in (vivos[0], *atual["alternativas"])
                    if not iguais(nome, v["valor"], escolha["valor"])
                ]
                antes = atual["valor"]
                atual.update(
                    valor=escolha["valor"],
                    fonte=escolha["fontes"][0] if escolha["fontes"] else item["fonte"],
                    fontes=escolha["fontes"],
                    alternativas=outros,
                    conflito=False,
                    desempate={"por": item["fonte"], **prova},
                )
                saida.append(_parecer(item, DESEMPATOU, atual=antes))
            else:
                saida.append(_parecer(item, SUGESTAO, _falta(item), atual=atual["valor"]))
    return saida
