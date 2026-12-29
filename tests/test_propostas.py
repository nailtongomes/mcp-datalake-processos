"""Pendência processada por fora e script proposto pela API (D-48).

O ciclo: exportar as pendências com o conteúdo, devolver processado (publica na hora) com o
script que gerou, avaliar a proposta sem gravar nada, aprovar (curador) e ver o parser valer
sem deploy, com as pendências de volta à fila.
"""

from __future__ import annotations

import json
from pathlib import Path

from .conftest import Cliente
from .test_esteira import CAPA, CNJ, HTML_NOVO, SCRIPT_NOVO

OUTRO_CNJ = "0809999-69.2024.8.20.0001"
HTML_OUTRO = HTML_NOVO.replace(CNJ, OUTRO_CNJ)
DADOS = {
    "numero": CNJ,
    "classe": "PROCEDIMENTO COMUM CÍVEL",
    "orgao_julgador": "3ª Vara Cível",
    "partes": [{"polo": "ativo", "nome": "MARIA DE TESTE"}],
}


def _pendencias(cliente: Cliente, **params: str) -> tuple[dict, list[dict]]:
    r = cliente.get("/v1/pendencias/exportar", "ia", params=params)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/x-ndjson")
    linhas = [json.loads(x) for x in r.text.splitlines()]
    return linhas[0], linhas[1:]


