"""Bancada local por MCP, da investigação à publicação e reanálise."""

import json
import time

from sqlalchemy import update

from datalake.radar import Sanitizador
from datalake.schema import limpos

from .conftest import Cliente
from .test_agente import CASO, CODIGO
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO, SCRIPT_NOVO
from .test_mcp import OUTRO, _base, _ferramenta, _rpc


def test_fluxo_sem_parser(cliente: Cliente) -> None:
    bid = cliente.enviar(CAPA, HTML_NOVO)["id"]
    cliente.enviar(f"tjrn-pje-1g:{OUTRO}:capa", HTML_NOVO.replace(CNJ, OUTRO))
    cliente.processar()
    [g] = cliente.get("/v1/grupos").json()["grupos"]
    args = {"grupo_id": g["id"]}
    amostra = _ferramenta(cliente, "ia", "amostra_pendencia", **args)
    assert CNJ not in amostra and "MARIA" not in amostra and 'class="campo"' in amostra
    assert "Sem permissão" in _ferramenta(
        cliente, "supervisor", "amostra_pendencia", sanitizar=False, **args
    )
    assert CNJ in _ferramenta(cliente, "ia", "amostra_pendencia", sanitizar=False, **args)
    assert "Sem permissão" in _ferramenta(cliente, "ia", "reprocessar_grupo", **args)
    assert (
        json.loads(_ferramenta(cliente, "curador", "reprocessar_grupo", limite=1, **args))[
            "reprocessados"
        ]
        == 1
    )
    assert cliente.processar() == 1
    parser = {"nome": "capa_local", "codigo": SCRIPT_NOVO}
    teste = json.loads(_ferramenta(cliente, "ia", "testar_script", bruto_id=bid, **parser))
    assert teste["valido"] and teste["isolamento"] == "seccomp-v1"
    assert teste["saida"]["numero"] == CNJ and teste["diff"]["caminhos"]
    assert cliente.get("/v1/propostas").json()["propostas"] == []
    r = _ferramenta(
        cliente,
        "ia",
        "propor_script",
        exemplos=[{"entrada": HTML_NOVO, "esperado": teste["saida"]}],
        **args,
        **parser,
    )
    assert "APROVÁVEL" in r, r
    pid = cliente.get("/v1/propostas").json()["propostas"][0]["id"]
    ok = json.loads(
        _ferramenta(cliente, "curador", "decidir_proposta", id=pid, acao="aprovar", motivo="ok")
    )
    assert ok["reprocessados"] == 2
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{CNJ}").status_code == 200
    assert "revertida" in _ferramenta(
        cliente, "curador", "decidir_proposta", id=pid, acao="reverter", motivo="ensaio"
    )


def test_fluxo_proveniencia(cliente: Cliente) -> None:
    bid = cliente.enviar(CAPA, HTML, capturado_em="2025-01-02T12:00:00Z")["id"]
    cliente.processar()
    ficha = _ferramenta(cliente, "ia", "ficha_processo", numero=CNJ)
    assert "bruto_id" in ficha and "2025-01-02 12:00:00 UTC" in ficha
    args = {"entidade": CNJ, "bruto_id": bid}
    r = _ferramenta(cliente, "ia", "inspecionar_captura", **args)
    assert CNJ not in r and "MARIA DE TESTE" not in r
    assert json.loads(r)["origem"]["classe"]["fonte"] == "tjrn-pje-1g"
    c = json.loads(r)["capturas"][0]
    assert c["fragmentos"][0]["script_versao"] == 1 and "def extrai" in c["scripts"][0]["codigo"]
    assert c["capturado_em"] and c["bruto_id"] == bid
    assert "Sem permissão" in _ferramenta(cliente, "leitor_a", "inspecionar_captura", **args)
    assert "Não encontrado" in _ferramenta(
        cliente, "ia", "inspecionar_captura", entidade=OUTRO, bruto_id=bid
    )
    original = json.loads(
        _ferramenta(cliente, "ia", "inspecionar_captura", sanitizar=False, **args)
    )
    assert original["capturas"][0]["entrada"] == HTML
    assert "inspecionar_original" in _ferramenta(
        cliente, "curador", "consultar_auditoria", acao="inspecionar_original"
    )
    script = c["scripts"][0]
    pacote = json.loads(
        _ferramenta(cliente, "ia", "preparar_reparo", script=script["nome"], **args)
    )
    assert [a["id"] for a in pacote["amostras"]] == [bid]
    assert not cliente.get(
        "/v1/operacao/reparo/" + script["nome"], params={"bruto_id": 9999}
    ).json()["amostras"]
    novo = script["codigo"].replace("VERSAO = 1", "VERSAO = 2")
    teste = json.loads(
        _ferramenta(cliente, "ia", "testar_script", nome=script["nome"], codigo=novo, entrada=HTML)
    )
    assert teste["valido"] and not teste["diff"]["caminhos"]
    assert "APROVÁVEL" in _ferramenta(
        cliente, "ia", "propor_script", nome=script["nome"], codigo=novo
    )
    _ferramenta(cliente, "curador", "decidir_proposta", id=1, acao="aprovar")
    assert cliente.servicos.biblioteca.scripts[script["nome"]].versao == 2
    assert json.loads(_ferramenta(cliente, "ia", "inspecionar_captura", **args))["capturas"][0][
        "scripts"
    ] == [script]
    assert not json.loads(_ferramenta(cliente, "ia", "reanalisar", numero=CNJ))["aplicado"]
    assert "Sem permissão" in _ferramenta(cliente, "ia", "reanalisar", numero=CNJ, aplicar=True)
    assert (
        cliente.post(
            "/v1/reanalises:lote", "ia", json={"entidades": [CNJ], "aplicar": True}
        ).status_code
        == 403
    )
    assert cliente.post(f"/v1/entidades/{CNJ}/reanalisar?aplicar=true").status_code == 422
    assert json.loads(_ferramenta(cliente, "curador", "reanalisar", numero=CNJ, aplicar=True))[
        "aplicado"
    ]


