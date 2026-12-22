"""Biblioteca de schemas e scripts (D-06, D-07, D-08).

Um pacote é uma pasta::

    pacotes/juridico/
        schemas/capa.v1.json          JSON Schema do tipo "capa", versão 1
        scripts/pje_capa_html.py      um script (contrato abaixo)
        fixtures/pje_capa_html/       casos aprovados: <caso>.html + <caso>.esperado.json

Contrato de um script::

    TIPO = "capa"
    VERSAO = 3
    FORMATOS = ("html",)          # opcional: html, json, texto
    MOTORES = ("tjrn-pje-1g",)    # opcional: motores sugeridos pelos robôs que o preferem
    PRIORIDADE = 0                # opcional: desempate entre scripts que reconhecem o mesmo item

    def reconhece(item: str) -> bool: ...
    def extrai(item: str) -> dict: ...   # validado pelo schema do tipo

Extensões de schema (lidas pelo serviço, nunca executadas):

    x-volatil      campos ignorados no hash do limpo (D-04)
    x-desmembra    o tipo é um envelope ``{"fragmentos": [{"tipo", "fonte"?, "dados"}]}``: cada
                   fragmento é validado pelo schema do seu tipo e publicado na sua chave (D-18)
    x-colecao      ``{"campo": "publicacoes", "id": "id", "ordem": "data"}``: versões novas
                   acumulam itens em vez de substituir a lista (D-19)
    x-plausivel    regras de plausibilidade por campo: lixo vai para a quarentena (D-38)
    x-entidade     o que entra na visão consolidada (D-20). Cada campo é um caminho
                   (``"valor_causa": "valor_causa"``), um caminho com a data do fato
                   (``{"caminho": "classe", "data": "consultado_em"}``), o item mais recente de
                   uma lista (``{"lista": "publicacoes", "caminho": "classe",
                   "data": "data_disponibilizacao"}``) ou uma lista juntada entre fontes
                   (``{"caminho": "partes", "chave": ["documento", "nome"]}``); ``"sem":
                   ["texto"]`` tira campos pesados dos itens da visão (ficam só no limpo)

``pacote.json`` (opcional) na raiz do pacote; tudo declarativo, nada executável (D-22, D-23)::

    {"prioridade_fontes": ["jusbr", "autos"],
     "criterios": {"classe": "recente"},
     "transicoes": [{"campo": "classe", "lista": "movimentos", "texto": "descricao",
                     "data": "data_hora",
                     "padrao": "evolu[ií]da a classe de (?P<de>.+) para (?P<para>.+)"}],
     "marcos": {"lista": "movimentos", "texto": "descricao", "data": "data_hora",
                "regras": [{"marco": "sentença", "padrao": "^julgad[oa] procedente"}]},
     "indicadores": {"listas": {"movimentos": {"texto": "descricao", "data": "data_hora"}},
                     "ruido": "\\bintimacao\\b|\\bcertidao\\b",
                     "escolha": {"desfecho": "ordem"},
                     "regras": [{"indicador": "revelia_decretada",
                                 "padrao": "decretad[oa] a revelia", "ignorar": "sob pena de"},
                                {"indicador": "desfecho", "valor": "improcedente",
                                 "padrao": "julgad[oa] improcedente", "em": ["movimentos"]},
                                {"indicador": "prazo_decorrido",
                                 "padrao": "decorrido prazo de (?P<alvo>.+?) em \\d"}]}}

Indicadores (D-27) são fatos com data e evidência (o trecho que casou), não decisões: "revelia
decretada em 2025-05-20", "desfecho: improcedente". O grupo ``alvo`` guarda quem o andamento
nomeia (``prazo decorrido de BANCO X``), para a consulta perguntar "foi a minha parte?"; o
grupo ``valor`` captura uma quantia (``R$ 1.234,56``), que vira ``montante`` (D-33).

Pedidos (D-35): o que se pode pedir a um robô e em que sistemas procurar cada tribunal::

    "pedidos": {
      "pecas": {"capa": {"tipos": ["capa"]},
                "documento": {"tipos": ["arquivo"], "alvo": "documento"},
                "copia_integral": {"tipos": ["arquivo"], "item": {"escopo": "integral"}}},
      "tribunais": {"8.19": [{"sistema": "eproc-tjxx", "desde_ano": 2024},
                             {"sistema": "pje-tjxx-1g", "ate_ano": 2023, "origens": ["0001"]}]},
      "sistemas": {"pje-tjxx-1g": {"login": "https://pje.exemplo.jus.br/login.seam"}}}

Uma peça é atendida quando chega captura de um dos ``tipos`` (com um item que tenha os valores
de ``item`` e, se a peça tem ``alvo``, o campo ``alvo`` igual ao alvo do pedido). Os sistemas
de um tribunal (``J.TR`` do número CNJ) são candidatos na ordem declarada; ``desde_ano``,
``ate_ano`` (ano do número) e ``origens`` (``OOOO``) restringem. ``sistemas`` guarda o link de
login de cada um (gerado por ``datalake catalogo`` a partir do mapa do operador).

O processo da API nunca executa o código de um script: lê as constantes pela AST. A execução
acontece só nos processos do executor (``executor.py``).
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError

from .chaves import CNJ_FORMATADO
from .formatos import FORMATOS
from .plausibilidade import Regra, RegraInvalida, ler_regras

_NOME_SCRIPT = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
_NOME_SCHEMA = re.compile(r"^(?P<tipo>[a-z][a-z0-9_-]{0,79})\.v(?P<versao>\d+)\.json$")
_EXTENSOES = {".html": "html", ".htm": "html", ".json": "json", ".txt": "texto"}

checker = FormatChecker()


@checker.checks("cnj")
def _formato_cnj(valor: object) -> bool:
    return not isinstance(valor, str) or bool(CNJ_FORMATADO.match(valor))


class BibliotecaInvalida(ValueError):
    pass


@dataclass(frozen=True)
class Colecao:
    campo: str
    id: str
    ordem: str | None = None
    # Campos que dizem "é o mesmo item" mesmo com id diferente: comparados sem acento, caixa,
    # pontuação e com a data cortada no segundo (D-51). Vazio: só o id.
    unico: tuple[str, ...] = ()


@dataclass(frozen=True)
class Campo:
    """Campo simples da visão consolidada. ``lista``: o valor vem do item mais recente dela."""

    caminho: str
    data: str | None = None
    lista: str | None = None


@dataclass(frozen=True)
class Transicao:
    """Um andamento que diz que o valor de um campo mudou (``de`` -> ``para``) numa data."""

    campo: str
    lista: str
    texto: str
    data: str
    padrao: re.Pattern[str]


@dataclass(frozen=True)
class Marcos:
    """Itens de uma lista que importam (sentença, trânsito...): o resto é ruído na ficha."""

    lista: str
    texto: str
    data: str
    regras: tuple[tuple[str, re.Pattern[str]], ...]


CRITERIOS = ("prioridade", "recente")
ESCOLHAS = ("recente", "ordem")


@dataclass(frozen=True)
class RegraIndicador:
    indicador: str
    valor: str | None  # None: o indicador é só "sim" (True)
    padrao: re.Pattern[str]
    ignorar: re.Pattern[str] | None
    em: tuple[str, ...]  # listas onde a regra procura; vazio: todas
    ordem: int


@dataclass(frozen=True)
class Indicadores:
    """Sinais tirados dos textos das listas (andamentos, publicações), com data e evidência."""

    listas: dict[str, tuple[str, str]]  # lista -> (campo do texto, campo da data)
    regras: tuple[RegraIndicador, ...]
    ruido: re.Pattern[str] | None = None
    escolha: dict[str, str] = field(default_factory=dict)  # indicador -> recente | ordem


@dataclass(frozen=True)
class Lista:
    """Campo de lista na visão consolidada: itens de fontes diferentes juntados por chave."""

    caminho: str
    chave: tuple[str, ...]
    sem: tuple[str, ...] = ()  # campos que não entram na visão (texto extraído, por exemplo)


@dataclass(frozen=True)
class Peca:
    """O que se pode pedir a um robô e como saber que chegou (D-35)."""

    tipos: tuple[str, ...]
    item: tuple[tuple[str, str], ...] = ()
    alvo: str | None = None
    # D-106: exigência só de um dos tipos. A petição inicial chega como texto extraído ou como
    # PDF anexado; no PDF (tipo arquivo) é preciso conferir qual documento é.
    por_tipo: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()

    def exigido(self, tipo: str) -> tuple[tuple[str, str], ...]:
        return self.item + dict(self.por_tipo).get(tipo, ())


@dataclass(frozen=True)
class RotaSistema:
    sistema: str
    desde_ano: int | None = None
    ate_ano: int | None = None
    origens: tuple[str, ...] = ()

    def serve(self, ano: int, origem: str) -> bool:
        return (
            (self.desde_ano is None or ano >= self.desde_ano)
            and (self.ate_ano is None or ano <= self.ate_ano)
            and (not self.origens or origem in self.origens)
        )


@dataclass(frozen=True)
class Schema:
    tipo: str
    versao: int
    documento: dict[str, Any]
    volateis: tuple[str, ...]
    validador: Draft202012Validator = field(compare=False, repr=False)
    desmembra: bool = False
    colecao: Colecao | None = None
    campos: dict[str, Campo] = field(default_factory=dict)
    listas: dict[str, Lista] = field(default_factory=dict)
    plausivel: tuple[Regra, ...] = ()

    def erros(self, dados: Any, limite: int = 5) -> list[str]:
        saida = []
        for erro in sorted(self.validador.iter_errors(dados), key=lambda e: list(e.path)):
            caminho = ".".join(str(p) for p in erro.absolute_path) or "(raiz)"
            saida.append(f"{caminho}: {erro.message}")
            if len(saida) >= limite:
                break
        return saida


@dataclass(frozen=True)
class Script:
    nome: str
    pacote: str
    tipo: str
    versao: int
    formatos: tuple[str, ...]
    motores: tuple[str, ...]
    prioridade: int
    codigo: str
    sha: str
    caminho: Path


@dataclass(frozen=True)
class Candidato:
    """O que o executor recebe: o código e a posição na ordem de preferência."""

    nome: str
    versao: int
    sha: str
    codigo: str
    rank: tuple[int, int]  # (casa com o motor, prioridade): maior vem primeiro


# Aumente quando o código da consolidação ou dos vínculos mudar o que grava: as fichas são
# recalculadas ao subir, como já acontece quando muda uma regra do pacote (D-20).
PROJECAO = 1


@dataclass
class Biblioteca:
    schemas: dict[str, Schema] = field(default_factory=dict)  # tipo -> versão vigente
    scripts: dict[str, Script] = field(default_factory=dict)
    pastas: list[Path] = field(default_factory=list)
    # Script local de mesmo nome que um da imagem, e o que a conferência ao subir achou (D-109).
    # Fora da comparação: a publicação confere se a biblioteca carregada é a prevista.
    locais: list[dict[str, Any]] = field(default_factory=list, compare=False)
    sobreposicoes: list[dict[str, Any]] = field(default_factory=list, compare=False)
    prioridade_fontes: list[str] = field(default_factory=list)
    # Quem só leva a captura (n8n): a fonte dos fragmentos é a que o script deduz (D-50).
    transportes: set[str] = field(default_factory=set)
    # Fonte que só vale enquanto nenhuma captura de verdade traz o dado (descoberta, D-56).
    provisorias: set[str] = field(default_factory=set)
    criterios: dict[str, str] = field(default_factory=dict)  # campo -> prioridade | recente
    transicoes: list[Transicao] = field(default_factory=list)
    marcos: Marcos | None = None
    indicadores: Indicadores | None = None
    regras_pacote: list[dict[str, Any]] = field(default_factory=list)  # como estão no disco
    pecas: dict[str, Peca] = field(default_factory=dict)
    tribunais: dict[str, list[RotaSistema]] = field(default_factory=dict)  # "J.TR" -> sistemas
    sistemas: dict[str, dict[str, str]] = field(default_factory=dict)  # sistema -> {login}

    # Uma biblioteca nova é instalada a cada recarga.
    catalogo_json: bytes | None = field(default=None, init=False, compare=False, repr=False)
    schemas_json: dict[str, bytes] = field(
        default_factory=dict, init=False, compare=False, repr=False
    )

    @property
    def regras_sha(self) -> str:
        """Muda quando muda o que a visão consolidada lê: reconsolidar as entidades (D-20)."""
        regras = {
            "projecao": PROJECAO,
            "prioridade": self.prioridade_fontes,
            "provisorias": sorted(self.provisorias),
            "pacotes": self.regras_pacote,
            "tipos": {
                t: {
                    k: v
                    for k, v in s.documento.items()
                    if k
                    in (
                        "x-entidade",
                        "x-colecao",
                        "x-minuto",
                        "x-sinonimos",
                        "x-instancia",
                        "x-por-instancia",
                        "x-vincular",
                    )
                }
                for t, s in sorted(self.schemas.items())
            },
        }
        return hashlib.sha256(json.dumps(regras, sort_keys=True).encode()).hexdigest()[:16]

    def candidatos(self, tipo: str, formato: str, motor: str | None) -> list[Candidato]:
        saida = []
        for s in self.scripts.values():
            if s.tipo != tipo or (s.formatos and formato not in s.formatos):
                continue
            casa_motor = 1 if motor and motor in s.motores else 0
            saida.append(Candidato(s.nome, s.versao, s.sha, s.codigo, (casa_motor, s.prioridade)))
        saida.sort(key=lambda c: (-c.rank[0], -c.rank[1], c.nome))
        return saida


def _constantes(arvore: ast.Module, caminho: Path) -> dict[str, Any]:
    valores: dict[str, Any] = {}
    funcoes: dict[str, int] = {}
    for no in arvore.body:
        if isinstance(no, ast.Assign) and len(no.targets) == 1:
            alvo = no.targets[0]
            if isinstance(alvo, ast.Name) and alvo.id.isupper():
                try:
                    valores[alvo.id] = ast.literal_eval(no.value)
                except ValueError:
                    continue
        elif isinstance(no, ast.FunctionDef):
            funcoes[no.name] = len(no.args.args)
    for nome in ("reconhece", "extrai"):
        if funcoes.get(nome) != 1:
            raise BibliotecaInvalida(f"{caminho}: falta a função {nome}(item) com um argumento")
    return valores


def _ler_script(caminho: Path, pacote: str) -> Script:
    return script_de_codigo(caminho.read_text(encoding="utf-8"), caminho.stem, pacote, caminho)


def script_de_codigo(codigo: str, nome: str, pacote: str, caminho: Path | None = None) -> Script:
    """Lê o contrato do script pela AST, sem executar nada (D-08). Serve à proposta (D-48)."""
    caminho = caminho or Path(f"<proposta {nome}>")
    if not _NOME_SCRIPT.match(nome):
        raise BibliotecaInvalida(f"{caminho}: nome de script inválido (use [a-z0-9_])")
    try:
        arvore = ast.parse(codigo, filename=str(caminho))
    except SyntaxError as exc:
        raise BibliotecaInvalida(f"{caminho}: erro de sintaxe: {exc}") from exc
    c = _constantes(arvore, caminho)
    tipo, versao = c.get("TIPO"), c.get("VERSAO")
    if not isinstance(tipo, str) or not tipo:
        raise BibliotecaInvalida(f"{caminho}: TIPO deve ser um texto literal")
    if not isinstance(versao, int) or versao < 1:
        raise BibliotecaInvalida(f"{caminho}: VERSAO deve ser um inteiro literal >= 1")
    formatos = tuple(c.get("FORMATOS", ()))
    if any(f not in FORMATOS for f in formatos):
        raise BibliotecaInvalida(f"{caminho}: FORMATOS aceita só {', '.join(FORMATOS)}")
    prioridade = c.get("PRIORIDADE", 0)
    if not isinstance(prioridade, int):
        raise BibliotecaInvalida(f"{caminho}: PRIORIDADE deve ser inteiro")
    return Script(
        nome=nome,
        pacote=pacote,
        tipo=tipo,
        versao=versao,
        formatos=formatos,
        motores=tuple(str(m) for m in c.get("MOTORES", ())),
        prioridade=prioridade,
        codigo=codigo,
        sha=hashlib.sha256(codigo.encode()).hexdigest(),
        caminho=caminho,
    )


def _ler_schema(caminho: Path) -> Schema:
    m = _NOME_SCHEMA.match(caminho.name)
    if not m:
        raise BibliotecaInvalida(f"{caminho}: nome deve ser <tipo>.v<N>.json")
    try:
        documento = json.loads(caminho.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(documento)
    except (ValueError, SchemaError) as exc:
        raise BibliotecaInvalida(f"{caminho}: schema inválido: {exc}") from exc
    try:
        plausivel = ler_regras(documento.get("x-plausivel"))
    except RegraInvalida as exc:
        raise BibliotecaInvalida(f"{caminho}: {exc}") from exc
    volateis = documento.get("x-volatil", [])
    if not isinstance(volateis, list) or not all(isinstance(v, str) for v in volateis):
        raise BibliotecaInvalida(f"{caminho}: x-volatil deve ser uma lista de caminhos")
    colecao = documento.get("x-colecao")
    if colecao is not None:
        if (
            not isinstance(colecao, dict)
            or not isinstance(colecao.get("campo"), str)
            or not isinstance(colecao.get("id"), str)
            or not isinstance(colecao.get("ordem", ""), str)
            or not isinstance(colecao.get("unico", []), list)
        ):
            raise BibliotecaInvalida(f"{caminho}: x-colecao precisa de campo e id (textos)")
        colecao = Colecao(
            colecao["campo"],
            colecao["id"],
            colecao.get("ordem"),
            tuple(str(u) for u in colecao.get("unico", [])),
        )
    campos: dict[str, Campo] = {}
    listas: dict[str, Lista] = {}
    entidade = documento.get("x-entidade", {})
    if not isinstance(entidade, dict):
        raise BibliotecaInvalida(f"{caminho}: x-entidade deve ser um objeto")
    for nome, regra in entidade.items():
        if isinstance(regra, str):
            campos[nome] = Campo(regra)
        elif (
            isinstance(regra, dict)
            and "chave" not in regra
            and isinstance(regra.get("caminho"), str)
            and set(regra) <= {"caminho", "data", "lista"}
            and all(isinstance(regra.get(k, ""), str) for k in ("data", "lista"))
            and (not regra.get("lista") or regra.get("data"))
        ):
            campos[nome] = Campo(regra["caminho"], regra.get("data"), regra.get("lista"))
        elif (
            isinstance(regra, dict)
            and isinstance(regra.get("caminho"), str)
            and isinstance(regra.get("chave"), list)
            and regra["chave"]
            and all(isinstance(c, str) for c in regra["chave"])
            and set(regra) <= {"caminho", "chave", "sem"}
            and isinstance(regra.get("sem", []), list)
            and all(isinstance(c, str) for c in regra.get("sem", []))
        ):
            listas[nome] = Lista(
                regra["caminho"], tuple(regra["chave"]), tuple(regra.get("sem", []))
            )
        else:
            raise BibliotecaInvalida(
                f"{caminho}: x-entidade.{nome} deve ser um caminho, {{caminho, data?, lista?}}"
                " (lista exige data) ou {caminho, chave: [...], sem?: [...]}"
            )
    return Schema(
        tipo=m["tipo"],
        versao=int(m["versao"]),
        documento=documento,
        volateis=tuple(volateis),
        validador=Draft202012Validator(documento, format_checker=checker),
        desmembra=bool(documento.get("x-desmembra")),
        colecao=colecao,
        campos=campos,
        listas=listas,
        plausivel=plausivel,
    )


def _regex(config: Path, onde: str, padrao: Any) -> re.Pattern[str]:
    if not isinstance(padrao, str) or not padrao:
        raise BibliotecaInvalida(f"{config}: {onde}: padrao deve ser um texto")
    try:
        return re.compile(padrao, re.IGNORECASE)
    except re.error as exc:
        raise BibliotecaInvalida(f"{config}: {onde}: regex inválida: {exc}") from exc


def _textos(config: Path, onde: str, regra: Any, nomes: tuple[str, ...]) -> dict[str, str]:
    if not isinstance(regra, dict) or not all(isinstance(regra.get(n), str) for n in nomes):
        raise BibliotecaInvalida(f"{config}: {onde} precisa de {', '.join(nomes)} (textos)")
    return {n: regra[n] for n in nomes}


def _ler_pacote(bib: Biblioteca, config: Path) -> None:
    """Regras declarativas do pacote: prioridade, critérios, transições e marcos (D-22, D-23).

    As expressões regulares são do pacote (revisadas no git) e só servem para casar texto:
    continua não havendo código de pacote rodando na API (D-08)."""
    try:
        dados = json.loads(config.read_text(encoding="utf-8"))
        prioridade = dados["prioridade_fontes"]
    except (ValueError, KeyError, TypeError) as exc:
        raise BibliotecaInvalida(f"{config}: precisa de prioridade_fontes") from exc
    if not isinstance(prioridade, list) or not all(isinstance(f, str) for f in prioridade):
        raise BibliotecaInvalida(f"{config}: prioridade_fontes deve ser lista de textos")
    bib.prioridade_fontes += [f for f in prioridade if f not in bib.prioridade_fontes]
    transportes = dados.get("transportes", [])
    if not isinstance(transportes, list) or not all(isinstance(t, str) for t in transportes):
        raise BibliotecaInvalida(f"{config}: transportes deve ser lista de textos")
    bib.transportes |= set(transportes)
    provisorias = dados.get("fontes_provisorias", [])
    if not isinstance(provisorias, list) or not all(isinstance(t, str) for t in provisorias):
        raise BibliotecaInvalida(f"{config}: fontes_provisorias deve ser lista de textos")
    bib.provisorias |= set(provisorias)

    criterios = dados.get("criterios", {})
    if not isinstance(criterios, dict) or any(c not in CRITERIOS for c in criterios.values()):
        raise BibliotecaInvalida(f"{config}: criterios: campo -> {' | '.join(CRITERIOS)}")
    bib.criterios.update(criterios)

    transicoes = dados.get("transicoes", [])
    if not isinstance(transicoes, list):
        raise BibliotecaInvalida(f"{config}: transicoes deve ser uma lista")
    for i, t in enumerate(transicoes):
        onde = f"transicoes[{i}]"
        campos = _textos(config, onde, t, ("campo", "lista", "texto", "data"))
        padrao = _regex(config, onde, t.get("padrao"))
        if not {"de", "para"} <= set(padrao.groupindex):
            raise BibliotecaInvalida(f"{config}: {onde}: o padrao precisa dos grupos de e para")
        bib.transicoes.append(Transicao(padrao=padrao, **campos))

    marcos = dados.get("marcos")
    if marcos is not None:
        campos = _textos(config, "marcos", marcos, ("lista", "texto", "data"))
        regras = marcos.get("regras")
        if not isinstance(regras, list) or not regras:
            raise BibliotecaInvalida(f"{config}: marcos.regras deve ser uma lista não vazia")
        compiladas = []
        for i, r in enumerate(regras):
            onde = f"marcos.regras[{i}]"
            nome = _textos(config, onde, r, ("marco",))["marco"]
            compiladas.append((nome, _regex(config, onde, r.get("padrao"))))
        bib.marcos = Marcos(regras=tuple(compiladas), **campos)

    if (indicadores := dados.get("indicadores")) is not None:
        bib.indicadores = _ler_indicadores(config, indicadores)

    if (pedidos := dados.get("pedidos")) is not None:
        _ler_pedidos(bib, config, pedidos)

    bib.regras_pacote.append(
        {
            k: dados.get(k)
            for k in ("criterios", "transicoes", "marcos", "indicadores")
            if k in dados
        }
    )


NOME_PECA = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
NOME_SISTEMA = re.compile(r"^[a-z0-9._-]{1,60}$")
_TRIBUNAL = re.compile(r"^\d\.\d{2}$")
_CAMPO = re.compile(r"^[a-z_][a-z0-9_]{0,59}$")


def _ler_pedidos(bib: Biblioteca, config: Path, dados: Any) -> None:
    """Catálogo de peças e mapa tribunal -> sistemas (D-35). Os tipos são conferidos no fim."""
    if not isinstance(dados, dict) or not set(dados) <= {"pecas", "tribunais", "sistemas"}:
        raise BibliotecaInvalida(f"{config}: pedidos: {{pecas?, tribunais?, sistemas?}}")
    sistemas = dados.get("sistemas", {})
    if not isinstance(sistemas, dict):
        raise BibliotecaInvalida(f"{config}: pedidos.sistemas: sistema -> {{login}}")
    for nome, info in sistemas.items():
        if (
            not NOME_SISTEMA.match(nome)
            or not isinstance(info, dict)
            or not set(info) <= {"login"}
            or not re.match(r"^https?://", str(info.get("login") or ""))
        ):
            raise BibliotecaInvalida(
                f"{config}: pedidos.sistemas.{nome}: {{login: https://...}} e nome [a-z0-9._-]"
            )
        bib.sistemas[nome] = {"login": info["login"]}
    pecas = dados.get("pecas", {})
    if not isinstance(pecas, dict):
        raise BibliotecaInvalida(f"{config}: pedidos.pecas: nome -> {{tipos, item?, alvo?}}")
    for nome, regra in pecas.items():
        onde = f"{config}: pedidos.pecas.{nome}"
        if not NOME_PECA.match(nome):
            raise BibliotecaInvalida(f"{onde}: nome inválido (use [a-z0-9_])")
        if nome in bib.pecas:
            raise BibliotecaInvalida(f"{onde}: peça declarada em dois pacotes")
        tipos = regra.get("tipos") if isinstance(regra, dict) else None
        item = regra.get("item", {}) if isinstance(regra, dict) else None
        alvo = regra.get("alvo") if isinstance(regra, dict) else None
        por_tipo = regra.get("por_tipo", {}) if isinstance(regra, dict) else None
        if (
            not isinstance(regra, dict)
            or not set(regra) <= {"tipos", "item", "alvo", "por_tipo"}
            or not isinstance(tipos, list)
            or not tipos
            or not all(isinstance(t, str) for t in tipos)
            or not isinstance(item, dict)
            or not all(_CAMPO.match(str(k)) and isinstance(v, str) for k, v in item.items())
            or (alvo is not None and not (isinstance(alvo, str) and _CAMPO.match(alvo)))
            or not isinstance(por_tipo, dict)
            or not set(por_tipo) <= set(tipos)
            or not all(
                isinstance(r, dict)
                and all(_CAMPO.match(str(k)) and isinstance(v, str) for k, v in r.items())
                for r in por_tipo.values()
            )
        ):
            raise BibliotecaInvalida(
                f"{onde}: {{tipos: [...], item?: {{campo: valor}}, alvo?: campo, "
                "por_tipo?: {tipo: {campo: valor}}}"
            )
        bib.pecas[nome] = Peca(
            tuple(tipos),
            tuple(sorted(item.items())),
            alvo,
            tuple((t, tuple(sorted(r.items()))) for t, r in sorted(por_tipo.items())),
        )
    tribunais = dados.get("tribunais", {})
    if not isinstance(tribunais, dict):
        raise BibliotecaInvalida(f"{config}: pedidos.tribunais: J.TR -> [{{sistema, ...}}]")
    for tribunal, rotas in tribunais.items():
        onde = f"{config}: pedidos.tribunais.{tribunal}"
        if not _TRIBUNAL.match(tribunal) or not isinstance(rotas, list) or not rotas:
            raise BibliotecaInvalida(f"{onde}: chave J.TR (ex.: 8.19) e lista não vazia")
        destino = bib.tribunais.setdefault(tribunal, [])
        for i, r in enumerate(rotas):
            ok = (
                isinstance(r, dict)
                and set(r) <= {"sistema", "desde_ano", "ate_ano", "origens"}
                and isinstance(r.get("sistema"), str)
                and NOME_SISTEMA.match(r["sistema"])
                and all(
                    r.get(k) is None or (isinstance(r[k], int) and not isinstance(r[k], bool))
                    for k in ("desde_ano", "ate_ano")
                )
                and isinstance(r.get("origens", []), list)
                and all(
                    isinstance(o, str) and re.fullmatch(r"\d{4}", o) for o in r.get("origens", [])
                )
            )
            if not ok:
                raise BibliotecaInvalida(
                    f"{onde}[{i}]: {{sistema: [a-z0-9._-], desde_ano?, ate_ano?, origens?: "
                    '["OOOO"]}}'
                )
            destino.append(
                RotaSistema(
                    r["sistema"], r.get("desde_ano"), r.get("ate_ano"), tuple(r.get("origens", []))
                )
            )


_NOME_INDICADOR = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


def _ler_indicadores(config: Path, dados: Any) -> Indicadores:
    if not isinstance(dados, dict):
        raise BibliotecaInvalida(f"{config}: indicadores deve ser um objeto")
    listas_cfg = dados.get("listas")
    if not isinstance(listas_cfg, dict) or not listas_cfg:
        raise BibliotecaInvalida(f"{config}: indicadores.listas: lista -> {{texto, data}}")
    listas = {}
    for nome, regra in listas_cfg.items():
        campos = _textos(config, f"indicadores.listas.{nome}", regra, ("texto", "data"))
        listas[nome] = (campos["texto"], campos["data"])
    escolha = dados.get("escolha", {})
    if not isinstance(escolha, dict) or any(e not in ESCOLHAS for e in escolha.values()):
        raise BibliotecaInvalida(f"{config}: indicadores.escolha: nome -> recente | ordem")
    ruido = dados.get("ruido")
    regras_cfg = dados.get("regras")
    if not isinstance(regras_cfg, list) or not regras_cfg:
        raise BibliotecaInvalida(f"{config}: indicadores.regras deve ser uma lista não vazia")
    regras = []
    for i, r in enumerate(regras_cfg):
        onde = f"indicadores.regras[{i}]"
        nome = _textos(config, onde, r, ("indicador",))["indicador"]
        if not _NOME_INDICADOR.match(nome):
            raise BibliotecaInvalida(f"{config}: {onde}: indicador deve ser [a-z0-9_]")
        valor = r.get("valor")
        em = r.get("em", [])
        if valor is not None and not isinstance(valor, str):
            raise BibliotecaInvalida(f"{config}: {onde}: valor deve ser texto")
        if not isinstance(em, list) or any(x not in listas for x in em):
            raise BibliotecaInvalida(f"{config}: {onde}: em deve citar listas de indicadores")
        padrao = _regex(config, onde, r.get("padrao"))
        if not set(padrao.groupindex) <= {"alvo", "valor"}:
            raise BibliotecaInvalida(f"{config}: {onde}: grupos com nome aceitos: alvo e valor")
        ignorar = _regex(config, onde, r["ignorar"]) if r.get("ignorar") is not None else None
        regras.append(RegraIndicador(nome, valor, padrao, ignorar, tuple(em), i))
    for nome in escolha:
        if nome not in {r.indicador for r in regras}:
            raise BibliotecaInvalida(f"{config}: indicadores.escolha: {nome} não tem regra")
    return Indicadores(
        listas=listas,
        regras=tuple(regras),
        ruido=_regex(config, "indicadores.ruido", ruido) if ruido is not None else None,
        escolha=dict(escolha),
    )


def ler_caminho(dados: Any, caminho: str) -> Any:
    """``a.b.c`` em dicionários aninhados; ``None`` se algum pedaço não existir."""
    atual = dados
    for parte in caminho.split("."):
        if not isinstance(atual, dict):
            return None
        atual = atual.get(parte)
    return atual


def carregar(pastas: Iterable[Path], local: Path | None = None) -> Biblioteca:
    """``local``: o pacote local de correções aprovadas pela API (D-48), por último. Nele um
    script pode substituir o de mesmo nome do pacote da imagem, se a ``VERSAO`` for maior; se a
    imagem já trouxe versão igual ou maior (o commit chegou), o local é ignorado."""
    bib = Biblioteca()
    pastas = list(pastas)
    if local is not None and local.is_dir():
        pastas.append(local)
    for pasta in pastas:
        pasta = Path(pasta)
        if not pasta.is_dir():
            raise BibliotecaInvalida(f"pacote não encontrado: {pasta}")
        bib.pastas.append(pasta)
        config = pasta / "pacote.json"
        if config.exists():
            _ler_pacote(bib, config)
        for caminho in sorted((pasta / "schemas").glob("*.json")):
            schema = _ler_schema(caminho)
            atual = bib.schemas.get(schema.tipo)
            if atual is None or schema.versao > atual.versao:
                bib.schemas[schema.tipo] = schema
        for caminho in sorted((pasta / "scripts").glob("*.py")):
            if caminho.name.startswith("_"):
                continue
            script = _ler_script(caminho, pasta.name)
            existente = bib.scripts.get(script.nome)
            if existente is not None and pasta == local:
                vale = script.versao > existente.versao
                bib.locais.append(
                    {
                        "script": script.nome,
                        "versao": script.versao,
                        "situacao": "substitui" if vale else "ignorado",
                        "com": f"{existente.nome}@{existente.versao}",
                    }
                )
                if vale:
                    bib.scripts[script.nome] = script
                continue
            if existente is not None:
                raise BibliotecaInvalida(f"script {script.nome} aparece em dois pacotes")
            bib.scripts[script.nome] = script
    for s in bib.scripts.values():
        if s.tipo not in bib.schemas:
            raise BibliotecaInvalida(f"script {s.nome}: tipo {s.tipo!r} não tem schema")
    for nome, peca in bib.pecas.items():
        if faltam := [t for t in peca.tipos if t not in bib.schemas]:
            raise BibliotecaInvalida(f"pedidos.pecas.{nome}: tipo sem schema: {', '.join(faltam)}")
    return bib


@dataclass(frozen=True)
class Fixture:
    script: str
    caso: str
    caminho: Path
    formato: str
    esperado: Any


def fixtures(bib: Biblioteca) -> list[Fixture]:
    saida = []
    for pasta in bib.pastas:
        for caminho in sorted((pasta / "fixtures").glob("*/*")):
            formato = _EXTENSOES.get(caminho.suffix)
            if formato is None or caminho.name.endswith(".esperado.json"):
                continue
            esperado_path = caminho.with_name(caminho.stem + ".esperado.json")
            if not esperado_path.exists():
                raise BibliotecaInvalida(f"{caminho}: falta {esperado_path.name}")
            saida.append(
                Fixture(
                    script=caminho.parent.name,
                    caso=caminho.stem,
                    caminho=caminho,
                    formato=formato,
                    esperado=json.loads(esperado_path.read_text(encoding="utf-8")),
                )
            )
    return saida
