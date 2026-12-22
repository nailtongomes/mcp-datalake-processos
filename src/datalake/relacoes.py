"""Relação de processos sem padrão (D-114): planilha colada, CSV, array ou dataframe viram os
itens da descoberta (D-56).

O que interessa são três coisas: o número, o que foi pesquisado (CPF, CNPJ, OAB ou nome) e de
onde a informação saiu. As colunas são achadas pelo nome; o que não for reconhecido vai junto
na captura e é dito na resposta. Aqui só se lê e se compara: quem grava é a rota.
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from .chaves import (
    CNJ_FORMATADO,
    FONTE_DESCOBERTA,
    documento_forte,
    normalizar_entidade,
    normalizar_oab,
    problema_cnj,
)
from .conhecimento import etiquetas_da_captura
from .schema import brutos, entidades, limpos

MAX_LINHAS = 20_000
MAX_PROCESSOS = 5000
_CABECALHO_ATE = 20  # relatório costuma abrir com título e data de emissão
_OUTRAS_MAX = 4000

# Campo -> nomes de coluna, sem acento, pontuação nem "do/da/de/dos".
_NOMES = {
    "numero": "numero|numero processo|n processo|no processo|num processo|nr processo|processo|"
    "processos|cnj|numero cnj|n cnj|numero unico|autos|numero autos|n autos|no autos",
    "pesquisa": "pesquisa|pesquisado|busca|buscado|consulta|consultado|termo|termo pesquisado|"
    "termo pesquisa|termo busca|pesquisado por|pesquisa por|busca por|documento|cpf cnpj|cnpj cpf|"
    "cpfcnpj|cpf ou cnpj|documento pesquisado|informacao pesquisada|informacao pesquisa",
    "cpf": "cpf|cpf pesquisado",
    "cnpj": "cnpj|cnpj pesquisado",
    "oab": "oab|oab pesquisada|numero oab",
    "nome": "nome|nome pesquisado|nome parte|razao social|pessoa",
    "fonte": "fonte|origem|onde|site|sistema|fonte consulta|fonte pesquisa|fonte informacao|"
    "local consulta|certidao",
    "etiqueta": "etiqueta|etiquetas|tag|tags",
    "segredo": "segredo|segredo justica|sigilo|sigiloso",
    "classe": "classe|classe judicial|classe processual",
    "data_distribuicao": "distribuicao|data distribuicao|distribuido em|ajuizamento|"
    "data ajuizamento",
    "polo_ativo": "polo ativo|autor|autora|autores|requerente|exequente|reclamante",
    "polo_passivo": "polo passivo|reu|re|reus|requerido|requerida|executado|executada|reclamado|"
    "reclamada",
}
CAMPOS = tuple(_NOMES)
_POR_NOME = {nome: campo for campo, nomes in _NOMES.items() for nome in nomes.split("|")}
_PESQUISAS = ("pesquisa", "cpf", "cnpj", "oab", "nome")

_CNJ = re.compile(r"(?<!\d)\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}(?!\d)")
_CIENTIFICA = re.compile(r"^\d+[.,]\d+E\+?\d+$", re.IGNORECASE)
_DATA = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})")
_SIM = {"sim", "s", "true", "1", "x", "verdadeiro", "segredo", "segredo justica", "sigiloso"}
_NAO = {"nao", "n", "false", "0", "falso"}

EXCEL = (
    "o Excel transformou o número em conta e perdeu os últimos dígitos: "
    "formate a coluna como texto e exporte de novo"
)
SEM_NUMERO = "sem número CNJ (administrativo ou numeração antiga?)"


@dataclass
class Relacao:
    itens: dict[str, dict[str, Any]] = field(default_factory=dict)  # CNJ -> item da descoberta
    etiquetas: dict[str, list[str]] = field(default_factory=dict)
    recusados: list[dict[str, Any]] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    colunas: dict[str, str] = field(default_factory=dict)
    ignoradas: list[str] = field(default_factory=list)
    linhas: int = 0


def _solto(texto: Any) -> str:
    sem = "".join(
        c for c in unicodedata.normalize("NFKD", str(texto)) if not unicodedata.combining(c)
    )
    palavras = re.sub(r"[^a-z0-9]+", " ", sem.lower()).split()
    return " ".join(p for p in palavras if p not in ("do", "da", "de", "dos", "das"))


def _celula(valor: Any) -> str:
    if valor is None or (isinstance(valor, float) and valor != valor):  # NaN do pandas
        return ""
    if isinstance(valor, float) and valor.is_integer() and abs(valor) < 2**53:
        valor = int(valor)
    if isinstance(valor, list) and all(isinstance(v, str) for v in valor):
        return "; ".join(valor)
    if isinstance(valor, dict | list):
        return json.dumps(valor, ensure_ascii=False)
    texto = " ".join(str(valor).split())
    return "" if texto.lower() in ("nan", "nat", "none", "null", "-", "n/a") else texto


# --- Do formato que veio para tabela ----------------------------------------------------------


def _texto_em_linhas(texto: str) -> list[list[Any]]:
    linhas = texto.lstrip("\ufeff").splitlines()
    amostra = [x for x in linhas if x.strip()][:_CABECALHO_ATE]
    separador = next(
        (s for s in "\t;|," if 2 * sum(s in x for x in amostra) >= len(amostra) > 0), None
    )
    if separador is None:
        return [[x] for x in linhas]
    return [list(x) for x in csv.reader(linhas, delimiter=separador)]


def _tabela(dados: Any) -> tuple[list[str] | None, list[list[Any]]]:
    """(colunas, linhas). ``None``: o cabeçalho, se houver, ainda está entre as linhas."""
    if isinstance(dados, str):
        if dados.lstrip()[:1] in ("[", "{"):
            try:
                return _tabela(json.loads(dados))
            except ValueError:
                pass
        return None, _texto_em_linhas(dados)
    if isinstance(dados, dict):
        if isinstance(dados.get("columns"), list) and isinstance(dados.get("data"), list):
            return [str(c) for c in dados["columns"]], [list(x) for x in dados["data"]]
        listas = [
            v for v in dados.values() if isinstance(v, list) and v and isinstance(v[0], dict | list)
        ]
        if len(listas) == 1:  # {"processos": [...], "total": 2}
            return _tabela(listas[0])
        valores = list(dados.values())
        if valores and all(isinstance(v, dict) for v in valores):  # DataFrame.to_dict()
            chaves = list(dict.fromkeys(k for v in valores for k in v))
            return [str(c) for c in dados], [[v.get(k) for v in valores] for k in chaves]
        if valores and all(isinstance(v, list) for v in valores):  # to_dict("list")
            n = max(len(v) for v in valores)
            return [str(c) for c in dados], [
                [v[i] if i < len(v) else None for v in valores] for i in range(n)
            ]
        dados = [dados]
    if not isinstance(dados, list):
        raise ValueError("mande texto (CSV ou planilha colada), lista de objetos ou de linhas")
    if any(isinstance(x, dict) for x in dados):
        registros = [x if isinstance(x, dict) else {"numero": x} for x in dados]
        colunas = list(dict.fromkeys(str(k) for x in registros for k in x))
        return colunas, [[x.get(c) for c in colunas] for x in registros]
    return None, [x if isinstance(x, list) else [x] for x in dados]


def _mapear(nomes: list[str], ajuste: dict[str, str]) -> dict[int, str]:
    dito = {_solto(k): v for k, v in ajuste.items()}
    mapa = {}
    for i, nome in enumerate(nomes):
        campo = dito.get(_solto(nome), _POR_NOME.get(_solto(nome)))
        if campo:
            mapa[i] = campo
    return mapa


def _achar_cabecalho(
    linhas: list[list[Any]], ajuste: dict[str, str]
) -> tuple[list[str], int, dict[int, str]]:
    """(colunas, índice da primeira linha de dados, mapa). Sem cabeçalho, as colunas se chamam
    ``coluna_1``, ``coluna_2``... e só número e documento são reconhecidos, pelo conteúdo."""
    for n, linha in enumerate(linhas[:_CABECALHO_ATE]):
        if any(_numeros(c)[0] for c in linha):
            break
        nomes = [_celula(c) for c in linha]
        mapa = _mapear(nomes, ajuste)
        if "numero" in mapa.values():
            return nomes, n + 1, mapa
    largura = max((len(x) for x in linhas), default=0)
    nomes = [f"coluna_{i + 1}" for i in range(largura)]
    mapa = _mapear(nomes, ajuste)
    amostra = linhas[:200]
    for i in range(largura):
        celulas = [x[i] for x in amostra if i < len(x) and _celula(x[i])]
        if i in mapa or not celulas:
            continue
        if any(_numeros(c)[0] for c in celulas):
            mapa[i] = "numero"
        elif 2 * sum(_documento(_celula(c)) is not None for c in celulas) > len(celulas):
            mapa[i] = "pesquisa"
    return nomes, 0, mapa


# --- Células ----------------------------------------------------------------------------------


def _numeros(valor: Any) -> tuple[list[str], str | None]:
    """(CNJs válidos da célula, por que não deu)."""
    texto = _celula(valor)
    if not texto:
        return [], None
    if _CIENTIFICA.match(texto) or (isinstance(valor, float) and valor >= 2**53):
        return [], EXCEL
    achados = _CNJ.findall(texto) or _CNJ.findall(texto.replace(" ", ""))
    if not achados and texto.isdigit() and 16 <= len(texto) < 20:
        cheio = normalizar_entidade(texto.zfill(20))  # planilha come os zeros da frente
        if problema_cnj(cheio) is None:
            return [cheio], None
    certos, motivo = [], None if achados else SEM_NUMERO
    for a in achados:
        nome = normalizar_entidade(a)
        problema = problema_cnj(nome)
        if problema is None and CNJ_FORMATADO.match(nome):
            certos.append(nome)
        elif texto.isdigit() and texto.endswith("0000"):
            motivo = EXCEL
        else:
            motivo = problema
    return certos, motivo


def _documento(texto: str) -> str | None:
    """``cpf:``/``cnpj:`` com dígito certo, devolvendo os zeros que a planilha comeu."""
    digitos = re.sub(r"\D", "", texto)
    if not 8 <= len(digitos) <= 14 or re.search(r"[A-Za-z]", texto):
        return None
    return documento_forte(digitos.zfill(11)) or documento_forte(digitos.zfill(14))


def pesquisa(valor: Any, campo: str = "pesquisa") -> str | None:
    """``cpf:529...``, ``cnpj:...``, ``oab:RN12345`` ou ``nome:FULANA``; ``None`` se for um
    documento que não confere: pesquisa errada não pode ligar o processo a outra pessoa."""
    texto = _celula(valor)
    tipo, _, resto = texto.partition(":")
    if resto and tipo.strip().lower() in ("cpf", "cnpj", "oab", "nome"):
        campo, texto = tipo.strip().lower(), resto.strip()
    if campo in ("pesquisa", "cpf", "cnpj"):
        achado = _documento(texto)
        if achado and (campo == "pesquisa" or achado.startswith(campo)):
            return achado
    if campo in ("pesquisa", "oab") and (oab := normalizar_oab(texto)):
        return f"oab:{oab}"
    if campo in ("pesquisa", "nome") and len(re.findall(r"[^\W\d_]", texto)) >= 2:
        return f"nome:{texto.upper()[:120]}"
    return None


def _somar(item: dict[str, Any], campo: str, valor: Any) -> None:
    lista = item.setdefault(campo, [])
    if valor not in lista:
        lista.append(valor)


# --- A relação inteira --------------------------------------------------------------------------


def ler(
    dados: Any,
    *,
    busca: str | None = None,
    fonte: str | None = None,
    colunas: dict[str, str] | None = None,
) -> Relacao:
    """Lê a relação. ``busca`` e ``fonte`` valem para as linhas que não trazem as suas;
    ``colunas`` corrige o reconhecimento (``{"Feito": "numero"}``)."""
    ajuste = colunas or {}
    if ruins := sorted({c for c in ajuste.values() if c and c not in CAMPOS}):
        raise ValueError(f"campo desconhecido em colunas: {', '.join(ruins)} (há {CAMPOS})")
    padrao = pesquisa(busca) if busca else None
    if busca and padrao is None:
        raise ValueError("busca: CPF ou CNPJ com dígito certo, OAB com UF ou nome")
    nomes, linhas = _tabela(dados)
    if len(linhas) > MAX_LINHAS:
        raise ValueError(f"até {MAX_LINHAS} linhas por vez: divida a relação")
    inicio = 0
    if nomes is None:
        nomes, inicio, mapa = _achar_cabecalho(linhas, ajuste)
    else:
        mapa = _mapear(nomes, ajuste)
    if "numero" not in mapa.values():
        vistas = ", ".join(n for n in nomes if n)[:300] or "nenhuma"
        raise ValueError(
            f"não achei a coluna do número do processo (colunas: {vistas}). Diga qual é em "
            'colunas, por exemplo {"Feito": "numero"}'
        )
    r = Relacao(
        colunas={nomes[i]: campo for i, campo in mapa.items()},
        ignoradas=[n for i, n in enumerate(nomes) if n and i not in mapa],
    )
    for n, linha in enumerate(linhas[inicio:], inicio + 1):
        if any(_celula(c) for c in linha):
            r.linhas += 1
            _ler_linha(r, n, linha, nomes, mapa, padrao, fonte)
    if len(r.itens) > MAX_PROCESSOS:
        raise ValueError(f"até {MAX_PROCESSOS} processos por vez: divida a relação")
    return r


def _ler_linha(
    r: Relacao,
    n: int,
    linha: list[Any],
    nomes: list[str],
    mapa: dict[int, str],
    padrao: str | None,
    fonte: str | None,
) -> None:
    numeros: list[str] = []
    motivo = None
    campos: dict[str, list[Any]] = {}
    outras: dict[str, str] = {}
    for i, valor in enumerate(linha):
        texto = _celula(valor)
        if not texto:
            continue
        campo = mapa.get(i)
        if campo == "numero":
            achados, erro = _numeros(valor)
            numeros += achados
            motivo = motivo or erro
        elif campo:
            campos.setdefault(campo, []).append(valor)
        else:
            outras[nomes[i] if i < len(nomes) else f"coluna_{i + 1}"] = texto
    if motivo or not numeros:
        mostrado = " | ".join(_celula(c) for i, c in enumerate(linha) if mapa.get(i) == "numero")
        r.recusados.append({"linha": n, "numero": mostrado[:60], "motivo": motivo or SEM_NUMERO})

    buscas: list[str] = []
    for campo in _PESQUISAS:
        for valor in campos.get(campo, []):
            if achada := pesquisa(valor, campo):
                buscas.append(achada)
            else:
                r.avisos.append(
                    f"linha {n}: {campo} {_celula(valor)[:40]!r} não confere; "
                    "o processo entrou sem essa pesquisa"
                )
    buscas = list(dict.fromkeys(buscas)) or ([padrao] if padrao else [])
    fontes = [_celula(v)[:200] for v in campos.get("fonte", [])] or ([fonte] if fonte else [])
    rotulos, ruins = etiquetas_da_captura([_celula(v) for v in campos.get("etiqueta", [])])
    if ruins:
        r.avisos.append(f"linha {n}: etiqueta inválida: {', '.join(ruins)}")

    for numero in dict.fromkeys(numeros):
        item = r.itens.setdefault(numero, {"numero": numero})
        for b in buscas:
            por, _, valor_b = b.partition(":")
            _somar(item, "buscas", {"por": por, "valor": valor_b})
        for f in fontes:
            alvos: list[str | None] = [*buscas] or [None]
            for alvo in alvos:
                _somar(item, "origens", {"fonte": f, "pesquisa": alvo})
        for v in campos.get("segredo", []):
            dito = _solto(_celula(v))
            if dito in _SIM or (dito in _NAO and "segredo_justica" not in item):
                item["segredo_justica"] = dito in _SIM
        for v in campos.get("classe", []):
            item.setdefault("classe", _celula(v))
        for v in campos.get("data_distribuicao", []):
            if _DATA.match(_celula(v)):
                item.setdefault("data_distribuicao", _celula(v))
            else:
                outras["data_distribuicao"] = _celula(v)
        for polo in ("polo_ativo", "polo_passivo"):
            for v in campos.get(polo, []):
                for parte in v if isinstance(v, list) else [v]:
                    _somar(item, polo, parte if isinstance(parte, dict) else _celula(parte))
        if outras and len(json.dumps(item.get("outras_colunas", []))) < _OUTRAS_MAX:
            _somar(item, "outras_colunas", {k: v[:500] for k, v in outras.items()})
        for rotulo in rotulos:
            if rotulo not in r.etiquetas.setdefault(numero, []):
                r.etiquetas[numero].append(rotulo)


# --- O que a base já sabe -------------------------------------------------------------------

# Com um destes, a linha pode completar a ficha mesmo sem pesquisa nova.
DETALHES = frozenset({"classe", "data_distribuicao", "polo_ativo", "polo_passivo"})
NOVO, NOVA_BUSCA, REPETIDO = "novo", "nova_busca", "repetido"


async def comparar(conn: AsyncConnection, itens: dict[str, dict[str, Any]]) -> dict[str, str]:
    """``novo``: a base não tinha o processo. ``nova_busca``: tinha, mas não por esta pesquisa ou
    fonte. ``repetido``: nada a acrescentar, nem vale reenviar (o worker que varre todo dia)."""
    nomes = list(itens)
    na_base: set[str] = set()
    sabidas: dict[str, tuple[set[str], set[tuple[str, str]], bool | None]] = {}
    for i in range(0, len(nomes), 500):
        parte = nomes[i : i + 500]
        for coluna in (entidades.c.entidade, brutos.c.entidade):
            achadas = await conn.execute(select(coluna).where(coluna.in_(parte)).distinct())
            na_base.update(achadas.scalars())
        chaves = [f"{FONTE_DESCOBERTA}:{n}:descoberta" for n in parte]
        for linha in await conn.execute(
            select(limpos.c.entidade, limpos.c.dados)
            .where(limpos.c.chave.in_(chaves))
            .order_by(limpos.c.versao)  # a última versão fica por cima
        ):
            d = linha.dados
            sabidas[linha.entidade] = (
                {b["id"] for b in d.get("buscas", [])},
                {(o["fonte"].casefold(), o.get("pesquisa") or "") for o in d.get("origens", [])},
                d.get("segredo_justica"),
            )
    saida = {}
    for nome, item in itens.items():
        if nome not in na_base:
            saida[nome] = NOVO
            continue
        buscas, origens, segredo = sabidas.get(nome, (set(), set(), None))
        novas = {f"{b['por']}:{b['valor']}" for b in item.get("buscas", [])} - buscas
        fontes = {(o["fonte"].casefold(), o["pesquisa"] or "") for o in item.get("origens", [])}
        mudou = item.get("segredo_justica") not in (None, segredo)
        saida[nome] = NOVA_BUSCA if novas or fontes - origens or mudou else REPETIDO
    return saida
