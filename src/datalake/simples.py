"""A ficha simples (D-116): o valor direto em cada campo e, à parte, de quais fontes ele veio.

``classe: "Execução"`` em vez de um objeto com fonte, critério e alternativas; e sem repetir, por
fonte, o que já está consolidado. É o que um software grava e o que um agente lê gastando pouco.
A ficha completa continua em ``formato=json``.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from . import atos, trajeto
from .consolidacao import CANCELADAS

ANDAMENTOS = 20
PUBLICACOES = 5
DOCUMENTOS = 20
INTIMACOES = 5


def _so(item: dict[str, Any], **nomes: str) -> dict[str, Any]:
    """Os campos pedidos, com o nome novo, sem os vazios."""
    return {novo: item[velho] for novo, velho in nomes.items() if item.get(velho) not in (None, "")}


def _parte(p: dict[str, Any]) -> dict[str, Any]:
    saida = _so(p, nome="nome", polo="polo", papel="papel", documento="documento")
    if len(digitos := re.sub(r"\D", "", str(saida.get("documento", "")))) in (11, 14):
        saida["documento"] = digitos  # cada fonte pontua de um jeito; mascarado fica como veio
    advogados = [_so(a, nome="nome", oab="oab") for a in p.get("advogados") or []]
    return {**saida, "advogados": advogados} if advogados else saida


def _intimacao(i: dict[str, Any]) -> dict[str, Any]:
    prazos = [_so(p, prazo="prazo", para="para", trecho="trecho") for p in i["prazos"]]
    return {
        **_so(i, data="data", orgao="orgao", link="link"),
        "prazos": prazos,
        "intimados": i["intimados"],
    }


def _valores(conflito: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"valor": v["valor"], "fontes": v["fontes"]} for v in conflito.get("valores", [])]


def ficha_simples(nota: dict[str, Any]) -> dict[str, Any]:
    c = nota["consolidado"]
    listas: dict[str, list[dict[str, Any]]] = c.get("listas", {})
    campos: dict[str, dict[str, Any]] = c["campos"]
    movimentos = listas.get("movimentos", [])
    publicacoes = listas.get("publicacoes", [])
    documentos = listas.get("documentos", [])
    base = f"/v1/entidades/{quote(nota['entidade'], safe='')}/arquivos/"
    return {
        "numero": nota["entidade"],
        "dados": {k: v["valor"] for k, v in campos.items() if k != "numero"},
        # Em que sistema e instância ele está hoje, e com que certeza (D-274).
        "tramitacao": c.get("tramitacao"),
        # Tribunal, UF, ano, onde nasceu e o endereço do sistema: vale mesmo sem captura (D-319).
        "pelo_numero": nota.get("pelo_numero"),
        # Texto, só link, listada (dá para pedir) ou não localizada (D-285).
        "inicial": nota.get("inicial"),
        # O resultado de hoje em palavras, e de onde ele veio (D-331).
        "resultado": trajeto.em_palavras(c),
        # Autor, réu ou em parte, com o porquê e a certeza (D-334).
        "ganhou": trajeto.quem_ganhou(c),
        "julgamentos": c.get("julgamentos", []),
        # Cada fase por que passou, com a data; reabertura também (D-330).
        "caminho": c.get("caminho", []),
        # Atual e original pela tabela do CNJ, e se a da capa ficou para trás (D-332).
        "classes": c.get("classes"),
        "partes": [_parte(p) for p in listas.get("partes", [])],
        # Quem decide no processo, do que mais aparece ao que menos aparece (D-316).
        "magistrados": c.get("magistrados", []),
        "indicadores": {
            nome: _so(i, valor="valor", data="data") for nome, i in c.get("indicadores", {}).items()
        },
        # Do mais novo para o mais antigo; o resto está em /andamentos e /documentos.
        "andamentos": [
            _so(m, data="data_hora", texto="descricao") for m in reversed(movimentos[-ANDAMENTOS:])
        ],
        "publicacoes": [
            {
                **_so(p, id="id", data="data_disponibilizacao", orgao="orgao", texto="texto"),
                **_so(p, link="link"),
                "ato": atos.de(p),
            }
            for p in reversed(publicacoes[-PUBLICACOES:])
        ],
        # O prazo como está escrito na publicação; o vencimento não é calculado (D-157).
        "intimacoes": [_intimacao(i) for i in nota.get("intimacoes", [])[:INTIMACOES]],
        "audiencias": nota.get("audiencias", []),
        "ligados": [
            {
                **_so(x, numero="numero", relacao="relacao", tipo="tipo", certeza="certeza"),
                **_so(x, classe="classe", orgao="orgao", fase="fase", ultimo="ultimo"),
                **_so(x, situacao="situacao"),
                **({"na_base": x["na_base"]} if "na_base" in x else {}),
            }
            for x in nota.get("ligados", [])
        ],
        "documentos": [
            _so(d, id="id", data="data_juntada", nome="nome", tipo="tipo")
            for d in reversed(documentos[-DOCUMENTOS:])
        ],
        "arquivos": [
            {
                **_so(a, id="id", nome="nome", paginas="paginas"),
                "baixar": (aqui := base + quote(str(a["id"]), safe=":")),
                "tem_texto": bool(a.get("tem_texto")),
                **({"ler": aqui + "/texto"} if a.get("tem_texto") else {}),
            }
            for a in listas.get("arquivos", [])
        ],
        "totais": {
            "andamentos": len(movimentos),
            "publicacoes": len(publicacoes),
            "publicacoes_canceladas": len(listas.get(CANCELADAS, [])),
            "documentos": len(documentos),
        },
        "anotacoes": {k: v[0]["valor"] for k, v in (c.get("anotacoes") or {}).items() if v},
        "etiquetas": nota.get("etiquetas", []),
        # De onde veio cada dado: quem consome decide em quem confiar.
        "fontes": {k: v.get("fontes") or [v["fonte"]] for k, v in campos.items() if k != "numero"},
        "origens": [_so(o, fonte="fonte", pesquisa="pesquisa") for o in listas.get("origens", [])],
        "discordam": [{"campo": x["campo"], "valores": _valores(x)} for x in c["conflitos"]],
        "falta": nota.get("falta", []),
        "confianca": nota.get("confianca"),
        "lido_por_ia": sorted(
            nome
            for grupo in (campos, c.get("indicadores", {}))
            for nome, i in grupo.items()
            if i.get("origem") == "ia" or i.get("desempate")
        ),
    }