def test_adaptador_estavel(cliente: Cliente) -> None:
    _base(cliente)
    p = dict(cliente="a", nome="extrato", codigo=CODIGO)
    teste = json.loads(_ferramenta(cliente, "ia", "testar_adaptador", entrada=CASO["entrada"], **p))
    assert (
        teste["saida"] == CASO["esperado"]
        and not cliente.get("/v1/adaptadores").json()["adaptadores"]
    )
    for versao in [1, 2]:
        pid = cliente.post(
            "/v1/adaptadores", "ia", json=dict(p, versao=versao, casos=[CASO])
        ).json()["id"]
        assert "ativa" in _ferramenta(
            cliente, "curador", "decidir_adaptador", id=pid, acao="aprovar", motivo="ok"
        )
        r = cliente.get(
            "/v1/adaptadores/extrato/ficha", "leitor_a", params={"entidade": CNJ}
        ).json()
        assert r["id"] == pid and r["versao"] == versao
    assert not json.loads(_ferramenta(cliente, "ia", "testar_adaptador", entidade=CNJ, **p))[
        "diff"
    ]["caminhos"]
    url = "/v1/adaptadores/extrato:lote"
    assert cliente.post(url, "leitor_b", json={"entidades": [CNJ]}).status_code == 404
    assert cliente.post(url, "leitor_a", json={"entidades": [CNJ, OUTRO]}).status_code == 404
    assert (
        cliente.post(url, "leitor_a", json={"entidades": [CNJ]}).json()["itens"][0]["dados"]
        == r["dados"]
    )
    recurso = _rpc(cliente, "ia", "resources/read", {"uri": "datalake://schemas/ficha"}).json()[
        "result"
    ]
    schema = json.loads(recurso["contents"][0]["text"])
    assert schema["properties"]["campos"] and schema["x-exemplo-evento"]["id"]


def test_estrutura_e_privacidade() -> None:
    filtro = Sanitizador()
    campos = {
        "formato_novo_v2": "MARIA TESTE",
        "cnj_processo": CNJ,
        "classe_judicial": "a@exemplo.com",
    }
    limpo = json.loads(filtro.entrada(json.dumps(campos)))
    assert limpo.keys() == campos.keys() and not set(limpo.values()) & set(campos.values())
    h = filtro.entrada(
        '<painel-novo class="bloco-novo v2" id="campo_3" '
        'data-cpf="111.222.333-44">MARIA TESTE</painel-novo>'
    )
    assert (
        'painel-novo class="bloco-novo v2" id="campo_3"' in h
        and "111.222" not in h
        and "MARIA" not in h
    )


def test_fragmento_ausente(cliente: Cliente) -> None:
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
                .values(publicado_em=fim - 1, tipo="acesso")
            )

    cliente.http.portal.call(preparar)
    alertas = json.loads(
        _ferramenta(cliente, "supervisor", "ver_operacao", visao="radar", minimo=1)
    )["alertas"]
    assert any(
        a["motivo"] == "cobertura_fragmento"
        and a["tipo"] == "capa"
        and a["atual"]["percentual"] == 0
        for a in alertas
    )


