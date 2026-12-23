"""Regressões das issues 49–52 com dados sintéticos."""

import json

import pytest

from datalake.ab2l import exportar
from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar
from datalake.limpeza_html import limpar_html
from datalake.pessoas import vinculos_de

from .conftest import PACOTE, Cliente, fixture_texto
from .test_esteira import CNJ
from .test_mcp import _ferramenta


@pytest.mark.parametrize("tipo", ["captura", "publicacao"])
def test_vazia(cliente: Cliente, tipo: str) -> None:
    chave = f"djen:{CNJ}:{tipo}"
    for count, estado in [(0, "sem_mudanca"), (1, "sem_script")]:
        r = cliente.enviar(chave, {"status": "success", "count": count, "items": []})
        cliente.processar()
        assert cliente.get(f"/v1/brutos/{r['id']}", "ia").json()["estado"] == estado
    assert cliente.get(f"/v1/entidades/{CNJ}", "ia").status_code == 404


def test_mcp_json(cliente: Cliente) -> None:
    codigo = """import json
TIPO="capa"
VERSAO=1
FORMATOS=("json",)
def reconhece(item):
    return isinstance(json.loads(item),(list,dict))
def extrai(item):
    return {"classe":"Teste"}
"""
    for entrada in [{"nome": "A"}, [{"nome": "A"}]]:
        resposta = _ferramenta(
            cliente, "ia", "testar_script", nome="teste_json", codigo=codigo, entrada=entrada
        )
        assert json.loads(resposta)["valido"]


def test_html(cliente: Cliente) -> None:
    item = fixture_texto("eproc_captura_html/caso_eventos.html")
    ruido = "<style>css</style><!-- ruido -->"
    ruido += (
        '<script>ruido</script><input type="hidden" name="javax.faces.ViewState" value="ruido">'
    )
    ruido += '<a onclick="abrir(123)" href="/doc/1">doc</a>'
    conteudo = item.replace("<body>", "<body>" + ruido)
    limpo = limpar_html(conteudo)
    assert "ruido" not in limpo and "abrir(123)" in limpo and "/doc/1" in limpo
    cliente.enviar(f"eproc:{CNJ}:captura", conteudo)
    cliente.enviar(f"pje:{CNJ}:captura", fixture_texto("pje_autos_html/caso_parcial.html"))
    cliente.processar()
    ficha = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]
    assert "1 de 2" in ficha["campos"]["aviso_captura"]["valor"]
    assert len(ficha["listas"]["movimentos"]) == 3 and not ficha["marcos"]
    assert len(ficha["listas"]["documentos"]) == 1
    assert len(exportar(CNJ, ficha)[0]["processosVinculados"]) == 1
    assert "Ninguém" not in _ferramenta(
        cliente, "ia", "buscar_pessoa", nome_completo="empresa exemplo"
    )


def test_favicon(cliente: Cliente) -> None:
    r = cliente.http.get("/favicon.svg")
    assert r.headers["content-type"] == "image/svg+xml" and "<svg" in r.text
    for url in ["/", "/ui"]:
        assert "/favicon.svg" in cliente.http.get(url).text


def test_merge() -> None:
    registros = []
    for fonte, grau in [("jusbr", None), ("pdpj", "G1"), ("pje", "G2")]:
        movs = [
            {
                "id": str(i),
                "descricao": f"Evento {i}",
                "data_hora": "2025-01-01T12:00:00",
                "grau": grau,
            }
            for i in range(101)
        ]
        if grau == "G2":
            movs = movs[:1]
        registros.append(Registro(fonte, fonte, "movimentacao", {"movimentos": movs}, 1))
        registros.append(
            Registro(
                fonte,
                fonte,
                "documentos",
                {
                    "documentos": [
                        {
                            "id": "123",
                            "nome": "Certidão" + (".html" if grau else ""),
                            "tipo": "Certidão",
                            "data_juntada": "2025-01-01T12:00" + (":01.003" if grau else ""),
                        }
                    ]
                },
                1,
            )
        )
    ficha = consolidar(registros, carregar([PACOTE]))
    mov = ficha["listas"]["movimentos"]
    assert len(mov) == 102 and sum(m.get("grau") == "G1" for m in mov) == 101
    assert len(exportar(CNJ, ficha)[0]["movimentacoes"]) == 102
    docs = ficha["listas"]["documentos"]
    assert len(docs) == 1 and "divergencias" not in docs[0]


