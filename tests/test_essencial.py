"""O que o cliente recebe no MCP: poucas ferramentas, ler separado de pedir, argumento errado que
vira erro, dado estruturado e vigia com limite (D-142 a D-144)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from datalake.api.declaracao import FERRAMENTAS, do_perfil, em_markdown
from datalake.api.mensagens import parecido
from datalake.api.servidor_mcp import criar_servidor_mcp
from datalake.schema import vigias as tabela

from .conftest import RAIZ, TOKENS, Cliente
from .test_autonomia import _cnj, chamar, ferramentas
from .test_compartilhamentos import FILA, headers, rpc
from .test_consumo_cliente import abertos, emitir, visao
from .test_esteira import CNJ
from .test_mcp import _base, _ferramenta

FORA = "0000001-13.2024.8.20.0001"
ESSENCIAIS = {
    "contar_processos",
    "obter_processos",
    "buscar_processos",
    "processos_da_pessoa",
    "andamentos_processo",
    "documentos_processo",
    "ler_documento",
    "agenda",
    "o_que_mudou",
    "solicitar_captura",
    "listar_solicitacoes",
    "receitas",
}


def resultado(c: Cliente, acesso: dict[str, Any], nome: str, /, **args: Any) -> dict[str, Any]:
    r: dict[str, Any] = rpc(c, acesso, "tools/call", name=nome, arguments=args).json()["result"]
    return r


# --- Poucas ferramentas -----------------------------------------------------------------------


def test_o_cliente_comeca_pelo_essencial(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    assert ferramentas(cliente, a["token"]) == ESSENCIAIS
    assert len(ferramentas(cliente, a["token"], "completo")) == 20
    # O que não aparece continua respondendo: integração antiga não quebra.
    assert CNJ in chamar(cliente, a, "ficha_processo", numero=CNJ)
    # Quem não pede captura não vê o que não pode usar.
    b = emitir(cliente, "b", pedidos="nao")
    visiveis = ferramentas(cliente, b["token"])
    assert "solicitar_captura" not in visiveis and "obter_processos" in visiveis
    assert "vigiar" not in ferramentas(cliente, b["token"], "completo")


def test_a_lista_do_cliente_cabe_em_poucos_tokens(cliente: Cliente) -> None:
    """Todo agente carrega esta lista em toda conversa: ela não pode voltar a crescer sozinha."""
    a = emitir(cliente, pedidos="direto")
    lista = rpc(cliente, a, "tools/list").json()["result"]["tools"]
    tamanho = len(json.dumps(lista, ensure_ascii=False))
    assert tamanho < 12_500, tamanho  # perto de 3 mil tokens


def test_cada_ferramenta_e_declarada_num_lugar_so(cliente: Cliente) -> None:
    registradas = asyncio.run(criar_servidor_mcp(cliente.http.app).list_tools())
    assert {t.name for t in registradas} == set(FERRAMENTAS)
    assert do_perfil("consulta") < do_perfil("curadoria") < do_perfil("completo")
    assert do_perfil("essencial") == ESSENCIAIS
    for t in registradas:
        assert t.annotations is not None
        assert t.annotations.read_only_hint == (FERRAMENTAS[t.name].tipo == "leitura"), t.name
    escrito = Path(RAIZ / "docs" / "ferramentas.md").read_text(encoding="utf-8")
    assert escrito == em_markdown(), "rode: uv run datalake ferramentas > docs/ferramentas.md"


# --- Ler e pedir ------------------------------------------------------------------------------


def test_ler_nunca_pede(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    texto = chamar(cliente, a, "obter_processos", numeros=[CNJ, FORA])
    assert "falta capturar" in texto and "solicitar_captura(numeros=[" in texto
    assert FORA in texto.split("Para capturar:")[1]
    assert abertos(cliente) == []
    assert _lista_pedidos(cliente, a) == []
    chamar(cliente, a, "solicitar_captura", numeros=[FORA])
    assert len(_lista_pedidos(cliente, a)) == 2  # capa e andamentos
    texto = chamar(cliente, a, "obter_processos", numeros=FORA)
    assert "captura pedida" in texto and "solicitar_captura" not in texto
    # A equipe lê do mesmo jeito, e a dica é a ferramenta dela.
    assert "pedir_capturas" in _ferramenta(cliente, "ia", "obter_processos", numeros=[_cnj(7)])


def _lista_pedidos(c: Cliente, a: dict[str, Any]) -> list[Any]:
    itens: list[Any] = c.http.get(FILA, headers=headers(a)).json()["itens"]
    return itens


def test_a_api_le_sem_pedir_quando_se_diz(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    url, corpo = "/v1/processos", {"numeros": [FORA, CNJ], "pecas": ["copia_integral"]}
    r = cliente.http.post(url, headers=headers(a), json={**corpo, "pedir": False}).json()
    assert r["contagem"] == {"nao_pedido": 2}
    motivos = [i["pedidos"][0]["motivo"] for i in r["itens"]]
    assert "ainda não há captura" in motivos[0] and "não trouxe isto" in motivos[1]
    assert _lista_pedidos(cliente, a) == []
    # Quem já integrou continua como estava: a mesma chamada pede (D-115).
    assert cliente.http.post(url, headers=headers(a), json=corpo).json()["contagem"] == {
        "capturando": 2
    }


# --- Argumento errado -------------------------------------------------------------------------


def test_argumento_que_nao_existe_e_erro_com_o_nome_certo(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    r = resultado(cliente, a, "buscar_processos", nome="Fulano")
    texto = r["content"][0]["text"]
    assert r["isError"] and "nome não existe (seria q?)" in texto and CNJ not in texto
    casos: tuple[tuple[str, dict[str, Any], str], ...] = (
        ("obter_processos", {"numero": CNJ}, "seria numeros?"),
        ("processos_da_pessoa", {"cpf": "1"}, "seria documento_ou_oab?"),
        ("o_que_mudou", {"desde_dta": "2026-01-01"}, "seria desde_data?"),
        ("vigiar", {"oab": "RN1234"}, "seria alvo?"),
        ("listar_solicitacoes", {"zzz": 1}, "zzz não existe."),
    )
    for nome, args, dica in casos:
        texto = resultado(cliente, a, nome, **args)["content"][0]["text"]
        assert dica in texto and "Nada foi executado" in texto, texto
    texto = chamar(cliente, a, "obter_processos", numeros=[CNJ], atualizar=True)
    assert "só lê" in texto and "solicitar_captura" in texto


def test_a_api_tambem_recusa_filtro_que_nao_existe(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente))
    r = cliente.http.get("/v1/entidades?nome=Fulano", headers=h)
    assert r.status_code == 422 and "nome não existe (seria q?)" in r.json()["detail"]
    assert cliente.http.get("/v1/entidades?q=Fulano&limite=1", headers=h).status_code == 200
    r = cliente.http.get("/v1/quem-sou?x=1", headers=h)
    assert r.status_code == 422 and "nenhum" in r.json()["detail"]


def test_parecido() -> None:
    assert parecido("limit", ["limite", "q"]) == "limite"
    assert parecido("etiquetas", ["etiqueta"]) == "etiqueta"
    assert parecido("xyz", ["etiqueta"]) is None


# --- Dado estruturado -------------------------------------------------------------------------


def test_json_vem_estruturado(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    for nome, args, chave in (
        ("buscar_processos", {"formato": "json"}, "itens"),
        ("obter_processos", {"numeros": [CNJ], "formato": "json"}, "contagem"),
        ("o_que_mudou", {"formato": "json"}, "proximo"),
        ("andamentos_processo", {"numero": CNJ, "formato": "json"}, "total"),
        ("documentos_processo", {"numero": CNJ}, "arquivos"),
        ("solicitar_captura", {"numeros": [FORA]}, "contagem"),
        ("listar_solicitacoes", {}, "itens"),
        ("vigiar", {}, "itens"),
    ):
        r = resultado(cliente, a, nome, **args)
        assert chave in r["structuredContent"], nome
        if nome != "vigiar":
            assert json.loads(r["content"][0]["text"]) == r["structuredContent"], nome
    # Quem lê recebe texto, sem o dado repetido ao lado.
    assert "structuredContent" not in resultado(cliente, a, "buscar_processos")


def test_quem_anuncia_esquema_de_saida_o_cumpre(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    lista = rpc(cliente, a, "tools/list", perfil="completo").json()["result"]["tools"]
    com = {t["name"]: t["outputSchema"]["properties"] for t in lista if t.get("outputSchema")}
    assert set(com) == {
        "documentos_processo",
        "solicitar_captura",
        "listar_solicitacoes",
        "vigiar",
    }
    tipos = {"array": list, "object": dict, "string": str, "integer": int}
    for nome, args in (
        ("documentos_processo", {"numero": CNJ}),
        ("solicitar_captura", {"numeros": [FORA]}),
        ("solicitar_captura", {"numero": FORA}),
        ("listar_solicitacoes", {}),
        ("vigiar", {"alvo": "RN1234"}),
        ("vigiar", {}),
        ("vigiar", {"parar": 1}),
    ):
        dado = resultado(cliente, a, nome, **args)["structuredContent"]
        for campo, regra in com[nome].items():
            tipo = regra["type"]
            if campo in dado and isinstance(tipo, str):
                assert isinstance(dado[campo], tipos[tipo]), (nome, campo)


# --- Vigia do cliente -------------------------------------------------------------------------


def _vigiar(c: Cliente, a: dict[str, Any], alvo: str, **extra: Any) -> Any:
    return c.http.put("/v1/vigias", headers=headers(a), json={"alvo": alvo, **extra})


def _achar(c: Cliente, codigo: int, *numeros: str) -> dict[str, Any]:
    corpo = {"coletor": "djen", "numeros": list(numeros)}
    r = c.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    assert r.status_code == 200, r.text
    c.processar()
    d: dict[str, Any] = r.json()
    return d


def _vigias(c: Cliente, a: dict[str, Any]) -> dict[str, dict[str, Any]]:
    r = c.http.get("/v1/vigias", headers=headers(a))
    return {v["valor"]: v for v in r.json()["itens"]}


def _decidir(c: Cliente, codigo: int, acao: str, papel: str = "curador", **extra: Any) -> Any:
    return c.post(f"/v1/vigias/{codigo}/decidir", papel, json={"acao": acao, **extra})


def test_o_cliente_vigia_na_carteira_dele(cliente: Cliente) -> None:
    a, b = emitir(cliente, pedidos="direto"), emitir(cliente, "b", pedidos="direto")
    v = _vigiar(cliente, a, "RN1234").json()
    assert v["estado"] == "ativa" and v["etiqueta"] == "cliente_a" and v["busca_automatica"]
    assert not {"coletores", "cliente", "teto", "buscas"} & v.keys()
    # A mesma OAB interessa a dois clientes e à equipe, cada um com a sua.
    assert _vigiar(cliente, b, "RN1234").json()["id"] != v["id"]
    da_equipe = {"alvo": "RN1234", "etiqueta": "carteira_x"}
    r = cliente.http.put(
        "/v1/vigias", headers={"Authorization": f"Bearer {TOKENS['ia']}"}, json=da_equipe
    )
    assert r.status_code == 200 and len(cliente.get("/v1/vigias", "ia").json()["itens"]) == 3
    # O achado entra na carteira de quem vigia, numa busca só (D-358), e aparece nas novidades.
    outro = emitir(cliente, "c", pedidos="direto")
    assert _achar(cliente, v["id"], FORA)["novos"] == [FORA]
    assert cliente.http.get(f"/v1/entidades/{FORA}", headers=headers(a)).status_code == 200
    assert cliente.http.get(f"/v1/entidades/{FORA}", headers=headers(b)).status_code == 200
    assert cliente.http.get(f"/v1/entidades/{FORA}", headers=headers(outro)).status_code == 404
    assert FORA in chamar(cliente, a, "o_que_mudou")
    assert _vigias(cliente, a)["RN1234"]["trazidos"] == 1
    # Um não encerra a do outro.
    assert cliente.http.delete(f"/v1/vigias/{v['id']}", headers=headers(b)).status_code == 404
    assert _vigiar(cliente, a, "RN1", etiqueta="cliente_b").status_code == 422


def test_quem_nao_pede_nao_vigia_e_quem_passa_por_revisao_espera(cliente: Cliente) -> None:
    nao = emitir(cliente, "n", pedidos="nao")
    assert _vigiar(cliente, nao, "RN1234").status_code == 403
    # O leitor do ambiente também é cliente, e os pedidos dele passam pela equipe.
    visao(cliente, "a", "cliente_a")
    leitor = {"token": TOKENS["leitor_a"]}
    r = _vigiar(cliente, leitor, "RN1234").json()
    assert r["estado"] == "em_analise" and "passam pela equipe" in r["aviso"]


def test_acima_do_limite_espera_o_curador(cliente: Cliente) -> None:
    cliente.servicos.settings.vigias_por_cliente = 2
    a = emitir(cliente, pedidos="direto")
    for alvo in ("RN1", "RN2", "RN3"):
        assert _vigiar(cliente, a, alvo).status_code == 200
    v = _vigias(cliente, a)
    assert [v[x]["estado"] for x in ("RN1", "RN2", "RN3")] == ["ativa", "ativa", "em_analise"]

    # A que espera não vai para a busca; repetir não a libera nem cria outra.
    def comandos() -> str:
        return json.dumps(cliente.get("/v1/pedidos/a-capturar", "robo").json()["buscas"])

    assert "RN2" in comandos() and "RN3" not in comandos()
    assert _vigiar(cliente, a, "RN3").json()["estado"] == "em_analise"
    texto = chamar(cliente, a, "vigiar")
    assert "ESPERA APROVAÇÃO" in texto and "acima das 2" in texto
    # Aparece no que fazer hoje, e só o curador decide: a IA não.
    codigo = v["RN3"]["id"]
    hoje = _ferramenta(cliente, "ia", "o_que_fazer_hoje")
    assert "decidir_solicitacao(vigia=" in hoje
    assert _decidir(cliente, codigo, "aprovar", "ia").status_code == 403
    assert "Sem permissão" in _ferramenta(
        cliente, "ia", "decidir_solicitacao", vigia=codigo, acao="aprovar"
    )
    assert "ativa" in _ferramenta(
        cliente, "curador", "decidir_solicitacao", vigia=codigo, acao="aprovar"
    )
    assert "RN3" in comandos()
    # A aprovada não ocupa vaga; parar uma livre só abre a vaga no dia seguinte.
    primeira = f"/v1/vigias/{v['RN1']['id']}"
    assert cliente.http.delete(primeira, headers=headers(a)).status_code == 200
    assert "RN1" not in _vigias(cliente, a)
    assert _vigiar(cliente, a, "RN4").json()["estado"] == "em_analise"
    assert _vigiar(cliente, a, "RN1").json()["estado"] == "ativa"  # voltar atrás pode
    cliente.http.delete(primeira, headers=headers(a))
    _gravar(cliente, update(tabela).where(tabela.c.valor == "RN1").values(mudou_em=0))
    # A que já esperava segue com o curador; uma nova entra na vaga.
    assert _vigiar(cliente, a, "RN4").json()["estado"] == "em_analise"
    assert _vigiar(cliente, a, "RN5").json()["estado"] == "ativa"


def _gravar(c: Cliente, comando: Any) -> None:
    async def fazer() -> None:
        async with c.servicos.db.escrita() as conn:
            await conn.execute(comando)

    c.http.portal.call(fazer)  # type: ignore[union-attr]


def test_recusada_nao_volta_sozinha(cliente: Cliente) -> None:
    cliente.servicos.settings.vigias_por_cliente = 0
    a = emitir(cliente, pedidos="direto")
    codigo = _vigiar(cliente, a, "Fulano de Tal").json()["id"]
    r = _decidir(cliente, codigo, "recusar", motivo="nome comum demais")
    assert r.status_code == 200 and "nome comum demais" in chamar(cliente, a, "vigiar")
    assert _vigiar(cliente, a, "Fulano de Tal").status_code == 409
    assert cliente.http.delete(f"/v1/vigias/{codigo}", headers=headers(a)).status_code == 404
    # O curador pode mudar de ideia; e não decide sobre vigia da equipe ou que não existe.
    assert _decidir(cliente, codigo, "aprovar").json()["estado"] == "ativa"
    assert _decidir(cliente, 999, "aprovar").status_code == 404
    # Uma que ainda espera some de vez quando o cliente desiste.
    outra = _vigiar(cliente, a, "RN9").json()["id"]
    assert cliente.http.delete(f"/v1/vigias/{outra}", headers=headers(a)).status_code == 200
    assert "RN9" not in _vigias(cliente, a)


def test_a_fila_do_curador_tem_teto(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    from datalake import vigias

    monkeypatch.setattr(vigias, "MAX_ESPERANDO", 1)
    cliente.servicos.settings.vigias_por_cliente = 0
    cliente.servicos.settings.solicitacoes_diretas_por_dia = 0
    cliente.servicos.settings.solicitacoes_esperando_por_cliente = 2
    a = emitir(cliente, pedidos="direto")
    assert _vigiar(cliente, a, "RN1").status_code == 200
    r = _vigiar(cliente, a, "RN2")
    assert r.status_code == 429 and "esperando a aprovação" in r.json()["detail"]
    lote = {"numeros": [_cnj(n) for n in range(1, 5)], "pecas": ["copia_integral"]}
    r = cliente.http.post(FILA + ":lote", headers=headers(a), json=lote).json()
    assert r["contagem"] == {"em_analise": 2, "nao_deu": 2}
    assert "esperando decisão" in r["itens"][-1]["motivo"]
    # Repetir o que já espera continua devolvendo o mesmo protocolo.
    r2 = cliente.http.post(FILA + ":lote", headers=headers(a), json=lote).json()
    assert r2["itens"][0]["id"] == r["itens"][0]["id"]


def test_busca_que_traz_demais_e_suspensa_sem_gravar(cliente: Cliente) -> None:
    """Nome comum: sem o teto, a carteira do cliente viraria a lista de homônimos."""
    cliente.servicos.settings.vigia_processos_sem_aprovacao = 2
    a = emitir(cliente, pedidos="direto")
    codigo = _vigiar(cliente, a, "RN1234").json()["id"]
    _achar(cliente, codigo, _cnj(1), _cnj(2))
    r = _achar(cliente, codigo, _cnj(1), _cnj(2), _cnj(3))
    assert "acima dos 2" in r["suspensa"] and r["novos"] == []
    assert cliente.http.get("/v1/entidades", headers=headers(a)).json()["itens"][2:] == []
    assert _achar(cliente, codigo, _cnj(4))["suspensa"] == "em_analise"
    # Suspensa, o cliente pode desistir dela; retomar não zera o que ela já trouxe.
    assert cliente.http.delete(f"/v1/vigias/{codigo}", headers=headers(a)).status_code == 200
    assert _vigiar(cliente, a, "RN1234").json()["estado"] == "ativa"
    assert "acima dos 2" in _achar(cliente, codigo, _cnj(3))["suspensa"]
    # Aprovada, a busca volta desde o começo, porque nada do excesso foi gravado, e sem teto.
    assert _decidir(cliente, codigo, "aprovar").status_code == 200
    assert str(codigo) in json.dumps(cliente.get("/v1/pedidos/a-capturar", "robo").json()["buscas"])
    assert len(_achar(cliente, codigo, _cnj(1), _cnj(2), _cnj(3))["novos"]) == 1


def test_visao_geral_vigia_com_a_etiqueta_propria(cliente: Cliente) -> None:
    a = emitir(cliente, "Geral", acesso="geral", pedidos="direto")
    v = _vigiar(cliente, a, "RN1234").json()
    assert v["etiqueta"] == "cliente_geral"
    _achar(cliente, v["id"], FORA)
    r = cliente.http.get("/v1/entidades?etiqueta=cliente_geral", headers=headers(a)).json()
    assert [i["entidade"] for i in r["itens"]] == [FORA]


# --- Pedido acima do limite -------------------------------------------------------------------


def test_pedido_acima_do_limite_so_o_curador_aprova(cliente: Cliente) -> None:
    cliente.servicos.settings.solicitacoes_diretas_por_dia = 1
    a = emitir(cliente, pedidos="direto")
    dentro = json.loads(
        chamar(cliente, a, "solicitar_captura", numeros=[_cnj(1)], pecas=["copia_integral"])
    )["itens"][0]
    acima = json.loads(
        chamar(cliente, a, "solicitar_captura", numeros=[_cnj(2)], pecas=["copia_integral"])
    )["itens"][0]
    assert dentro["situacao"] == "capturando" and acima["situacao"] == "em_analise"
    assert "aprovação do curador" in acima["aviso"]
    url = f"{FILA}/{acima['id']}/decidir"
    corpo = {"acao": "encaminhar", "liberar": True}
    r = cliente.post(url, "ia", json=corpo)
    assert r.status_code == 403 and "só o curador" in r.json()["detail"]
    lote = cliente.post(FILA + ":decidir", "ia", json={"ids": [acima["id"]], **corpo}).json()
    assert lote["decididos"] == [] and "só o curador" in lote["erros"][0]["motivo"]
    assert cliente.post(url, "curador", json=corpo).status_code == 200
    # O que passa por revisão por escolha do curador continua com a IA.
    b = emitir(cliente, "b", pedidos="revisar")
    comum = json.loads(chamar(cliente, b, "solicitar_captura", numeros=[_cnj(3)]))["itens"][0]
    url = f"{FILA}/{comum['id']}/decidir"
    assert cliente.post(url, "ia", json=corpo).status_code == 200


# --- Conectar ---------------------------------------------------------------------------------


def test_pagina_conectar_traz_o_endereco_e_nenhum_segredo(cliente: Cliente) -> None:
    r = cliente.http.get("/conectar")
    assert r.status_code == 200 and "http://testserver/mcp" in r.text
    for nome in ("Claude", "ChatGPT", "Grok", "Muse", "Nod", "Hermes", "n8n", "Cursor"):
        assert f"<summary>{nome}" in r.text, nome
    assert "{mcp}" not in r.text and "{base}" not in r.text and "[[" not in r.text
    assert "script-src &#x27;" not in r.text
    nonce = r.headers["content-security-policy"].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in r.text
    assert "${DATALAKE_TOKEN}" in r.text and "dlr_<" in r.text
    assert "/conectar" in cliente.http.get("/").text + cliente.http.get("/llms.txt").text
    assert cliente.http.get("/integracoes.json").json()["conectar"] == "/conectar"
