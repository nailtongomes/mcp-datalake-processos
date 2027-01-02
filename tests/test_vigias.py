"""Vigiar OAB, CPF, CNPJ e nome (D-136)."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from datalake import vigias
from datalake.schema import vigias as tabela

from .conftest import Cliente, cabecalho
from .test_coletores import CODIGO, _modulo, _salvar, sem_env  # noqa: F401
from .test_mcp import _ferramenta

A = "0801111-14.2024.8.20.0001"
B = "0802222-33.2024.8.20.0001"
CNPJ = "11222333000181"


def _vigiar(cliente: Cliente, alvo: str = "RN 1234", papel: str = "ia", **extra: Any) -> Any:
    corpo = {"alvo": alvo, "etiqueta": "carteira_teste", **extra}
    return cliente.http.put("/v1/vigias", headers=cabecalho(papel), json=corpo)


def _pendentes(cliente: Cliente, filtro: str = "") -> dict[str, Any]:
    r = cliente.get(f"/v1/pedidos/a-capturar{filtro}", "robo")
    assert r.status_code == 200, r.text
    d: dict[str, Any] = r.json()
    return d


def _achar(cliente: Cliente, codigo: int, *numeros: str, coletor: str = "djen") -> dict[str, Any]:
    corpo = {"coletor": coletor, "numeros": list(numeros)}
    r = cliente.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    assert r.status_code == 200, r.text
    cliente.processar()
    d: dict[str, Any] = r.json()
    return d


@pytest.mark.parametrize(
    ("texto", "alvo"),
    [
        ("OAB/RN 1.234", ("oab", "RN1234", None)),
        ("oab:RN1234", ("oab", "RN1234", None)),
        ("529.982.247-25", ("cpf", "52998224725", None)),
        ("11.222.333/0001-81", ("cnpj", CNPJ, None)),
        ("  Fulana   de Tal ", ("nome", "Fulana de Tal", None)),
        ("nome: D'Ávila & Filhos (Natal) Ltda.", ("nome", "D'Ávila & Filhos (Natal) Ltda.", None)),
        ("representante:529.982.247-25", ("cpf", "52998224725", "representante")),
        ("advogada: Fulana de Tal", ("nome", "Fulana de Tal", "representante")),
        ("nome_representante:Fulana de Tal", ("nome", "Fulana de Tal", "representante")),
        ("CPF da parte", ("nome", "CPF da parte", None)),
        ("cpf_parte:529.982.247-25", ("cpf", "52998224725", None)),
        ("representante:RN1234", ("oab", "RN1234", None)),  # a OAB já é de quem representa
    ],
)
def test_reconhece_o_que_vigiar(texto: str, alvo: tuple[str, str, str | None]) -> None:
    assert vigias.ler_alvo(texto) == alvo


@pytest.mark.parametrize(
    "texto",
    ["529.982.247-26", "cpf:123", "1234", "oab:ZZ1", 'X" ; rm -rf ~', "FULANO $(id)", "A `id` B"],
)
def test_recusa_o_que_nao_serve(cliente: Cliente, texto: str) -> None:
    r = _vigiar(cliente, texto)
    assert r.status_code == 422 and "etiqueta" not in r.text


def test_a_busca_entra_no_que_falta_capturar(cliente: Cliente) -> None:
    r = _vigiar(cliente, desde="2026-01-10")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["por"] == "oab" and v["etiqueta"] == "carteira_teste" and v["coletores"] == ["djen"]
    d = _pendentes(cliente)
    assert d["total"] == 0 and [b["comando"] for b in d["buscas"]] == [
        "uv run djen.py --oab RN1234 --desde 2026-01-10"
    ]
    assert _pendentes(cliente, "?peca=movimentos")["buscas"] == []
    texto = _ferramenta(cliente, "robo", "capturas_pendentes")
    assert "--oab RN1234" in texto and "carteira_teste" in texto

    _vigiar(cliente, "Empresa D'Ávila & Cia", desde="2026-01-10")
    comando = _pendentes(cliente)["buscas"][1]["comando"]
    assert '--parte "Empresa D\'Ávila & Cia" --desde' in comando


def test_o_processo_achado_e_cadastrado_com_a_etiqueta(cliente: Cliente) -> None:
    codigo = _vigiar(cliente).json()["id"]
    cliente.enviar(f"descoberta:{A}:descoberta", {"numero": A})
    cliente.processar()
    r = _achar(cliente, codigo, A, B, B, "0801111-15.2024.8.20.0001", coletor="djen@3")
    assert r["achados"] == 2 and r["novos"] == [A, B] and len(r["recusados"]) == 1
    itens = cliente.get("/v1/entidades?etiqueta=carteira_teste", "ia").json()["itens"]
    assert {i["entidade"] for i in itens} == {A, B}
    ficha = cliente.get(f"/v1/entidades/{B}?formato=md", "ia").text
    assert "djen (oab:RN1234)" in ficha
    # A busca foi feita: só volta quando vencer; e o que já se conhece não é novo.
    assert _pendentes(cliente)["buscas"] == []
    assert _achar(cliente, codigo, A)["novos"] == []
    [v] = cliente.get("/v1/vigias", "ia").json()["itens"]
    assert v["buscas"]["djen"]["achados"] == 1 and not v["atrasada"]


def _envelhecer(cliente: Cliente, codigo: int, dias: float) -> None:
    async def fazer() -> None:
        async with cliente.servicos.db.escrita() as conn:
            v = await vigias.obter(conn, codigo)
            assert v is not None
            em = time.time() - dias * 86_400
            feitas = {c: {**b, "em": em} for c, b in v["buscas"].items()}
            onde = update(tabela).where(tabela.c.id == codigo)
            await conn.execute(onde.values(buscas=feitas, criado_em=em))
            if v["unica_em"]:  # foi pedida antes de a busca rodar
                await conn.execute(onde.values(unica_em=em - 60))

    cliente.http.portal.call(fazer)  # type: ignore[union-attr]


def test_vence_recua_uns_dias_e_avisa_quando_atrasa(cliente: Cliente) -> None:
    codigo = _vigiar(cliente, desde="2020-01-01").json()["id"]
    _achar(cliente, codigo)  # não achou nada: também conta como busca feita
    assert _pendentes(cliente)["buscas"] == []
    _envelhecer(cliente, codigo, 1)
    [b] = _pendentes(cliente)["buscas"]
    assert b["desde"] == time.strftime("%Y-%m-%d", time.gmtime(time.time() - 4 * 86_400))
    hoje = cliente.get("/v1/curadoria/hoje", "curador").json()["itens"]
    assert "vigias_atrasadas" not in {i["tipo"] for i in hoje}
    _envelhecer(cliente, codigo, 5)
    [item] = [
        i
        for i in cliente.get("/v1/curadoria/hoje", "curador").json()["itens"]
        if i["tipo"] == "vigias_atrasadas"
    ]
    assert item["total"] == 1
    assert "ATRASADA" in _ferramenta(cliente, "ia", "vigiar")


def test_enviar_de_novo_muda_o_prazo_e_desde_recomeca(cliente: Cliente) -> None:
    codigo = _vigiar(cliente).json()["id"]
    _achar(cliente, codigo, A)
    assert _vigiar(cliente, "RN1234", dias=7).json()["id"] == codigo
    [v] = cliente.get("/v1/vigias", "ia").json()["itens"]
    assert v["dias"] == 7 and v["buscas"]
    _vigiar(cliente, "RN1234", desde="2025-01-01")
    assert _pendentes(cliente)["buscas"][0]["desde"] == "2025-01-01"


def test_sem_coletor_que_saiba_buscar_e_dito(cliente: Cliente) -> None:
    v = _vigiar(cliente, CNPJ).json()
    assert "nenhum coletor" in v["aviso"]
    [sem] = _pendentes(cliente)["buscas_sem_coletor"]
    assert sem["por"] == "cnpj"
    _salvar(
        cliente,
        "curador",
        buscas={"cnpj": "uv run empresa_x.py --doc {valor} --tag {etiqueta} --enviar"},
    )
    d = _pendentes(cliente)
    assert not d["buscas_sem_coletor"]
    assert d["buscas"][0]["comando"] == (
        f"uv run empresa_x.py --doc {CNPJ} --tag carteira_teste --enviar"
    )
    assert "busca por cnpj" in _ferramenta(cliente, "ia", "coletores")


@pytest.mark.parametrize(
    "buscas",
    [
        {"cnpj": "uv run x.py --enviar"},
        {"cnpj": "uv run x.py {valor} {senha}"},
        {"telefone": "uv run x.py {valor}"},
        {"oab": "TOKEN='a8f3k2j9d0s7x6' uv run x.py {valor}"},
    ],
)
def test_busca_mal_declarada_e_recusada(cliente: Cliente, buscas: dict[str, str]) -> None:
    assert _salvar(cliente, "curador", buscas=buscas).status_code == 422


def test_salvar_sem_buscas_mantem_as_de_antes(cliente: Cliente) -> None:
    _salvar(cliente, "curador", buscas={"oab": "uv run x.py {valor} --enviar"})
    _salvar(cliente, "curador", codigo=CODIGO + "\n# mudou\n")
    c = cliente.get("/v1/coletores/empresa_x", "ia").json()
    assert c["versao"] == 2 and c["buscas"] == {"oab": "uv run x.py {valor} --enviar"}


def test_parte_e_representante_sao_buscas_diferentes(cliente: Cliente) -> None:
    """A API do CNJ separa os dois: cada um tem o comando dele (D-345)."""
    cpf = "52998224725"
    _salvar(cliente, "curador", buscas={"cpf": "uv run empresa_x.py --cpf-parte {valor}"})
    parte = _vigiar(cliente, cpf).json()
    do_advogado = _vigiar(cliente, f"representante:{cpf}").json()
    assert parte["id"] != do_advogado["id"] and parte["papel"] is None
    assert do_advogado["papel"] == "representante" and do_advogado["por"] == "cpf"
    assert "CPF do representante" in do_advogado["aviso"]
    d = _pendentes(cliente)
    assert [b["id"] for b in d["buscas"]] == [parte["id"]]
    [sem] = d["buscas_sem_coletor"]
    assert sem["id"] == do_advogado["id"] and sem["campo"] == "cpf_representante"
    texto = _ferramenta(cliente, "ia", "capturas_pendentes")
    assert "CPF do representante" in texto and "buscas.cpf_representante" in texto
    _salvar(
        cliente,
        "curador",
        codigo=CODIGO + "\n# v2\n",
        buscas={
            "cpf": "uv run empresa_x.py --cpf-parte {valor}",
            "cpf_representante": "uv run empresa_x.py --cpf-representante {valor}",
        },
    )
    comandos = {b["id"]: b["comando"] for b in _pendentes(cliente)["buscas"]}
    assert comandos[parte["id"]].endswith(f"--cpf-parte {cpf}")
    assert comandos[do_advogado["id"]].endswith(f"--cpf-representante {cpf}")
    _achar(cliente, do_advogado["id"], A, coletor="empresa_x")
    [busca] = cliente.get(f"/v1/entidades/{A}", "ia").json()["consolidado"]["listas"]["buscas"]
    assert busca["por"] == "cpf" and busca["valor"] == cpf
    assert _vigiar(cliente, f"representante:{CNPJ}").status_code == 422
    # O DJEN separa o nome do advogado do nome da parte.
    assert _vigiar(cliente, "advogado:Fulana de Tal").json()["coletores"] == ["djen"]
    assert '--advogado "Fulana de Tal"' in str(_pendentes(cliente)["buscas"][-1]["comando"])


def test_quem_pode(cliente: Cliente) -> None:
    assert _vigiar(cliente, papel="robo").status_code == 403
    assert cliente.get("/v1/vigias", "robo").status_code == 403
    # O cliente vigia (D-144), mas só com etiqueta da carteira dele, e só vê as suas.
    assert _vigiar(cliente, papel="leitor_a").status_code == 422
    codigo = _vigiar(cliente).json()["id"]
    assert cliente.get("/v1/vigias", "leitor_a").json() == {"itens": []}
    corpo = {"coletor": "djen", "numeros": []}
    assert cliente.post(f"/v1/vigias/{codigo}/achados", "leitor_a", json=corpo).status_code == 403
    assert cliente.post("/v1/vigias/999/achados", "robo", json=corpo).status_code == 404


def test_pelo_mcp(cliente: Cliente) -> None:
    assert "Ninguém" in _ferramenta(cliente, "ia", "vigiar")
    assert "etiqueta" in _ferramenta(cliente, "ia", "vigiar", alvo="RN1234")
    texto = _ferramenta(cliente, "ia", "vigiar", alvo="RN1234", etiqueta="minha")
    assert "Vigia 1: OAB RN1234, etiqueta minha" in texto and "ainda sem busca" in texto
    assert "nenhum coletor" in _ferramenta(cliente, "ia", "vigiar", alvo=CNPJ, etiqueta="minha")
    assert "removida" in _ferramenta(cliente, "ia", "vigiar", parar=1)
    assert len(cliente.get("/v1/vigias", "ia").json()["itens"]) == 1


def test_o_djen_conta_a_vigia_o_que_achou(
    cliente: Cliente, capsys: pytest.CaptureFixture[str]
) -> None:
    """O script de verdade e o que o programa faz com a saída dele; só o diário é falso."""
    codigo = _vigiar(cliente).json()["id"]
    publicacao = {
        "id": 1,
        "numeroprocessocommascara": A,
        "siglaTribunal": "TJRN",
        "data_disponibilizacao": "2026-12-01",
        "texto": "Intimação para manifestação no prazo de 15 dias.",
        "tipoComunicacao": "Intimação",
    }

    def rede(r: httpx.Request) -> httpx.Response:
        assert r.url.params["numeroOab"] == "1234"
        return httpx.Response(200, json={"items": [publicacao]})

    http = httpx.Client(transport=httpx.MockTransport(rede))
    assert _modulo("djen").main(["--oab", "RN1234"], http) == 0
    itens = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert cliente.post("/v1/brutos:lote", "robo", json={"itens": itens}).is_success
    corpo = {"coletor": "djen@5", "numeros": [i["entidade"] for i in itens]}
    r = cliente.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    assert r.status_code == 200, r.text
    cliente.processar()
    nota = cliente.get(f"/v1/entidades/{A}", "ia").json()
    assert nota["etiquetas"] == ["carteira_teste"] and "djen" in nota["fontes"]
    assert len(nota["consolidado"]["listas"]["publicacoes"]) == 1
    assert _pendentes(cliente)["buscas"] == []
