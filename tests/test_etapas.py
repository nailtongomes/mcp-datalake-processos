"""A versão nova refaz uma amostra antes de mexer na base, e para se as fichas piorarem (D-298)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from datalake import conhecimento, releitura, servicos
from datalake.biblioteca import _do_minimo
from datalake.schema import entidades

from .carteira_sintetica import numero
from .conftest import FIXTURES, Cliente
from .test_mcp import _ferramenta
from .test_qualidade import _captura, _script
from .test_releitura import ESPERA, _hoje, _reler

FICHAS = [numero(70 + i) for i in range(8)]


@pytest.fixture
def base(cliente: Cliente, pacote: Path) -> Cliente:
    """Oito fichas; em metade, o parser antigo pôs um andamento que o novo não traz."""
    _script(pacote, 1, corrigido=False)
    cliente.post("/v1/biblioteca/recarregar")
    for i, n in enumerate(FICHAS):
        dados = _captura(numero=n) if i % 2 else _captura(numero=n, lixo=[])
        cliente.enviar(f"robo-teste:{n}:captura", json.dumps(dados), motor="robo-teste")
    cliente.processar()
    return cliente


def _capa_sem(pacote: Path, *campos: str) -> None:
    """Uma versão que deixa de levar estes campos da capa para a ficha."""
    caminho = max((pacote / "schemas").glob("capa.v*.json"))
    doc = json.loads(caminho.read_text(encoding="utf-8"))
    for c in campos:
        del doc["x-entidade"][c]
    caminho.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _campos(cliente: Cliente) -> list[bool]:
    """Em cada ficha, se a classe continua lá."""
    return [
        "classe" in cliente.get(f"/v1/entidades/{n}").json()["consolidado"]["campos"]
        for n in FICHAS
    ]


def _auditoria(cliente: Cliente, acao: str) -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = cliente.get("/v1/auditoria", params={"acao": acao}).json()[
        "itens"
    ]
    return itens


def _parada(cliente: Cliente) -> Any:
    return cliente.get(ESPERA).json()["parada"]


def test_regra_que_tira_dado_para_antes_de_gravar(base: Cliente, pacote: Path) -> None:
    _capa_sem(pacote, "classe")
    r = base.post("/v1/biblioteca/recarregar").json()
    assert r["reconsolidadas"] == 0 and all(_campos(base))
    p = _parada(base)
    assert (p["etapa"], p["vistas"], p["piores"], p["sai"]) == ("regras", 8, 8, {"classe": 8})
    assert len(p["exemplos"]) == releitura.EXEMPLOS

    item = _hoje(base, "fichas_pararam")
    assert item and item["prioridade"] == 1 and item["quem_decide"] == "curador"
    assert "De 8 testadas, 8 perderiam: classe (8)" in item["titulo"]
    assert "parei antes de gravar" in _ferramenta(base, "ia", "o_que_fazer_hoje")

    # Reiniciar não refaz a amostra nem insiste.
    base.post("/v1/biblioteca/recarregar")
    assert all(_campos(base)) and len(_auditoria(base, releitura.PAROU)) == 1


def test_o_curador_manda_seguir(base: Cliente, pacote: Path) -> None:
    _capa_sem(pacote, "classe")
    base.post("/v1/biblioteca/recarregar")
    seguir = {"acao": "continuar", "motivo": "a classe saiu de propósito"}
    assert base.post(ESPERA, "ia", json=seguir).status_code == 403
    assert base.post(ESPERA, "curador", json=seguir).json()["acao"] == "continuar"
    base.http.portal.call(lambda: _fim(base))
    assert not any(_campos(base)) and _parada(base) is None
    assert _hoje(base, "fichas_pararam") is None
    [dita] = _auditoria(base, releitura.SEGUIU)
    assert dita["detalhes"]["motivo"] == seguir["motivo"]
    assert base.post(ESPERA, json=seguir).status_code == 409, "não há mais o que seguir"


async def _fim(cliente: Cliente) -> None:
    assert cliente.servicos._refazendo is not None
    await cliente.servicos._refazendo


def test_o_curador_deixa_como_esta_ate_outra_versao(base: Cliente, pacote: Path) -> None:
    _capa_sem(pacote, "classe")
    base.post("/v1/biblioteca/recarregar")
    assert base.post(ESPERA, json={"acao": "manter", "motivo": "vou esperar"}).status_code == 200
    assert _parada(base) is None and _hoje(base, "fichas_pararam") is None
    base.post("/v1/biblioteca/recarregar")
    assert all(_campos(base)) and _parada(base) is None
    _capa_sem(pacote, "orgao_julgador")  # a versão seguinte pergunta de novo
    base.post("/v1/biblioteca/recarregar")
    assert _parada(base)["sai"] == {"classe": 8, "orgao_julgador": 8}


def test_poucas_perdas_nao_param(base: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    a = releitura.Amostra("regras")
    for i in range(200):
        a.anotar(str(i), {"classe"} if i < 10 else set())
    assert not a.piora, "5% é o tolerado"
    a.anotar("mais uma", {"classe"})
    assert a.piora
    duas = releitura.Amostra("regras", vistas=2, piores=2)
    assert not duas.piora, "duas fichas não dizem nada da versão"


def test_regra_que_so_soma_segue_e_deixa_registro(base: Cliente, pacote: Path) -> None:
    _capa_sem(pacote, "classe")
    base.post("/v1/biblioteca/recarregar")
    seguir = {"acao": "continuar", "motivo": "de propósito"}
    base.post(ESPERA, json=seguir)
    base.http.portal.call(lambda: _fim(base))
    caminho = max((pacote / "schemas").glob("capa.v*.json"))
    caminho.write_text(max((FIXTURES.parent / "schemas").glob("capa.v*.json")).read_text("utf-8"))
    r = base.post("/v1/biblioteca/recarregar").json()
    assert r["reconsolidadas"] == 8 and all(_campos(base))
    [amostra] = _auditoria(base, releitura.AMOSTRADA)
    assert (amostra["detalhes"]["vistas"], amostra["detalhes"]["piores"]) == (8, 0)


def test_parser_que_le_menos_para_antes_de_gravar(base: Cliente, pacote: Path) -> None:
    """Quatro das oito perderiam um andamento. As outras esperam junto."""
    _script(pacote, 2, corrigido=True)
    assert _reler(base) == {}
    p = _parada(base)
    assert (p["etapa"], p["vistas"], p["piores"], p["sai"]) == ("parsers", 8, 4, {"movimentos": 4})
    assert base.get(ESPERA).json()["total"] == 0, "a fila de uma em uma não enche"
    assert not _auditoria(base, "reanalise")
    aviso = base.get("/v1/curadoria/hoje").json()["atualizacao"]
    assert aviso is None or not aviso["relendo"]

    base.post(ESPERA, json={"acao": "continuar", "motivo": "o andamento era lixo"})

    async def fim() -> dict[str, int]:
        assert base.servicos._relendo is not None
        return await base.servicos._relendo

    # O que sairia continua esperando, ficha por ficha: seguir não é aceitar.
    assert base.http.portal.call(fim) == {"atualizadas": 8, "esperando": 4}
    assert base.get(ESPERA).json()["total"] == 4


def _versao_seguinte(pacote: Path) -> None:
    """Uma versão que mexe só num parser que estas fichas não usam."""
    caminho = pacote / "scripts" / "pagina_lixo.py"
    codigo = re.sub(
        r"(?m)^VERSAO = (\d+)", lambda m: f"VERSAO = {int(m[1]) + 1}", caminho.read_text("utf-8")
    )
    caminho.write_text(codigo, encoding="utf-8")


def _seguir(base: Cliente) -> None:
    base.post(ESPERA, json={"acao": "continuar", "motivo": "o andamento era lixo"})

    async def fim() -> dict[str, int]:
        assert base.servicos._relendo is not None
        return await base.servicos._relendo

    base.http.portal.call(fim)


def test_a_versao_seguinte_nao_para_por_quem_ja_esperava(base: Cliente, pacote: Path) -> None:
    """Na produção, 139 fichas esperavam o curador e outras 4,8 mil já estavam em dia. A versão
    seguinte tirou a amostra só das 139 e disse que todas piorariam (D-366)."""
    _script(pacote, 2, corrigido=True)
    _reler(base)
    _seguir(base)
    assert base.get(ESPERA).json()["total"] == 4
    for _ in range(2):  # duas atualizações seguidas, e a fila continua a mesma
        _versao_seguinte(pacote)
        assert _reler(base)["esperando"] == 4
        assert _parada(base) is None and _hoje(base, "fichas_pararam") is None
        assert base.get(ESPERA).json()["total"] == 4


def test_quem_ja_esperava_nao_esconde_a_versao_ruim(base: Cliente, pacote: Path) -> None:
    """A que lê pior nas outras para como antes. Ao seguir, todas voltam à fila."""
    _script(pacote, 2, corrigido=True)
    _reler(base)
    _seguir(base)
    _script(pacote, 3, corrigido=True)
    caminho = pacote / "scripts" / "robo_teste_json.py"
    codigo = caminho.read_text("utf-8")
    partes = '[{"polo": "ativo", "nome": d["autor"]}]'
    assert partes in codigo
    caminho.write_text(codigo.replace(partes, "[]"), encoding="utf-8")
    assert _reler(base) == {}
    p = _parada(base)
    assert (p["vistas"], p["piores"]) == (4, 4)
    assert base.get(ESPERA).json()["total"] == 0, "a decisão é uma só: a da versão"

    # Saiu outra versão, boa: a que esperava continua conhecida, e nada para.
    _script(pacote, 4, corrigido=True)
    assert _reler(base)["esperando"] == 4 and _parada(base) is None


def test_parser_que_quebra_na_amostra_para(
    base: Cliente, pacote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script(pacote, 2, corrigido=True)

    async def quebrar(*_: Any, **__: Any) -> Any:
        raise RuntimeError("defeito da versão")

    monkeypatch.setattr(releitura.reanalise, "reanalisar", quebrar)
    assert _reler(base) == {}
    assert _parada(base)["sai"] == {"a ficha não pôde ser relida": 8}


def test_regra_trocada_no_painel_espera_a_decisao(base: Cliente, pacote: Path) -> None:
    """A troca refaz a base inteira: passaria por cima da parada."""
    _capa_sem(pacote, "classe")
    base.post("/v1/biblioteca/recarregar")
    r = base.post("/v1/indicadores/regras/desfecho/voltar-ao-pacote")
    assert r.status_code == 409 and "decida em Hoje" in r.text


def test_uma_ficha_que_quebra_nao_para_as_outras(
    base: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Antes, com as regras mudadas, o serviço nem subia."""
    original = conhecimento.atualizar_entidade

    async def quebrar(conn: Any, entidade: str, *a: Any, **k: Any) -> None:
        if entidade == FICHAS[3]:
            raise RuntimeError("ficha estranha")
        await original(conn, entidade, *a, **k)

    monkeypatch.setattr(conhecimento, "atualizar_entidade", quebrar)
    _envelhecer(base)
    assert base.post("/v1/biblioteca/recarregar").json()["reconsolidadas"] == 7


