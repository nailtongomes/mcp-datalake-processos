"""Casos de uso comuns de quem consome o datalake (D-58 a D-62).

Contato da pessoa para acordo, perfil para análise de litigância, fichas em lote para uma IA,
exportar e devolver com aviso de ficha que mudou, links de documentos e dados completos, e as
receitas servidas pela API e pelo MCP. Dados sintéticos (CPF/CNPJ de teste).
"""

from __future__ import annotations

import gzip
import json
from typing import Any

from .conftest import Cliente, cabecalho
from .test_descoberta import CNPJ, CPF, A, B, C, _capa
from .test_mcp import _ferramenta


def _base(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A), etiquetas="carteira_x;cliente_a")
    cliente.enviar(f"jusbr:{B}:captura", _capa(B), etiquetas="carteira_x;cliente_b")
    cliente.enviar(f"jusbr:{C}:captura", _capa(C, cpf="39053344705", oab=None))
    cliente.processar()


def _visoes(cliente: Cliente) -> None:
    for nome in ("a", "b"):
        r = cliente.http.put(
            "/v1/visoes",
            json={"cliente": nome, "etiqueta": f"cliente_{nome}", "ativa": True},
            headers=cabecalho("curador"),
        )
        assert r.status_code == 200, r.text


def _contatos(cliente: Cliente, itens: list[dict[str, Any]], papel: str = "robo") -> Any:
    return cliente.post("/v1/contatos:lote", papel, json={"itens": itens})


def test_contatos_presos_ao_documento_com_fonte_e_auditoria(cliente: Cliente) -> None:
    _base(cliente)
    r = _contatos(
        cliente,
        [
            {
                "pessoa": "529.982.247-25",
                "tipo": "telefone",
                "valor": "+55 (84) 99999-0000",
                "fonte": "peticao-inicial",
                "entidade": A,
                "evidencia": "qualificação da autora",
            },
            # o mesmo telefone escrito de outro jeito, por outra fonte: confirma
            {"pessoa": CPF, "tipo": "telefone", "valor": "84999990000", "fonte": "planilha"},
            {
                "pessoa": f"cnpj:{CNPJ}",
                "tipo": "email",
                "valor": "Juridico@Exemplo.com.br",
                "fonte": "planilha",
            },
            {"pessoa": "52998224700", "tipo": "email", "valor": "x@y.com", "fonte": "planilha"},
            {"pessoa": CPF, "tipo": "telefone", "valor": "123", "fonte": "planilha"},
        ],
    )
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert (corpo["novos"], corpo["atualizados"], corpo["total_recusados"]) == (3, 0, 2)
    assert [x["indice"] for x in corpo["recusados"]] == [3, 4]
    # Reenviar o mesmo da mesma fonte atualiza, não duplica.
    r = _contatos(
        cliente,
        [{"pessoa": CPF, "tipo": "telefone", "valor": "(84) 99999-0000", "fonte": "planilha"}],
    )
    assert (r.json()["novos"], r.json()["atualizados"]) == (0, 1)

    lidos = cliente.get(f"/v1/pessoas/{CPF}/contatos?finalidade=acordo", "ia").json()
    assert len(lidos["contatos"]) == 1
    tel = lidos["contatos"][0]
    assert tel["tipo"] == "telefone"
    assert sorted(f["fonte"] for f in tel["fontes"]) == ["peticao-inicial", "planilha"]
    email = cliente.get(f"/v1/pessoas/cnpj:{CNPJ}/contatos", "ia").json()["contatos"][0]
    assert email["valor"] == "juridico@exemplo.com.br"

    # Leitura de contato fica na auditoria, com a finalidade.
    auditoria = cliente.get("/v1/auditoria?acao=ler_contatos").json()
    itens = auditoria["itens"] if isinstance(auditoria, dict) else auditoria
    assert any((i.get("detalhes") or {}).get("finalidade") == "acordo" for i in itens)

    # Leitor não grava nem lê contatos.
    _visoes(cliente)
    assert (
        _contatos(
            cliente,
            [{"pessoa": CPF, "tipo": "email", "valor": "a@b.com", "fonte": "x"}],
            "leitor_a",
        ).status_code
        == 403
    )
    # Leitor lê contato de quem está na carteira dele (D-64); fora dela, 404.
    do_leitor = cliente.get(f"/v1/pessoas/{CPF}/contatos", "leitor_a").json()
    assert do_leitor["contatos"][0]["tipo"] == "telefone"
    perfil_leitor = cliente.get(f"/v1/pessoas/{CPF}/perfil", "leitor_a").json()
    assert perfil_leitor["contatos"][0]["tipo"] == "telefone"
    assert cliente.get("/v1/pessoas/39053344705/contatos", "leitor_a").status_code == 404
    assert cliente.get(f"/v1/pessoas/cnpj:{CNPJ}/contatos", "leitor_b").status_code == 200

    # Corrigir um, e o pedido de eliminação do titular apaga tudo.
    um = tel["fontes"][0]["id"]
    assert cliente.http.delete(f"/v1/contatos/{um}", headers=cabecalho("ia")).status_code == 200
    assert (
        len(cliente.get(f"/v1/pessoas/{CPF}/contatos", "ia").json()["contatos"][0]["fontes"]) == 1
    )
    assert (
        cliente.http.delete(f"/v1/pessoas/{CPF}/contatos", headers=cabecalho("ia")).status_code
        == 403
    )
    r = cliente.http.delete(f"/v1/pessoas/{CPF}/contatos", headers=cabecalho("curador"))
    assert r.json()["apagados"] == 1
    assert cliente.get(f"/v1/pessoas/{CPF}/contatos", "ia").json()["contatos"] == []

    # Telemetria pública: só números.
    t = cliente.get("/v1/telemetria").json()
    assert t["descoberta"]["pessoas"]["pessoas_com_contato"] == 1
    assert "juridico@" not in json.dumps(t)


