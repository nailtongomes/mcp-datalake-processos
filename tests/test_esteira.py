"""A esteira de ponta a ponta, pela API: entra bruto, sai limpo; o que falha vira pendência."""

from __future__ import annotations

import json
from pathlib import Path

from .conftest import Cliente, cabecalho, fixture_texto

CNJ = "0801234-12.2024.8.20.0001"
CAPA = f"tjrn-pje-1g:{CNJ}:capa"
PUB = f"djen:{CNJ}:publicacao"
HTML = fixture_texto("pje_capa_html/caso_basico.html")
DJEN = json.loads(fixture_texto("djen_publicacao_json/caso_duas_publicacoes.json"))

# Mesmo processo, layout que nenhum script conhece.
HTML_NOVO = """<html><body><section class="capa">
<p class="campo"><b>Processo</b> <span>0801234-12.2024.8.20.0001</span></p>
<p class="campo"><b>Classe</b> <span>PROCEDIMENTO COMUM CÍVEL</span></p>
<p class="campo"><b>Vara</b> <span>3ª Vara Cível</span></p>
<p class="campo"><b>Autor</b> <span>MARIA DE TESTE</span></p>
</section></body></html>"""

SCRIPT_NOVO = """
import re
TIPO = "capa"
VERSAO = 1
FORMATOS = ("html",)

def reconhece(item):
    return 'class="capa"' in item

def extrai(item):
    campos = dict(re.findall(r"<b>([^<]+)</b> <span>([^<]+)</span>", item))
    return {
        "numero": campos["Processo"],
        "classe": campos["Classe"],
        "orgao_julgador": campos["Vara"],
        "partes": [{"polo": "ativo", "nome": campos["Autor"]}],
    }
"""


def _cnj(sequencial: str, resto: str) -> str:
    """CNJ sintético com o dígito verificador certo (a esteira recusa o errado, D-52)."""
    n, j_tr_o = sequencial, resto.replace(".", "")
    return f"{n}-{98 - int(n + j_tr_o + '00') % 97:02d}.{resto}"


def _script(pacote: Path, nome: str, codigo: str) -> None:
    (pacote / "scripts" / f"{nome}.py").write_text(codigo, encoding="utf-8")


def test_novo_limpo_e_consumo(cliente: Cliente) -> None:
    r = cliente.enviar(
        CAPA, HTML, origem="https://pje.exemplo/consulta", motor="tjrn-pje-1g", clientes=["a"]
    )
    assert r["status"] == "novo"
    cliente.enviar(PUB, DJEN, clientes=["a", "b"])  # JSON como objeto
    assert cliente.processar() == 2

    nota = cliente.get(f"/v1/entidades/{CNJ}", "leitor_a").json()
    assert nota["fontes"] == ["djen", "tjrn-pje-1g"]
    assert nota["tipos"] == ["capa", "publicacao"]
    capa = next(x for x in nota["registros"] if x["tipo"] == "capa")
    assert capa["dados"]["classe"] == "PROCEDIMENTO COMUM CÍVEL (7)"
    assert capa["script"] == {"nome": "pje_capa_html", "versao": 1}
    assert capa["bruto"]["origem"] == "https://pje.exemplo/consulta"
    assert capa["bruto"]["corpo_disponivel"] is True
    assert "MARIA DE TESTE" in capa["bruto"]["trecho"]

    # Entidade sem máscara cai na mesma nota.
    assert cliente.get("/v1/entidades/08012341220248200001", "leitor_a").status_code == 200

    feed = cliente.get("/v1/limpos?limite=1", "ia").json()
    assert len(feed["itens"]) == 1
    resto = cliente.get(f"/v1/limpos?desde={feed['proximo']}", "ia").json()
    assert len(resto["itens"]) == 1 and resto["itens"][0]["id"] > feed["proximo"]