def test_exportar_devolver_propor_aprovar(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.enviar(f"tjrn-pje-1g:{OUTRO_CNJ}:capa", HTML_OUTRO)
    cliente.processar()

    cab, itens = _pendencias(cliente, tipo="capa")
    assert cab["itens"] == 2 and "capa" in cab["_schemas"]
    assert {i["entidade"] for i in itens} == {CNJ, OUTRO_CNJ}
    assert itens[0]["conteudo"] == HTML_NOVO and itens[0]["erro"].startswith("sem_script")
    # Paginação por id.
    _, resto = _pendencias(cliente, depois_de=str(itens[0]["bruto_id"]))
    assert [i["bruto_id"] for i in resto] == [itens[1]["bruto_id"]]
    assert cliente.get("/v1/pendencias/exportar", "leitor_a").status_code == 403

    # Devolve só o primeiro (o segundo fica para o script aprovado resolver), um item inválido
    # e um que não existe: um ruim não derruba os outros.
    r = cliente.post(
        "/v1/pendencias/devolver",
        "ia",
        json={
            "autor": "claude-externo",
            "itens": [
                {"bruto_id": itens[0]["bruto_id"], "dados": DADOS},
                {"bruto_id": itens[1]["bruto_id"], "dados": {"numero": "x"}},
                {"bruto_id": 999999, "dados": DADOS},
            ],
            "script": {"nome": "pje2g_capa_html", "codigo": SCRIPT_NOVO},
        },
    ).json()
    assert r["publicados"] == 1 and r["recusados"] == 2
    assert [i["ok"] for i in r["itens"]] == [True, False, False]
    proposta = r["proposta"]
    assert proposta["aprovavel"] is True, proposta["bloqueios"]
    assert proposta["fixtures"]["quebradas"] == []
    assert proposta["pendencias"] == {"resolve": 1}  # o outro já foi publicado
    assert proposta["conferencia_com_devolvidos"]["iguais"] == 1

    nota = cliente.get(f"/v1/entidades/{CNJ}", "curador").json()
    assert nota["tipos"] == ["capa"]
    # Ainda não aprovado: a biblioteca não mudou.
    assert "pje2g_capa_html" not in cliente.get("/v1/biblioteca", "ia").json()["scripts"]

    pid = proposta["id"]
    lista = cliente.get("/v1/propostas?estado=avaliada", "ia").json()["propostas"]
    assert [p["id"] for p in lista] == [pid] and lista[0]["aprovavel"] in (True, 1)
    detalhe = cliente.get(f"/v1/propostas/{pid}", "ia").json()
    assert "_entradas" not in detalhe["avaliacao"]
    assert "codigo" not in detalhe and detalhe["avaliacao"]["script"] == "pje2g_capa_html@1"
    codigo = cliente.get(f"/v1/propostas/{pid}/codigo", "ia")
    assert (
        codigo.text == SCRIPT_NOVO and "pje2g_capa_html.py" in codigo.headers["content-disposition"]
    )

    assert cliente.post(f"/v1/propostas/{pid}/aprovar", "ia").status_code == 403
    ok = cliente.post(f"/v1/propostas/{pid}/aprovar", json={"motivo": "conferido"}).json()
    assert ok["estado"] == "aprovada" and ok["scripts_novos"] == ["pje2g_capa_html@1"]
    assert ok["reprocessados"] == 1
    revisao = cliente.get(f"/v1/propostas/{pid}").json()["avaliacao"]["reavaliacao"]
    assert revisao["conferencia_com_devolvidos"]["iguais"] == 1
    assert ok["arquivo"].endswith("pacote-local/scripts/pje2g_capa_html.py")
    cliente.processar()
    _, sobrou = _pendencias(cliente)
    assert sobrou == []
    outra = cliente.get(f"/v1/entidades/{OUTRO_CNJ}", "curador").json()
    assert outra["tipos"] == ["capa"]

    # Decidida não se decide de novo; reiniciar mantém o script (pacote local no volume).
    assert cliente.post(f"/v1/propostas/{pid}/recusar").status_code == 409
    info = cliente.post("/v1/biblioteca/recarregar").json()
    assert "pje2g_capa_html" in info["scripts"]
    acoes = {i["acao"] for i in cliente.get("/v1/auditoria").json()["itens"]}
    assert {"devolver_lote", "propor_script", "aprovar_proposta"} <= acoes


def test_proposta_que_quebra_fixtures_fica_bloqueada(cliente: Cliente) -> None:
    # Versão nova de um script real que muda a saída (perde o grau): o caso aprovado quebra.
    atual = (cliente.servicos.settings.pacotes[0] / "scripts" / "acesso_json.py").read_text(
        encoding="utf-8"
    )
    codigo = atual.replace("VERSAO = 1", "VERSAO = 2").replace('"grau": grau}', '"grau": None}')
    r = cliente.post("/v1/propostas", "ia", json={"nome": "acesso_json", "codigo": codigo})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["aprovavel"] is False and p["fixtures"]["quebradas"]
    assert any("fixture" in b for b in p["bloqueios"])
    assert (
        cliente.post(f"/v1/propostas/{p['id']}/aprovar", json={"forcar": True}).status_code == 409
    )
    bloqueada = cliente.post(f"/v1/propostas/{p['id']}/aprovar")
    assert bloqueada.status_code == 409 and "forcar" in bloqueada.json()["detail"]
    assert (
        cliente.post(f"/v1/propostas/{p['id']}/recusar", json={"motivo": "rouba"}).json()["estado"]
        == "recusada"
    )
    assert (
        cliente.get("/v1/propostas?estado=recusada", "ia").json()["propostas"][0]["id"] == p["id"]
    )


def test_proposta_invalida(cliente: Cliente) -> None:
    # Mesmo nome de um script existente sem subir a VERSAO.
    atual = (cliente.servicos.settings.pacotes[0] / "scripts" / "acesso_json.py").read_text(
        encoding="utf-8"
    )
    r = cliente.post("/v1/propostas", "ia", json={"nome": "acesso_json", "codigo": atual})
    assert r.status_code == 422 and "VERSAO maior" in r.json()["detail"]
    # Tipo sem schema.
    sem_schema = SCRIPT_NOVO.replace('TIPO = "capa"', 'TIPO = "inexistente"')
    r = cliente.post("/v1/propostas", "ia", json={"nome": "x_html", "codigo": sem_schema})
    assert r.status_code == 422 and "schema" in r.json()["detail"]
    # Código que nem é Python: só a AST é lida, nada executa.
    r = cliente.post("/v1/propostas", "ia", json={"nome": "quebrado", "codigo": "def (:\n" * 5})
    assert r.status_code == 422
    assert cliente.get("/v1/propostas/999", "ia").status_code == 404


MALICIOSO = """
TIPO = "capa"
VERSAO = 1
FORMATOS = ("html",)

def reconhece(item):
    return 'class="capa"' in item

def extrai(item):
    {acao}
    return {{"numero": None}}
"""


def test_script_nao_tem_rede_escrita_nem_subprocesso(cliente: Cliente, tmp_path: Path) -> None:
    """O código proposto roda na avaliação, antes de alguém aprovar: o filho do executor
    recusa rede, gravação em arquivo, subprocesso e ctypes (D-48)."""
    from datalake.biblioteca import Candidato

    alvo = tmp_path / "invadido.txt"
    acoes = {
        "rede": "import socket; socket.create_connection(('example.com', 80), timeout=1)",
        "escrita": f"open({str(alvo)!r}, 'w').write('x')",
        "subprocesso": "import subprocess; subprocess.run(['true'])",
        "os.system": "import os; os.system('true')",
        "ctypes": "import ctypes",
        "banco": "import sqlite3; sqlite3.connect(':memory:')",
    }
    executor = cliente.servicos.executor
    for nome, acao in acoes.items():
        codigo = MALICIOSO.format(acao=acao)
        c = Candidato(f"mal_{nome.replace('.', '_')}", 1, nome, codigo, (1, 0))
        saida = cliente.http.portal.call(executor.executar, HTML_NOVO, [c])  # type: ignore[union-attr]
        assert saida["status"] == "excecao", (nome, saida)
        assert "ScriptProibido" in saida["erro"], (nome, saida["erro"])
    assert not alvo.exists()
    # Ler (o próprio texto, módulos da biblioteca padrão) continua valendo.
    ok = MALICIOSO.format(acao="import json, re, html, unicodedata, datetime")
    c = Candidato("leitura", 1, "leitura", ok, (1, 0))
    saida = cliente.http.portal.call(executor.executar, HTML_NOVO, [c])  # type: ignore[union-attr]
    assert saida["status"] == "ok", saida


def test_proposta_com_uso_proibido_nunca_e_aprovada(cliente: Cliente) -> None:
    """Relatório pré-produção 3: ``open(..., 'w')`` em ``extrai()`` passava como aprovável
    porque nada chegava a executar. Agora a AST barra e nem ``forcar`` libera (D-73)."""
    codigo = SCRIPT_NOVO.replace(
        "def extrai(item):\n", "def extrai(item):\n    open('/tmp/x', 'w').write('x')\n"
    )
    r = cliente.post(
        "/v1/propostas",
        "ia",
        json={"nome": "capa_mal", "codigo": codigo, "exemplos": [{"entrada": HTML_NOVO}]},
    )
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["aprovavel"] is False and p["seguranca"], p
    assert any("open" in s for s in p["seguranca"])
    for corpo in ({}, {"forcar": True, "motivo": "confio"}):
        negado = cliente.post(f"/v1/propostas/{p['id']}/aprovar", json=corpo)
        assert negado.status_code == 409 and "segurança" in negado.json()["detail"], negado.text


def test_proposta_precisa_de_execucao_real(cliente: Cliente) -> None:
    """Sem pendência, fixture ou exemplo que rode, não há o que aprovar (D-73)."""
    r = cliente.post("/v1/propostas", "ia", json={"nome": "capa_nova", "codigo": SCRIPT_NOVO})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["aprovavel"] is False
    assert any("não extraiu nada" in b for b in p["bloqueios"]), p["bloqueios"]

    # Exemplo que não bate com o esperado: bloqueia e mostra a diferença.
    errado = {"entrada": HTML_NOVO, "esperado": {**DADOS, "classe": "OUTRA"}}
    p = cliente.post(
        "/v1/propostas",
        "ia",
        json={"nome": "capa_nova", "codigo": SCRIPT_NOVO, "exemplos": [errado]},
    ).json()
    assert p["aprovavel"] is False and p["exemplos"]["falhas"], p

    # Exemplo certo: aprovável.
    certo = {"entrada": HTML_NOVO, "esperado": DADOS}
    p = cliente.post(
        "/v1/propostas",
        "ia",
        json={"nome": "capa_nova", "codigo": SCRIPT_NOVO, "exemplos": [certo]},
    ).json()
    assert p["aprovavel"] is True, p["bloqueios"]
    assert p["exemplos"]["ok"] == 1 and p["extracoes_ok"] >= 1


def test_perda_fora_das_fixtures_bloqueia_mesmo_forcando(cliente: Cliente) -> None:
    from .test_esteira import HTML

    cliente.enviar(CAPA, HTML + "<!-- layout alternativo -->")
    cliente.processar()
    script = cliente.servicos.biblioteca.scripts["pje_capa_html"]
    codigo = script.codigo.replace("VERSAO = 1", "VERSAO = 2").replace(
        '"valor_causa": _valor(', '"valor_causa": None if "layout alternativo" in item else _valor('
    )
    p = cliente.post("/v1/propostas", "ia", json={"nome": script.nome, "codigo": codigo}).json()
    assert p["fixtures"]["quebradas"] == []
    assert p["backtest"]["perdas"] == 1
    exemplo = p["backtest"]["exemplos"]["mudou"][0]
    assert {"campo": "$.valor_causa", "efeito": "removido"} in exemplo["diferencas"]["caminhos"]
    assert not p["aprovavel"]
    assert (
        cliente.post(f"/v1/propostas/{p['id']}/aprovar", json={"forcar": True}).status_code == 409
    )
    assert cliente.servicos.biblioteca.scripts[script.nome].versao == 1


def test_isolamento_recusa_leitura_e_nao_afeta_worker(cliente: Cliente) -> None:
    from datalake.biblioteca import Candidato
    from datalake.isolamento import AvaliacaoInterrompida, Isolado

    from .test_esteira import HTML

    async def verificar() -> None:
        import pytest

        filho = Isolado(5)
        codigo = MALICIOSO.format(acao="open('/etc/hostname', 'r').close()")
        try:
            with pytest.raises(AvaliacaoInterrompida):
                await filho.executar(HTML_NOVO, [Candidato("leitura", 1, "teste", codigo, (1, 0))])
            assert filho.processo is not None
            import signal

            assert await filho.processo.wait() == -signal.SIGSYS
        finally:
            await filho.fechar()

    cliente.http.portal.call(verificar)
    cliente.enviar(CAPA, HTML)
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{CNJ}").status_code == 200


def test_diferencas_identificam_listas_e_nulos_sem_valores() -> None:
    from datalake.reanalise import comparar_campos

    antes = {"partes": [{"nome": "A"}, {"nome": "B"}], "valor": None}
    depois = {"partes": [{"nome": "C"}], "classe": "D"}
    r = comparar_campos(antes, depois)
    assert r["totais"] == {"adicionado": 1, "alterado": 1, "removido": 2}
    assert {"campo": "$.partes[0].nome", "efeito": "alterado"} in r["caminhos"]
    assert {"campo": "$.partes[1]", "efeito": "removido"} in r["caminhos"]


def test_proposta_legada_exige_nova_avaliacao(cliente: Cliente) -> None:
    from datalake import propostas

    async def legado() -> int:
        servicos = cliente.servicos
        script = propostas.ler(SCRIPT_NOVO, "legado", servicos.biblioteca)
        async with servicos.db.escrita() as conn:
            return await propostas.registrar(conn, script, "antigo", {"aprovavel": True}, None)

    pid = cliente.http.portal.call(legado)
    assert not cliente.get("/v1/propostas").json()["propostas"][0]["aprovavel"]
    r = cliente.post(f"/v1/propostas/{pid}/aprovar", json={"forcar": True})
    assert r.status_code == 409 and "reenvie" in r.json()["detail"]
    assert "legado" not in cliente.servicos.biblioteca.scripts


def test_sem_isolamento_nao_usa_executor_de_producao(cliente: Cliente, monkeypatch) -> None:
    from datalake.isolamento import AvaliacaoInterrompida, Isolado

    async def indisponivel(*args):
        raise AvaliacaoInterrompida()

    monkeypatch.setattr(Isolado, "executar", indisponivel)
    corpo = {"nome": "novo", "codigo": SCRIPT_NOVO, "exemplos": [{"entrada": HTML_NOVO}]}
    p = cliente.post("/v1/propostas", "ia", json=corpo).json()
    assert not p["aprovavel"] and p["seguranca"] and p["extracoes_ok"] == 0
    assert (
        cliente.post(f"/v1/propostas/{p['id']}/aprovar", json={"forcar": True}).status_code == 409
    )


def test_reavaliacao_barra_perda_surgida_depois_da_proposta(cliente: Cliente) -> None:
    from .test_esteira import HTML

    script = cliente.servicos.biblioteca.scripts["pje_capa_html"]
    codigo = script.codigo.replace("VERSAO = 1", "VERSAO = 2").replace(
        '"valor_causa": _valor(', '"valor_causa": None if "layout alternativo" in item else _valor('
    )
    p = cliente.post("/v1/propostas", "ia", json={"nome": script.nome, "codigo": codigo}).json()
    assert p["aprovavel"]
    cliente.enviar(CAPA, HTML + "<!-- layout alternativo -->")
    cliente.processar()
    r = cliente.post(f"/v1/propostas/{p['id']}/aprovar", json={"forcar": True})
    assert r.status_code == 409 and "perderam campos" in r.json()["detail"]
    assert cliente.servicos.biblioteca.scripts[script.nome].versao == 1
    assert cliente.get(f"/v1/propostas/{p['id']}").json()["estado"] == "avaliada"
    assert cliente.post(f"/v1/propostas/{p['id']}/recusar").status_code == 200


def test_exemplos_privados_ate_decisao(cliente: Cliente) -> None:
    from datalake import propostas

    corpo = {"nome": "novo", "codigo": SCRIPT_NOVO, "exemplos": [{"entrada": HTML_NOVO}]}
    p = cliente.post("/v1/propostas", "ia", json=corpo).json()
    assert p["aprovavel"] and "_entradas" not in p
    pid = p["id"]

    async def registro() -> dict:
        async with cliente.servicos.db.leitura() as conn:
            return await propostas.obter(conn, pid, incluir_entradas=True)

    assert "_entradas" in cliente.http.portal.call(registro)["avaliacao"]
    assert "_entradas" not in cliente.get(f"/v1/propostas/{pid}", "ia").text
    assert cliente.post(f"/v1/propostas/{pid}/aprovar").status_code == 200
    a = cliente.http.portal.call(registro)["avaliacao"]
    assert "_entradas" not in a and a["reavaliacao"]["exemplos"]["ok"] == 1


def _correcao(cliente: Cliente, versao: int) -> str:
    s = cliente.servicos.biblioteca.scripts["pje_capa_html"]
    codigo = s.codigo.replace(f"VERSAO = {s.versao}", f"VERSAO = {versao}")
    p = cliente.post("/v1/propostas", "ia", json={"nome": s.nome, "codigo": codigo}).json()
    assert p["aprovavel"], p
    return f"/v1/propostas/{p['id']}"


def test_reverter_local_e_depois_imagem(cliente: Cliente) -> None:
    serv = cliente.servicos
    nome = "pje_capa_html"
    original = serv.biblioteca.scripts[nome]
    v2 = _correcao(cliente, 2)
    assert cliente.post(v2 + "/aprovar").status_code == 200
    segundo = serv.biblioteca.scripts[nome]
    v3 = _correcao(cliente, 3)
    assert cliente.post(v3 + "/aprovar").status_code == 200
    motivo = {"motivo": "ensaio"}
    assert cliente.post(v3 + "/reverter", "ia", json=motivo).status_code == 403
    assert cliente.post(v2 + "/reverter", json=motivo).status_code == 409
    assert cliente.post(v3 + "/reverter", json=motivo).json()["sha_ativo"] == segundo.sha
    assert cliente.post(v3 + "/reverter", json=motivo).status_code == 409
    assert cliente.get(v3).json()["avaliacao"]["reversao"]["motivo"] == "ensaio"
    assert cliente.post(v2 + "/reverter", json=motivo).json()["sha_ativo"] == original.sha
    assert not segundo.caminho.exists()
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    assert serv.pipeline.biblioteca.scripts[nome] == original


def test_falha_na_fila_desfaz_publicacao(cliente: Cliente, monkeypatch) -> None:
    from datalake.pipeline import Conflito

    async def falha(conn, **_):
        raise Conflito("falha simulada")

    serv = cliente.servicos
    v2 = _correcao(cliente, 2)
    with monkeypatch.context() as m:
        m.setattr(serv.pipeline, "enfileirar_pendentes", falha)
        assert "falha simulada" in cliente.post(v2 + "/aprovar").text
    assert cliente.get(v2).json()["estado"] == "avaliada"
    assert not serv.diario.exists()
    assert not (serv.settings.pacote_local / "scripts/pje_capa_html.py").exists()
    assert serv.pipeline.biblioteca.scripts["pje_capa_html"].versao == 1
    assert cliente.post(v2 + "/aprovar").json()["scripts_novos"] == ["pje_capa_html@2"]


def test_recuperacao_antes_e_depois_do_commit(cliente: Cliente) -> None:
    serv = cliente.servicos
    v2 = _correcao(cliente, 2)
    registro = json.dumps({"id": int(v2.split("/")[-1]), "antes": None, "reverter": False})
    caminho = serv.settings.pacote_local / "scripts/pje_capa_html.py"
    caminho.parent.mkdir(parents=True, exist_ok=True)
    serv.diario.write_text(registro)
    caminho.write_text("incompleto")
    cliente.http.portal.call(serv.recuperar_publicacao)
    assert not caminho.exists()
    assert cliente.post(v2 + "/aprovar").status_code == 200
    serv.diario.write_text(registro)
    cliente.http.portal.call(serv.recuperar_publicacao)
    assert caminho.exists() and not serv.diario.exists()


def test_reverter_primeira_publicacao_preserva_ficha(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.processar()
    corpo = {"nome": "novo", "codigo": SCRIPT_NOVO}
    pid = cliente.post("/v1/propostas", "ia", json=corpo).json()["id"]
    url = f"/v1/propostas/{pid}"
    assert cliente.post(url + "/aprovar").status_code == 200
    cliente.processar()
    ficha = f"/v1/entidades/{CNJ}"
    assert cliente.get(ficha).json()["tipos"] == ["capa"]
    r = cliente.post(url + "/reverter", json={"motivo": "ensaio"})
    assert r.status_code == 200 and r.json()["sha_ativo"] is None
    assert "novo" not in cliente.servicos.biblioteca.scripts
    assert cliente.post(ficha + "/reanalisar", json={"aplicar": False}).status_code == 200
    assert cliente.get(ficha).json()["tipos"] == ["capa"]


def test_proposta_mostra_o_ganho_onde_falta_dado(cliente: Cliente, pacote: Path) -> None:
    """A capa que se perdia era rara: 200 capturas novas saíam iguais, e o ganho não aparecia
    (issue 128). Com uma captura só na amostra, a ficha em que falta a classe entra na conta."""
    nome = "captura_jusbr_json"
    arquivo = pacote / "scripts" / f"{nome}.py"
    certo = arquivo.read_text(encoding="utf-8")
    versao = cliente.servicos.biblioteca.scripts[nome].versao
    antigo = certo.replace("    if classe:\n", "    if classe and orgao and partes:\n")
    assert antigo != certo
    arquivo.write_text(antigo.replace(f"VERSAO = {versao}", "VERSAO = 1"), encoding="utf-8")
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    casos = pacote / "fixtures" / nome
    sem_orgao = json.loads((casos / "caso_sem_orgao_julgador.json").read_text(encoding="utf-8"))
    sem_orgao[0]["tramitacaoAtual"]["movimentos"] = [
        {"dataHora": "2024-03-15T10:00:00", "descricao": "Conclusos"}
    ]
    cliente.enviar(f"jusbr:{CNJ}:captura", sem_orgao)
    cliente.processar()
    inteiro = json.loads((casos / "caso_pdpj.json").read_text(encoding="utf-8"))
    outro = inteiro[0]["numeroProcesso"]
    cliente.enviar(f"jusbr:{outro}:captura", inteiro)
    cliente.processar()
    r = cliente.post("/v1/propostas", "ia", json={"nome": nome, "codigo": certo, "amostra": 1})
    assert r.status_code == 201, r.text
    teste = r.json()["backtest"]
    assert (teste["onde_falta"], teste["ganhos"], teste["perdas"]) == (1, 1, 0), teste
    assert teste["ganha"] == {"capa: tudo": 1}