def test_perfil_da_pessoa_e_do_advogado_para_acordo_e_litigancia(cliente: Cliente) -> None:
    _base(cliente)
    _contatos(
        cliente,
        [{"pessoa": CPF, "tipo": "email", "valor": "joao@exemplo.com", "fonte": "planilha"}],
    )
    p = cliente.get(f"/v1/pessoas/{CPF}/perfil?finalidade=acordo", "ia").json()
    assert p["chave"] == f"cpf:{CPF}"
    assert p["na_base"]["processos"] == 2
    assert p["na_base"]["valor_causa_soma"] == 2000.0
    assert p["tribunal"] == [{"valor": "TJRN", "processos": 2}]
    assert p["classe"][0]["processos"] == 2
    assert p["contrapartes"][0] == {
        "chave": f"cnpj:{CNPJ}",
        "nome": "EMPRESA FICTÍCIA DE TESTE LTDA",
        "processos": 2,
    }
    assert p["advogados_do_lado_dela"][0]["chave"] == "oab:RN12345"
    assert [c["valor"] for c in p["contatos"]] == ["joao@exemplo.com"]
    assert isinstance(p["sinais"], list) and p["aviso"]

    # A empresa: três processos, contrapartes são os dois Joões.
    e = cliente.get(f"/v1/pessoas/cnpj:{CNPJ}/perfil?contatos=false", "ia").json()
    assert e["na_base"]["processos"] == 3
    assert {c["chave"] for c in e["contrapartes"]} == {f"cpf:{CPF}", "cpf:39053344705"}
    assert "contatos" not in e

    # A advogada: clientes que representa e partes contrárias.
    o = cliente.get("/v1/pessoas/12345-RN/perfil", "ia").json()
    assert o["clientes"] == [{"nome": "JOÃO DA SILVA SAURO", "processos": 2}]
    assert o["partes_contrarias"][0]["chave"] == f"cnpj:{CNPJ}"
    assert any("cliente(s) distinto(s)" in s for s in o["sinais"])

    # Leitor: só a carteira; fora dela, 404.
    _visoes(cliente)
    pa = cliente.get(f"/v1/pessoas/{CPF}/perfil", "leitor_a").json()
    assert pa["na_base"]["processos"] == 1
    assert cliente.get("/v1/pessoas/39053344705/perfil", "leitor_a").status_code == 404
    assert cliente.get("/v1/pessoas/12345678900/perfil", "ia").status_code == 422

    texto = _ferramenta(
        cliente, "ia", "processos_da_pessoa", documento_ou_oab="529.982.247-25", formato="perfil"
    )
    assert texto.startswith(f"# cpf:{CPF} — JOÃO DA SILVA SAURO")
    assert "## Contrapartes" in texto and "joao@exemplo.com" in texto
    texto_leitor = _ferramenta(
        cliente, "leitor_a", "processos_da_pessoa", documento_ou_oab=CPF, formato="perfil"
    )
    assert "joao@exemplo.com" in texto_leitor  # contato de quem está na carteira (D-64)