def test_repetido_sem_mudanca_e_nova_versao(cliente: Cliente) -> None:
    assert cliente.enviar(CAPA, HTML)["status"] == "novo"
    assert cliente.enviar(CAPA, HTML)["status"] == "repetido"
    cliente.processar()

    # O HTML mudou (sessão e horário da consulta), a informação não.
    so_ruido = HTML.replace("sess-8812", "sess-1234").replace("10:31:02", "11:00:00")
    assert cliente.enviar(CAPA, so_ruido)["status"] == "nova_versao"
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/{CAPA}/versoes", "ia").json()["versoes"]
    assert len(versoes) == 1

    mudou = HTML.replace("R$ 15.000,00", "R$ 20.000,00")
    cliente.enviar(CAPA, mudou)
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/{CAPA}/versoes", "ia").json()["versoes"]
    assert [v["versao"] for v in versoes] == [2, 1]
    assert versoes[0]["dados"]["valor_causa"] == 20000.0

    resumo = cliente.get("/v1/resumo", "ia").json()
    assert resumo["tratados"] == 3 and resumo["publicados"] == 2 and resumo["sem_mudanca"] == 1
    assert resumo["percentual_sem_intervencao"] == 100
    assert resumo["texto"].startswith("3 tratados (100% sem intervenção), nenhum item parado")


def test_formato_novo_vira_pendencia_e_script_novo_reprocessa(
    cliente: Cliente, pacote: Path
) -> None:
    cliente.enviar(CAPA, HTML)
    for i in range(3):
        numero = _cnj(f"080123{i}", "2024.8.20.0001")
        cliente.enviar(f"tjrn-pje-2g:{numero}:capa", HTML_NOVO.replace(CNJ, numero))
    cliente.processar()

    grupos = cliente.get("/v1/grupos", "ia").json()["grupos"]
    assert len(grupos) == 1
    g = grupos[0]
    assert (g["motivo"], g["itens"], g["fonte"], g["formato"]) == (
        "sem_script",
        3,
        "tjrn-pje-2g",
        "html",
    )
    assert "MARIA DE TESTE" in g["exemplo"]["trecho"]
    resumo = cliente.get("/v1/resumo", "ia").json()
    assert resumo["texto"] == (
        "1 tratado (25% sem intervenção), 1 formato pendente com 3 itens parados (1 novo)"
    )

    _script(pacote, "pje2g_capa_html", SCRIPT_NOVO)
    info = cliente.post("/v1/biblioteca/recarregar").json()
    assert info["scripts_novos"] == ["pje2g_capa_html@1"]
    assert info["reprocessados"] == 3
    cliente.processar()

    assert cliente.get("/v1/grupos", "ia").json()["grupos"] == []
    resolvidos = cliente.get("/v1/grupos?estado=resolvido", "ia").json()["grupos"]
    assert len(resolvidos) == 1 and resolvidos[0]["resolvido_em"]
    resumo = cliente.get("/v1/resumo", "ia").json()
    assert resumo["itens_parados"] == 0 and resumo["tratados"] == 4
    assert resumo["resolucao_formato_seconds"]["resolvidos"] == 1
    # Resolvidos depois de pendência não contam como "sem intervenção".
    assert resumo["percentual_sem_intervencao"] == 25


def test_saida_fora_do_schema_falha_e_nao_publica(cliente: Cliente, pacote: Path) -> None:
    _script(
        pacote, "capa_errada", SCRIPT_NOVO.replace('"classe": campos["Classe"],', '"classe": 7,')
    )
    cliente.post("/v1/biblioteca/recarregar")
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.processar()
    g = cliente.get("/v1/grupos", "ia").json()["grupos"][0]
    assert g["motivo"] == "schema_invalido"
    assert "classe" in g["ultimo_erro"]
    assert cliente.get(f"/v1/chaves/{CAPA}/versoes", "ia").status_code == 404


def test_excecao_e_timeout_viram_pendencia(cliente: Cliente, pacote: Path) -> None:
    _script(
        pacote,
        "capa_lenta",
        SCRIPT_NOVO.replace(
            "def extrai(item):\n", "def extrai(item):\n    while True:\n        pass\n"
        ),
    )
    _script(
        pacote,
        "pub_quebrada",
        """
TIPO = "publicacao"
VERSAO = 1
def reconhece(item):
    return "quebra" in item
def extrai(item):
    return 1 / 0
""",
    )
    cliente.post("/v1/biblioteca/recarregar")
    cliente.servicos.executor.timeout = 1
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.enviar(PUB, "texto que quebra o script")
    cliente.processar()
    motivos = {g["motivo"]: g for g in cliente.get("/v1/grupos", "ia").json()["grupos"]}
    assert set(motivos) == {"timeout", "excecao"}
    assert "ZeroDivisionError" in motivos["excecao"]["ultimo_erro"]
    # O executor se recupera depois de matar o processo preso.
    cliente.enviar(f"tjrn-pje-1g:{CNJ}:capa", HTML)
    cliente.processar()
    assert cliente.get(f"/v1/chaves/{CAPA}/versoes", "ia").status_code == 200


