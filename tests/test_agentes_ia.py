"""O agente que trabalha sozinho: acesso próprio, pedidos, próxima tarefa e conserto de parser na
máquina dele (D-176 a D-179)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update

from datalake.api import auth, capacidades, parsers, robo
from datalake.api.declaracao import FERRAMENTAS
from datalake.schema import brutos, compartilhamentos, pausas, pedidos, tarefas

from .conftest import Cliente, fixture_texto
from .test_autonomia import _cnj, chamar, citadas, ferramentas
from .test_classificacao import em_disputa
from .test_compartilhamentos import headers, rpc
from .test_consumo_cliente import emitir
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO, SCRIPT_NOVO
from .test_mcp import _base

URL = "/v1/compartilhamentos"
PJE = "tjrn-pje-1g"


def agente(c: Cliente, nome: str = "robo-rn", *permissoes: str, **extra: Any) -> dict[str, Any]:
    corpo = {"agente": nome, "permissoes": permissoes or ("capturar",), **extra}
    r = c.post(URL, json=corpo)
    assert r.status_code == 201, r.text
    dados: dict[str, Any] = r.json()
    return dados


def chamada(c: Cliente, a: dict[str, Any], url: str, **corpo: Any) -> httpx.Response:
    r: httpx.Response = c.http.post(url, headers=headers(a), json=corpo)
    return r


def proxima(c: Cliente, a: dict[str, Any], **corpo: Any) -> dict[str, Any]:
    r = chamada(c, a, "/v1/tarefas:proxima", **corpo)
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def devolver(c: Cliente, a: dict[str, Any], **corpo: Any) -> httpx.Response:
    return chamada(c, a, "/v1/tarefas:devolver", **corpo)


def pedir(c: Cliente, *numeros: str, sistema: str = PJE, peca: str = "capa", **e: Any) -> list[int]:
    itens = [{"entidade": n, "peca": peca, "sistema": sistema} for n in numeros]
    r = c.post("/v1/pedidos:lote", "ia", json={"itens": itens, **e})
    assert r.status_code == 200, r.text
    return [p["id"] for p in r.json()["ids_por_item"]] if "ids_por_item" in r.json() else []


def executar(c: Cliente, consulta: Any) -> Any:
    async def rodar() -> Any:
        async with c.servicos.db.escrita() as conn:
            r = await conn.execute(consulta)
            return [tuple(x) for x in r] if r.returns_rows else r.rowcount

    return c.http.portal.call(rodar)  # type: ignore[union-attr]


def hoje(c: Cliente) -> dict[str, dict[str, Any]]:
    return {i["tipo"]: i for i in c.get("/v1/curadoria/hoje").json()["itens"]}


def grupo_novo(c: Cliente, chave: str = CAPA, html: str = HTML_NOVO) -> int:
    c.enviar(chave, html)
    c.processar()
    grupos = c.get("/v1/grupos").json()["grupos"]
    return int(max(g["id"] for g in grupos))


# --- Acesso próprio (D-176) -------------------------------------------------------------------


def test_o_agente_so_alcanca_o_que_a_permissao_abre(cliente: Cliente) -> None:
    indice = capacidades.indexar(cliente.http.app)
    todas = auth.DO_AGENTE.union(*auth.ROTAS_DO_AGENTE.values())
    assert todas <= indice.keys(), todas - indice.keys()
    # Nenhuma permissão abre o que é decisão do curador, em rota nem em ferramenta.
    assert not [r for r in todas if indice[r] == {"curador"}]
    decide = {r for f in FERRAMENTAS.values() if f.tipo == "decisao" for r in f.rotas}
    assert not todas & decide

    captura, propoe, le = (agente(cliente, p, p) for p in ("capturar", "propor", "ler"))
    listas = {a["agente"]: ferramentas(cliente, a["token"]) for a in (captura, propoe, le)}
    basicas = {"proxima_tarefa", "devolver_tarefa", "minhas_capacidades", "receitas"}
    assert all(basicas <= nomes for nomes in listas.values())
    assert "ingerir_bruto" in listas["capturar"] and "propor_script" not in listas["capturar"]
    assert "propor_script" in listas["propor"] and "ficha_processo" not in listas["propor"]
    assert "classificar_processos" in listas["ler"] and "ingerir_bruto" not in listas["ler"]
    assert max(len(nomes) for nomes in listas.values()) <= 25  # lista curta, sem escolher perfil

    # Esconder não é autorizar: a rota também recusa, e diz o que ele pode.
    for a, metodo, rota in (
        (captura, "GET", "/v1/entidades"),
        (captura, "POST", "/v1/propostas"),
        (propoe, "GET", f"/v1/entidades/{CNJ}"),
        (le, "POST", "/v1/brutos"),
        (le, "GET", URL),
        (propoe, "GET", "/v1/auditoria"),
    ):
        r = cliente.http.request(metodo, rota, headers=headers(a), json={})
        assert r.status_code == 403, (a["agente"], rota, r.text)
        assert a["agente"] in r.json()["detail"]


def test_quem_e_e_o_que_pode(cliente: Cliente) -> None:
    a = agente(cliente, "rn", "capturar", "ler", fontes=["tjrn-*"], por_dia=50)
    eu = cliente.http.get("/v1/quem-sou", headers=headers(a)).json()
    assert (eu["papel"], eu["nome"], eu["fontes"], eu["por_dia"]) == (
        "agente",
        "rn",
        ["tjrn-*"],
        50,
    )
    c = json.loads(chamar(cliente, a, "minhas_capacidades"))
    assert c["permissoes"] == ["capturar", "ler"] and "aviso" in c["validade"]
    guia = rpc(
        cliente,
        a,
        "initialize",
        protocolVersion="2025-06-18",
        capabilities={},
        clientInfo={"name": "t", "version": "1"},
    ).json()["result"]["instructions"]
    assert "proxima_tarefa" in guia and "/parsers.py" not in guia
    assert citadas(guia) <= ferramentas(cliente, a["token"])


def test_criar_mudar_e_revogar(cliente: Cliente) -> None:
    for corpo in (
        {"agente": "x"},
        {"agente": "x", "permissoes": ["mandar"]},
        {"agente": "x", "cliente": "acme", "permissoes": ["ler"]},
        {"cliente": "acme", "permissoes": ["ler"]},
        {"agente": "x", "permissoes": ["ler"], "pedidos": "direto"},
        {"agente": "Com Espaço", "permissoes": ["ler"]},
        {},
    ):
        assert cliente.post(URL, json=corpo).status_code == 422, corpo
    assert cliente.post(URL, "ia", json={"agente": "x", "permissoes": ["ler"]}).status_code == 403
    a = agente(cliente, "x", "ler")
    assert cliente.post(URL, json={"agente": "x", "permissoes": ["ler"]}).status_code == 409

    # O de cliente continua separado: nome igual não se mistura, e a lista dele não mostra agente.
    acme = emitir(cliente, "x")
    lista = cliente.get(URL).json()
    assert [t["cliente"] for t in lista["ativos"]] == ["x"]
    assert [t["agente"] for t in lista["agentes"]] == ["x"] and a["token"] not in str(lista)

    def mudar(codigo: int, **corpo: Any) -> Any:
        return cliente.http.patch(
            f"{URL}/{codigo}", headers={"Authorization": f"Bearer {CURADOR}"}, json=corpo
        )

    from .conftest import TOKENS

    CURADOR = TOKENS["curador"]
    assert mudar(acme["id"], permissoes=["ler"]).status_code == 422
    assert mudar(a["id"], pedidos="direto").status_code == 422
    r = mudar(a["id"], permissoes=["capturar"], por_dia=3, fontes=["pje"]).json()
    assert (r["permissoes"], r["por_dia"], r["fontes"]) == (["capturar"], 3, ["pje"])
    assert "ingerir_bruto" in ferramentas(cliente, a["token"])  # vale na chamada seguinte
    r = mudar(a["id"], por_dia=0, fontes=[]).json()
    assert r["por_dia"] is None and r["fontes"] == [] and r["permissoes"] == ["capturar"]
    assert cliente.post(f"{URL}/{a['id']}/revogar").status_code == 200
    assert cliente.http.get("/v1/quem-sou", headers=headers(a)).status_code == 401


def test_limite_do_dia_e_fontes(cliente: Cliente) -> None:
    a = agente(cliente, "rn", "capturar", fontes=["tjrn-*"], por_dia=3)
    pedir(cliente, _cnj(1), _cnj(2))
    pedir(cliente, _cnj(3), sistema="esaj")
    # Só vê a fila das fontes dele, e não pega de outra nem pedindo pelo nome.
    assert proxima(cliente, a, sistema="esaj")["tarefa"] is None
    r = chamada(cliente, a, "/v1/pedidos:reservar", sistema="esaj")
    assert r.status_code == 403 and "esaj" in r.json()["detail"]
    t = proxima(cliente, a)["tarefa"]
    assert t["sistema"] == PJE and len(t["pedidos"]) == 2
    # Entregar o que pegou não gasta; o que ninguém pediu gasta, e só das fontes dele.
    [um, dois] = [p["entidade"] for p in t["pedidos"]]
    html = HTML.replace(CNJ, um)
    assert chamada(cliente, a, "/v1/brutos", chave=f"{PJE}:{um}:capa", conteudo=html).is_success
    fora = {"chave": f"esaj:{_cnj(8)}:capa", "conteudo": HTML.replace(CNJ, _cnj(8))}
    assert chamada(cliente, a, "/v1/brutos", **fora).status_code == 403
    avulsa = {"chave": f"{PJE}:{_cnj(9)}:capa", "conteudo": HTML.replace(CNJ, _cnj(9))}
    assert chamada(cliente, a, "/v1/brutos", **avulsa).is_success
    r = chamada(cliente, a, "/v1/brutos:lote", itens=[{**avulsa, "chave": f"{PJE}:{_cnj(7)}:capa"}])
    assert r.status_code == 429 and "restam 0" in r.json()["detail"]
    assert chamada(cliente, a, "/v1/tarefas:proxima").status_code == 429
    # O que já pegou continua podendo entregar.
    html = HTML.replace(CNJ, dois)
    assert chamada(cliente, a, "/v1/brutos", chave=f"{PJE}:{dois}:capa", conteudo=html).is_success
    cliente.processar()
    [eu] = cliente.get(URL).json()["agentes"]
    assert eu["hoje"] == {"pedidos": 2, "avulsas": 1}
    assert eu["em_30_dias"]["pedidos"] == {"pegos": 2, "entregues": 2, "sem_resposta": 0}
    assert eu["em_30_dias"]["capturas"] == {"total": 3, "nao_entendidas": 0}


def test_nome_na_reserva_e_do_agente(cliente: Cliente) -> None:
    """O ``worker`` que ele mandar não conta: senão um agente responderia pelo pedido do outro."""
    a, b = agente(cliente, "um"), agente(cliente, "dois")
    pedir(cliente, CNJ)
    r = chamada(cliente, a, "/v1/pedidos:reservar", sistema=PJE, worker="dois").json()
    [p] = r["pedidos"]
    assert executar(cliente, select(pedidos.c.reservado_por)) == [("agente:um",)]
    r = chamada(cliente, b, f"/v1/pedidos/{p['id']}/responder", resultado="inexistente")
    assert r.status_code == 409
    r = devolver(cliente, b, ids=[p["id"]], resultado="inexistente").json()
    assert "não está mais com você" in r["pedidos"][0]["recusado"]
    assert devolver(cliente, a, ids=[p["id"]], resultado="inexistente").json()["pedidos"][0][
        "estado"
    ]


def test_aviso_de_validade_e_oauth(cliente: Cliente) -> None:
    a = agente(cliente)
    executar(cliente, update(compartilhamentos).values(expira=int(time.time()) + 86_400 * 2))
    eu = cliente.http.get("/v1/quem-sou", headers=headers(a)).json()
    assert eu["dias_restantes"] <= 2 and eu["aviso"]
    assert "tokens_vencendo" in hoje(cliente)


# --- O motivo decide o que vem depois (D-177) ---------------------------------------------------


def _solicitar(c: Cliente, acesso: dict[str, Any], numero: str) -> None:
    corpo = {"numero": numero, "pecas": ["dados"]}
    r = c.http.post("/v1/solicitacoes", headers=headers(acesso), json=corpo)
    assert r.is_success, r.text
    executar(c, update(pedidos).values(sistema=PJE))


def _motivos(c: Cliente, acesso: dict[str, Any], numero: str) -> set[str | None]:
    r = c.http.get("/v1/solicitacoes", headers=headers(acesso)).json()
    assert all("captura" not in i for i in r["itens"])
    return {i.get("motivo") for i in r["itens"] if i["numero"] == numero}


def test_site_fora_do_ar_para_a_fonte_e_volta_sozinho(cliente: Cliente) -> None:
    acme = emitir(cliente, "acme", pedidos="direto")
    _solicitar(cliente, acme, CNJ)
    a = agente(cliente)
    t = proxima(cliente, a, n=1)["tarefa"]
    assert "de cliente" in t["por_que"]
    r = devolver(
        cliente, a, ids=[t["pedidos"][0]["id"]], resultado="fora_do_ar", motivo="503"
    ).json()
    [p] = r["pedidos"]
    assert p["estado"] == "aberto" and 0 < p["pausa"]["ate"] - time.time() <= 900
    # Ninguém mais tenta, e o pedido não gastou tentativa.
    n = proxima(cliente, a)
    assert n["tarefa"] is None and n["pausas"][0]["sistema"] == PJE
    r = cliente.post("/v1/pedidos:reservar", "robo", json={"sistema": PJE}).json()
    assert r["pedidos"] == [] and r["pausa"]["motivo"] == "fora_do_ar"
    assert executar(cliente, select(pedidos.c.tentativas).distinct()) == [(0,)]
    # O cliente lê o motivo em palavras, sem o sistema nem o erro.
    [motivo] = _motivos(cliente, acme, CNJ)
    assert motivo and "fora do ar" in motivo and "tentamos de novo" in motivo
    assert "503" not in motivo and PJE not in motivo
    visto = chamar(cliente, acme, "obter_processos", numeros=[CNJ])
    assert "fora do ar" in visto

    # Venceu a espera: volta a ser oferecido. Caiu de novo: a espera dobra.
    executar(cliente, update(pausas).values(ate=time.time() - 1))
    t = proxima(cliente, a, n=1)["tarefa"]
    r = devolver(cliente, a, ids=[t["pedidos"][0]["id"]], resultado="fora_do_ar").json()
    assert 900 < r["pedidos"][0]["pausa"]["ate"] - time.time() <= 1800
    assert "fonte_fora_do_ar" not in hoje(cliente)
    executar(cliente, update(pausas).values(desde=time.time() - 2 * 86_400))
    assert hoje(cliente)["fonte_fora_do_ar"]["argumentos"] == {"reabrir": [f"pausa:{PJE}"]}

    # Uma entrega daquela fonte mostra que ela voltou.
    cliente.enviar(CAPA, HTML, motor=PJE)
    cliente.processar()
    assert executar(cliente, select(pausas.c.sistema)) == []


def test_dois_avisos_da_mesma_queda_contam_um(cliente: Cliente) -> None:
    a, b = agente(cliente, "a"), agente(cliente, "b")
    pedir(cliente, _cnj(1), _cnj(2))
    ta, tb = proxima(cliente, a, n=1)["tarefa"], proxima(cliente, b, n=1)["tarefa"]
    for quem, t in ((a, ta), (b, tb)):
        devolver(cliente, quem, ids=[t["pedidos"][0]["id"]], resultado="fora_do_ar")
    assert executar(cliente, select(pausas.c.falhas)) == [(1,)]


def test_login_vencido_espera_alguem(cliente: Cliente) -> None:
    acme = emitir(cliente, "acme", pedidos="direto")
    _solicitar(cliente, acme, CNJ)
    a, b = agente(cliente, "a"), agente(cliente, "b", fontes=["esaj"])
    t = proxima(cliente, a)["tarefa"]
    ids = [p["id"] for p in t["pedidos"]]
    devolver(cliente, a, ids=ids, resultado="login_vencido", motivo="senha recusada")
    assert proxima(cliente, a)["pausas"][0]["ate"] is None
    assert _motivos(cliente, acme, CNJ) == {"estamos renovando o nosso acesso a este tribunal"}
    item = hoje(cliente)["login_vencido"]
    assert item["prioridade"] == 1 and PJE in item["titulo"]
    # Quem não atende a fonte não a reabre.
    assert devolver(cliente, b, reabrir=[f"pausa:{PJE}"]).status_code == 403
    r = cliente.post("/v1/tarefas:devolver", json=item["argumentos"]).json()
    assert r["reabertas"] == 1 and proxima(cliente, a)["tarefa"]["pedidos"]


@pytest.mark.parametrize(
    ("resultado", "estado", "gasta"),
    [("erro", "aberto", 1), ("devolvido", "aberto", 0), ("sem_acesso", "sem_acesso", 0)],
)
def test_os_outros_motivos(cliente: Cliente, resultado: str, estado: str, gasta: int) -> None:
    a = agente(cliente)
    pedir(cliente, CNJ)
    [p] = proxima(cliente, a)["tarefa"]["pedidos"]
    [r] = devolver(cliente, a, ids=[p["id"]], resultado=resultado).json()["pedidos"]
    assert r["estado"] == estado
    assert executar(cliente, select(pedidos.c.tentativas)) == [(gasta,)]


def test_robo_modelo_para_na_primeira_queda(cliente: Cliente, capsys: Any) -> None:
    from .conftest import TOKENS

    pedir(cliente, _cnj(1), _cnj(2), _cnj(3))
    tentados = []

    def captura(numero: str, *_: Any) -> Any:
        tentados.append(numero)
        raise robo.ForaDoAr("503")

    r = robo.Robo("http://x", TOKENS["robo"], PJE, captura, http=cliente.http)
    assert r.uma_volta() and len(tentados) == 1
    assert executar(cliente, select(pedidos.c.estado, pedidos.c.tentativas).distinct()) == [
        ("aberto", 0)
    ]
    assert r.uma_volta() and len(tentados) == 1  # parada: nada vem


# --- A próxima tarefa (D-178) -----------------------------------------------------------------


def test_ordem_do_que_vale_mais(cliente: Cliente) -> None:
    a = agente(cliente, "tudo", "capturar", "propor", "ler")
    assert proxima(cliente, a) == {"tarefa": None}
    em_disputa(cliente)
    grupo = grupo_novo(cliente, f"{PJE}:{_cnj(50)}:capa", HTML_NOVO.replace(CNJ, _cnj(50)))
    pedir(cliente, _cnj(1))
    acme = emitir(cliente, "acme", pedidos="direto")
    corpo = {"numero": _cnj(2), "pecas": ["peticao_inicial"]}
    cliente.http.post("/v1/solicitacoes", headers=headers(acme), json=corpo)
    executar(cliente, update(pedidos).where(pedidos.c.entidade == _cnj(2)).values(sistema="esaj"))
    ordem = []
    while t := proxima(cliente, a)["tarefa"]:
        ordem.append((t["tipo"], t["chave"]))
        assert t["por_que"] and t["como"]
        if t["tipo"] == "parser":
            assert t["amostras"] and t["schema"] and t["grupo_id"] == grupo
            assert f"--grupo {grupo}" in t["como"][0]
            devolver(cliente, a, chave=t["chave"], motivo="layout ilegível")
        if t["tipo"] == "leitura":
            assert t["processos"][0]["perguntas"]
            break
    assert ordem == [
        ("pedidos", "pedidos:esaj"),
        ("parser", f"grupo:{grupo}"),
        ("pedidos", f"pedidos:{PJE}"),
        ("leitura", "leitura"),
    ]
    # A devolvida aparece para o curador com o motivo, e só ele a põe de volta.
    item = hoje(cliente)["tarefas_devolvidas"]
    assert item["exemplos"][0]["motivo"] == "layout ilegível"
    assert devolver(cliente, a, reabrir=[f"grupo:{grupo}"]).status_code == 403
    assert proxima(cliente, a, tipo="parser")["tarefa"] is None
    assert cliente.post("/v1/tarefas:devolver", json=item["argumentos"]).json()["reabertas"] == 1
    assert proxima(cliente, a, tipo="parser")["tarefa"]["grupo_id"] == grupo


def test_dois_agentes_nao_fazem_o_mesmo(cliente: Cliente) -> None:
    nomes = [f"a{i}" for i in range(4)]
    todos = [agente(cliente, n, "capturar", "propor") for n in nomes]
    grupo_novo(cliente)
    pedir(cliente, *[_cnj(i) for i in range(1, 9)])
    pegos: list[int] = []
    parsers: list[str] = []

    def trabalhar(a: dict[str, Any]) -> None:
        for tipo in ("pedidos", "parser"):
            t = proxima(cliente, a, tipo=tipo, n=2)["tarefa"]
            if t and tipo == "pedidos":
                pegos.extend(p["id"] for p in t["pedidos"])
            elif t:
                parsers.append(t["chave"])

    fios = [threading.Thread(target=trabalhar, args=(a,)) for a in todos]
    for f in fios:
        f.start()
    for f in fios:
        f.join()
    assert len(pegos) == len(set(pegos)) == 8
    assert len(parsers) == 1
    # Quem está com ela e caiu recebe a mesma de volta; vencido o prazo, qualquer um pega.
    [dono] = executar(cliente, select(tarefas.c.quem))[0]
    meu = todos[nomes.index(dono.removeprefix("agente:"))]
    outro = next(a for a in todos if a is not meu)
    assert proxima(cliente, meu, tipo="parser")["tarefa"]["chave"] == parsers[0]
    assert proxima(cliente, outro, tipo="parser")["tarefa"] is None
    assert devolver(cliente, outro, chave=parsers[0], motivo="x").status_code == 409
    executar(cliente, update(tarefas).values(ate=time.time() - 1))
    assert proxima(cliente, outro, tipo="parser")["tarefa"]["chave"] == parsers[0]


def test_so_o_que_o_acesso_permite(cliente: Cliente) -> None:
    grupo_novo(cliente)
    pedir(cliente, _cnj(1))
    propoe = agente(cliente, "p", "propor")
    assert proxima(cliente, propoe)["tarefa"]["tipo"] == "parser"
    assert chamada(cliente, propoe, "/v1/tarefas:proxima", tipo="pedidos").status_code == 403
    assert devolver(cliente, propoe, ids=[1], resultado="erro").status_code == 403
    longe = agente(cliente, "q", "propor", fontes=["esaj"])
    assert proxima(cliente, longe)["tarefa"] is None
    # O token de robô também usa: só pedidos.
    r = cliente.post("/v1/tarefas:proxima", "robo", json={}).json()
    assert r["tarefa"]["tipo"] == "pedidos"
    for corpo in ({}, {"ids": [1]}, {"resultado": "erro"}, {"chave": "grupo:1"}):
        assert devolver(cliente, propoe, **corpo).status_code == 422, corpo


def test_leitura_entregue_sai_da_fila(cliente: Cliente) -> None:
    em_disputa(cliente)
    a = agente(cliente, "leitor", "ler", por_dia=5)
    t = json.loads(chamar(cliente, a, "proxima_tarefa", n=1))["tarefa"]
    [p] = t["processos"]
    assert t["tipo"] == "leitura" and p["perguntas"]
    outro = agente(cliente, "outro", "ler")
    t2 = proxima(cliente, outro, n=1)["tarefa"]
    assert t2 is None or t2["processos"][0]["numero"] != p["numero"]
    itens = [{"numero": p["numero"], "sem_achados": True}]
    r = json.loads(chamar(cliente, a, "classificar_processos", itens=itens, aplicar=True))
    assert r["gravado"]
    executar(cliente, tarefas.delete())
    vistos = {
        i["numero"] for t in [proxima(cliente, a, n=50)["tarefa"]] if t for i in t["processos"]
    }
    assert p["numero"] not in vistos
    [eu, _] = sorted(cliente.get(URL).json()["agentes"], key=lambda x: x["agente"] != "leitor")
    assert eu["hoje"] == {"leituras": 1}


def test_fonte_que_piorou_vira_tarefa(cliente: Cliente, monkeypatch: Any) -> None:
    _base(cliente)
    from datalake import notas

    [bid, script] = executar(
        cliente, select(brutos.c.id, brutos.c.script).where(brutos.c.tipo == "capa").limit(1)
    )[0]
    campos = [{"campo": "classe", "pct": 10, "antes": 100, "caiu": True}]
    piorou = {
        "fonte": PJE,
        "nota": 3.0,
        "antes": 9.0,
        "piorou": True,
        "por_que": ["classe: 10%, eram 100%"],
        "tipos": [{"tipo": "capa", "campos": campos, "parsers": [f"{script}@1"]}],
    }

    async def notas_de_teste(*_: Any, **__: Any) -> dict[str, Any]:
        return {"dias": 30, "consultado_em": time.time(), "piorou": 1, "itens": [piorou]}

    monkeypatch.setattr(notas, "por_fonte", notas_de_teste)
    t = proxima(cliente, agente(cliente, "p", "propor"))["tarefa"]
    assert (t["tipo"], t["chave"], t["script"]) == ("fonte", f"fonte:{PJE}", script)
    assert bid in [a["id"] for a in t["parser"]["amostras"]] and "10%" in t["por_que"]


# --- O conserto na máquina do agente (D-179) ----------------------------------------------------


@pytest.fixture
def na_maquina(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    def entrar(a: dict[str, Any]) -> Path:
        pasta = tmp_path / "maquina"
        pasta.mkdir(exist_ok=True)
        monkeypatch.chdir(pasta)
        monkeypatch.setenv("DATALAKE_URL", "http://localhost")
        monkeypatch.setenv("DATALAKE_TOKEN", a["token"])
        return pasta

    return entrar


def test_conserto_do_inicio_ao_fim(cliente: Cliente, na_maquina: Any, capsys: Any) -> None:
    grupo = grupo_novo(cliente)
    a = agente(cliente, "p", "propor", "ler")
    pasta = na_maquina(a) / "reparo"

    def rodar(*args: str) -> tuple[int, str]:
        codigo = parsers.main(list(args), cliente.http)
        return codigo, "".join(capsys.readouterr())

    assert rodar("testar")[0] == 2
    codigo, saida = rodar("baixar")
    assert codigo == 0 and "nenhum parser entende" in saida
    [caso] = (pasta / "casos").glob("pendente-*")
    assert CNJ in caso.read_text("utf-8") and (pasta / ".gitignore").read_text() == "*\n"
    codigo, saida = rodar("testar")
    assert codigo == 1 and "não reconhece" in saida and "Ainda não" in saida
    assert rodar("enviar", "--nome", "capa_local")[0] == 2
    assert "já tem um reparo" in rodar("baixar")[1]
    (pasta / "parser.py").write_text(SCRIPT_NOVO, "utf-8")
    codigo, saida = rodar("testar")
    assert codigo == 0 and "Pronto para enviar" in saida, saida
    codigo, saida = rodar("enviar", "--nome", "capa_local")
    assert codigo == 0 and "Agora o curador decide" in saida, saida
    [p] = cliente.get("/v1/propostas").json()["propostas"]
    assert (p["autor"], p["grupo_id"], p["estado"]) == ("agente:p", grupo, "avaliada")
    # Com proposta esperando, o grupo não é trabalho para mais ninguém.
    assert proxima(cliente, a, tipo="parser")["tarefa"] is None
    corpo = {"motivo": "ok"}
    assert cliente.post(f"/v1/propostas/{p['id']}/aprovar", json=corpo).is_success
    [eu] = cliente.get(URL).json()["agentes"]
    assert eu["em_30_dias"]["propostas"] == {"enviadas": 1, "aprovadas": 1, "recusadas": 0}


def test_o_teste_local_ve_a_perda(cliente: Cliente, na_maquina: Any, capsys: Any) -> None:
    _base(cliente)
    script = executar(cliente, select(brutos.c.script).where(brutos.c.tipo == "capa").limit(1))[0][
        0
    ]
    pasta = na_maquina(agente(cliente, "p", "propor", "ler")) / "reparo"
    assert parsers.main(["baixar", "--script", script], cliente.http) == 0
    casos = [c.name for c in (pasta / "casos").iterdir()]
    assert any(c.startswith("em_uso-") for c in casos)
    assert any(c.startswith("exemplo-") for c in casos)
    r = parsers.testar(pasta)
    assert {c["situacao"] for c in r["casos"]} == {"igual"} and not r["pronto"]
    assert "aumente VERSAO" in r["avisos"][0]
    codigo = (pasta / "parser.py").read_text("utf-8")
    sem_classe = (
        "\n_antes = extrai\nVERSAO += 1\ndef extrai(item):\n"
        "    d = _antes(item)\n    d.pop('classe', None)\n    return d\n"
    )
    (pasta / "parser.py").write_text(codigo + sem_classe, "utf-8")
    r = parsers.testar(pasta)
    assert not r["pronto"] and {c["situacao"] for c in r["casos"]} == {"perdeu"}
    assert "classe" in r["casos"][0]["perdeu"]
    capsys.readouterr()
    assert parsers.main(["enviar"], cliente.http) == 2
    assert "não enviei" in "".join(capsys.readouterr())
    assert cliente.get("/v1/propostas").json()["propostas"] == []


def test_kit_mascarado_para_quem_nao_le(cliente: Cliente) -> None:
    grupo = grupo_novo(cliente)
    url = f"/v1/operacao/kit?grupo_id={grupo}"
    sem, com = agente(cliente, "s", "propor"), agente(cliente, "c", "propor", "ler")
    k = cliente.http.get(url, headers=headers(sem)).json()
    assert k["mascarado"] and CNJ not in str(k["casos"]) and "MARIA" not in str(k["casos"])
    assert CNJ in str(cliente.http.get(url, headers=headers(com)).json()["casos"])
    rastro = cliente.get("/v1/auditoria?acao=baixar_kit").text
    assert '"original":false' in rastro.replace(" ", "") and f"grupo:{grupo}" in rastro
    assert cliente.http.get(url, headers=headers(agente(cliente, "r"))).status_code == 403
    assert cliente.get("/v1/operacao/kit", "supervisor").status_code == 403
    assert cliente.get("/v1/operacao/kit?grupo_id=999").status_code == 404
    assert cliente.get("/v1/operacao/kit?script=nao_existe").status_code == 404
    assert cliente.get("/v1/operacao/kit").status_code == 422


def test_o_programa_e_servido_e_explicado(cliente: Cliente) -> None:
    assert cliente.http.get("/parsers.py").text.startswith("# /// script")
    assert "/parsers.py" in cliente.http.get("/llms.txt").text
    assert cliente.http.get("/integracoes.json").json()["parsers_locais"] == "/parsers.py"


def test_fixture_do_pacote_continua_aprovada_no_programa(tmp_path: Path) -> None:
    """O teste local e o do serviço dizem o mesmo sobre um caso aprovado."""
    from datalake.reparo import LIMPEZA

    pacote = Path(__file__).parent.parent / "pacotes" / "juridico" / "scripts"
    nome = "pje_capa_html"
    codigo = (pacote / f"{nome}.py").read_text("utf-8")
    (tmp_path / "casos").mkdir()
    for arquivo, texto in (
        ("parser.py", codigo),
        ("limpeza.py", LIMPEZA),
        ("schema.json", "null"),
        ("casos/exemplo-basico.html", fixture_texto(f"{nome}/caso_basico.html")),
        ("casos/exemplo-basico.esperado", fixture_texto(f"{nome}/caso_basico.esperado.json")),
    ):
        (tmp_path / arquivo).write_text(texto, "utf-8")
    [caso] = parsers.testar(tmp_path)["casos"]
    assert caso["situacao"] in ("igual", "mudou") and not caso["erro"] and "perdeu" not in caso
