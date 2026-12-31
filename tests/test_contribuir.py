"""O software de um cliente que manda dados e recebe a ficha na hora (D-232 e D-233)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from datalake import ensaio
from datalake.api import capacidades, contrato
from datalake.api.app import create_app
from datalake.chaves import FONTE_USUARIO
from datalake.config import Settings
from datalake.schema import brutos, grupos
from datalake.schema import envios as tabela
from datalake.servicos import Servicos

from .conftest import Cliente, cabecalho, fixture_texto
from .test_autonomia import _cnj, ferramentas
from .test_consumo_cliente import emitir, headers
from .test_esteira import CNJ, HTML
from .test_webhooks import Mensageiro, _definir, _volta, c, mens  # noqa: F401

ROTA = "/v1/contribuicoes"
PJE = "tjrn-pje-1g"
NOVO = "<html><body><div class='novo-layout'>Processo</div></body></html>"
VALOR = "15.000,00"


def software(cli: Cliente, nome: str = "software", **extra: Any) -> dict[str, Any]:
    return emitir(cli, nome, contribuir=True, **extra)


def item(conteudo: Any = HTML, numero: str = CNJ, fonte: str = PJE, **extra: Any) -> dict[str, Any]:
    return {"numero": numero, "fonte": fonte, "conteudo": conteudo, **extra}


def chamar(cli: Cliente, a: dict[str, Any], *itens: Any, usuario: str = "u-1", **extra: Any) -> Any:
    corpo = {"usuario": usuario, "itens": list(itens), **extra}
    return cli.http.post(ROTA, headers=headers(a), json=corpo)


def mandar(cli: Cliente, a: dict[str, Any], *itens: Any, **extra: Any) -> dict[str, Any]:
    r = chamar(cli, a, *itens, **extra)
    assert r.status_code == 200, r.text
    contrato.Contribuicao.model_validate(r.json())
    dados: dict[str, Any] = r.json()
    return dados


def contar(cli: Cliente, t: Any, *onde: Any) -> int:
    async def ler() -> int:
        async with cli.servicos.db.leitura() as conn:
            return int(await conn.scalar(select(func.count()).select_from(t).where(*onde)) or 0)

    n: int = cli.http.portal.call(ler)  # type: ignore[union-attr]
    return n


def publicacao(codigo: int, texto: str, numero: str = CNJ) -> dict[str, Any]:
    base = json.loads(fixture_texto("djen_captura_json/caso_varias_publicacoes.json"))
    uma = {**base["items"][0], "id": codigo, "texto": texto}
    uma |= {"numero_processo": re.sub(r"\D", "", numero), "numeroprocessocommascara": numero}
    return {**base, "count": 1, "items": [uma]}


def em_segredo(cli: Cliente, numero: str = CNJ) -> None:
    """Outra fonte já disse que o processo corre em segredo, e contou o que sabia dele."""
    dados = {"numero": numero, "segredo_justica": True, "classe": "GUARDA DE INFANTE"}
    corpo = {"chave": f"tjrn-esaj-1g:{numero}:capa", "dados": dados}
    r = cli.post("/v1/classificados:lote", "ia", json={"itens": [corpo]})
    assert r.status_code == 200, r.text
    assert cli.get(f"/v1/entidades/{numero}").status_code == 200


# --- O que o software recebe --------------------------------------------------------------------


def test_manda_uma_pagina_e_recebe_a_ficha_na_mesma_chamada(cliente: Cliente) -> None:
    a = software(cliente)
    assert a["contribuir"] is True
    r = mandar(cliente, a, item())
    assert re.fullmatch(r"c-[a-z0-9]{8}", r["contribuicao"]) and r["contagem"] == {"na_ficha": 1}
    [p] = r["processos"]
    assert (p["numero"], p["em_segredo"], p["na_carteira"]) == (CNJ, False, True)
    assert p["ficha"]["dados"]["valor_causa"] == 15000.0 and p["ficha"]["confianca"]
    assert r["itens"][0]["parser"].startswith("pje_capa_html@")
    # A ficha é a mesma que a leitura comum entrega depois.
    depois = cliente.http.get(f"/v1/entidades/{CNJ}?formato=simples", headers=headers(a)).json()
    p["ficha"]["confianca"].pop("idade_dias"), depois["confianca"].pop("idade_dias")
    assert depois == p["ficha"]
    assert cliente.processar() == 0, "nada ficou para a esteira"


def test_soma_o_que_a_base_ja_tinha_com_o_que_chegou(cliente: Cliente) -> None:
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    a = software(cliente)
    r = mandar(
        cliente, a, item(publicacao(1, "Intime-se a parte autora em 15 dias."), fonte="djen")
    )
    ficha = r["processos"][0]["ficha"]
    assert ficha["dados"]["valor_causa"] == 15000.0, "veio da captura do robô"
    assert [x["texto"] for x in ficha["publicacoes"]] == ["Intime-se a parte autora em 15 dias."]


def test_varias_publicacoes_do_mesmo_processo_viram_uma_ficha(cliente: Cliente) -> None:
    a = software(cliente)
    textos = [f"Despacho número {i}: manifeste-se a parte ré em {i} dias." for i in range(5, 15)]
    pubs = [item(publicacao(i, t), fonte="djen") for i, t in enumerate(textos)]
    r = mandar(cliente, a, *pubs)
    assert r["contagem"] == {"na_ficha": 10} and len(r["processos"]) == 1
    assert r["processos"][0]["ficha"]["totais"]["publicacoes"] == 10


def test_repetir_a_chamada_nao_duplica_nem_deixa_registro(cliente: Cliente) -> None:
    a = software(cliente)
    pubs = [item(publicacao(i, f"Publicação de número {i}."), fonte="djen") for i in range(3)]
    primeira = mandar(cliente, a, item(), *pubs)
    antes = contar(cliente, brutos)
    outra = mandar(cliente, a, item(), *pubs, usuario="u-2")
    assert contar(cliente, brutos) == antes and outra["contagem"] == {"na_ficha": 4}
    assert outra["processos"][0]["ficha"]["totais"] == primeira["processos"][0]["ficha"]["totais"]
    # As mesmas passam a ser da chamada mais nova: desfazer a última é o que tira.
    lista = cliente.http.get(ROTA, headers=headers(a)).json()["contribuicoes"]
    por = {x["codigo"]: x["contagem"]["capturas"] for x in lista}
    assert por == {primeira["contribuicao"]: 0, outra["contribuicao"]: 4}


def test_o_que_o_robo_ja_tinha_trazido_nao_vira_do_software(cliente: Cliente) -> None:
    cliente.enviar(f"{PJE}:{CNJ}:captura", HTML)
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    a = software(cliente)
    r = mandar(cliente, a, item(tipo="capa"))
    assert r["contribuicao"] is None and r["processos"][0]["na_carteira"]
    assert contar(cliente, tabela) == 0


def test_um_item_ruim_nao_derruba_os_outros(cliente: Cliente) -> None:
    a = software(cliente)
    outro = _cnj(77)
    r = mandar(
        cliente,
        a,
        item(),
        item(numero="123"),
        item(NOVO, numero=outro),
        item(HTML, numero=_cnj(78)),
        item(fonte="curador"),
        item(fonte=FONTE_USUARIO),
        item(tipo="nao-existe"),
        item("   "),
    )
    assert [i["situacao"] for i in r["itens"]] == [
        "na_ficha", "recusada", "guardada", "guardada", "recusada", "recusada", "recusada",
        "recusada",
    ]  # fmt: skip
    dicas = [i["dica"] for i in r["itens"]]
    assert "CNJ inválido" in dicas[1] and "nenhum parser" in dicas[2]
    assert "não é o que você informou" in dicas[3] and "reservada" in dicas[4]
    fichas = {p["numero"]: p["ficha"] for p in r["processos"]}
    assert fichas[CNJ] and fichas[outro] is None


def test_o_que_nao_leu_vira_pendencia_e_o_parser_novo_completa(
    cliente: Cliente, pacote: Any
) -> None:
    a = software(cliente)
    r = mandar(cliente, a, item(NOVO))
    assert r["contagem"] == {"guardada": 1} and not r["processos"][0]["na_carteira"]
    [g] = cliente.get("/v1/grupos").json()["grupos"]
    assert g["motivo"] == "sem_script" and g["fonte"] == PJE
    visto = cliente.http.get(f"{ROTA}/{r['contribuicao']}", headers=headers(a)).json()
    assert visto["itens"][0]["destino"] == "pendente" and visto["nome"] == "usuário u-1"
    script = (
        'TIPO = "capa"\nVERSAO = 1\nFORMATOS = ("html",)\n\n\n'
        'def reconhece(item):\n    return "novo-layout" in item\n\n\n'
        f'def extrai(item):\n    return {{"numero": "{CNJ}", "classe": "Monitória"}}\n'
    )
    (pacote / "scripts" / "capa_nova.py").write_text(script, encoding="utf-8")
    cliente.http.portal.call(cliente.servicos.recarregar_biblioteca)  # type: ignore[union-attr]
    # O software manda de novo: agora é lida, e a pendência de antes se resolve com ela.
    r = mandar(cliente, a, item(NOVO, tipo="capa"))
    assert r["contagem"] == {"na_ficha": 1} and r["processos"][0]["na_carteira"]


def test_a_correcao_da_equipe_tambem_poe_na_carteira(cliente: Cliente) -> None:
    a = software(cliente)
    r = mandar(cliente, a, item(NOVO, tipo="capa"))
    [x] = cliente.http.get(f"{ROTA}/{r['contribuicao']}", headers=headers(a)).json()["itens"]
    dados = {"numero": CNJ, "classe": "Monitória"}
    ok = cliente.post(
        "/v1/pendencias/devolver", "ia", json={"itens": [{"bruto_id": x["id"], "dados": dados}]}
    )
    assert ok.json()["publicados"] == 1, ok.text
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(a)).status_code == 200


def test_pendencia_de_outro_que_agora_e_lida_nao_abre_o_segredo(
    cliente: Cliente, pacote: Any
) -> None:
    em_segredo(cliente)
    cliente.enviar(f"{PJE}:{CNJ}:capa", NOVO, etiquetas=["da-equipe"])
    cliente.processar()
    script = (
        'TIPO = "capa"\nVERSAO = 1\nFORMATOS = ("html",)\n\n\n'
        'def reconhece(item):\n    return "novo-layout" in item\n\n\n'
        f'def extrai(item):\n    return {{"numero": "{CNJ}", "classe": "Monitória"}}\n'
    )
    (pacote / "scripts" / "capa_nova.py").write_text(script, encoding="utf-8")
    cliente.http.portal.call(cliente.servicos.recarregar_biblioteca)  # type: ignore[union-attr]
    a = software(cliente)
    r = mandar(cliente, a, item(NOVO, tipo="capa"))
    assert r["contagem"] == {"na_ficha": 1} and not r["processos"][0]["na_carteira"]
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(a)).status_code == 404
    marcas = cliente.get(f"/v1/entidades/{CNJ}?formato=simples").json()["etiquetas"]
    assert marcas == ["da-equipe"], "a etiqueta de quem mandou antes continua"


# --- Segredo de justiça -------------------------------------------------------------------------


def test_em_segredo_a_resposta_so_tem_o_que_veio_na_chamada(cliente: Cliente) -> None:
    em_segredo(cliente)
    nota = {"entidade": CNJ, "chave": "segredo_da_equipe", "valor": "sim", "fonte": "equipe"}
    cliente.post("/v1/anotacoes:lote", json={"itens": [nota]})
    a = software(cliente)
    r = mandar(cliente, a, item(publicacao(1, "Vista ao Ministério Público."), fonte="djen"))
    [p] = r["processos"]
    assert p["em_segredo"] and not p["na_carteira"] and "só o que veio" in p["aviso"]
    texto = json.dumps(r, ensure_ascii=False)
    assert "Vista ao Ministério Público." in texto
    assert "GUARDA DE INFANTE" not in texto and "segredo_da_equipe" not in texto
    # Contribuir não é chave para abrir o resto.
    for url in (f"/v1/entidades/{CNJ}", f"/v1/entidades/{CNJ}/andamentos"):
        assert cliente.http.get(url, headers=headers(a)).status_code == 404
    assert cliente.http.get("/v1/entidades", headers=headers(a)).json()["itens"] == []
    # O que veio ficou guardado, para a equipe.
    assert "Vista ao" in json.dumps(cliente.get(f"/v1/entidades/{CNJ}").json(), ensure_ascii=False)


def test_em_segredo_nada_lido_nao_devolve_ficha(cliente: Cliente) -> None:
    em_segredo(cliente)
    [p] = mandar(cliente, software(cliente), item(NOVO))["processos"]
    assert p["em_segredo"] and p["ficha"] is None and not p["na_carteira"]


def test_segredo_dito_pela_propria_pagina(cliente: Cliente) -> None:
    a = software(cliente)
    pagina = json.loads(fixture_texto("robo_pje_capa_json/caso_so_dados_html.json"))
    r = mandar(cliente, a, item(pagina, numero=pagina["numero_processo"]))
    assert r["contagem"] == {"na_ficha": 1}, r
    assert r["processos"][0]["em_segredo"] and not r["processos"][0]["na_carteira"]
    assert r["processos"][0]["ficha"]["falta"] == []


# --- O anexo do usuário -------------------------------------------------------------------------


def test_anexo_alterado_nao_mexe_no_dado_do_tribunal(cliente: Cliente) -> None:
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    antes = cliente.get(f"/v1/entidades/{CNJ}?formato=simples").json()
    falso = HTML.replace(VALOR, "9.999.999,99").replace("EMPRESA EXEMPLO", "EMPRESA PLANTADA")
    falso = falso.replace("COMUM CÍVEL", "FALSO")
    assert falso.count("PLANTADA") and falso.count("9.999.999,99")
    r = mandar(cliente, software(cliente), item(falso, anexo_do_usuario=True))
    ficha = r["processos"][0]["ficha"]
    assert r["contagem"] == {"na_ficha": 1}, "lido e guardado, mas sem lugar na ficha"
    texto = json.dumps(ficha, ensure_ascii=False)
    assert "PLANTADA" not in texto and "9999999" not in texto and "FALSO" not in texto
    for campo in ("dados", "partes", "indicadores", "andamentos", "discordam", "falta", "totais"):
        assert ficha[campo] == antes[campo], campo


def test_anexo_preenche_o_que_falta_ate_o_tribunal_trazer(cliente: Cliente) -> None:
    a = software(cliente)
    r = mandar(cliente, a, item(HTML.replace(VALOR, "77.000,00"), anexo_do_usuario=True))
    ficha = r["processos"][0]["ficha"]
    assert ficha["dados"]["valor_causa"] == 77000.0
    assert ficha["fontes"]["valor_causa"] == [FONTE_USUARIO]
    assert "enviado por usuário" in ficha["confianca"]["motivos"][0]
    assert ficha["confianca"]["situacao"] != "em_dia" and not ficha["confianca"]["ultima_captura"]
    # A captura do tribunal chega e manda, mesmo mais velha que o anexo.
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML, capturado_em="2024-06-01T00:00:00Z")
    cliente.processar()
    f = cliente.get(f"/v1/entidades/{CNJ}?formato=simples").json()
    assert f["dados"]["valor_causa"] == 15000.0 and f["fontes"]["valor_causa"] == [PJE]
    assert f["discordam"] == []


def test_anexo_nao_encerra_o_pedido_de_captura(cliente: Cliente) -> None:
    pedido = {"itens": [{"entidade": CNJ, "peca": "capa"}]}
    cliente.post("/v1/pedidos:lote", json=pedido).raise_for_status()
    a = software(cliente)
    abertos = "/v1/pedidos?estado=aberto"
    mandar(cliente, a, item(anexo_do_usuario=True))
    assert len(cliente.get(abertos).json()["pedidos"]) == 1
    mandar(cliente, a, item())
    assert cliente.get(abertos).json()["pedidos"] == []


# --- O acesso -----------------------------------------------------------------------------------


def test_so_quem_tem_a_permissao_contribui(cliente: Cliente) -> None:
    leitor = emitir(cliente, "leitor")
    assert leitor["contribuir"] is False
    r = chamar(cliente, leitor, item())
    assert r.status_code == 403 and "permissão de contribuir" in r.text
    corpo = {"usuario": "u", "itens": [item()]}
    for papel in ("leitor_a", "ia", "robo", "curador"):
        assert cliente.post(ROTA, papel, json=corpo).status_code == 403, papel
    assert cliente.http.post(ROTA, json=corpo).status_code == 401
    # Liga e desliga sem trocar o token.
    url = f"/v1/compartilhamentos/{leitor['id']}"
    for liga, esperado in ((True, 200), (False, 403)):
        r = cliente.http.patch(url, json={"contribuir": liga}, headers=cabecalho("curador"))
        assert r.json()["contribuir"] is liga
        assert chamar(cliente, leitor, item()).status_code == esperado
        eu = cliente.http.get("/v1/quem-sou", headers=headers(leitor)).json()
        assert eu["contribuir"] is liga
    agente = {"agente": "x", "permissoes": ["ler"], "contribuir": True}
    assert cliente.post("/v1/compartilhamentos", json=agente).status_code == 422


def test_contribuir_nao_abre_mais_nada(cliente: Cliente) -> None:
    com, sem = software(cliente), emitir(cliente, "leitor")
    regras = capacidades.indexar(cliente.http.app)  # type: ignore[arg-type]
    so_dele = set()
    for rota in cliente.http.app.routes:  # type: ignore[attr-defined]
        if getattr(rota, "name", None) not in regras:
            continue
        for metodo in rota.methods - {"HEAD"}:
            url = re.sub(r"\{[^}]+\}", "1", rota.path)
            r, s = (
                cliente.http.request(metodo, url, headers=headers(x), json={}) for x in (com, sem)
            )
            if (r.status_code == 403) != (s.status_code == 403):
                so_dele.add(rota.name)
    assert so_dele == {
        "contribuir",
        "receber_publicacoes",
        "corrigir_publicacao",
        "listar_correcoes",
        "listar_contribuicoes",
        "ver_contribuicao",
        "desfazer_contribuicao",
    }
    assert ferramentas(cliente, com["token"]) == ferramentas(cliente, sem["token"])


def test_o_usuario_e_um_codigo_e_nao_um_documento(cliente: Cliente) -> None:
    a = software(cliente)
    for ruim in ("529.982.247-25", "52998224725", "joao@exemplo.com", "Maria Silva", ""):
        assert chamar(cliente, a, item(), usuario=ruim).status_code == 422, ruim
    r = chamar(cliente, a, item(), usuario="529.982.247-25")
    assert "código interno" in r.text
    assert chamar(cliente, a, *[item()] * 31).status_code == 422


# --- A cota -------------------------------------------------------------------------------------


@pytest.fixture
def apertado(settings: Settings) -> Iterator[Cliente]:
    novas = settings.model_copy(
        update={"contribuicao_por_usuario": 3, "contribuicao_por_software": 5}
    )
    servicos = Servicos(novas)
    with TestClient(create_app(novas, servicos, tarefas=False)) as http:
        yield Cliente(http, servicos)


def test_um_usuario_nao_gasta_a_vez_do_outro(
    apertado: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    agora = [1_800_000_000.0]
    monkeypatch.setattr("datalake.api.rotas.contribuir.time.time", lambda: agora[0])
    minuto = staticmethod(lambda: int(agora[0] // 60))
    monkeypatch.setattr("datalake.api.auth.PorMinuto.agora", minuto)
    a = software(apertado, dias=365)
    assert chamar(apertado, a, item(), item(NOVO), item(NOVO + " ")).status_code == 200
    antes = contar(apertado, brutos)
    r = chamar(apertado, a, item(NOVO + "  "))
    assert r.status_code == 429 and "deste usuário" in r.text and "nada desta" in r.text
    assert int(r.headers["retry-after"]) >= 1 and contar(apertado, brutos) == antes
    assert chamar(apertado, a, item(), item(), usuario="u-2").status_code == 200
    r = chamar(apertado, a, item(), usuario="u-3")
    assert r.status_code == 429 and "deste software" in r.text
    outro = software(apertado, "outro", dias=365)
    assert chamar(apertado, outro, item()).status_code == 200
    agora[0] += 60
    assert chamar(apertado, a, item()).status_code == 200


# --- Desfazer -----------------------------------------------------------------------------------


def test_desfaz_so_o_proprio_e_a_ficha_volta(cliente: Cliente) -> None:
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    antes = cliente.get(f"/v1/entidades/{CNJ}?formato=simples").json()
    a, outro = software(cliente), software(cliente, "outro")
    novo = _cnj(77)
    pub = item(publicacao(9, "Publicação mandada por engano."), fonte="djen")
    r = mandar(cliente, a, pub, item(publicacao(8, "De outro.", novo), numero=novo, fonte="djen"))
    url = f"{ROTA}/{r['contribuicao']}/desfazer"
    assert cliente.http.post(url, headers=headers(outro), json={}).status_code == 404
    previa = cliente.http.post(url, headers=headers(a), json={}).json()
    assert previa["somem"] == 1 and previa["aplicado"] is False
    feito = cliente.http.post(url, headers=headers(a), json={"aplicar": True}).json()
    contrato.ContribuicaoDesfeita.model_validate(feito)
    assert feito["restam"] == 0
    depois = cliente.get(f"/v1/entidades/{CNJ}?formato=simples").json()
    for f in (antes, depois):
        f["confianca"].pop("idade_dias")
    assert depois == antes and cliente.get(f"/v1/entidades/{novo}").status_code == 404
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(a)).status_code == 404


def test_desfazer_uma_nao_tira_da_carteira_o_que_outra_trouxe(cliente: Cliente) -> None:
    a = software(cliente)
    primeira = mandar(cliente, a, item())
    segunda = mandar(cliente, a, item(publicacao(1, "Outra coisa."), fonte="djen"))
    for r, ainda in ((segunda, 200), (primeira, 404)):
        url = f"{ROTA}/{r['contribuicao']}/desfazer"
        cliente.http.post(url, headers=headers(a), json={"aplicar": True}).raise_for_status()
        ver = cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(a))
        assert ver.status_code == ainda


def test_o_que_dois_softwares_mandaram_nao_sai_com_um(cliente: Cliente) -> None:
    a, b = software(cliente), software(cliente, "outro")
    r = mandar(cliente, a, item())
    mandar(cliente, b, item())
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(b)).status_code == 200
    url = f"{ROTA}/{r['contribuicao']}/desfazer"
    cliente.http.post(url, headers=headers(a), json={"aplicar": True})
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=headers(b)).status_code == 200


def test_o_curador_ve_e_desfaz_e_as_remessas_da_equipe_ficam_a_parte(cliente: Cliente) -> None:
    r = mandar(cliente, software(cliente), item())
    assert cliente.get("/v1/envios").json()["envios"] == []
    [x] = cliente.get(ROTA).json()["contribuicoes"]
    assert (x["codigo"], x["nome"]) == (r["contribuicao"], "usuário u-1")
    assert cliente.post(f"{ROTA}/{x['codigo']}/desfazer", json={"aplicar": True}).status_code == 200
    assert cliente.get(f"/v1/entidades/{CNJ}").status_code == 404
    assert cliente.post(f"{ROTA}/abcdefgh/desfazer", json={}).status_code == 404


# --- O aviso, a falha e o resto -----------------------------------------------------------------


def test_o_que_o_software_traz_avisa_quem_acompanha(
    c: Cliente,  # noqa: F811
    mens: Mensageiro,  # noqa: F811
) -> None:
    a = software(c)
    b = emitir(c, "b")
    c.enviar(f"{PJE}:{CNJ}:capa", HTML, etiquetas=["cliente_b"])
    c.processar()
    r = c.http.put("/v1/webhook", json={"url": "https://b.exemplo.com/x"}, headers=headers(b))
    assert r.status_code == 200, r.text
    assert _volta(c) == 0
    mandar(c, a, item(publicacao(1, "Intime-se a parte autora."), fonte="djen"))
    assert _volta(c) == 1
    [p] = mens.processos("b")
    assert p["processo"] == CNJ and "publicacoes" in p["assuntos"]


def test_erro_ao_publicar_nao_perde_o_que_chegou(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = software(cliente)

    async def quebra(*_: Any, **__: Any) -> Any:
        raise RuntimeError("defeito na ficha")

    with monkeypatch.context() as m:
        m.setattr("datalake.pipeline.atualizar_entidade", quebra)
        r = mandar(cliente, a, item(), item(publicacao(1, "Também chegou."), fonte="djen"))
    assert r["contagem"] == {"lendo": 2} and r["contribuicao"]
    cliente.processar()
    ver = cliente.http.get(f"/v1/entidades/{CNJ}?formato=simples", headers=headers(a)).json()
    assert ver["dados"]["valor_causa"] == 15000.0 and ver["totais"]["publicacoes"] == 1


def test_pagina_de_sessao_vencida_e_recusada_com_o_motivo(cliente: Cliente) -> None:
    r = mandar(cliente, software(cliente), item("<body>Sessão expirada</body>", tipo="capa"))
    [i] = r["itens"]
    assert i["situacao"] == "recusada" and "login ou sessão expirada: capture de novo" in i["dica"]
    assert r["processos"][0]["ficha"] is None and contar(cliente, grupos) == 0


def test_ficha_que_nao_cabe_diz_onde_ler(cliente: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("datalake.api.rotas.contribuir.TETO", 1_000)
    outro = _cnj(77)
    r = mandar(cliente, software(cliente), item(), item(HTML.replace(CNJ, outro), numero=outro))
    primeiro, segundo = r["processos"]
    assert primeiro["ficha"] and segundo["ficha"] is None and outro in segundo["aviso"]


def test_paginas_tentadas_existem_na_biblioteca(cliente: Cliente) -> None:
    tipos = {s.tipo for s in cliente.servicos.biblioteca.scripts.values()}
    assert set(ensaio.PAGINAS) <= tipos


def test_processo_retirado_a_pedido_nao_volta_pela_contribuicao(cliente: Cliente) -> None:
    """D-276: o item é recusado e dito, e os outros da mesma chamada seguem."""
    motivo = {"motivo": "pedido do titular", "aplicar": True}
    assert cliente.post(f"/v1/entidades/{CNJ}/retirar", json=motivo).status_code == 200
    outro = "0000001-13.2024.8.20.0001"
    a = software(cliente)
    r = mandar(cliente, a, item(), item(HTML.replace(CNJ, outro), outro))
    assert [i["situacao"] for i in r["itens"]] == ["recusada", "na_ficha"]
    assert r["itens"][0]["motivo"] == "retirado" and "a pedido" in r["itens"][0]["dica"]
    assert [p["numero"] for p in r["processos"]] == [outro]
    assert cliente.get(f"/v1/entidades/{CNJ}").status_code == 404
