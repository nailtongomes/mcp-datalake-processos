"""O que o CI trata como quebra para o cliente, e o que não é (D-272)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from datalake.api import contrato
from datalake.api.app import create_app
from datalake.config import Settings

from .compatibilidade import avisadas, quebras

Doc = dict[str, Any]


@pytest.fixture(scope="module")
def doc() -> Doc:
    return contrato.montar(create_app(Settings(tokens=[]), tarefas=False))


def _modelo(d: Doc, nome: str) -> Doc:
    m: Doc = d["components"]["schemas"][nome]
    return m


def _parametro(d: Doc, nome: str) -> Doc:
    achado: Doc = next(
        p for p in d["paths"]["/v1/eventos"]["get"]["parameters"] if p["name"] == nome
    )
    return achado


def _tirar_campo(d: Doc) -> None:
    del _modelo(d, "Eventos")["properties"]["proximo"]
    _modelo(d, "Eventos")["required"].remove("proximo")


def _trocar_tipo(d: Doc) -> None:
    _modelo(d, "Eventos")["properties"]["proximo"] = {"type": "string"}


def _passar_a_nulo(d: Doc) -> None:
    _modelo(d, "Eventos")["properties"]["proximo"] = {
        "anyOf": [{"type": "integer"}, {"type": "null"}]
    }


def _nem_sempre(d: Doc) -> None:
    _modelo(d, "Eventos")["required"].remove("proximo")


def _campo_de_dentro(d: Doc) -> None:
    del _modelo(d, "Evento")["properties"]["tipo"]


def _tirar_rota(d: Doc) -> None:
    del d["paths"]["/v1/eventos"]


def _tirar_parametro(d: Doc) -> None:
    d["paths"]["/v1/eventos"]["get"]["parameters"].remove(_parametro(d, "tipo"))


def _exigir_parametro(d: Doc) -> None:
    _parametro(d, "tipo")["required"] = True


def _parametro_novo_exigido(d: Doc) -> None:
    d["paths"]["/v1/eventos"]["get"]["parameters"].append(
        {"name": "motivo", "in": "query", "required": True, "schema": {"type": "string"}}
    )


def _baixar_teto(d: Doc) -> None:
    _parametro(d, "limite")["schema"]["maximum"] = 100


@pytest.mark.parametrize(
    ("mudar", "esperada"),
    [
        (_tirar_campo, "GET /v1/eventos resposta.proximo: o campo saiu"),
        (
            _trocar_tipo,
            "GET /v1/eventos resposta.proximo: o tipo mudou de integer para string",
        ),
        (
            _passar_a_nulo,
            "GET /v1/eventos resposta.proximo: o tipo mudou de integer para integer ou null",
        ),
        (_nem_sempre, "GET /v1/eventos resposta.proximo: deixou de vir sempre"),
        (_campo_de_dentro, "GET /v1/eventos resposta.itens[].tipo: o campo saiu"),
        (_tirar_rota, "GET /v1/eventos: a rota saiu"),
        (_tirar_parametro, "GET /v1/eventos tipo: o parâmetro saiu"),
        (_exigir_parametro, "GET /v1/eventos tipo: o parâmetro passou a ser obrigatório"),
        (
            _parametro_novo_exigido,
            "GET /v1/eventos motivo: o parâmetro passou a ser obrigatório",
        ),
        (_baixar_teto, "GET /v1/eventos limite: maximum era 1000 e agora é 100"),
    ],
)
def test_quebra(doc: Doc, mudar: Callable[[Doc], None], esperada: str) -> None:
    novo = copy.deepcopy(doc)
    mudar(novo)
    assert quebras(doc, novo) == [esperada]


def test_acrescentar_nao_quebra(doc: Doc) -> None:
    novo = copy.deepcopy(doc)
    _modelo(novo, "Eventos")["properties"]["total"] = {"type": "integer"}
    _modelo(novo, "Eventos")["required"].append("total")
    _parametro(novo, "limite")["schema"]["maximum"] = 5000
    novo["paths"]["/v1/eventos"]["get"]["parameters"].append(
        {"name": "ordem", "in": "query", "required": False, "schema": {"type": "string"}}
    )
    novo["paths"]["/v1/novidade"] = {"get": {"responses": {}}}
    assert quebras(doc, novo) == []
    assert quebras(doc, copy.deepcopy(doc)) == []


def _rota(entrada: Doc | None, saida: Doc, exigido: bool = True) -> Doc:
    operacao: Doc = {"responses": {"200": {"content": {"application/json": {"schema": saida}}}}}
    if entrada is not None:
        operacao["requestBody"] = {
            "required": exigido,
            "content": {"application/json": {"schema": entrada}},
        }
    return {"paths": {"/x": {"post": operacao}}}


def _objeto(*exigidos: str, **campos: Doc) -> Doc:
    return {"type": "object", "properties": campos, "required": list(exigidos)}


TEXTO, INTEIRO, NUMERO = {"type": "string"}, {"type": "integer"}, {"type": "number"}
AB, ABC = {**TEXTO, "enum": ["a", "b"]}, {**TEXTO, "enum": ["a", "b", "c"]}


@pytest.mark.parametrize(
    ("entrada", "saida", "esperada"),
    [
        # O que o cliente manda: o que valia continua valendo.
        ((_objeto(a=TEXTO), _objeto()), None, ["corpo.a: o campo saiu"]),
        ((_objeto(a=TEXTO), _objeto("a", a=TEXTO)), None, ["corpo.a: passou a ser obrigatório"]),
        ((_objeto(), _objeto("b", b=TEXTO)), None, ["corpo.b: passou a ser obrigatório"]),
        ((_objeto(), _objeto(b=TEXTO)), None, []),
        ((ABC, AB), None, ["corpo: saiu o valor c"]),
        ((AB, ABC), None, []),
        ((TEXTO, AB), None, ["corpo: agora só aceita alguns valores"]),
        ((TEXTO, {**TEXTO, "maxLength": 5}), None, ["corpo: maxLength era livre e agora é 5"]),
        ((TEXTO, {**TEXTO, "pattern": "^a"}), None, ["corpo: o formato aceito mudou"]),
        ((NUMERO, INTEIRO), None, ["corpo: o tipo mudou de number para integer"]),
        ((INTEIRO, NUMERO), None, []),
        (({}, TEXTO), None, ["corpo: o tipo mudou de qualquer para string"]),
        ((TEXTO, {}), None, []),
        ((None, TEXTO), None, ["corpo: passou a ser obrigatório"]),
        ((TEXTO, None), None, ["corpo: deixou de ser aceito"]),
        # O que ele lê: não aparece o que ele não esperava.
        (None, (ABC, AB), ["resposta: saiu o valor c"]),
        (None, (AB, ABC), []),
        (None, (NUMERO, INTEIRO), []),
        (None, (INTEIRO, NUMERO), ["resposta: o tipo mudou de integer para number"]),
        (None, (TEXTO, {}), ["resposta: o tipo mudou de string para qualquer"]),
        (None, ({}, TEXTO), []),
        (
            None,
            (
                {"type": "object", "additionalProperties": _objeto(a=TEXTO)},
                {"type": "object", "additionalProperties": _objeto()},
            ),
            ["resposta.*.a: o campo saiu"],
        ),
    ],
)
def test_entrada_e_saida(entrada: Any, saida: Any, esperada: list[str]) -> None:
    a, d = entrada or (None, None)
    sa, sd = saida or (TEXTO, TEXTO)
    achadas = quebras(_rota(a, sa), _rota(d, sd))
    assert achadas == [f"POST /x {e}" for e in esperada]


def test_modelo_que_cita_a_si_mesmo_termina() -> None:
    ref = {"$ref": "#/components/schemas/No"}
    modelos = {"components": {"schemas": {"No": _objeto(filhos={"type": "array", "items": ref})}}}
    lado = _rota(None, ref) | modelos
    assert quebras(lado, copy.deepcopy(lado)) == []


def test_quebra_avisada_so_vale_na_versao_do_topo() -> None:
    notas = (
        "# Histórico\n\n## 0.9.0 • Nova\n\nTexto.\n\n### Muda para o cliente\n\n"
        "- `GET /v1/eventos resposta.proximo` virou texto.\n\n### Atualização\n\n- `outra`\n\n"
        "## 0.8.0 • Velha\n\n### Muda para o cliente\n\n- `GET /v1/velha`\n"
    )
    assert avisadas(notas) == {"GET /v1/eventos resposta.proximo"}
    assert avisadas("## 0.9.0 • Nova\n\n## 0.8.0\n\n### Muda para o cliente\n\n- `x`\n") == set()