def _envelhecer(cliente: Cliente) -> None:
    async def gravar() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(entidades.update().values(regras_sha="velha"))

    cliente.http.portal.call(gravar)


def test_base_grande_nao_segura_a_subida(base: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    """O serviço fica no ar enquanto as fichas são refeitas, e diz quantas faltam."""
    import asyncio

    pode = asyncio.Event()
    original = servicos.reconsolidar

    async def devagar(*a: Any, **k: Any) -> int:
        await pode.wait()
        return await original(*a, **k)

    monkeypatch.setattr(servicos, "reconsolidar", devagar)
    monkeypatch.setattr(servicos, "ESPERA_AO_SUBIR", 0.05)
    _envelhecer(base)
    assert base.post("/v1/biblioteca/recarregar").json()["reconsolidadas"] is None
    assert base.servicos.relendo and base.servicos.faltam == 8

    async def soltar() -> None:
        pode.set()
        await _fim(base)

    base.http.portal.call(soltar)
    assert not base.servicos.relendo and base.servicos.faltam == 0


def test_amostra_pega_a_base_do_comeco_ao_fim(
    base: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(releitura, "AMOSTRA", 4)
    _envelhecer(base)
    vistas: list[str] = []
    monkeypatch.setattr(releitura.Amostra, "anotar", lambda _, nome, __: vistas.append(nome))
    s = base.servicos
    base.http.portal.call(releitura.amostra_das_regras, s.db, s.biblioteca)
    assert vistas == sorted(FICHAS)[1::2]


@pytest.mark.parametrize(
    ("velha", "nova", "sai"),
    [
        ({"campos": {"a": {"valor": 1}}}, {"campos": {"a": {"valor": 2}}}, set()),
        ({"campos": {"a": {"valor": 1}}}, {"campos": {"a": {"valor": None}}}, {"a"}),
        ({"campos": {"a": {"valor": 1}}}, {"campos": {}}, {"a"}),
        ({"indicadores": {"tutela": {"valor": "sim"}}}, {}, {"indicador tutela"}),
        ({"listas": {"partes": [{"nome": "A"}, {"nome": "B"}]}}, {"listas": {}}, {"partes"}),
        (
            {"listas": {"partes": [{"nome": "A"}, {"nome": "B"}]}},
            {"listas": {"partes": [{"nome": "A"}]}},
            {"partes"},
        ),
    ],
)
def test_o_que_conta_como_perda(
    base: Cliente, velha: dict[str, Any], nova: dict[str, Any], sai: set[str]
) -> None:
    assert releitura._saiu(velha, nova, base.servicos.biblioteca) == sai


def _casos() -> Iterator[Any]:
    for caminho in sorted(FIXTURES.glob("*/*.esperado.json")):
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        yield from (
            (f["dados"] for f in dados.get("fragmentos", [])) if "fragmentos" in dados else [dados]
        )


def test_o_minimo_conferido_do_jeito_rapido_da_no_mesmo(base: Cliente) -> None:
    schemas = base.servicos.biblioteca.schemas.values()
    sem = 0
    for dados in _casos():
        for d in (dados, {}, dict.fromkeys(dados), dict(list(dados.items())[::3])):
            for s in schemas:
                inteiro = any(map(_do_minimo, s.validador.iter_errors(d)))
                assert s.sem_minimo(d) == inteiro, s.tipo
                sem += inteiro
    assert sem, "nenhum caso sem o mínimo: o teste não prova nada"
