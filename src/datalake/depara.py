"""O formato do cliente por exemplo ou por tabela "de para" (D-165).

O cliente não precisa escrever JSON Schema. Ele manda um processo preenchido como o sistema dele
usa, e :func:`inferir` descobre a tradução comparando com a ficha do mesmo processo: pelo valor e
pelo nome. Ou manda a tabela pronta. Nos dois casos :func:`compilar` transforma o de para no JSON
Schema com ``x-*`` que ``modelos`` já sabe aplicar: um formato só, guardado num lugar só.

Tudo aqui é dado. Nada que o cliente manda é executado.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .biblioteca import Biblioteca
from .chaves import CNJ_FORMATADO, normalizar_entidade
from .modelos import (
    MAX_BYTES,
    MAX_NIVEIS,
    MAX_NOS,
    POLOS,
    Ajuste,
    Props,
    _plano,
    ajustar,
    colher,
    marcas,
    origem_pelo_nome,
    vocabulario,
)

MAX_VALORES = 200  # de uma origem com muitas pessoas
MAX_ITENS = 20  # itens de uma lista do exemplo que entram na comparação
JUNTAR = "; "
_CAMINHO = re.compile(r"([\w$-]+)(?:\[([\w-]+)=([^\]]{1,80})\])?((?:\.[\w-]+){0,5})")
_SEPARADORES = ("; ", ";", ", ", ",", " / ", "/", " | ", "|", "\n", " e ")

Troca = dict[Annotated[str, Field(max_length=200)], str | int | float | bool | None]


class Regra(BaseModel):
    """De onde sai um campo do cliente. Só o ``de`` basta na maioria dos casos."""

    model_config = ConfigDict(extra="forbid")
    de: str | None = Field(
        default=None,
        max_length=200,
        description="numero, classe, orgao_julgador, partes[polo=passivo].nome, "
        "ultimo_andamento.data, indicadores.citacao.data",
    )
    ajuste: Ajuste | list[Ajuste] | None = Field(default=None, description="aplicado ao valor")
    troca: Troca | None = Field(default=None, description='{"ativo": "A", "*": "outro"}')
    juntar: str | Literal[False] | None = Field(
        default=None, description='vários valores num texto ("; "); false: só o primeiro'
    )
    fixo: str | int | float | bool | None = Field(default=None, description="valor constante")
    tipo: Literal["texto", "numero", "inteiro", "booleano"] | None = None
    lista: bool = Field(default=False, description="uma lista de valores em vez de um texto só")
    itens: dict[str, str | Regra | None] | None = Field(
        default=None, description="os campos de cada item de uma lista"
    )
    dentro: dict[str, str | Regra | None] | None = Field(
        default=None, description="um objeto que agrupa outros campos"
    )


DePara = dict[str, str | Regra | None]
_TIPOS = {"texto": "string", "numero": "number", "inteiro": "integer", "booleano": "boolean"}


# --- Do de para ao JSON Schema ----------------------------------------------------------------


def _caminho(texto: str, onde: str) -> tuple[str, dict[str, str], str]:
    m = _CAMINHO.fullmatch(texto.strip())
    if m is None:
        raise ValueError(
            f"{onde}: não entendi {texto[:80]!r}. Exemplos: numero, classe, "
            "partes[polo=passivo].nome, ultimo_andamento.data"
        )
    base, campo, valor, resto = m.groups()
    return base, ({campo: valor} if campo else {}), resto[1:]


def _no(regra: str | Regra | None, onde: str) -> dict[str, Any]:
    if regra is None:
        return {"type": ["string", "null"], "x-sem-origem": True}
    if isinstance(regra, str):
        regra = Regra(de=regra)
    usos = [n for n in ("de", "fixo", "dentro") if getattr(regra, n) is not None]
    if len(usos) != 1:
        raise ValueError(f"{onde}: informe um entre de, fixo e dentro")
    if regra.dentro is not None:
        return {"type": "object", "properties": _nos(regra.dentro, onde)}
    if regra.fixo is not None:
        return {"const": regra.fixo}
    assert regra.de is not None
    base, filtro, campo = _caminho(regra.de, onde)
    s: dict[str, Any] = {"x-filtro": filtro} if filtro else {}
    if regra.itens is not None or regra.lista:
        s["type"] = "array"
        if regra.itens is not None:
            s["x-origem"] = ".".join(p for p in (base, campo) if p)
            s["items"] = {"type": "object", "properties": _nos(regra.itens, onde)}
            return s
        s |= {"x-origem": base, "items": _folha(regra)}
        if campo:
            s["items"]["x-origem"] = campo
        return s
    s |= _folha(regra)
    # Com filtro, ou numa lista, o que vem depois do ponto é lido em cada item.
    if filtro or (campo and base in LISTAS_DE_ITENS):
        s["x-origem"] = base
        if campo:
            s["x-campo"] = campo
    else:
        s["x-origem"] = ".".join(p for p in (base, campo) if p)
    if regra.juntar is not False:
        s["x-juntar"] = JUNTAR if regra.juntar is None else regra.juntar
    return s


LISTAS_DE_ITENS = {
    "partes",
    "movimentos",
    "publicacoes",
    "documentos",
    "arquivos",
    "processos_relacionados",
    "advogados",
}


def _folha(regra: Regra) -> dict[str, Any]:
    s: dict[str, Any] = {}
    if regra.tipo:
        s["type"] = [_TIPOS[regra.tipo], "null"]
    else:
        s |= {"type": ["string", "null"], "x-livre": True}
    if regra.ajuste:
        s["x-ajuste"] = regra.ajuste if isinstance(regra.ajuste, list) else [regra.ajuste]
    if regra.troca:
        s["x-troca"] = regra.troca
    return s


def _nos(regras: DePara, onde: str = "") -> dict[str, Any]:
    if not regras:
        raise ValueError(f"{onde or 'de_para'}: nenhum campo")
    return {n: _no(r, f"{onde}.{n}" if onde else n) for n, r in regras.items()}


_LER: TypeAdapter[DePara] = TypeAdapter(DePara)


def compilar(regras: dict[str, Any]) -> dict[str, Any]:
    """O JSON Schema que ``modelos.preparar`` entende, com o de para junto, para ler depois."""
    nos = _nos(_LER.validate_python(regras))
    return {"type": "object", "properties": nos, "x-de-para": regras}


# --- Do exemplo ao de para --------------------------------------------------------------------


@dataclass
class Proposta:
    de_para: dict[str, Any] = field(default_factory=dict)
    confira: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _Origem:
    """Um lugar da ficha, com os valores que ela tem lá."""

    de: str
    valores: tuple[Any, ...]
    base: tuple[str, ...]  # para comparar com o achado pelo nome
    marcas: tuple[frozenset[str], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "marcas", tuple(marcas(v) for v in self.valores[:MAX_VALORES]))


def ler_exemplo(bruto: Any) -> dict[str, Any]:
    """Um objeto JSON, ou o cabeçalho e uma linha de planilha (colada, CSV)."""
    if isinstance(bruto, list) and bruto:
        bruto = bruto[0]
    if isinstance(bruto, str):
        texto = bruto.strip().lstrip("\ufeff")
        if texto[:1] in "{[":
            try:
                return ler_exemplo(json.loads(texto))
            except (ValueError, RecursionError) as exc:
                raise ValueError("o exemplo parece JSON, mas não é válido") from exc
        primeira = texto.partition("\n")[0]
        sep = max("\t;,|", key=primeira.count)
        linhas = [x for x in csv.reader(io.StringIO(texto), delimiter=sep) if any(x)][:2]
        if not linhas or len(linhas[0]) < 2:
            raise ValueError("mande um objeto JSON, ou o cabeçalho e uma linha da planilha")
        valores = linhas[1] if len(linhas) > 1 else []
        bruto = {
            c.strip(): (valores[i].strip() if i < len(valores) else "")
            for i, c in enumerate(linhas[0])
            if c.strip()
        }
    if not isinstance(bruto, dict) or not bruto:
        raise ValueError("o exemplo é um processo preenchido: um objeto JSON com os seus campos")
    if len(json.dumps(bruto, ensure_ascii=False).encode()) > MAX_BYTES:
        raise ValueError("exemplo acima de 64 KiB: mande menos itens nas listas")
    if _campos(bruto) > MAX_NOS:
        raise ValueError(f"exemplo grande demais: até {MAX_NOS} campos e {MAX_NIVEIS} níveis")
    return bruto


def _campos(no: Any, nivel: int = 1) -> int:
    """Quantos campos o exemplo tem. Lista conta o maior item: os outros são repetição."""
    if nivel > MAX_NIVEIS:
        return MAX_NOS + 1
    if isinstance(no, dict):
        return sum(1 + _campos(v, nivel + 1) for v in no.values())
    if isinstance(no, list):
        return max((_campos(v, nivel + 1) for v in no), default=0)
    return 0


def numero_no_exemplo(exemplo: dict[str, Any]) -> str | None:
    """O CNJ que o exemplo traz, com ou sem pontuação, no topo ou num grupo."""
    for v in exemplo.values():
        if isinstance(v, dict) and (achado := numero_no_exemplo(v)):
            return achado
        if isinstance(v, (str, int)) and not isinstance(v, bool):
            nome = normalizar_entidade(str(v).strip()[:200])
            if CNJ_FORMATADO.match(nome):
                return nome
    return None


def _texto_util(v: Any) -> bool:
    """Valor que, sozinho, identifica a origem: ``A``, ``1`` e ``true`` casariam com tudo."""
    if isinstance(v, bool) or v is None:
        return False
    return len(re.sub(r"\W", "", str(v))) >= 4


AJUSTES_TENTADOS: tuple[tuple[Ajuste, ...], ...] = (
    (),
    ("digitos",),
    ("data",),
    ("data_br",),
    ("data_hora_br",),
    ("moeda_br",),
    ("maiusculas",),
    ("minusculas",),
    ("sem_acento",),
    ("maiusculas", "sem_acento"),
)


def _ajuste_que_iguala(nosso: Any, seu: Any) -> tuple[Ajuste, ...] | None:
    for tentativa in AJUSTES_TENTADOS:
        saida = ajustar(nosso, tentativa)
        if saida == seu and isinstance(saida, bool) == isinstance(seu, bool):
            return tentativa
    return None


def _forca(
    nossos: Iterable[Any], seu: Any, prontas: Iterable[frozenset[str]] | None = None
) -> tuple[int, dict[str, Any]]:
    """Quanto o valor do cliente bate com o nosso (0 a 3) e os ajustes que faltam."""
    valores = [v for v in nossos if v not in (None, "", [])][:MAX_VALORES]
    if not valores or seu in (None, ""):
        return 0, {}
    dele = marcas(seu)
    # Ajuste nenhum muda o dado: sem marca em comum, não adianta tentar.
    comum = any(dele & m for m in (prontas or (marcas(v) for v in valores)))
    if len(valores) == 1:
        if comum:
            a = _ajuste_que_iguala(valores[0], seu)
            return (3, _so_se(ajuste=a)) if a is not None else (2, {})
        a_, b_ = str(valores[0]).casefold(), str(seu).casefold()
        return (1, {}) if min(len(a_), len(b_)) >= 8 and (a_ in b_ or b_ in a_) else (0, {})
    if isinstance(seu, str) and len(seu) > len(str(valores[0])):
        partidos = {_plano(p) for p in re.split(r"[;,/|\n]| e ", seu)} - {""}
        if partidos & {_plano(str(v)) for v in valores}:
            for a in AJUSTES_TENTADOS:
                textos = [str(ajustar(v, a)) for v in valores]
                for sep in _SEPARADORES:
                    if sep.join(textos) == seu:
                        return 3, _so_se(ajuste=a, juntar=None if sep == JUNTAR else sep)
            if partidos == {_plano(str(v)) for v in valores}:
                return 2, {}
    if comum and (a2 := _ajuste_que_iguala(valores[0], seu)) is not None:
        return 2, {**_so_se(ajuste=a2), "juntar": False}
    return 0, {}


def _so_se(**campos: Any) -> dict[str, Any]:
    pronto = {k: v for k, v in campos.items() if v not in (None, (), [])}
    if a := pronto.get("ajuste"):
        pronto["ajuste"] = a[0] if len(a) == 1 else list(a)
    return pronto


def _origens(ficha: dict[str, Any], vocab: dict[str, Props]) -> list[_Origem]:
    """Tudo o que a ficha tem e que cabe num campo simples."""
    achadas = [_Origem("numero", (ficha["numero"],), ("numero",))]
    for nome, valor in ficha["campos"].items():
        lista = valor if isinstance(valor, list) else [valor]
        if not any(isinstance(v, dict) for v in lista):
            achadas.append(_Origem(nome, tuple(lista), ("campos", nome)))
    for raiz in ("ultimo_andamento", "ultima_publicacao"):
        for campo, valor in (ficha.get(raiz) or {}).items():
            achadas.append(_Origem(f"{raiz}.{campo}", (valor,), (raiz, campo)))
    for nome, ind in (ficha.get("indicadores") or {}).items():
        for campo in ("valor", "data"):
            if isinstance(ind, dict) and campo in ind:
                de = f"indicadores.{nome}.{campo}"
                achadas.append(_Origem(de, (ind[campo],), tuple(de.split("."))))
    partes = [p for p in (ficha.get("listas") or {}).get("partes") or [] if isinstance(p, dict)]
    polos = sorted({p["polo"] for p in partes if isinstance(p.get("polo"), str)})
    for campo, abaixo in vocab["listas"].get("partes", {}).items():
        if campo in ("polo", "fontes"):
            continue
        for caminho in [f"{campo}.{c}" for c in abaixo] or [campo]:
            for polo in (*polos, None):
                dele = [p for p in partes if polo is None or p.get("polo") == polo]
                filtro = f"[polo={polo}]" if polo else ""
                achadas.append(
                    _Origem(
                        f"partes{filtro}.{caminho}",
                        tuple(colher(dele, tuple(caminho.split(".")))),
                        ("listas", "partes", polo or "", caminho),
                    )
                )
    return achadas


def _por_nome(nome: str, vocab: dict[str, Props], grupo: str) -> tuple[str, tuple[str, ...]] | None:
    """O que o nome sozinho sugere, na escrita do de para."""
    if grupo in POLOS and (item := vocab["listas"].get("partes")):
        # {"reu": {"nome": ...}}: o grupo diz o polo, e o campo é o da parte.
        achado = origem_pelo_nome(nome, "string", vocab, item)[0]
        if achado:
            polo = POLOS[grupo]
            de = f"partes[polo={polo}].{achado[0]}"
            return de, ("listas", "partes", polo, achado[0])
    origem, filtro = origem_pelo_nome(nome, "string", vocab, None)
    if origem is None:
        return None
    if origem == ("listas", "partes") and filtro:
        polo = str(filtro[0][1])
        return f"partes[polo={polo}].nome", ("listas", "partes", polo, "nome")
    if origem[0] == "listas":
        return None  # uma lista inteira não cabe num campo simples
    return ".".join(origem[1:] if origem[0] == "campos" else origem), origem


class _Leitor:
    def __init__(self, ficha: dict[str, Any] | None, bib: Biblioteca) -> None:
        self.vocab = vocabulario(bib)
        self.ficha = ficha
        self.origens = _origens(ficha, self.vocab) if ficha else []
        self.p = Proposta()

    def duvida(self, campo: str, motivo: str, **extra: Any) -> None:
        self.p.confira.append({"campo": campo, "motivo": motivo, **extra})

    def objeto(self, exemplo: dict[str, Any], onde: str, grupo: str = "") -> dict[str, Any]:
        saida: dict[str, Any] = {}
        for nome, valor in exemplo.items():
            nome = str(nome)
            local = f"{onde}.{nome}" if onde else nome
            if isinstance(valor, dict) and valor:
                saida[nome] = {"dentro": self.objeto(valor, local, _plano(nome))}
            elif isinstance(valor, list):
                saida[nome] = self.lista(nome, valor, local)
            else:
                saida[nome] = self.simples(nome, valor, local, grupo)
        return saida

    def simples(self, nome: str, seu: Any, onde: str, grupo: str) -> Any:
        pelo_nome = _por_nome(nome, self.vocab, grupo)
        base = pelo_nome[1] if pelo_nome else None
        notas: list[tuple[int, int, _Origem, dict[str, Any]]] = []
        for i, o in enumerate(self.origens):
            forca, extra = _forca(o.valores, seu, o.marcas)
            if forca and (o.base == base or _texto_util(seu)):
                notas.append((forca * 2 + (3 if o.base == base else 0), -i, o, extra))
        if not notas:
            if pelo_nome is None:
                return None
            nossos = next((o.valores for o in self.origens if o.base == base), ())
            return self.so_pelo_nome(pelo_nome[0], nossos, seu, onde)
        notas.sort(key=lambda n: (n[0], n[1]), reverse=True)
        nota, _, melhor, extra = notas[0]
        outras = [o.de for n, _, o, _ in notas[1:] if n == nota][:4]
        if melhor.base != base:
            if outras:
                self.duvida(onde, "mais de um campo tem este valor", usei=melhor.de, outras=outras)
            elif "polo=" in melhor.de:
                self.duvida(
                    onde,
                    "neste processo o valor é deste polo; em outro processo pode ser do outro",
                    usei=melhor.de,
                )
        if nota % 3 != 0 and nota < 6:  # nem o nome nem o valor inteiro confirmam
            self.duvida(onde, "o valor é parecido, não igual", usei=melhor.de, seu=seu)
        return {"de": melhor.de, **extra} if extra else melhor.de

    def so_pelo_nome(self, de: str, nossos: tuple[Any, ...], seu: Any, onde: str) -> Any:
        nosso = next((v for v in nossos if v not in (None, "")), None)
        if nosso is None or seu in (None, ""):
            if self.ficha is not None and seu not in (None, ""):
                self.duvida(onde, "achei pelo nome, mas a ficha não tem o valor", usei=de, seu=seu)
            return de
        curto = isinstance(seu, bool) or len(str(seu)) <= 12
        if curto and isinstance(nosso, (str, bool)) and len(str(nosso)) <= 40:
            troca = {_chave(nosso): seu}
            self.duvida(onde, "só vi este valor: complete a troca", usei=de, troca=troca)
            return {"de": de, "troca": troca}
        self.duvida(onde, "achei pelo nome, mas o valor é outro", usei=de, seu=seu, nosso=nosso)
        return de

    # --- listas ---

    def lista(self, nome: str, valores: list[Any], onde: str) -> Any:
        origem, filtro = origem_pelo_nome(nome, "array", self.vocab, None)
        listas = (self.ficha or {}).get("listas") or {}
        certa = origem[1] if origem and origem[0] == "listas" else None
        if origem and origem[0] == "campos" and not any(isinstance(v, dict) for v in valores):
            return {"de": origem[1], "lista": True}
        exemplos = [v for v in valores if v not in (None, "", {})][:MAX_ITENS]
        candidatas = [certa] if certa else [n for n, v in listas.items() if v]
        melhor: tuple[int, str, list[tuple[Any, dict[str, Any]]]] = (0, certa or "", [])
        for alvo in candidatas:
            pares = _parear(exemplos, listas.get(alvo) or [])
            if len(pares) > melhor[0]:
                melhor = (len(pares), alvo, pares)
        _, alvo, pares = melhor
        if not alvo:
            return None
        de, polo = alvo, str(filtro[0][1]) if filtro else None
        if polo is None and alvo == "partes" and pares:
            polo = _um_polo_so(exemplos, pares, listas[alvo])
            if polo:
                self.duvida(onde, f"o exemplo só traz o polo {polo}: filtrei por ele")
        if polo:
            de = f"{alvo}[polo={polo}]"
        item = self.vocab["listas"].get(alvo, {})
        if not any(isinstance(v, dict) for v in exemplos):
            if not exemplos:
                self.duvida(onde, "lista vazia no exemplo: mande uma com um item", usei=de)
            campo = self.campo_do_item("nome", [(v, i) for v, i in pares], item, onde) or "nome"
            extra = campo if isinstance(campo, dict) else {"de": campo}
            return {**extra, "de": f"{de}.{extra['de']}", "lista": True}
        campos: dict[str, Any] = {}
        nomes = dict.fromkeys(str(k) for v in exemplos if isinstance(v, dict) for k in v)
        for k in nomes:
            vistos = [(v.get(k), i) for v, i in pares if isinstance(v, dict)]
            campos[k] = self.campo_do_item(k, vistos, item, f"{onde}[].{k}")
        return {"de": de, "itens": campos}

    def campo_do_item(
        self, nome: str, vistos: list[tuple[Any, dict[str, Any]]], item: Props, onde: str
    ) -> Any:
        """O campo do item que repete, em todos os pares, o valor do cliente."""
        achado = origem_pelo_nome(nome, "string", self.vocab, item)[0]
        pelo_nome = achado[0] if achado else None
        caminhos = [f"{c}.{d}" for c, ab in item.items() for d in ab] + [
            c for c, ab in item.items() if not ab
        ]
        cheios = [(v, i) for v, i in vistos if v not in (None, "", [])]
        notas = []
        for ordem, caminho in enumerate(caminhos):
            juntos = [_forca(colher(i, tuple(caminho.split("."))), v) for v, i in cheios]
            if not juntos or not all(f for f, _ in juntos):
                continue
            if caminho != pelo_nome and not any(_texto_util(v) for v, _ in cheios):
                continue
            ajustes = {json.dumps(e, sort_keys=True, default=list) for f, e in juntos if f == 3}
            extra = juntos[0][1] if len(ajustes) == 1 and juntos[0][0] == 3 else {}
            nota = min(f for f, _ in juntos) * 2 + (3 if caminho == pelo_nome else 0)
            notas.append((nota, -ordem, caminho, extra))
        if notas:
            _, _, caminho, extra = max(notas, key=lambda n: (n[0], n[1]))
            return {"de": caminho, **extra} if extra else caminho
        if pelo_nome is None:
            return None
        troca: dict[str, Any] = {}
        for seu, i in cheios:
            nosso = next(iter(colher(i, (pelo_nome,))), None)
            if not isinstance(nosso, (str, bool)) or len(str(nosso)) > 40:
                return pelo_nome
            if troca.setdefault(_chave(nosso), seu) != seu:
                return pelo_nome  # o mesmo valor nosso virou dois do cliente: não é troca
        if not troca:
            return pelo_nome
        self.duvida(onde, "confira a troca e complete o que faltar", usei=pelo_nome, troca=troca)
        return {"de": pelo_nome, "troca": troca}


def _chave(valor: Any) -> str:
    return ("true" if valor else "false") if isinstance(valor, bool) else str(valor)


def _valores_do_item(item: dict[str, Any]) -> Iterator[Any]:
    for v in item.values():
        if isinstance(v, list):
            for x in v:
                if isinstance(x, dict):
                    yield from _valores_do_item(x)
        elif v is not None and not isinstance(v, dict):
            yield v


def _parear(exemplos: list[Any], nossos: list[Any]) -> list[tuple[Any, dict[str, Any]]]:
    """Cada item do cliente com o item da ficha que repete mais valores dele."""
    indice: dict[str, set[int]] = {}
    for n, i in enumerate(nossos):
        for v in _valores_do_item(i) if isinstance(i, dict) else ():
            for marca in marcas(v):
                indice.setdefault(marca, set()).add(n)
    pares = []
    for e in exemplos:
        votos: Counter[int] = Counter()
        for v in e.values() if isinstance(e, dict) else [e]:
            if _texto_util(v):
                votos.update(set().union(*(indice.get(m, ()) for m in marcas(v))))
        if votos:
            maior = max(votos.values())
            pares.append((e, nossos[min(n for n, k in votos.items() if k == maior)]))
    return pares


def _um_polo_so(exemplos: list[Any], pares: list[tuple[Any, Any]], nossos: list[Any]) -> str | None:
    polos = {i.get("polo") for _, i in pares}
    todos = [i.get("polo") for i in nossos if isinstance(i, dict)]
    if len(polos) != 1 or len(pares) != len(exemplos):
        return None
    polo = polos.pop()
    return polo if isinstance(polo, str) and todos.count(polo) < len(todos) else None


def corrigir(p: Proposta, certas: dict[str, Any]) -> None:
    """Troca o que o cliente decidiu. O nome é o mesmo de ``confira``: ``DS_VARA``,
    ``processo.numero`` ou ``partes[].TP_POLO``."""
    for campo, regra in certas.items():
        onde: Any = p.de_para
        passos = [campo] if campo in onde else campo.split(".")
        for passo in passos[:-1]:
            no = onde.get(passo.removesuffix("[]"))
            onde = no.get("itens" if passo.endswith("[]") else "dentro") if _grupo(no) else None
            if not isinstance(onde, dict):
                raise ValueError(f"de_para: {campo[:120]} não existe no exemplo")
        onde[passos[-1]] = regra
        dele = (campo + ".", campo + "[]")
        p.confira = [
            c for c in p.confira if c["campo"] != campo and not c["campo"].startswith(dele)
        ]


def _grupo(no: Any) -> bool:
    return isinstance(no, dict) and ("itens" in no or "dentro" in no)


def inferir(
    exemplo: dict[str, Any],
    ficha: dict[str, Any] | None,
    bib: Biblioteca,
    certas: dict[str, Any] | None = None,
) -> Proposta:
    """O de para que leva a ``ficha`` ao ``exemplo``. ``certas``: o que o cliente já decidiu."""
    leitor = _Leitor(ficha, bib)
    leitor.p.de_para = leitor.objeto(exemplo, "")
    corrigir(leitor.p, certas or {})
    return leitor.p


def diferencas(exemplo: Any, saida: Any, onde: str = "") -> list[dict[str, Any]]:
    """O que saiu diferente do que o cliente mostrou no exemplo (listas: só o tamanho)."""
    if isinstance(exemplo, dict) and isinstance(saida, dict):
        return [
            d
            for k, v in exemplo.items()
            for d in diferencas(v, saida.get(k), f"{onde}.{k}" if onde else str(k))
        ]
    if isinstance(exemplo, list) and isinstance(saida, list):
        if len(exemplo) == len(saida):
            return []
        return [{"campo": onde, "seu": f"{len(exemplo)} item(ns)", "nosso": f"{len(saida)}"}]
    if exemplo in (None, "") and saida in (None, "", []):
        return []
    return [] if exemplo == saida else [{"campo": onde, "seu": exemplo, "nosso": saida}]


# --- Planilha ---------------------------------------------------------------------------------


def achatar(dados: dict[str, Any], onde: str = "") -> dict[str, Any]:
    """Uma linha: grupo vira ``grupo.campo``; lista de valores, texto; lista de itens, JSON."""
    linha: dict[str, Any] = {}
    for k, v in dados.items():
        nome = f"{onde}.{k}" if onde else k
        if isinstance(v, dict):
            linha |= achatar(v, nome)
        elif isinstance(v, list):
            simples = not any(isinstance(i, (dict, list)) for i in v)
            linha[nome] = (
                JUNTAR.join(str(i) for i in v)
                if simples
                else json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            )
        else:
            linha[nome] = v
    return linha
