import json
import time

from sqlalchemy import update

from datalake import radar
from datalake.schema import limpos

from .conftest import Cliente
from .test_esteira import CNJ
from .test_mcp import OUTRO, _base, _ferramenta


def test_radar_e_pacote(cliente: Cliente) -> None:
    _base(cliente)
    fim = int(time.time()) // 86400 * 86400

    async def preparar():
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(
                update(limpos).where(limpos.c.entidade == CNJ).values(publicado_em=fim - 86401)
            )
            await conn.execute(
                update(limpos)
                .where(limpos.c.entidade == OUTRO)
                .values(publicado_em=fim - 1, dados={"partes": []})
            )
        for _ in range(2):
            await radar.diario(cliente.servicos.db, fim + 1)

    cliente.http.portal.call(preparar)
    r = json.loads(_ferramenta(cliente, "supervisor", "ver_operacao", visao="radar", minimo=1))
    alerta = next(a for a in r["alertas"] if a["campo"] == "partes")
    assert alerta["anterior"]["percentual"] == 100 and alerta["atual"]["percentual"] == 0
    assert alerta["afetados"] == 1
    dados = json.loads(
        _ferramenta(
            cliente, "ia", "preparar_reparo", script=alerta["script"], ids=alerta["amostras"]
        )
    )
    assert dados["fixtures"] and "def extrai" in dados["codigo"]
    entrada = dados["amostras"][0]["entrada"]
    assert OUTRO not in entrada and "MARIA" not in entrada
    assert "propertyView" in entrada
    codigo = dados["codigo"].replace("VERSAO = 1", "VERSAO = 2")
    proposta = cliente.post(
        "/v1/propostas",
        "ia",
        json={"nome": alerta["script"], "codigo": codigo, "exemplos": [{"entrada": entrada}]},
    ).json()
    assert proposta["isolamento"] == "seccomp-v1"
    assert proposta["exemplos"]["ok"] == 1, proposta["exemplos"]
    assert not proposta["fixtures"]["quebradas"]
    assert (
        len(
            json.loads(_ferramenta(cliente, "supervisor", "ver_operacao", visao="boletins"))[
                "relatorios"
            ]
        )
        == 1
    )
    assert cliente.get("/v1/operacao/resumo", "ia").json()["radar"]["fim"] == fim
    assert cliente.get("/v1/operacao/radar", "leitor_a").status_code == 403


def test_mascara() -> None:
    filtro = radar.Sanitizador()
    valores = [
        "MARIA TESTE",
        "123.456.789-00",
        "12.345.678/0001-99",
        "RN12345",
        "nome@exemplo.com",
        "(84) 99999-9999",
    ]
    for v in valores:
        a = filtro.entrada(json.dumps({"nome": v, "autor": v}))
        assert v not in a and json.loads(a)["nome"] == json.loads(a)["autor"]
        b = filtro.entrada(f'<p id="{v}" data-x="{v}">{v}</p><!-- {v} -->')
        assert v not in b and json.loads(a)["nome"] in b


CODIGO = "def transformar(ficha):\n    return {'origens': ficha['fontes']}"
CASO = {"entrada": {"fontes": ["teste"]}, "esperado": {"origens": ["teste"]}}


def test_saida(cliente: Cliente) -> None:
    _base(cliente)
    p = dict(cliente="a", nome="extrato", versao=1, codigo=CODIGO, casos=[CASO])
    assert cliente.post("/v1/adaptadores", "supervisor", json=p).status_code == 403
    proposta = json.loads(_ferramenta(cliente, "ia", "propor_adaptador", **p))
    assert proposta["isolamento"] == "seccomp-v1"
    pid = proposta["id"]

    def decidir(i, acao):
        return json.loads(
            _ferramenta(cliente, "curador", "decidir_adaptador", pid=i, acao=acao, motivo="teste")
        )

    assert "Sem permissão" in _ferramenta(
        cliente, "ia", "decidir_adaptador", pid=pid, acao="aprovar", motivo="teste"
    )
    assert decidir(pid, "aprovar")["estado"] == "ativa"
    url = f"/v1/adaptadores/{pid}/ficha"
    assert cliente.get(url, "leitor_b", params={"entidade": OUTRO}).status_code == 404
    assert cliente.get(url, "leitor_a", params={"entidade": OUTRO}).status_code == 404
    assert json.loads(_ferramenta(cliente, "leitor_a", "exportar_ficha", pid=pid, entidade=CNJ))[
        "dados"
    ]["origens"]
    ruim = dict(
        p,
        versao=2,
        codigo="def transformar(ficha): return {}",
        casos=[{"entrada": {}, "esperado": {}}],
    )
    assert cliente.post("/v1/adaptadores", "ia", json=ruim).status_code == 409
    for codigo in ["import os", "def transformar(ficha):\n    while True: pass"]:
        assert (
            cliente.post("/v1/adaptadores", "ia", json=dict(p, versao=2, codigo=codigo)).status_code
            == 409
        )
    novo = cliente.post("/v1/adaptadores", "ia", json=dict(p, versao=2)).json()
    assert novo["fixtures"] == 2
    decidir(novo["id"], "aprovar")
    assert cliente.get(url, "leitor_a", params={"entidade": CNJ}).status_code == 404
    decidir(novo["id"], "reverter")
    assert cliente.get(url, "leitor_a", params={"entidade": CNJ}).status_code == 200
