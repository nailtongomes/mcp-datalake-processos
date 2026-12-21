"""O processo no formato do cliente (D-105): um JSON Schema dele, preenchido com a ficha.

O cliente manda o schema que o sistema dele já usa; nada de código. Cada propriedade acha sua
origem na ficha de um destes jeitos:

- pelo nome: ``numeroProcesso``, ``vara``, ``autores``, ``movimentacoes``... (``SINONIMOS``);
- por ``"x-origem"``: ``campos.classe``, ``listas.partes``, ``indicadores.citacao.data``. Dentro
  de um item de lista o caminho é do item (``nome``); ``$.campos.classe`` volta à raiz;
- ``"x-filtro": {"polo": "ativo"}`` escolhe os itens de uma lista.

``pattern`` e ``format`` do cliente não são executados (regex de terceiro no processo da API
seria um jeito de travá-lo): a saída segue os tipos, e o que faltou vira aviso.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .biblioteca import Biblioteca
from .db import inserir
from .schema import modelos

MAX_BYTES = 65_536
MAX_NOS = 400  # propriedades, já com os $ref abertos: um schema recursivo para aqui
MAX_NIVEIS = 10
MAX_AVISOS = 20
RAIZES = (
    "numero",
    "campos",
    "listas",
    "indicadores",
    "marcos",
    "financeiro",
    "anotacoes",
    "fontes",
)
TIPOS = ("object", "array", "string", "number", "integer", "boolean")

# Nome normalizado (sem acento, caixa nem separador) -> nome na ficha.
SINONIMOS = {
    alias: nome
    for nome, aliases in {
        "numero": "numero cnj numerocnj numeroprocesso numerodoprocesso processo",
        "classe": "classe classeprocessual classejudicial",
        "orgao_julgador": "orgaojulgador orgao vara juizo unidade",
        "magistrado": "magistrado juiz relator",
        "valor_causa": "valorcausa valordacausa valor",
        "data_distribuicao": "datadistribuicao distribuicao distribuidoem dataajuizamento "
        "ajuizamento",
        "comarca": "comarca foro",
        "grau": "grau instancia",
        "assuntos": "assuntos assunto",
        "tribunal": "tribunal",
        "status": "status situacao",
        "segredo_justica": "segredojustica segredodejustica sigilo sigiloso",
        "partes": "partes parte envolvidos",
        "movimentos": "movimentos movimentacoes movimentacao andamentos",
        "publicacoes": "publicacoes intimacoes comunicacoes",
        "documentos": "documentos docs",
        "arquivos": "arquivos anexos pdfs",
        "processos_relacionados": "processosrelacionados processosvinculados vinculados",
    }.items()
    for alias in aliases.split()
}
POLOS = {
    alias: polo
    for polo, aliases in {
        "ativo": "autor autores requerente requerentes exequente exequentes poloativo",
        "passivo": "reu reus requerido requeridos executado executados polopassivo",
    }.items()
    for alias in aliases.split()
}
# Dentro de um item, o mesmo nome pode ter mais de uma origem: vale a primeira que a lista tem.
NO_ITEM = {
    "data": ("data_hora", "data_disponibilizacao", "data_juntada", "data"),
    "datahora": ("data_hora", "data_disponibilizacao", "data_juntada"),
    "descricao": ("descricao", "texto", "nome"),
    "texto": ("texto", "descricao"),
    "titulo": ("nome", "tipo", "descricao"),
    "tipo": ("tipo", "papel", "tipo_comunicacao", "escopo"),
    "qualificacao": ("papel",),
    "cpfcnpj": ("documento",),
    "cpf": ("documento",),
    "cnpj": ("documento",),
    "url": ("local", "link"),
    "link": ("local", "link"),
    "href": ("local", "link"),
    "orgaojulgador": ("orgao",),
    "numeroprocesso": ("numero",),
    "cnj": ("numero",),
}


def _plano(nome: str) -> str:
    sem = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", sem.lower())


Props = dict[str, Any]  # campo do item -> campos do item dele (listas aninhadas)


@dataclass(frozen=True)
class No:
    tipo: str
    nulo: bool
    origem: tuple[str, ...] | None = None  # None: agrupa (object) ou não achou
    raiz: bool = False  # origem conta da raiz, mesmo dentro de um item
    filhos: tuple[tuple[str, No, bool], ...] = ()  # nome, nó, obrigatório
    item: No | None = None
    filtro: tuple[tuple[str, Any], ...] = ()
    padrao: Any = None
    valores: tuple[Any, ...] = ()  # enum
    so_data: bool = False


@dataclass
class _Montagem:
    esquema: dict[str, Any]
    vocabulario: dict[str, Props]
    nos: int = 0
    mapeados: dict[str, str] = field(default_factory=dict)
    sem_origem: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Modelo:
    raiz: No
    mapeados: dict[str, str]
    sem_origem: list[str]


def _props(schema: Any) -> Props:
    """Campos de um item de lista, com os das listas dentro dele (advogados de uma parte)."""
    campos = schema.get("properties", {}) if isinstance(schema, dict) else {}
    return {n: _props(s.get("items", {})) for n, s in campos.items() if isinstance(s, dict)}


def vocabulario(bib: Biblioteca) -> dict[str, Props]:
    """O que a ficha pode ter, dos schemas da biblioteca: campos e, por lista, os do item."""
    campos: Props = {}
    listas: Props = {}
    for s in bib.schemas.values():
        campos |= {c: {} for c in s.campos if c != "numero"}
        for nome, regra in s.listas.items():
            item = s.documento.get("properties", {}).get(regra.caminho, {}).get("items", {})
            listas.setdefault(nome, {}).update(_props(item))
    return {"campos": campos, "listas": listas}


# --- Do schema do cliente ao plano ------------------------------------------------------------


def _resolver(m: _Montagem, s: Any, onde: str) -> tuple[dict[str, Any], bool]:
    """Abre ``$ref`` local e o ``anyOf`` de "isto ou nulo"; diz se aceita nulo."""
    nulo = False
    for _ in range(MAX_NIVEIS):
        if not isinstance(s, dict):
            raise ValueError(f"{onde}: esperava um objeto de JSON Schema")
        if isinstance(ref := s.get("$ref"), str):
            if not ref.startswith("#/"):
                raise ValueError(f"{onde}: só $ref local (#/$defs/...)")
            alvo: Any = m.esquema
            for parte in ref[2:].split("/"):
                chave = parte.replace("~1", "/").replace("~0", "~")
                alvo = alvo.get(chave) if isinstance(alvo, dict) else None
            if alvo is None:
                raise ValueError(f"{onde}: $ref não encontrado: {ref[:80]}")
            s = {**alvo, **{k: v for k, v in s.items() if k != "$ref"}}
            continue
        opcoes = s.get("anyOf") or s.get("oneOf")
        if isinstance(opcoes, list):
            reais = [o for o in opcoes if not (isinstance(o, dict) and o.get("type") == "null")]
            if len(reais) != 1:
                raise ValueError(f"{onde}: anyOf/oneOf só para aceitar nulo")
            nulo = nulo or len(reais) < len(opcoes)
            s = {**reais[0], **{k: v for k, v in s.items() if k not in ("anyOf", "oneOf")}}
            continue
        return s, nulo
    raise ValueError(f"{onde}: $ref em círculo")


def _tipo(s: dict[str, Any], onde: str) -> tuple[str, bool]:
    bruto = s.get("type")
    tipos = [t for t in (bruto if isinstance(bruto, list) else [bruto]) if t is not None]
    nulo = "null" in tipos
    tipos = [t for t in tipos if t != "null"]
    if not tipos:
        return ("object" if "properties" in s else "array" if "items" in s else "string"), nulo
    if len(tipos) > 1 or tipos[0] not in TIPOS:
        raise ValueError(f"{onde}: use um tipo só entre {', '.join(TIPOS)} (e null)")
    return str(tipos[0]), nulo


def _explicita(
    texto: Any, vocab: dict[str, Props], item: Props | None, onde: str
) -> tuple[tuple[str, ...], bool]:
    """Caminho do ``x-origem`` e se ele conta da raiz da ficha."""
    if not isinstance(texto, str) or not re.fullmatch(r"[\w$-]+(\.[\w-]+){0,5}", texto):
        raise ValueError(f"{onde}: x-origem é um caminho com pontos, como campos.classe")
    partes = tuple(texto.split("."))
    if partes[0] == "$":
        partes = partes[1:]
    elif item is not None:
        return partes, False
    for grupo in ("campos", "listas"):
        if partes and partes[0] in vocab[grupo]:
            return (grupo, *partes), True
    if partes and partes[0] in RAIZES:
        return partes, True
    raise ValueError(f"{onde}: x-origem começa por {', '.join(RAIZES)} ou um campo da ficha")


def _pelo_nome(
    nome: str, tipo: str, vocab: dict[str, Props], item: Props | None
) -> tuple[tuple[str, ...] | None, tuple[tuple[str, Any], ...]]:
    chave = _plano(nome)
    if item is not None:
        exato = [c for c in item if _plano(c) == chave]
        opcoes = [*exato, *(c for c in NO_ITEM.get(chave, ()) if c in item)]
        return ((opcoes[0],) if opcoes else None), ()
    if chave in POLOS:
        return ("listas", "partes"), (("polo", POLOS[chave]),)
    certo = SINONIMOS.get(chave)
    if certo == "numero" and tipo != "object":
        return ("numero",), ()
    # Um objeto só se liga sozinho a uma lista ("autor": {nome}); "orgao": {...} agrupa campos.
    for grupo in ("listas",) if tipo == "object" else ("campos", "listas"):
        for opcao in vocab[grupo]:
            if opcao == certo or _plano(opcao) == chave:
                return (grupo, opcao), ()
    return None, ()


def _descer(origem: tuple[str, ...], raiz: bool, vocab: Props, item: Props | None) -> Props:
    """Os campos que existem no lugar apontado pela origem (vazio: a biblioteca não diz)."""
    onde: Any = vocab if raiz else item
    for parte in origem:
        onde = onde.get(parte, {}) if isinstance(onde, dict) else {}
    return onde if isinstance(onde, dict) else {}


def _montar(
    m: _Montagem, s: Any, nome: str, onde: str, item: Props | None, nivel: int, lista: bool
) -> No:
    """Um nó do plano. ``item``: campos do item em que se está (None: a ficha inteira);
    ``lista``: já dentro de uma lista."""
    m.nos += 1
    if m.nos > MAX_NOS or nivel > MAX_NIVEIS:
        raise ValueError(f"schema grande demais: até {MAX_NOS} propriedades e {MAX_NIVEIS} níveis")
    local = onde or "(raiz)"
    s, nulo = _resolver(m, s, local)
    tipo, tambem_nulo = _tipo(s, local)
    padrao = s.get("const", s.get("default"))
    origem: tuple[str, ...] | None = None
    raiz = item is None
    filtro: tuple[tuple[str, Any], ...] = ()
    if "x-origem" in s:
        origem, raiz = _explicita(s["x-origem"], m.vocabulario, item, local)
    elif nome and "const" not in s:
        origem, filtro = _pelo_nome(nome, tipo, m.vocabulario, item)
    if "x-filtro" in s:
        regra = s["x-filtro"]
        if not isinstance(regra, dict) or any(isinstance(v, (dict, list)) for v in regra.values()):
            raise ValueError(f"{local}: x-filtro é {{campo do item: valor}}")
        filtro = tuple(regra.items())
    if lista and raiz and origem and tipo in ("array", "object"):
        # Lista da raiz repetida em cada item de outra lista multiplicaria a saída.
        raise ValueError(f"{local}: dentro de uma lista, só listas do próprio item")
    if origem:
        marca = f" ({', '.join(f'{k}={v}' for k, v in filtro)})" if filtro else ""
        m.mapeados[local] = ".".join(origem) + marca
        item = _descer(origem, raiz, m.vocabulario, item)
    elif nome and tipo != "object" and padrao is None:
        m.sem_origem.append(local)
    filho = None
    filhos: list[tuple[str, No, bool]] = []
    if tipo == "array":
        itens = s.get("items", {"type": "string"})
        filho = _montar(m, itens, "", f"{local}[]", item or {}, nivel + 1, True)
    elif tipo == "object":
        props = s.get("properties", {})
        obrigatorios = s.get("required", [])
        if not isinstance(props, dict) or not isinstance(obrigatorios, list):
            raise ValueError(f"{local}: properties é um objeto e required, uma lista")
        for n, filho_s in props.items():
            abaixo = f"{onde}.{n}" if onde else n
            no = _montar(m, filho_s, n, abaixo, item, nivel + 1, lista)
            filhos.append((n, no, n in obrigatorios))
    enum = s.get("enum")
    return No(
        tipo=tipo,
        nulo=nulo or tambem_nulo,
        origem=origem,
        raiz=raiz,
        filhos=tuple(filhos),
        item=filho,
        filtro=filtro,
        padrao=padrao,
        valores=tuple(enum) if isinstance(enum, list) else (),
        so_data=s.get("format") == "date",
    )


def preparar(esquema: dict[str, Any], bib: Biblioteca) -> Modelo:
    """Confere o schema e diz de onde sai cada propriedade. ``ValueError`` se não serve."""
    if len(json.dumps(esquema, ensure_ascii=False).encode()) > MAX_BYTES:
        raise ValueError("schema acima de 64 KiB")
    m = _Montagem(esquema, vocabulario(bib))
    raiz = _montar(m, esquema, "", "", None, 0, False)
    if raiz.tipo != "object" or not raiz.filhos:
        raise ValueError('a raiz do schema precisa ser "type": "object" com "properties"')
    return Modelo(raiz, m.mapeados, m.sem_origem)


# --- Da ficha ao formato do cliente ----------------------------------------------------------

_NADA: Any = object()


def _pegar(onde: Any, caminho: tuple[str, ...]) -> Any:
    for parte in caminho:
        if isinstance(onde, list):
            onde = onde[0] if onde else None
        onde = onde.get(parte) if isinstance(onde, dict) else None
    return onde


def _texto(valor: Any) -> str | None:
    if isinstance(valor, list):
        return "; ".join(t for v in valor if (t := _texto(v))) or None
    if isinstance(valor, dict):
        principal = next((c for c in ("valor", "nome", "descricao", "texto") if valor.get(c)), None)
        return _texto(valor[principal]) if principal else None
    if isinstance(valor, bool):
        return "true" if valor else "false"
    return None if valor is None else str(valor)


def _simples(no: No, valor: Any) -> Any:
    """O valor da ficha no tipo pedido; ``None`` quando não dá."""
    if isinstance(valor, dict) and "valor" in valor:
        valor = valor["valor"]
    if no.tipo == "string":
        texto = _texto(valor)
        return texto[:10] if texto and no.so_data else texto
    if isinstance(valor, list):
        valor = valor[0] if valor else None
    if no.tipo == "boolean":
        return valor if isinstance(valor, bool) else None
    if isinstance(valor, bool) or not isinstance(valor, (int, float, str)):
        return None
    try:
        numero = float(valor)
    except ValueError:
        return None
    if numero not in (float("inf"), float("-inf")) and numero == numero:
        if no.tipo == "number":
            return numero
        return int(numero) if numero == int(numero) else None
    return None


def _valor(no: No, aqui: Any, ficha: dict[str, Any], onde: str, avisos: list[str]) -> Any:
    """Valor de um nó, ou ``_NADA`` quando a ficha não tem o dado."""
    base = ficha if no.raiz else aqui
    achado = _pegar(base, no.origem) if no.origem else aqui
    if no.filtro and isinstance(achado, list):
        achado = [
            i for i in achado if isinstance(i, dict) and all(i.get(k) == v for k, v in no.filtro)
        ]
    if no.tipo == "array":
        if no.origem is None or achado is None:
            return _NADA
        assert no.item is not None
        lista = achado if isinstance(achado, list) else [achado]
        itens = (_valor(no.item, i, ficha, f"{onde}[]", avisos) for i in lista)
        return [i for i in itens if i is not _NADA]
    if no.tipo == "object":
        if isinstance(achado, list):
            achado = achado[0] if achado else None
        if no.origem and not isinstance(achado, dict):
            return _NADA
        saida = {}
        for nome, filho, obrigatorio in no.filhos:
            abaixo = f"{onde}.{nome}" if onde else nome
            v = _valor(filho, achado, ficha, abaixo, avisos)
            if v is _NADA and filho.padrao is not None:
                v = filho.padrao
            if v is _NADA:
                if filho.tipo == "array" and not filho.nulo:
                    v = []
                elif filho.nulo or obrigatorio:
                    v = None
                else:
                    continue
                if obrigatorio and not filho.nulo and v is None:
                    avisos.append(f"{abaixo}: obrigatório, sem dado na ficha")
            saida[nome] = v
        return saida
    if no.origem is None and not onde.endswith("[]"):
        return _NADA
    v = _simples(no, achado)
    if v is not None and no.valores and v not in no.valores:
        avisos.append(f"{onde}: valor fora do enum")
        return _NADA
    return _NADA if v is None else v


def aplicar(
    modelo: Modelo, entidade: str, consolidado: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """A ficha no formato do cliente e o que faltou (cada aviso uma vez)."""
    ficha = {
        **{k: consolidado.get(k) for k in RAIZES if k not in ("numero", "campos")},
        "numero": entidade,
        "campos": {k: v.get("valor") for k, v in (consolidado.get("campos") or {}).items()},
    }
    avisos: list[str] = []
    dados: dict[str, Any] = _valor(modelo.raiz, ficha, ficha, "", avisos)
    return dados, list(dict.fromkeys(avisos))[:MAX_AVISOS]


# --- Guarda: um por cliente ------------------------------------------------------------------


async def ler(conn: AsyncConnection, cliente: str) -> dict[str, Any] | None:
    q = select(modelos.c.esquema, modelos.c.atualizado_em).where(modelos.c.cliente == cliente)
    linha = (await conn.execute(q)).first()
    return None if linha is None else dict(linha._mapping)


async def gravar(conn: AsyncConnection, cliente: str, esquema: dict[str, Any], autor: str) -> None:
    valores = {"esquema": esquema, "autor": autor, "atualizado_em": time.time()}
    await conn.execute(
        inserir(conn, modelos)
        .values(cliente=cliente, **valores)
        .on_conflict_do_update(index_elements=["cliente"], set_=valores)
    )


async def remover(conn: AsyncConnection, cliente: str) -> bool:
    res = await conn.execute(delete(modelos).where(modelos.c.cliente == cliente))
    return bool(res.rowcount)