def test_advogado_publicacao() -> None:
    pub = {"id": "p1", "texto": "Intimação", "advogados": [{"nome": "João", "oab": "RN123"}]}
    ficha = {"campos": {}, "listas": {"publicacoes": [pub, pub]}}
    assert len(vinculos_de(CNJ, ficha)) == 1
    ab = exportar(CNJ, ficha)[0]
    assert len(ab["advogados"]) == 1 and ab["advogados"][0]["parte"] == ""
    assert ab["movimentacoes"][0]["texto"] == "Intimação"


def test_pdpj_e_eproc(cliente: Cliente) -> None:
    d = json.loads(fixture_texto("captura_jusbr_json/caso_pdpj.json"))[0]
    d["numeroProcesso"] = CNJ
    t = d["tramitacaoAtual"]
    t.pop("grau")
    d["tramitacoes"] = []
    t["partes"] = [
        {
            "nome": "Empresa Éxemplo S.A.",
            "polo": "ATIVO",
            "representantes": [{"nome": "ANA EXEMPLO", "oab": "RJ76543"}],
        }
    ]
    t["movimentos"] = [
        {
            "dataHora": "2025-01-10T12:10:02",
            "descricao": "PETIÇÃO PROTOCOLADA JUNTADA",
            "tipo": {"nome": "Juntada"},
            "idDocumento": "123",
        }
    ]
    t["documentos"] = [
        {
            "idOrigem": "123",
            "id": "uuid-exemplo",
            "nome": "Certidão.html",
            "arquivo": {"tipo": "TEXT_HTML"},
        }
    ]
    t["processosRelacionados"] = [
        {"numeroProcesso": "10000015220268190001", "tipoRelacao": "CONEXAO"}
    ]
    cliente.enviar(f"pdpj:{CNJ}:captura", [d])
    cliente.enviar(f"eproc:{CNJ}:captura", fixture_texto("eproc_captura_html/caso_eventos.html"))
    cliente.processar()
    ficha = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]
    listas = ficha["listas"]
    assert len(listas["movimentos"]) == 2
    mov = listas["movimentos"][-1]
    assert mov["descricao"] == "CONTESTAÇÃO" and mov["grau"] == "G1"
    assert len(mov["fontes"]) == 2 and mov["divergencias"]["descricao"]
    assert listas["documentos"][0]["ids"]["pdpj"] == "uuid-exemplo"
    assert len(listas["processos_relacionados"]) == 1
    ab = exportar(CNJ, ficha)[0]
    assert len(ab["advogados"]) == 1 and ab["advogados"][0]["dadosComplementares"]
    assert ab["capa"]["nivelSigilo"] == "0"
    assert ab["documentos"][0]["mimeType"] == "text/html"


def test_diario_e_repeticoes() -> None:
    registros = []
    for fonte, dia in [("pdpj", "10"), ("pje", "11")]:
        movs = [
            dict(
                id=f"{fonte}{n}",
                descricao="Disponibilizado no DJ Eletrônico em 10/01/2025",
                data_hora=f"2025-01-{dia}T12:00",
            )
            for n in range(2)
        ]
        registros.append(Registro(fonte, fonte, "movimentacao", {"movimentos": movs}, 1))
    mov = consolidar(registros, carregar([PACOTE]))["listas"]["movimentos"]
    assert len(mov) == 2 and all(len(m["fontes"]) == 2 for m in mov)


def test_reparo_paginado_preserva_original(cliente: Cliente) -> None:
    html = (
        "<html><body><script>"
        + "ruido" * 22000
        + "</script><div>"
        + ("Maria Exemplo<br>" * 1200)
        + "</div></body></html>"
    )
    bid = cliente.enviar(f"teste:{CNJ}:captura", html)["id"]
    cliente.processar()
    bruto = cliente.get(f"/v1/brutos/{bid}?conteudo=true", "ia").json()
    assert bruto["conteudo"] == html
    [grupo] = json.loads(_ferramenta(cliente, "supervisor", "ver_operacao", visao="diagnostico"))[
        "grupos"
    ]
    gid = grupo["grupo_id"]

    def pagina(inicio: int) -> dict:
        return json.loads(
            _ferramenta(cliente, "supervisor", "preparar_reparo", grupo_id=gid, inicio=inicio)
        )["amostras"][0]

    primeira = pagina(0)
    assert primeira["proximo_inicio"] == 16000
    segunda = pagina(primeira["proximo_inicio"])
    assert segunda["conteudo"] and not segunda["truncado"]
    for parte in [primeira, segunda]:
        assert "Maria" not in parte["conteudo"] and "ruido" not in parte["conteudo"]
