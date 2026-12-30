"""Onde o processo tramita hoje: em que sistema e em que instância (D-274).

O número CNJ diz o tribunal, e só. O processo sobe ao 2º grau e volta, e os tribunais estão
passando do PJe, do e-SAJ e do DCP para o eproc. Aqui os sinais das fontes viram uma resposta só,
com a certeza e o motivo:

- instância: o grau que a fonte dá a cada andamento, a remessa e a baixa, o órgão que publicou;
- sistema: o endereço que a fonte deu, com o último andamento visto lá, e o andamento da migração.

``confirmada``: uma fonte mostrou o processo ali. ``provavel``: saiu de uma remessa sem ninguém ter
visto a chegada, do catálogo de tribunais ou do número. Quem usa: a ficha, os clientes e a fila de
pedidos, que manda o robô primeiro ao sistema de hoje.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .numero import INSTANCIAS, TRIBUNAIS, nasceu_em, partes, uf

if TYPE_CHECKING:
    from .biblioteca import Biblioteca

NOMES = {
    "pje": "PJe",
    "eproc": "eproc",
    "jusbr": "Jus.br (PDPJ)",
    "djen": "DJEN",
    "datajud": "DataJud",
    "apicnj": "API do CNJ",
    "esaj": "e-SAJ",
    "projudi": "Projudi",
    "portal": "portal próprio",
}
APELIDOS = {"pdpj": "jusbr", "cnj": "jusbr", "saj": "esaj", "pjetr": "pje", "comunica": "djen"}
_JUNTAM = {"jusbr", "djen", "datajud", "apicnj"}  # mostram processos de todos os sistemas
_SO_AQUI = {"dcp": "DCP", "tucujuris": "Tucujuris", "jpethemis": "JPe Themis"}
_NO_CATALOGO = {"dcp": "portal"}  # o DCP do TJRJ se consulta pelo portal

NIVEL = {"G1": 1, "JE": 1, "G2": 2, "TR": 2, "G3": 3, "SUP": 3}
INSTANCIA = {
    "G1": "1º grau",
    "JE": "1º grau (juizado especial)",
    "G2": "2º grau",
    "TR": "2º grau (turma recursal)",
    "G3": "tribunal superior",
    "SUP": "tribunal superior",
}
GRAU = {1: "G1", 2: "G2", 3: "SUP"}
CONFIRMADA, PROVAVEL = "confirmada", "provavel"

# Andamento que só acontece com os autos na origem: traz o processo de volta mesmo sem a baixa.
_VOLTOU = {
    *("sentença", "início do cumprimento", "cumprimento de sentença", "alvará", "audiência"),
    "desarquivamento",
    *("arquivamento", "reativação", "distribuição", "redistribuição"),
}
_SUPERIOR = re.compile(
    r"\bst[fj]\b|\btst\b|supremo tribunal|tribuna(?:l|is) superior|superior tribu"
)
_RECURSAL = re.compile(r"\b(?:turma|conselho) recursal\b")
_SEGUNDO = re.compile(r"\b(?:turma|camara|gabinete|desembargador\w*|orgao especial|pleno)\b")
_PRIMEIRO = re.compile(r"\b(?:vara|juizado|juizo|comarca)\b")
_MIGRADA = re.compile(r"\bmigrada a tramitacao do processo\b")
_MIGRADA_PARA = re.compile(
    r"\bmigra(?:d[oa]|cao)\b.{0,80}?\bpara (?:o )?(?:sistema )?(eproc|e proc|pje|esaj|projudi)\b"
)


_DO_JUSBR = re.compile(r"^[a-z0-9]+-([123])g-([a-z]+)$")


def codigo(texto: str) -> str:
    """``Jus.br`` e ``PDPJ`` são ``jusbr``; ``tjrn-1g-pje`` é ``pje``."""
    fim = texto.strip().lower().split("-")[-1] if texto.count("-") >= 2 else texto.lower()
    sem = unicodedata.normalize("NFKD", fim).encode("ascii", "ignore").decode()
    limpo = "".join(c for c in sem if c.isalnum())
    return APELIDOS.get(limpo, limpo)


def familia(texto: str) -> str | None:
    """O sistema dentro de um código ou do nome de uma fonte: ``tjrn-pje-1g`` é ``pje``. Fonte que
    junta todos (Jus.br, DJEN, DataJud) não diz nenhum."""
    for parte in reversed(re.split(r"[-_.\s]+", texto.lower())):
        nome = codigo(parte)
        if nome not in _JUNTAM and (nome in NOMES or nome in _SO_AQUI):
            return nome
    return None


def nivel_do_codigo(texto: str) -> int | None:
    m = re.search(r"(?:^|[-_.])([123])g(?:[-_.]|$)", texto)
    return int(m[1]) if m else None


def _nivel_do_orgao(orgao: str) -> int | None:
    if _SUPERIOR.search(orgao):
        return 3
    if _RECURSAL.search(orgao):
        return 2
    segundo, primeiro = _SEGUNDO.search(orgao), _PRIMEIRO.search(orgao)
    return None if bool(segundo) == bool(primeiro) else 2 if segundo else 1


@dataclass
class _Sinal:
    data: str
    nivel: int
    forte: bool  # muda a instância mesmo para baixo
    texto: str = ""
    grau: str | None = None  # como a fonte chama; vazio: ninguém viu o processo lá


@dataclass
class _Lugar:
    sistema: str
    nivel: int | None
    codigo: str | None = None
    ultimo: str = ""
    saiu_em: str | None = None


def _sinais(
    listas: dict[str, list[dict[str, Any]]],
    graus: Iterable[tuple[str, str]],
    normalizar: Callable[[Any], str],
) -> list[_Sinal]:
    saida = [
        _Sinal(data, nivel, False, grau=grau) for data, grau in graus if (nivel := NIVEL.get(grau))
    ]
    for m in listas.get("movimentos", []):
        data, texto = str(m.get("data_hora") or ""), str(m.get("descricao") or "")
        marco = m.get("marco")
        # Quem não diz o grau às vezes diz no nome da fonte: ``tjrn-pje-1g``.
        da_fonte = next((n for f in m.get("fontes") or [] if (n := nivel_do_codigo(f))), None)
        grau = m.get("grau") or (GRAU[da_fonte] if da_fonte else None)
        aqui = NIVEL.get(str(grau or ""))
        if marco == "remessa ao 2º grau":
            sobe = 3 if aqui == 2 or _SUPERIOR.search(normalizar(texto)) else 2
            saida.append(_Sinal(data, sobe, True, texto))
        elif marco == "retorno do 2º grau" or (marco == "arquivamento" and (aqui or 1) > 1):
            desce = max((aqui or 2) - 1, 1)
            saida.append(_Sinal(data, desce, True, texto, GRAU[desce]))
        elif aqui:
            saida.append(_Sinal(data, aqui, marco in _VOLTOU, texto, grau))
    for p in listas.get("publicacoes", []):
        orgao = normalizar(p.get("orgao") or "")
        if nivel := _nivel_do_orgao(orgao):
            grau = "TR" if _RECURSAL.search(orgao) else GRAU[nivel]
            dito = f"publicação de {p['orgao']}"
            saida.append(_Sinal(str(p.get("data_disponibilizacao") or ""), nivel, True, dito, grau))
    return sorted(saida, key=lambda s: s.data)


def _instancia(sinais: list[_Sinal], numero: str, orgao: str) -> dict[str, Any]:
    atual: _Sinal | None = None
    mudou: _Sinal | None = None
    visto = False  # uma fonte mostrou o processo nesta instância
    rotulos: dict[int, str] = {}
    for s in sinais:
        if s.grau and (s.grau in ("JE", "TR") or s.nivel not in rotulos):
            rotulos[s.nivel] = s.grau
        if atual is None or s.nivel > atual.nivel or (s.nivel < atual.nivel and s.forte):
            mudou = s if atual is not None or s.grau is None else None
            atual, visto = s, s.grau is not None
        elif s.nivel == atual.nivel:
            visto = visto or s.grau is not None
    if atual is None:
        nivel = _nivel_do_orgao(orgao) or nasceu_em(numero) or 1
        return {"nivel": nivel, "grau": GRAU[nivel], "certeza": PROVAVEL}
    if atual.nivel == 2 and rotulos.get(1) == "JE":
        rotulos.setdefault(2, "TR")
    saida = {
        "nivel": atual.nivel,
        "grau": rotulos.get(atual.nivel) or GRAU[atual.nivel],
        "certeza": CONFIRMADA if visto else PROVAVEL,
    }
    if mudou and mudou.texto and mudou.data:
        saida |= {"desde": mudou.data[:10], "evidencia": " ".join(mudou.texto.split())[:240]}
    return saida


def _lugares(
    listas: dict[str, list[dict[str, Any]]], normalizar: Callable[[Any], str]
) -> list[_Lugar]:
    """Cada sistema em que uma fonte mostrou o processo, com o dia em que ele saiu de lá."""
    lugares: dict[tuple[str, int | None], _Lugar] = {}

    def em(sistema: str, nivel: int | None) -> _Lugar:
        return lugares.setdefault((sistema, nivel), _Lugar(sistema, nivel))

    for a in listas.get("acessos", []):
        nome = str(a.get("sistema") or "")
        if sistema := familia(nome):
            lugar = em(sistema, NIVEL.get(str(a.get("grau") or "")) or nivel_do_codigo(nome))
            extras = a.get("extras") or {}
            lugar.codigo = nome
            lugar.ultimo = max(lugar.ultimo, str(extras.get("ultimo_andamento") or ""))
            lugar.saiu_em = extras.get("migrado_em") or lugar.saiu_em
    migrou = ""
    destino: str | None = None
    for m in listas.get("movimentos", []):
        data = str(m.get("data_hora") or "")
        nivel = NIVEL.get(str(m.get("grau") or ""))
        for fonte in m.get("fontes") or []:
            if sistema := familia(fonte):
                lugar = em(sistema, nivel or nivel_do_codigo(fonte))
                lugar.ultimo = max(lugar.ultimo, data)
        texto = normalizar(m.get("descricao") or "")
        if "migra" not in texto or data < migrou:
            continue
        if para := _MIGRADA_PARA.search(texto):
            migrou, destino = data, para[1].replace(" ", "")
        elif _MIGRADA.search(texto):
            migrou, destino = data, "eproc" if ("eproc", nivel) in lugares else None
    if migrou:
        if destino:
            em(destino, None).ultimo = max(em(destino, None).ultimo, migrou)
        for lugar in lugares.values():
            # O sistema antigo ainda grava as certidões da saída no mesmo dia.
            if lugar.sistema not in (destino, "eproc") and lugar.ultimo[:10] <= migrou[:10]:
                lugar.saiu_em = lugar.saiu_em or migrou
    return list(lugares.values())


def _no_catalogo(bib: Biblioteca, numero: str, nivel: int | None) -> list[str]:
    ano, tribunal, origem = partes(numero)
    return [
        r.sistema
        for r in bib.tribunais.get(tribunal, [])
        if r.serve(ano, origem) and (not nivel or nivel_do_codigo(r.sistema) in (nivel, None))
    ]


def serve(codigo_do_sistema: str, sistema: str) -> bool:
    """O código do catálogo é deste sistema? O DCP se consulta pelo portal do tribunal."""
    return familia(codigo_do_sistema) == _NO_CATALOGO.get(sistema, sistema)


def do_catalogo(codigo_da_fonte: str, catalogo: list[str]) -> list[str]:
    """Os códigos do catálogo para um que ele não cita. O Jus.br dá o tribunal, o grau e o sistema
    (``tjrj-1g-dcp``, ``trf2-1g-eproc``), e o catálogo os chama ``tjrj-1g-portal`` e
    ``jfrj-1g-eproc``. Código inventado por um robô não passa por aqui: é o nome que ele usa."""
    if not (m := _DO_JUSBR.match(codigo_da_fonte)):
        return []
    return [c for c in catalogo if serve(c, m[2]) and nivel_do_codigo(c) == int(m[1])]


def _sistema(
    lugares: list[_Lugar], nivel: int, catalogo: list[str]
) -> tuple[str | None, str | None, str]:
    """``(sistema, código, certeza)`` na instância de hoje."""
    vivos = [p for p in lugares if p.saiu_em is None]
    aqui = [p for p in vivos if p.nivel in (nivel, None)]
    if aqui:
        melhor = max(aqui, key=lambda p: (p.ultimo, p.nivel is not None))
        proprio = next((p.codigo for p in aqui if p.sistema == melhor.sistema and p.codigo), None)
        iguais = [c for c in catalogo if serve(c, melhor.sistema)]
        no_catalogo = proprio in catalogo or len(iguais) != 1
        return melhor.sistema, proprio if no_catalogo else iguais[0], CONFIRMADA
    sairam = {p.sistema for p in lugares if p.saiu_em}
    outras = {f for c in catalogo if (f := familia(c)) and f not in sairam}
    de_fora = [p.sistema for p in vivos if p.sistema in outras]
    if sairam and "eproc" in outras:
        achado: str | None = "eproc"
    elif de_fora:
        achado = de_fora[0]
    else:
        achado = next(iter(outras)) if len(outras) == 1 else None
    iguais = [c for c in catalogo if achado and serve(c, achado)]
    return achado, iguais[0] if len(iguais) == 1 else None, PROVAVEL


def montar(
    numero: str,
    bib: Biblioteca,
    listas: dict[str, list[dict[str, Any]]],
    graus: list[tuple[str, str]],
    orgao: Any,
    normalizar: Callable[[Any], str],
    decidido: Any = None,
) -> dict[str, Any] | None:
    """``numero``: só dígitos. ``graus``: ``(data, grau)`` de cada capa.
    ``decidido``: o grau que o curador escolheu.
    Processo de que só se tem o número não tem resposta."""
    lugares = _lugares(listas, normalizar)
    sinais = _sinais(listas, graus, normalizar)
    if not (lugares or sinais or orgao or listas.get("movimentos")):
        return None
    onde = _instancia(sinais, numero, normalizar(orgao or ""))
    if nivel := NIVEL.get(str(decidido or "")):
        onde = {"nivel": nivel, "grau": decidido, "certeza": CONFIRMADA}
    catalogo = _no_catalogo(bib, numero, onde["nivel"])
    sistema, cod, certeza = _sistema(lugares, onde.pop("nivel"), catalogo)
    saida: dict[str, Any] = {"grau": onde["grau"], "instancia": INSTANCIA[onde["grau"]]}
    if sistema:
        saida |= {"sistema": sistema, "nome": NOMES.get(sistema) or _SO_AQUI[sistema]}
    if cod:
        saida["codigo"] = cod
    segura = onde["certeza"] == CONFIRMADA and (certeza == CONFIRMADA or not sistema)
    saida["certeza"] = CONFIRMADA if segura else PROVAVEL
    saida |= {k: onde[k] for k in ("desde", "evidencia") if k in onde}
    outros = {}
    for p in sorted(lugares, key=lambda p: p.ultimo, reverse=True):
        mesmo_nivel = p.nivel in (NIVEL[onde["grau"]], None)
        if p.sistema == sistema and mesmo_nivel:
            continue
        situacao = "migrado" if p.saiu_em else "mais antigo" if mesmo_nivel else "outra instância"
        outros[(p.sistema, p.nivel)] = {
            "sistema": p.sistema,
            **({"grau": GRAU[p.nivel]} if p.nivel else {}),
            "situacao": situacao,
            **({"ate": str(p.saiu_em)[:10]} if p.saiu_em else {}),
        }
    return {**saida, **({"outros": list(outros.values())} if outros else {})}


def pelo_numero(
    bib: Biblioteca, numero: str, onde: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """O que o número diz, com ou sem ficha, e o endereço dos sistemas em que procurar (D-319). O
    primeiro é onde o processo tramita ou, sem ficha, onde nasceu."""
    ano, codigo_do_tribunal, _ = partes(numero)
    nasceu = nasceu_em(numero)
    if nasceu is None:
        return None
    candidatos = [s for s in _no_catalogo(bib, numero, None) if do_estado(s, numero)]
    atual = (onde or {}).get("codigo")
    posicao = ordem(onde, "", numero)
    candidatos.sort(key=lambda s: (s != atual, posicao(s)))
    return {
        "tribunal": TRIBUNAIS.get(codigo_do_tribunal),
        "uf": uf(numero),
        "ano": ano,
        "nasceu_em": INSTANCIAS[nasceu],
        "sistemas": [
            {"sistema": s, "link": bib.sistemas[s]["login"]}
            for s in candidatos
            if s in bib.sistemas
        ],
    }


def em_palavras(t: dict[str, Any]) -> str:
    """``eproc, 1º grau; saiu do PJe em 2026-07-29``."""
    texto = ", ".join(x for x in (t.get("nome"), t["instancia"]) if x)
    if t["certeza"] == PROVAVEL:
        texto += " (provável)"
    for o in t.get("outros", []):
        if o["situacao"] == "migrado":
            nome = NOMES.get(o["sistema"]) or _SO_AQUI[o["sistema"]]
            texto += f"; saiu do {nome} em {o['ate']}"
    return texto


def do_estado(codigo_do_sistema: str, numero: str) -> bool:
    """``jfrj-1g-eproc`` é só do Rio: não serve a processo do Espírito Santo, também do TRF2."""
    m = re.match(r"jf([a-z]{2})-", codigo_do_sistema)
    estado = uf(numero)
    return not (m and estado) or m[1].upper() == estado


def ordem(t: dict[str, Any] | None, peca: str, numero: str) -> Callable[[str], tuple[bool, bool]]:
    """Por onde o robô começa (D-274): primeiro o sistema de hoje, por último o que o processo
    deixou. A petição inicial fica na origem; o resto se pede onde ele tramita. Sem ficha, o
    número diz se o processo nasceu no tribunal, e no estado de quem (D-319)."""
    nasceu = nasceu_em(numero) or 1
    if not t:
        return lambda c: (
            not do_estado(c, numero),
            nasceu > 1 and nivel_do_codigo(c) not in (nasceu, None),
        )
    nivel = NIVEL[t["grau"]]
    if peca == "peticao_inicial" and nivel == 2:
        nivel = min(nasceu, nivel)
    sairam = {o["sistema"] for o in t.get("outros", []) if o["situacao"] == "migrado"}

    def posicao(c: str) -> tuple[bool, bool]:
        hoje = nivel_do_codigo(c) in (nivel, None) and serve(c, t.get("sistema") or "")
        return any(serve(c, s) for s in sairam), not hoje

    return posicao