def test_fichas_em_lote_para_ia_e_devolucao_com_versao(cliente: Cliente) -> None:
    _base(cliente)
    r = cliente.get("/v1/analises/fichas?etiqueta=carteira_x", "ia")
    assert r.status_code == 200, r.text
    linhas = [json.loads(x) for x in r.text.splitlines() if x]
    assert [x["entidade"] for x in linhas] == [A, B]
    assert linhas[0]["consolidado"]["campos"]["classe"]["valor"] == "Procedimento Comum Cível"
    assert "carteira_x" in linhas[0]["etiquetas"]
    versao = linhas[0]["versao"]

    md = cliente.get("/v1/analises/fichas?etiqueta=carteira_x&formato=md&limite_entidades=1", "ia")
    assert md.headers["content-type"].startswith("text/markdown")
    assert md.text.count("# Processo ") == 1
    assert f"depois_de={A}" in md.text
    comprimido = cliente.get("/v1/analises/fichas?documento=" + CPF + "&gzip=true", "ia")
    assert len(gzip.decompress(comprimido.content).splitlines()) == 2
    assert (
        cliente.get("/v1/analises/fichas?formato=md&limite_entidades=501", "ia").status_code == 422
    )
    # Leitor exporta a carteira dele, inteira, com as etiquetas dele só (D-64).
    _visoes(cliente)
    do_leitor = cliente.get("/v1/analises/fichas", "leitor_a")
    linhas_leitor = [json.loads(x) for x in do_leitor.text.splitlines() if x]
    assert [x["entidade"] for x in linhas_leitor] == [A]
    assert linhas_leitor[0]["etiquetas"] == ["cliente_a"]

    def anotar(base: float) -> dict[str, Any]:
        r = cliente.post(
            "/v1/anotacoes:lote",
            "ia",
            json={
                "itens": [
                    {
                        "entidade": A,
                        "campo": "apto_arquivamento",
                        "valor": True,
                        "fonte": "ia-revisao",
                        "versao_base": base,
                    }
                ]
            },
        )
        assert r.status_code == 200, r.text
        resposta: dict[str, Any] = r.json()
        return resposta

    assert anotar(versao)["desatualizadas"] == []
    assert anotar(versao - 3600)["desatualizadas"] == [A]
    ficha = cliente.get(f"/v1/entidades/{A}", "ia").json()["consolidado"]
    assert ficha["anotacoes"]["apto_arquivamento"][0]["valor"] is True


