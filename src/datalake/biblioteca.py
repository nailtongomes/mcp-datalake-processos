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
class Schema:
    tipo: str
    versao: int
    documento: dict[str, Any]
    volateis: tuple[str, ...]
    validador: Draft202012Validator = field(compare=False, repr=False)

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


@dataclass
class Biblioteca:
    schemas: dict[str, Schema] = field(default_factory=dict)  # tipo -> versão vigente
    scripts: dict[str, Script] = field(default_factory=dict)
    pastas: list[Path] = field(default_factory=list)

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
    nome = caminho.stem
    if not _NOME_SCRIPT.match(nome):
        raise BibliotecaInvalida(f"{caminho}: nome de script inválido (use [a-z0-9_])")
    codigo = caminho.read_text(encoding="utf-8")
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
    volateis = documento.get("x-volatil", [])
    if not isinstance(volateis, list) or not all(isinstance(v, str) for v in volateis):
        raise BibliotecaInvalida(f"{caminho}: x-volatil deve ser uma lista de caminhos")
    return Schema(
        tipo=m["tipo"],
        versao=int(m["versao"]),
        documento=documento,
        volateis=tuple(volateis),
        validador=Draft202012Validator(documento, format_checker=checker),
    )


def carregar(pastas: Iterable[Path]) -> Biblioteca:
    bib = Biblioteca()
    for pasta in pastas:
        pasta = Path(pasta)
        if not pasta.is_dir():
            raise BibliotecaInvalida(f"pacote não encontrado: {pasta}")
        bib.pastas.append(pasta)
        for caminho in sorted((pasta / "schemas").glob("*.json")):
            schema = _ler_schema(caminho)
            atual = bib.schemas.get(schema.tipo)
            if atual is None or schema.versao > atual.versao:
                bib.schemas[schema.tipo] = schema
        for caminho in sorted((pasta / "scripts").glob("*.py")):
            if caminho.name.startswith("_"):
                continue
            script = _ler_script(caminho, pasta.name)
            if script.nome in bib.scripts:
                raise BibliotecaInvalida(f"script {script.nome} aparece em dois pacotes")
            bib.scripts[script.nome] = script
    for s in bib.scripts.values():
        if s.tipo not in bib.schemas:
            raise BibliotecaInvalida(f"script {s.nome}: tipo {s.tipo!r} não tem schema")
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