def test_classificacao_externa(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.processar()
    grupo = cliente.get("/v1/grupos", "ia").json()["grupos"][0]

    bloco = cliente.post(f"/v1/grupos/{grupo['id']}/reservar?n=5", "ia").json()
    assert len(bloco["itens"]) == 1
    item = bloco["itens"][0]
    assert item["conteudo"] == HTML_NOVO
    assert bloco["schema"]["title"] == "Capa do processo"
    # Reservado: não sai de novo para outro agente.
    assert cliente.post(f"/v1/grupos/{grupo['id']}/reservar", "ia").json()["itens"] == []

    ruim = cliente.post(
        f"/v1/brutos/{item['id']}/classificacao", "ia", json={"dados": {"numero": "x"}}
    )
    assert ruim.status_code == 422

    dados = {
        "numero": CNJ,
        "classe": "PROCEDIMENTO COMUM CÍVEL",
        "orgao_julgador": "3ª Vara Cível",
        "partes": [{"polo": "ativo", "nome": "MARIA DE TESTE"}],
    }
    ok = cliente.post(
        f"/v1/brutos/{item['id']}/classificacao", "ia", json={"dados": dados, "autor": "n8n-claude"}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["estado"] == "limpo"
    versao = cliente.get(f"/v1/chaves/{CAPA}/versoes", "ia").json()["versoes"][0]
    assert versao["script"] == {"nome": "externo:n8n-claude", "versao": 0}
    assert cliente.get("/v1/grupos", "ia").json()["grupos"] == []
    # Não pendente: 409.
    de_novo = cliente.post(f"/v1/brutos/{item['id']}/classificacao", "ia", json={"dados": dados})
    assert de_novo.status_code == 409
    acoes = [a["acao"] for a in cliente.get("/v1/auditoria").json()["itens"]]
    assert "classificacao_externa" in acoes and "reservar" in acoes


def test_descartar_pendencia(cliente: Cliente) -> None:
    r = cliente.enviar(CAPA, "<html><body><div class='erro'>Captcha</div></body></html>")
    cliente.processar()
    assert (
        cliente.post(
            f"/v1/brutos/{r['id']}/descartar", "ia", json={"motivo": "captcha"}
        ).status_code
        == 403
    )
    assert (
        cliente.post(f"/v1/brutos/{r['id']}/descartar", json={"motivo": "captcha"}).status_code
        == 200
    )
    assert cliente.get("/v1/grupos", "ia").json()["grupos"] == []


def test_captura_antiga_reprocessada_nao_volta_no_tempo(cliente: Cliente, pacote: Path) -> None:
    antigo = cliente.enviar(CAPA, HTML_NOVO)
    cliente.processar()  # sem script: pendente
    cliente.enviar(CAPA, HTML)  # captura mais nova, layout conhecido
    cliente.processar()
    _script(pacote, "pje2g_capa_html", SCRIPT_NOVO)
    cliente.post("/v1/biblioteca/recarregar")
    cliente.processar()
    bruto = cliente.get(f"/v1/brutos/{antigo['id']}", "ia").json()
    assert bruto["estado"] == "superado"
    versoes = cliente.get(f"/v1/chaves/{CAPA}/versoes", "ia").json()["versoes"]
    assert len(versoes) == 1 and versoes[0]["script"]["nome"] == "pje_capa_html"


def test_versao_igual_com_codigo_diferente_e_recusada(cliente: Cliente, pacote: Path) -> None:
    caminho = pacote / "scripts" / "pje_capa_html.py"
    caminho.write_text(caminho.read_text() + "\n# mudança\n", encoding="utf-8")
    r = cliente.post("/v1/biblioteca/recarregar")
    assert r.status_code == 422 and "aumente VERSAO" in r.json()["detail"]
    caminho.write_text(caminho.read_text().replace("VERSAO = 1", "VERSAO = 2"), encoding="utf-8")
    assert cliente.post("/v1/biblioteca/recarregar").json()["scripts_novos"] == ["pje_capa_html@2"]


def test_escopo_por_cliente(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML, clientes=["a"])
    cliente.enviar(PUB, DJEN, clientes=["b"])
    cliente.processar()
    tipos_a = [x["tipo"] for x in cliente.get("/v1/limpos", "leitor_a").json()["itens"]]
    tipos_b = [x["tipo"] for x in cliente.get("/v1/limpos", "leitor_b").json()["itens"]]
    assert tipos_a == ["capa"] and tipos_b == ["publicacao"]
    assert "pendentes" not in cliente.get(f"/v1/entidades/{CNJ}", "leitor_a").json()
    # Outro robô captura a mesma chave para o cliente b: o acesso se acumula.
    cliente.enviar(CAPA, HTML, clientes=["b"])
    assert len(cliente.get("/v1/limpos", "leitor_b").json()["itens"]) == 2


def test_papeis(cliente: Cliente) -> None:
    h = cliente.http
    assert h.get("/v1/limpos").status_code == 401
    assert h.get("/v1/limpos", headers={"Authorization": "Bearer errado"}).status_code == 401
    assert h.get("/v1/limpos", headers=cabecalho("robo")).status_code == 403
    corpo = {"chave": CAPA, "conteudo": HTML}
    assert h.post("/v1/brutos", json=corpo, headers=cabecalho("leitor_a")).status_code == 403
    assert h.get("/v1/grupos", headers=cabecalho("leitor_a")).status_code == 403
    assert h.get("/v1/brutos/1", headers=cabecalho("leitor_a")).status_code == 403
    assert h.post("/v1/biblioteca/recarregar", headers=cabecalho("ia")).status_code == 403
    quem = h.get("/v1/quem-sou", headers=cabecalho("leitor_a")).json()
    assert (
        quem["papel"] == "leitor" and quem["cliente"] == "a" and quem["token"].startswith("token:")
    )


def test_lote_e_validacao(cliente: Cliente) -> None:
    r = cliente.http.post(
        "/v1/brutos:lote",
        headers=cabecalho("robo"),
        json={
            "itens": [
                {"chave": CAPA, "conteudo": HTML},
                {"chave": "chave-sem-formato", "conteudo": "x"},
                {"chave": PUB, "conteudo": "   "},
                {"chave": CAPA, "conteudo": HTML},
            ]
        },
    ).json()
    assert [x["status"] for x in r["resultados"]] == ["novo", "invalido", "invalido", "repetido"]
    assert r["contagem"] == {"novo": 1, "invalido": 2, "repetido": 1}
    unico = cliente.http.post(
        "/v1/brutos", headers=cabecalho("robo"), json={"chave": "a:b", "conteudo": "x"}
    )
    assert unico.status_code == 422


def test_retencao_descarta_corpo_so_do_incorporado(cliente: Cliente) -> None:
    cliente.servicos.settings.retencao_bruto_seconds = 0
    limpo = cliente.enviar(CAPA, HTML)
    pendente = cliente.enviar(PUB, "texto solto sem script nenhum")
    cliente.processar()
    r = cliente.post("/v1/manutencao").json()
    assert r == {
        "brutos_marcados": 1,
        "corpos_apagados": 1,
        "corpos_arquivados": 0,
        "versoes_podadas": 0,
        "dados_compactados": 0,
        "fichas_compactadas": 0,
        "eventos_apagados": 0,
    }
    b = cliente.get(f"/v1/brutos/{limpo['id']}?conteudo=true", "ia").json()
    assert b["conteudo"] is None and b["hash_bruto"] and b["trecho"]
    p = cliente.get(f"/v1/brutos/{pendente['id']}?conteudo=true", "ia").json()
    assert p["conteudo"] == "texto solto sem script nenhum"
    # O reenvio do mesmo conteúdo continua reconhecido pelo hash.
    assert cliente.enviar(CAPA, HTML)["status"] == "repetido"
