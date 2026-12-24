"""Ninguém fica sem saída: o que cada token vê, o próximo passo de cada erro, pedidos em lote e
o aviso de que o pedido terminou (D-107 e D-108)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import insert, text

from datalake import receitas
from datalake.api.compartilhar import MAX_LOTE
from datalake.api.declaracao import FERRAMENTAS, PERFIS, do_perfil
from datalake.api.entradas import SINAIS_CLIENTE_POR_DIA
from datalake.api.instrucoes import guia
from datalake.config import Settings
from datalake.db import current_revision, make_sync_engine, migrate
from datalake.schema import pedidos as fila
from datalake.schema import solicitacoes

from .conftest import TOKENS, Cliente
from .test_compartilhamentos import FILA, headers, rpc
from .test_consumo_cliente import abertos, emitir, pedir, visao
from .test_esteira import CAPA, CNJ, HTML
from .test_mcp import ACEITA, OUTRO, _base, _ferramenta, _rpc

LOTE = FILA + ":lote"
DECIDIR = FILA + ":decidir"
FORA = "0000001-13.2024.8.20.0001"
INICIAR = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "teste", "version": "0"},
}


def _cnj(sequencial: int) -> str:
    resto = "20248200001"
    dv = 98 - int(f"{sequencial:07d}{resto}00") % 97
    return f"{sequencial:07d}-{dv:02d}.2024.8.20.0001"


def chamar(c: Cliente, acesso: dict[str, Any], nome: str, **args: Any) -> str:
    r = rpc(c, acesso, "tools/call", name=nome, arguments=args)
    texto: str = r.json()["result"]["content"][0]["text"]
    return texto


def ferramentas(c: Cliente, token: str, perfil: str = "") -> set[str]:
    r = c.http.post(
        "/mcp" + (f"?perfil={perfil}" if perfil else ""),
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={**ACEITA, "Authorization": f"Bearer {token}"},
    )
    return {t["name"] for t in r.json()["result"]["tools"]}


def citadas(texto: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", texto)) & set(FERRAMENTAS)


def eventos(c: Cliente, h: dict[str, str], **filtros: Any) -> list[dict[str, Any]]:
    r = c.http.get("/v1/eventos", headers=h, params={"tipo": "pedido_concluido", **filtros})
    assert r.status_code == 200, r.text
    itens: list[dict[str, Any]] = r.json()["itens"]
    return itens


def responder(c: Cliente, numero: str, resultado: str, sistema: str = "pje") -> None:
    aberto = next(
        p
        for p in c.get("/v1/pedidos", "ia").json()["pedidos"]
        if p["entidade"] == numero and p["estado"] in ("aberto", "reservado")
    )
    r = c.post(
        f"/v1/pedidos/{aberto['id']}/responder",
        "robo",
        json={"resultado": resultado, "sistema": sistema},
    )
    assert r.status_code == 200, r.text


# --- O que cada token vê (D-107) --------------------------------------------------------------


@pytest.mark.parametrize("papel", ["ia", "curador", "robo", "supervisor", "leitor_a"])
def test_lista_e_a_do_token(cliente: Cliente, papel: str) -> None:
    pode = set(cliente.get("/v1/capacidades", papel).json()["ferramentas"])
    # O cliente começa pelo essencial (D-142); a equipe, pela curadoria (D-167).
    padrao = {"leitor_a": "essencial", "ia": "curadoria", "curador": "curadoria"}
    assert ferramentas(cliente, TOKENS[papel]) == pode & do_perfil(padrao.get(papel, "completo"))
    assert ferramentas(cliente, TOKENS[papel], "completo") == pode


def test_quem_cura_nao_ve_o_que_e_so_do_cliente(cliente: Cliente) -> None:
    """E o inverso: a lista curta não tira nada de quem usava."""
    ia, curador = (ferramentas(cliente, TOKENS[p], "completo") for p in ("ia", "curador"))
    assert set(FERRAMENTAS) - curador == {"amostras_recentes", "solicitar_captura"}
    assert {"ingerir_bruto", "propor_script", "decidir_solicitacao", "testar_script"} <= ia
    assert not {"decidir_proposta", "criar_compartilhamento"} & ia


def test_esconder_nao_e_autorizar(cliente: Cliente) -> None:
    """Ferramenta fora da lista continua respondendo pela rota: 403 com o próximo passo."""
    texto = _ferramenta(cliente, "ia", "criar_compartilhamento", cliente="x")
    assert "Sem permissão" in texto and "minhas_capacidades" in texto


def test_a_equipe_comeca_leve_e_alcanca_o_resto(cliente: Cliente) -> None:
    """Sem perfil vem o dia a dia, com a captura na máquina local; o resto responde pelo nome."""
    cliente.enviar("tjrn-pje-1g:0800001-02.2024.8.20.0001:capa", "<html>formato novo</html>")
    cliente.processar()
    vistas = ferramentas(cliente, TOKENS["ia"])
    todas = ferramentas(cliente, TOKENS["ia"], "completo")
    dia_a_dia = {"o_que_fazer_hoje", "capturas_pendentes", "coletores", "proxima_tarefa"}
    assert dia_a_dia <= vistas < todas
    assert "listar_referencias" in todas - vistas
    assert "Sem permissão" not in _ferramenta(cliente, "ia", "listar_referencias")
    # A fila do dia aponta ferramenta de parser: diz onde ela aparece, e só quando não aparece.
    pedido = {"name": "o_que_fazer_hoje", "arguments": {}}
    for perfil, avisa in (("", True), ("parsers", False)):
        r = _rpc(cliente, "ia", "tools/call", pedido, perfil).json()["result"]["content"][0]["text"]
        assert "preparar_reparo(" in r and ("(aparece em /mcp?perfil=parsers)" in r) is avisa
    texto = _rpc(cliente, "ia", "initialize", INICIAR).json()["result"]["instructions"]
    assert "perfil=parsers" in texto and "perfil=completo" in texto


def test_perfil_encurta_sem_ampliar(cliente: Cliente) -> None:
    _base(cliente)
    todas = ferramentas(cliente, TOKENS["ia"], "completo")
    for nome in PERFIS:
        conjunto = do_perfil(nome)
        assert conjunto <= set(FERRAMENTAS), nome
        assert ferramentas(cliente, TOKENS["ia"], nome) == todas & conjunto
    a = emitir(cliente)
    completo = ferramentas(cliente, a["token"], "completo")
    assert ferramentas(cliente, a["token"], "parsers") <= completo
    r = cliente.http.post(
        "/mcp?perfil=errado",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={**ACEITA, "Authorization": f"Bearer {TOKENS['ia']}"},
    )
    assert r.status_code == 400 and "curadoria" in r.json()["detail"]
    # Sem token, o perfil não muda a resposta: 401 antes de tudo.
    assert cliente.http.post("/mcp?perfil=errado", json={}, headers=ACEITA).status_code == 401


def test_instrucoes_so_citam_o_que_existe_para_o_token(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    texto = rpc(cliente, a, "initialize", **INICIAR).json()["result"]["instructions"]
    assert citadas(texto) and citadas(texto) <= ferramentas(cliente, a["token"])
    assert "propor_script" not in texto and "obter_processos" in texto
    da_equipe = _rpc(cliente, "ia", "initialize", INICIAR).json()["result"]["instructions"]
    assert "casos_para_ia" in da_equipe and len(texto) < len(da_equipe) * 0.7
    # O leitor do ambiente também é cliente.
    leitor = _rpc(cliente, "leitor_a", "initialize", INICIAR).json()["result"]["instructions"]
    assert leitor == texto
    for perfil in PERFIS:
        assert citadas(guia(False, perfil)) <= do_perfil(perfil), perfil
    completo_dele = citadas(guia(True, "completo"))
    assert completo_dele <= ferramentas(cliente, a["token"], "completo") | {"reportar_problema"}


def test_guia_do_mcp_acompanha_o_token(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente)
    uri = "datalake://guias/operacao"
    do_cliente = rpc(cliente, a, "resources/read", uri=uri).json()["result"]["contents"][0]["text"]
    da_ia = _rpc(cliente, "ia", "resources/read", {"uri": uri}).json()["result"]["contents"][0]
    assert do_cliente == guia(True, "essencial") and da_ia["text"] == guia(False, "curadoria")


# --- O próximo passo de cada erro -------------------------------------------------------------


def test_fora_da_carteira_ensina_a_pedir(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, solicitar=True)
    de_outro = chamar(cliente, a, "ficha_processo", numero=OUTRO)
    assert f'solicitar_captura(numeros=["{OUTRO}"])' in de_outro
    # Existir na base de outro cliente e não existir dão a mesma resposta, no MCP e na API.
    inexistente = chamar(cliente, a, "ficha_processo", numero=FORA)
    assert inexistente == de_outro.replace(OUTRO, FORA)
    corpos = [
        cliente.http.get(f"/v1/entidades/{n}", headers=headers(a)).json() for n in (OUTRO, FORA)
    ]
    assert corpos[0] == corpos[1] and "/v1/processos" in corpos[0]["proximo_passo"]
    # Sem direito a pedir, não sugere o que daria 403.
    b = emitir(cliente, "b")
    assert "solicitar_captura" not in chamar(cliente, b, "ficha_processo", numero=CNJ)
    corpo = cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(b)).json()
    assert corpo == {"detail": "nada publicado para esta entidade"}


def test_seguir_o_proximo_passo_funciona(cliente: Cliente) -> None:
    """O agente copia a sugestão do erro e ela é aceita como veio."""
    _base(cliente)
    a = emitir(cliente, solicitar=True)
    erro = chamar(cliente, a, "ficha_processo", numero=FORA)
    achado = re.search(r'solicitar_captura\(numeros=\["([^"]+)"\]\)', erro)
    assert achado
    r = json.loads(chamar(cliente, a, "solicitar_captura", numeros=[achado[1]]))
    assert r["contagem"] == {"em_analise": 1}
    assert chamar(cliente, a, "obter_processos", numeros=FORA).startswith(
        f"{FORA}: aguardando a equipe"
    )
    # Já pedido: o mesmo erro agora manda esperar, e não pedir de novo.
    assert "sem pedir de novo" in chamar(cliente, a, "ficha_processo", numero=FORA)


def test_numero_incompleto_ou_trocado(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, solicitar=True)
    curto = chamar(cliente, a, "ficha_processo", numero=CNJ[:7])
    assert f'buscar_processos(q="{CNJ[:7]}")' in curto
    assert CNJ in chamar(cliente, a, "buscar_processos", q=CNJ[:7])
    digito = "0" if FORA[8] != "0" else "1"
    trocado = FORA[:8] + digito + FORA[9:]
    assert "verificador" in chamar(cliente, a, "ficha_processo", numero=trocado)
    h = headers(a)
    for numero, motivo in (("123", "20 dígitos"), (trocado, "CNJ inválido")):
        r = cliente.http.post(FILA, headers=h, json={"numero": numero})
        assert r.status_code == 422 and motivo in r.json()["detail"]


def test_ia_sem_publicacao_olha_pendencias(cliente: Cliente) -> None:
    assert "pendencias" in _ferramenta(cliente, "ia", "ficha_processo", numero=FORA)


# --- Pedir vários (D-107) ---------------------------------------------------------------------


def test_lote_aproveita_o_que_da(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, solicitar=True))
    novos = [_cnj(n) for n in (11, 12)]
    corpo = {"numeros": [novos[0], "123", novos[1].replace("-", ""), novos[0]], "pecas": ["dados"]}
    r = cliente.http.post(LOTE, headers=h, json=corpo)
    assert r.status_code == 202, r.text
    dados = r.json()
    assert dados["contagem"] == {"em_analise": 2, "invalido": 1}  # o repetido conta uma vez
    assert [i["numero"] for i in dados["itens"]] == [novos[0], "123", novos[1]]
    assert "20 dígitos" in dados["itens"][1]["motivo"]
    assert cliente.http.post(LOTE, headers=h, json=corpo).json() == dados  # repetir é seguro
    # Cada item é igual à resposta do pedido avulso.
    assert pedir(cliente, h, novos[0], "dados") == dados["itens"][0]


def test_lote_direto_chega_aos_robos_e_a_carteira(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    numeros = [_cnj(n) for n in (21, 22, 23)]
    r = json.loads(chamar(cliente, a, "solicitar_captura", numeros=numeros, pecas=["dados"]))
    assert r["contagem"] == {"capturando": 3}
    assert abertos(cliente) == sorted((n, p) for n in numeros for p in ("capa", "movimentos"))
    recusa = chamar(cliente, a, "solicitar_captura", numeros=numeros, numero=FORA)
    assert "Use numeros sozinho" in recusa


def test_lote_errado_nao_grava_nada(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    for corpo in (
        {"numeros": [FORA], "pecas": ["inventada"]},
        {"numeros": [FORA], "pecas": ["dados"], "etiqueta": "cliente_b"},
        {"numeros": [], "pecas": ["dados"]},
        {"numeros": [FORA] * (MAX_LOTE + 1)},
        {"numeros": [FORA], "publicacao": {}},
    ):
        assert cliente.http.post(LOTE, headers=h, json=corpo).status_code == 422, corpo
    assert not cliente.get(FILA, "ia").json()["itens"] and not abertos(cliente)


def test_lote_respeita_o_teto_diario(cliente: Cliente) -> None:
    _base(cliente)
    cliente.servicos.settings.solicitacoes_diretas_por_dia = 2
    h = headers(emitir(cliente, pedidos="direto"))
    numeros = [_cnj(n) for n in (31, 32)]
    r = cliente.http.post(LOTE, headers=h, json={"numeros": numeros, "pecas": ["dados"]}).json()
    assert r["contagem"] == {"capturando": 1, "em_analise": 1}
    assert "limite diário" in r["itens"][1]["aviso"]
    assert {n for n, _ in abertos(cliente)} == {numeros[0]}


def test_lote_so_para_quem_pode_pedir(cliente: Cliente) -> None:
    _base(cliente)
    corpo = {"numeros": [FORA], "pecas": ["dados"]}
    sem = headers(emitir(cliente))
    assert cliente.http.post(LOTE, headers=sem, json=corpo).status_code == 403
    assert cliente.post(LOTE, "robo", json=corpo).status_code == 403
    assert cliente.post(LOTE, "ia", json=corpo).status_code == 403


# --- Listar e decidir -------------------------------------------------------------------------


def _pendurar(c: Cliente, cliente: str, n: int) -> None:
    with make_sync_engine(c.servicos.settings).begin() as conn:
        conn.execute(
            insert(solicitacoes),
            [
                {
                    "cliente": cliente,
                    "numero": _cnj(100 + i),
                    "peca": "capa",
                    "estado": "pendente",
                    "criado_em": 1_700_000_000 + i,
                }
                for i in range(n)
            ],
        )


def test_paginacao_antiga_continua_e_a_nova_nao_pula(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente)
    h = headers(a)
    _pendurar(cliente, "a", 45)
    _pendurar(cliente, "b", 3)

    def ids(**p: Any) -> tuple[list[int], int | None]:
        r = cliente.http.get(FILA, headers=h, params=p).json()
        return [i["id"] for i in r["itens"]], r["proximo"]

    # Contrato da 0.6.0: 20 por vez, do mais antigo para o mais novo, com depois_de.
    antiga, _ = ids()
    assert antiga == list(range(1, 21))
    assert ids(depois_de=40)[0] == [41, 42, 43, 44, 45]
    vistos: list[int] = []
    cursor: dict[str, int] = {}
    while True:
        pagina, proximo = ids(recentes="true", **cursor)
        vistos += pagina
        if proximo is None:
            break
        cursor = {"antes_de": proximo}
    assert vistos == list(range(45, 0, -1))
    # No MCP, sem argumento vem o mais novo; com depois_de, como antes.
    mcp = json.loads(chamar(cliente, a, "listar_solicitacoes"))
    assert [i["id"] for i in mcp["itens"]] == list(range(45, 25, -1)) and mcp["proximo"] == 26
    assert mcp["itens"][0]["pedido_em"].startswith("2023-11-14T")
    mcp = json.loads(chamar(cliente, a, "listar_solicitacoes", depois_de=43))
    assert [i["id"] for i in mcp["itens"]] == [44, 45]


def test_filtro_por_numero_nao_mostra_o_de_outro(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente))
    _pendurar(cliente, "b", 2)
    filtro = {"numero": _cnj(100)}
    assert not cliente.http.get(FILA, headers=h, params=filtro).json()["itens"]
    assert len(cliente.get(FILA, "ia", params=filtro).json()["itens"]) == 1


def test_decidir_varios(cliente: Cliente) -> None:
    _base(cliente)
    a = headers(emitir(cliente, solicitar=True))
    numeros = [_cnj(n) for n in (41, 42)]
    ids = [pedir(cliente, a, n, "peticao_inicial")["id"] for n in numeros]
    corpo = {"ids": [*ids, ids[0], 9999], "acao": "encaminhar", "liberar": True}
    assert cliente.http.post(DECIDIR, headers=a, json=corpo).status_code == 403
    r = cliente.post(DECIDIR, "ia", json=corpo).json()
    assert [d["id"] for d in r["decididos"]] == ids and all(d["pedido_id"] for d in r["decididos"])
    assert [e["id"] for e in r["erros"]] == [9999]
    assert abertos(cliente) == [(n, "peticao_inicial") for n in numeros]
    assert len(cliente.get(DECIDIR.replace(":decidir", ""), "ia").json()["itens"]) == 2


def test_decidir_varios_com_etiqueta_em_duvida(cliente: Cliente) -> None:
    """Cliente com duas etiquetas: o erro volta por item e nada fica pela metade."""
    _base(cliente)
    visao(cliente, "a", "cliente_a2")
    a = headers(emitir(cliente, solicitar=True))
    b = headers(emitir(cliente, "b", solicitar=True))
    de_a = pedir(cliente, a, FORA, "peticao_inicial")["id"]
    de_b = pedir(cliente, b, FORA, "peticao_inicial")["id"]
    r = json.loads(
        _ferramenta(cliente, "ia", "decidir_solicitacao", codigos=[de_a, de_b], liberar=True)
    )
    assert [e["id"] for e in r["erros"]] == [de_a] and [d["id"] for d in r["decididos"]] == [de_b]
    assert cliente.http.get(FILA, headers=a).json()["itens"][0]["situacao"] == "em_analise"
    assert "codigo ou codigos" in _ferramenta(cliente, "ia", "decidir_solicitacao")


# --- O pedido terminou (D-108) ----------------------------------------------------------------


def test_captura_avisa_so_quem_pediu(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    h = headers(a)
    # b também vê o processo, mas não pediu.
    visao(cliente, "b", "cliente_a")
    b = headers(emitir(cliente, "b"))
    pedir(cliente, h, CNJ, "dados", atualizar=True)
    assert not eventos(cliente, h)
    cliente.enviar(CAPA, HTML.replace("Procedimento", "Outro procedimento"))
    cliente.processar()
    avisos = eventos(cliente, h)
    assert avisos and {e["entidade"] for e in avisos} == {CNJ}
    assert {e["detalhes"]["resultado"] for e in avisos} == {"capturado"}
    assert all("cliente" not in e for e in avisos)
    protocolos = {i["id"] for i in cliente.http.get(FILA, headers=h).json()["itens"]}
    assert {e["detalhes"]["solicitacao"] for e in avisos} <= protocolos
    assert not eventos(cliente, b) and not eventos(cliente, b, entidade=CNJ)
    assert {e["cliente"] for e in eventos(cliente, headers({"token": TOKENS["ia"]}))} == {"a"}
    texto = chamar(cliente, a, "o_que_mudou", tipo="pedido_concluido")
    assert "pedido_concluido" in texto and "resultado=capturado" in texto


def test_visao_geral_nao_ve_pedido_alheio(cliente: Cliente) -> None:
    _base(cliente)
    a = headers(emitir(cliente, pedidos="direto"))
    g = headers(emitir(cliente, "parceiro", acesso="geral"))
    pedir(cliente, a, FORA, "peticao_inicial")
    responder(cliente, FORA, "sem_acesso")
    assert len(eventos(cliente, a)) == 1 and not eventos(cliente, g)


def test_sql_do_leitor_nao_ve_pedido_alheio(cliente: Cliente) -> None:
    _base(cliente)
    cliente.servicos.settings.consulta_sql = ["leitor@b"]
    visao(cliente, "b", "cliente_a")
    a = headers(emitir(cliente, pedidos="direto"))
    pedir(cliente, a, CNJ, "copia_integral")
    responder(cliente, CNJ, "inexistente")
    sql = {"sql": "SELECT tipo, cnj FROM eventos"}
    linhas = cliente.post("/v1/consultas:sql", "leitor_b", json=sql).json()["linhas"]
    assert linhas and "pedido_concluido" not in {tipo for tipo, _ in linhas}
    linhas = cliente.post("/v1/consultas:sql", json=sql).json()["linhas"]
    assert "pedido_concluido" in {tipo for tipo, _ in linhas}


@pytest.mark.parametrize(
    ("resultado", "dito"),
    [("sem_acesso", "sem acesso"), ("inexistente", "não existe")],
)
def test_resposta_do_robo_avisa(cliente: Cliente, resultado: str, dito: str) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    pedir(cliente, h, FORA, "peticao_inicial")
    responder(cliente, FORA, resultado)
    (aviso,) = eventos(cliente, h)
    assert dito in aviso["detalhes"]["resultado"]
    item = cliente.http.get(FILA, headers=h).json()["itens"][0]
    assert item["situacao"] == "nao_deu" and dito in item["motivo"]


def _esgotar(c: Cliente) -> None:
    with make_sync_engine(c.servicos.settings).begin() as conn:
        conn.execute(fila.update().values(tentativas=99))


def _vencer(c: Cliente) -> None:
    with make_sync_engine(c.servicos.settings).begin() as conn:
        conn.execute(fila.update().values(validade_ate=time.time() - 1))


def _cancelar(c: Cliente) -> None:
    ids = [p["id"] for p in c.get("/v1/pedidos", "ia").json()["pedidos"]]
    assert c.post("/v1/pedidos:cancelar", "ia", json={"ids": ids}).status_code == 200


@pytest.mark.parametrize(
    ("fim", "dito"),
    [(_esgotar, "não foi possível"), (_vencer, "não foi possível"), (_cancelar, "cancelado")],
)
def test_fim_sem_captura_avisa_uma_vez(
    cliente: Cliente, fim: Callable[[Cliente], None], dito: str
) -> None:
    _base(cliente)
    h = headers(emitir(cliente, pedidos="direto"))
    pedir(cliente, h, FORA, "peticao_inicial")
    fim(cliente)

    async def varrer() -> None:
        from datalake import pedidos

        async with cliente.servicos.db.escrita() as conn:
            await pedidos.varrer(conn, time.time(), 3)

    for _ in range(2):
        cliente.http.portal.call(varrer)  # type: ignore[union-attr]
    (aviso,) = eventos(cliente, h)
    assert dito in aviso["detalhes"]["resultado"]


def test_recusa_avisa(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, solicitar=True))
    codigo = pedir(cliente, h, FORA, "peticao_inicial")["id"]
    cliente.post(f"{FILA}/{codigo}/decidir", "ia", json={"acao": "recusar"})
    (aviso,) = eventos(cliente, h)
    assert aviso["detalhes"] == {
        "solicitacao": codigo,
        "peca": "peticao_inicial",
        "resultado": "recusado pela equipe",
    }
    # O aviso não abre o processo.
    assert cliente.http.get(f"/v1/entidades/{FORA}", headers=h).status_code == 404


def test_pedido_da_equipe_nao_vira_aviso(cliente: Cliente) -> None:
    """A fila de sempre (D-35) segue sem evento novo quando nenhum cliente pediu."""
    _base(cliente)
    r = cliente.post("/v1/pedidos:lote", "ia", json={"itens": [{"entidade": FORA, "peca": "capa"}]})
    assert r.status_code < 300, r.text
    responder(cliente, FORA, "sem_acesso")
    assert not eventos(cliente, headers({"token": TOKENS["ia"]}))


def test_cancelar_lote_grande_cabe_no_sqlite(cliente: Cliente) -> None:
    async def cancelar() -> int:
        from datalake import pedidos

        async with cliente.servicos.db.escrita() as conn:
            agora = time.time()
            linha = {
                "peca": "capa",
                "candidatos": [],
                "descartados": [],
                "rota": "aberta",
                "estado": "aberto",
                "lote": "grande",
                "solicitante": "teste",
                "criado_em": agora,
                "atualizado_em": agora,
            }
            total = 300_000
            await conn.execute(insert(fila), [{**linha, "entidade": f"p{i}"} for i in range(total)])
            assert await pedidos.cancelar(conn, lote="grande") == total
            return total

    assert cliente.http.portal.call(cancelar)  # type: ignore[union-attr]


# --- Avisar que o dado está errado ------------------------------------------------------------


def test_cliente_reporta_e_acompanha(cliente: Cliente) -> None:
    _base(cliente)
    a, b = emitir(cliente), emitir(cliente, "b")
    texto = chamar(
        cliente, a, "reportar_problema", categoria="dado_errado", texto="classe trocada", numero=CNJ
    )
    codigo = int(re.findall(r"\d+", texto)[0])
    r = cliente.post(
        f"/v1/sinais/{codigo}/resolver",
        "ia",
        json={"resolucao": "nota interna", "resposta_cliente": "Corrigido"},
    )
    assert r.status_code == 200
    visto = chamar(cliente, a, "listar_sinais", sinal_id=codigo)
    assert "Corrigido" in visto and "nota interna" not in visto
    assert "Não encontrado" in chamar(cliente, b, "listar_sinais", sinal_id=codigo)
    # Reportar não abre a fila nem o andamento da equipe.
    for metodo, url in (
        ("GET", "/v1/sinais"),
        ("POST", f"/v1/sinais/{codigo}/andamentos"),
        ("POST", f"/v1/sinais/{codigo}/resolver"),
    ):
        assert cliente.http.request(metodo, url, headers=headers(a), json={}).status_code == 403


def test_aviso_de_cliente_tem_teto(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente))
    corpo: dict[str, Any] = {"categoria": "erro", "texto": "algo errado"}
    grande = {**corpo, "contexto": {"x": "y" * 5000}}
    assert cliente.http.post("/v1/sinais", headers=h, json=grande).status_code == 413
    for _ in range(SINAIS_CLIENTE_POR_DIA):
        assert cliente.http.post("/v1/sinais", headers=h, json=corpo).status_code == 201
    assert cliente.http.post("/v1/sinais", headers=h, json=corpo).status_code == 429
    # O teto é por token de cliente: robô e equipe seguem como antes.
    assert cliente.post("/v1/sinais", "robo", json=grande).status_code == 201


# --- Guia -------------------------------------------------------------------------------------


def test_receitas_do_cliente(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente)
    h = headers(a)
    casos = {
        i["caso"]
        for i in cliente.http.get("/v1/receitas?formato=json", headers=h).json()["receitas"]
    }
    assert casos == set(receitas.CLIENTE)
    texto = cliente.http.get("/v1/receitas", headers=h).text
    assert "/v1/solicitacoes:lote" in texto
    assert not re.search(r"/v1/(brutos|grupos|propostas|pedidos)|:decidir|curadoria", texto)
    assert cliente.http.get("/v1/receitas/solicitar", headers=h).status_code == 200
    assert cliente.http.get("/v1/receitas/publicar", headers=h).status_code == 404
    assert "solicitar" in chamar(cliente, a, "receitas")
    # Quem não é cliente compartilhado recebe tudo, como antes.
    for papel in ("robo", "leitor_a", "ia", "curador"):
        assert cliente.get("/v1/receitas", papel).text == receitas.texto()
        assert cliente.get("/v1/receitas/publicar", papel).status_code == 200


# --- Atualização ------------------------------------------------------------------------------


def test_banco_da_060_sobe_com_os_eventos(settings: Settings) -> None:
    migrate(settings, "0009")
    engine = make_sync_engine(settings)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO eventos (quando, tipo, entidade, detalhes)"
                    " VALUES (1, 'processo_novo', 'x', '{}')"
                )
            )
        migrate(settings)
        with engine.connect() as conn:
            linha = conn.execute(text("SELECT tipo, entidade, cliente FROM eventos")).one()
        assert tuple(linha) == ("processo_novo", "x", None)
        assert current_revision(settings) == "0026"
    finally:
        engine.dispose()
