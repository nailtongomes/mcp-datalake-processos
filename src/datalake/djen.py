"""O formato do DJEN, para quem o recebe pronto de um software (D-308).

O software manda o item como a API do DJEN o devolve ou só os campos que tem no banco dele. O que
vem em campos simples vira um item do DJEN aqui, e daí em diante o mesmo parser lê os dois.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .chaves import CNJ_FORMATADO, normalizar_entidade
from .entender import dia

# A ordem dos estados no número único (Res. CNJ 65/2008).
_ESTADOS = (
    *("AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA"),
    *("PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SE", "SP", "TO"),
)
_SEDES = {"1.00": "STF", "3.00": "STJ", "5.00": "TST", "6.00": "TSE", "7.00": "STM"}
_SEDES |= {"4.90": "CJF", "5.90": "CSJT"}
_REGIONAIS = {"4": "TRF", "5": "TRT"}
_ESTADUAIS = {"6": "TRE-", "8": "TJ", "9": "TJM"}
_POLOS = {"ativo": "A", "passivo": "P", "a": "A", "p": "P"}
_OAB = re.compile(r"^([A-Z]{2})[\s/-]*(\d[\d.]*-?[A-Z]?)$|^(\d[\d.]*-?[A-Z]?)[\s/-]*([A-Z]{2})$")


def tribunal_do_numero(numero: str) -> str | None:
    """A sigla que o próprio número diz: ``8.20`` é o TJRN, ``4.05`` é o TRF5."""
    if not CNJ_FORMATADO.fullmatch(numero):
        return None
    ramo, regiao = numero.split(".")[2], int(numero.split(".")[3])
    if sede := _SEDES.get(f"{ramo}.{regiao:02}"):
        return sede
    if ramo in _REGIONAIS and 0 < regiao < 90:
        return f"{_REGIONAIS[ramo]}{regiao}"
    if ramo in _ESTADUAIS and 1 <= regiao <= len(_ESTADOS):
        uf = _ESTADOS[regiao - 1]
        return "TJDFT" if (ramo, uf) == ("8", "DF") else _ESTADUAIS[ramo] + uf
    return None


def numero_de(item: dict[str, Any]) -> str:
    return normalizar_entidade(
        str(item.get("numeroprocessocommascara") or item.get("numero_processo") or "")[:60]
    )


def eh_item(x: Any) -> bool:
    return (
        isinstance(x, dict)
        and "texto" in x
        and ("numeroprocessocommascara" in x or "numero_processo" in x)
        and ("siglaTribunal" in x or "nomeOrgao" in x or "tipoComunicacao" in x)
    )


def separar(conteudo: Any) -> dict[str, dict[str, Any]]:
    """Processo -> só as publicações dele. Vazio quando não é uma página do DJEN com vários."""
    if isinstance(conteudo, str):
        if "numeroprocesso" not in conteudo and "numero_processo" not in conteudo:
            return {}
        try:
            conteudo = json.loads(conteudo)
        except (ValueError, RecursionError):
            return {}
    itens = conteudo.get("items") if isinstance(conteudo, dict) else conteudo
    if not isinstance(itens, list) or not itens or not all(eh_item(i) for i in itens):
        return {}
    por: dict[str, list[dict[str, Any]]] = {}
    for i in itens:
        por.setdefault(numero_de(i), []).append(i)
    if len(por) < 2:
        return {}
    return {
        n: {"status": "success", "message": "Sucesso", "count": len(x), "items": x}
        for n, x in por.items()
    }


def _dia(valor: Any, nome: str) -> str:
    texto = str(dia(str(valor or "").strip()))[:10]
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError as exc:
        raise ValueError(f"{nome}: use AAAA-MM-DD ou DD/MM/AAAA") from exc


def _advogado(a: Any) -> dict[str, Any]:
    dados = a if isinstance(a, dict) else {"nome": a}
    m = _OAB.match(str(dados.get("oab") or "").strip().upper())
    uf, numero = (m[1] or m[4], m[2] or m[3]) if m else (None, None)
    return {"advogado": {"nome": str(dados.get("nome") or ""), "numero_oab": numero, "uf_oab": uf}}


def completo(item: dict[str, Any]) -> dict[str, Any]:
    """O item cru com o que o parser exige: número com pontuação, data e tribunal."""
    numero = numero_de(item)
    quando = item.get("data_disponibilizacao") or item.get("datadisponibilizacao")
    return {
        **item,
        "numeroprocessocommascara": numero,
        "data_disponibilizacao": _dia(quando, "data_disponibilizacao"),
        "siglaTribunal": str(item.get("siglaTribunal") or tribunal_do_numero(numero) or "").upper(),
    }


def de_campos(p: dict[str, Any]) -> dict[str, Any]:
    """Os campos simples no formato do DJEN. O código do software não entra: o parser tomaria por
    número do DJEN, e dois softwares podem usar o mesmo."""
    numero = normalizar_entidade(str(p["numero"]))
    cancelada = bool(p.get("cancelada") or p.get("cancelada_em") or p.get("motivo_cancelamento"))
    return {
        "siglaTribunal": (p.get("tribunal") or tribunal_do_numero(numero) or "").upper(),
        "numeroprocessocommascara": numero,
        "numero_processo": re.sub(r"\D", "", numero),
        "data_disponibilizacao": _dia(p["data"], "data"),
        "texto": p["texto"],
        "nomeOrgao": p.get("orgao"),
        "tipoDocumento": p.get("tipo"),
        "tipoComunicacao": p.get("comunicacao"),
        "nomeClasse": p.get("classe"),
        "link": p.get("link"),
        "id": p.get("id_djen"),
        "destinatarios": [
            {"nome": d, "polo": None}
            if isinstance(d, str)
            else {
                "nome": str(d.get("nome") or ""),
                "polo": _POLOS.get(str(d.get("polo") or "").lower()),
            }
            for d in p.get("destinatarios") or []
        ],
        "destinatarioadvogados": [_advogado(a) for a in p.get("advogados") or []],
        "ativo": not cancelada,
        "data_cancelamento": _dia(p["cancelada_em"], "cancelada_em")
        if p.get("cancelada_em")
        else None,
        "motivo_cancelamento": p.get("motivo_cancelamento"),
    }