def test_ensaio_rejeita_e_nao_publica(cliente: Cliente) -> None:
    corpo = {"nome": "teste", "codigo": SCRIPT_NOVO, "entrada": HTML_NOVO}
    rota = "/v1/testes/script"
    for papel in ("leitor_a", "robo", "supervisor"):
        assert cliente.post(rota, papel, json=corpo).status_code == 403
    assert (
        cliente.post(rota, "ia", json=dict(corpo, codigo="import os\n" + SCRIPT_NOVO)).status_code
        == 409
    )
    invalido = SCRIPT_NOVO + "\ndef extrai(item): return {}\n"
    r = cliente.post(rota, "ia", json=dict(corpo, codigo=invalido)).json()
    assert not r["valido"] and r["erro"]
    assert not cliente.get("/v1/propostas").json()["propostas"]
    assert (
        cliente.post(
            "/v1/testes/adaptador",
            "ia",
            json={"nome": "teste", "codigo": "import os", "entrada": {}},
        ).status_code
        == 409
    )
    assert not cliente.get("/v1/adaptadores").json()["adaptadores"]


def test_publicacao_separada_da_fila(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.processar()
    [grupo] = cliente.get("/v1/grupos").json()["grupos"]
    p = cliente.post("/v1/propostas", "ia", json={"nome": "local", "codigo": SCRIPT_NOVO}).json()
    r = json.loads(
        _ferramenta(
            cliente,
            "curador",
            "decidir_proposta",
            id=p["id"],
            acao="aprovar",
            reprocessar_pendentes=False,
        )
    )
    assert r["reprocessados"] == 0
    r = json.loads(_ferramenta(cliente, "curador", "reprocessar_grupo", grupo_id=grupo["id"]))
    assert r["reprocessados"] == 1
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{CNJ}").status_code == 200


def test_pendencia_json_sem_pii(cliente: Cliente) -> None:
    valor = {
        "formato_novo_v2": {
            "nome": "Maria Teste",
            "cpf": "111.222.333-44",
            "email": "maria@teste.com",
            "cnj_processo": CNJ,
        }
    }
    cliente.enviar(CAPA, valor)
    cliente.processar()
    [grupo] = cliente.get("/v1/grupos").json()["grupos"]
    for papel in ("ia", "supervisor"):
        texto = _ferramenta(cliente, papel, "amostra_pendencia", grupo_id=grupo["id"])
        assert "formato_novo_v2" in texto and "cnj_processo" in texto
        assert all(v not in texto for v in valor["formato_novo_v2"].values())


def test_radar_queda_parcial_e_volume_minimo(cliente: Cliente) -> None:
    from sqlalchemy import insert

    from datalake.schema import brutos

    fim = int(time.time()) // 86400 * 86400

    async def preparar():
        async with cliente.servicos.db.escrita() as conn:
            for i in range(70):
                ts = fim - 86401 if i < 35 else fim - 1
                r = await conn.execute(
                    insert(brutos).values(
                        chave=CAPA,
                        fonte="pje",
                        tipo="captura",
                        entidade=CNJ,
                        formato="json",
                        hash_bruto=str(i),
                        trecho="teste",
                        tamanho=5,
                        estado="limpo",
                        recebido_em=ts,
                        ultimo_recebimento=ts,
                        assinatura="a",
                    )
                )
                for tipo in ["acesso", "capa"] if i < 38 else ["acesso"]:
                    await conn.execute(
                        insert(limpos).values(
                            chave="pje:" + CNJ + ":" + tipo,
                            entidade=CNJ,
                            fonte="pje",
                            tipo=tipo,
                            versao=i + 1,
                            schema_versao=1,
                            dados={},
                            hash_limpo=str(i),
                            script="parser",
                            script_versao=1,
                            bruto_id=r.inserted_primary_key[0],
                            publicado_em=ts,
                        )
                    )

    cliente.http.portal.call(preparar)
    r = cliente.get("/v1/operacao/radar", "ia").json()
    [alerta] = r["alertas"]
    assert alerta["anterior"]["presentes"] == 35 and alerta["atual"]["presentes"] == 3
    assert alerta["afetados"] == 32
    assert not cliente.get("/v1/operacao/radar?minimo=36", "ia").json()["alertas"]