def test_links_de_documentos_e_dados_completos(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.enviar(
        f"meu-armazenamento:{A}:arquivo",
        {
            "arquivos": [
                {
                    "escopo": "documento",
                    "nome": "Sentença",
                    "url": "https://drive.exemplo.com.br/s.pdf?token=segredo",
                },
                {"escopo": "dados", "local": "s3://dados/a/completo.zip"},
            ]
        },
    )
    cliente.processar()
    nota = cliente.get(f"/v1/entidades/{A}", "ia").json()
    arquivos = {a["id"]: a for a in nota["consolidado"]["listas"]["arquivos"]}
    assert arquivos["doc:sentenca"]["local"] == "https://drive.exemplo.com.br/s.pdf"
    assert arquivos["dados"]["local"] == "s3://dados/a/completo.zip"
    md = cliente.get(f"/v1/entidades/{A}?formato=md", "ia").text
    assert "| dados completos |" in md and "| Sentença |" in md


def test_receitas_na_api_e_no_mcp(cliente: Cliente) -> None:
    indice = cliente.get("/v1/receitas?formato=json", "robo").json()["receitas"]
    casos = {i["caso"] for i in indice}
    assert {
        "enviar",
        "relacao",
        "lote-cnj",
        "descoberta",
        "pessoa",
        "advogado",
        "ia",
        "exportar",
        "devolver",
        "links",
        "contatos",
        "onboarding",
        "publicar",
        "frescor",
        "formato-novo",
        "replay",
        "curadoria",
        "sql",
        "carteira",
    } <= casos
    texto = cliente.get("/v1/receitas", "leitor_a").text
    assert texto.startswith("# Receitas do datalake")
    uma = cliente.get("/v1/receitas/pessoa", "ia").text
    assert uma.startswith("## `pessoa`") and "## `contatos`" not in uma
    assert cliente.get("/v1/receitas/nao-existe", "ia").status_code == 404
    assert cliente.http.get("/v1/receitas").status_code == 401

    assert "- devolver:" in _ferramenta(cliente, "leitor_a", "receitas")
    assert "/v1/anotacoes:lote" in _ferramenta(cliente, "ia", "receitas", caso="devolver")


def test_leitor_ve_a_ficha_inteira_da_carteira(cliente: Cliente) -> None:
    """D-64: dentro da carteira, o leitor vê todas as fontes, anotações e documentos."""
    # A captura vem liberada só para o cliente a por chave; a publicação do DJEN não.
    cliente.enviar(f"jusbr:{A}:captura", _capa(A), clientes=["a"])
    cliente.enviar(f"jusbr:{B}:captura", _capa(B))
    cliente.processar()
    cliente.post(
        "/v1/anotacoes:lote",
        "ia",
        json={"itens": [{"entidade": A, "campo": "risco", "valor": "baixo", "fonte": "ia-x"}]},
    )
    nota = cliente.get(f"/v1/entidades/{A}", "leitor_a").json()
    assert nota["consolidado"]["anotacoes"]["risco"][0]["valor"] == "baixo"
    assert cliente.get(f"/v1/entidades/{B}", "leitor_a").status_code == 404
    md = cliente.get(f"/v1/entidades/{A}?formato=md", "leitor_a").text
    assert "risco" in md
    itens = cliente.get("/v1/analises/itens?lista=partes&gzip=false", "leitor_a").text
    assert A in itens and B not in itens
    tabela = cliente.get("/v1/analises/tabela?formato=jsonl", "leitor_a").text
    assert A in tabela and B not in tabela
    lista = cliente.get("/v1/entidades", "leitor_a").json()["itens"]
    assert [e["entidade"] for e in lista] == [A] and lista[0]["resumo"]["tribunal"] == "TJRN"


def test_ia_externa_publica_dado_classificado(cliente: Cliente) -> None:
    """D-65: serviço de IA externo manda o dado já no schema e ele entra na consolidação."""
    capa = {
        "numero": A,
        "classe": "Procedimento Comum Cível",
        "orgao_julgador": "1ª Vara Cível de Natal",
        "partes": [
            {"polo": "ativo", "nome": "JOÃO DA SILVA SAURO", "documento": CPF},
            {"polo": "passivo", "nome": "EMPRESA FICTÍCIA DE TESTE LTDA", "documento": CNPJ},
        ],
        "valor_causa": 5000,
    }
    r = cliente.post(
        "/v1/classificados:lote",
        "ia",
        json={
            "itens": [
                {
                    "fonte": "ia-externa",
                    "entidade": A,
                    "tipo": "capa",
                    "dados": capa,
                    "etiquetas": "revisao_ia",
                    "autor": "servico-ia",
                },
                # sem campo obrigatório: recusado, nada gravado
                {"fonte": "ia-externa", "entidade": B, "tipo": "capa", "dados": {"numero": B}},
                # dígito do CNJ errado
                {
                    "fonte": "ia-externa",
                    "entidade": "0801111-00.2024.8.20.0001",
                    "tipo": "capa",
                    "dados": {**capa, "numero": "0801111-00.2024.8.20.0001"},
                },
            ]
        },
    )
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["contagem"] == {"limpo": 1, "recusado": 2}
    assert "capa.v" in corpo["recusados"][0]["erro"]

    # Já está na ficha, sem esperar o worker, como a fonte informada.
    nota = cliente.get(f"/v1/entidades/{A}", "ia").json()
    assert nota["consolidado"]["campos"]["valor_causa"]["valor"] == 5000
    assert "ia-externa" in nota["fontes"]
    assert nota["etiquetas"] == ["revisao_ia"]
    registro = next(x for x in nota["registros"] if x["fonte"] == "ia-externa")
    assert registro["script"]["nome"] == "externo:servico-ia"
    assert cliente.get(f"/v1/entidades/{B}", "ia").status_code == 404
    assert cliente.processar() == 0  # nada ficou na fila

    # Reenviar igual não duplica; robô e leitor não publicam classificado.
    de_novo = cliente.post(
        "/v1/classificados:lote",
        "ia",
        json={"itens": [{"chave": f"ia-externa:{A}:capa", "dados": capa, "autor": "servico-ia"}]},
    )
    assert de_novo.json()["contagem"] == {"repetido": 1}
    corpo_robo = {"itens": [{"chave": f"x:{A}:capa", "dados": capa}]}
    assert cliente.post("/v1/classificados:lote", "robo", json=corpo_robo).status_code == 403
    assert cliente.post("/v1/classificados:lote", "leitor_a", json=corpo_robo).status_code == 403

    # O mesmo serviço também envia cru, pela esteira de sempre.
    r = cliente.post("/v1/brutos", "ia", json={"chave": f"jusbr:{B}:captura", "conteudo": _capa(B)})
    assert r.status_code == 202, r.text
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{B}", "ia").status_code == 200
