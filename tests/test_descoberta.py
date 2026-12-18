"""Descoberta, ficha mínima e cadastro de pessoas (D-56, D-57).

Cenários do uso real:
- planilha de um cliente com CNJs para conferir arquivamento: cadastrar só os números com a
  etiqueta do serviço, pedir a capa aos robôs e ver quais ainda estão incompletos;
- descoberta por CPF/CNPJ com classe e polos quando a busca acha, e só o número em segredo;
- migração de carteira: achar pela OAB do advogado anterior onde é preciso se habilitar.
Dados sintéticos: CPF 529.982.247-25 e CNPJ 11.222.333/0001-81 são números de teste.
"""

from __future__ import annotations

from typing import Any

from .conftest import Cliente

A = "0801111-14.2024.8.20.0001"
B = "0802222-33.2024.8.20.0001"
C = "0803333-52.2024.8.20.0001"
CPF = "52998224725"
CNPJ = "11222333000181"
SERVICO = "servico_arquivamento"


def _descobrir(cliente: Cliente, itens: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    r = cliente.post("/v1/descobertas:lote", "robo", json={"itens": itens, **extra})
    assert r.status_code == 200, r.text
    corpo: dict[str, Any] = r.json()
    cliente.processar()
    return corpo


def _capa(numero: str, cpf: str | None = CPF, oab: str | None = "RN 12345") -> dict[str, Any]:
    """Captura completa (formato JusBR) do mesmo processo, com nome escrito de outro jeito."""
    return {
        "numero_processo": numero,
        "tribunal": "TJRN",
        "classe": "Procedimento Comum Cível",
        "valor_acao": 1000,
        "orgao_julgador": "1ª Vara Cível de Natal",
        "partes": [
            {
                "polo": "ATIVO",
                "nome": "JOÃO DA SILVA SAURO",
                "documento": f"CPF {cpf}" if cpf else "",
                "advogados": [{"nome": "MARIA OLIVEIRA", "oab": oab}] if oab else [],
            },
            {"polo": "PASSIVO", "nome": "EMPRESA FICTÍCIA DE TESTE LTDA", "documento": CNPJ},
        ],
        "movimentos": [{"dataHora": "2024-03-15T10:00:00", "descricao": "Distribuído por sorteio"}],
    }


def _nomes(cliente: Cliente, url: str, papel: str = "ia") -> list[str]:
    r = cliente.get(url, papel)
    assert r.status_code == 200, r.text
    return sorted(e["entidade"] for e in r.json()["itens"])


def test_planilha_vira_ficha_minima_e_sai_da_lista_quando_capturada(cliente: Cliente) -> None:
    r = _descobrir(
        cliente,
        [
            {"numero": A.replace("-", "").replace(".", "")},  # só o número, sem máscara
            {
                "cnj": B,
                "classe": "PROCEDIMENTO COMUM CÍVEL",
                "data_distribuicao": "15/03/2024",
                "polo_ativo": ["JOÃO DA SILVA"],
                "polo_passivo": [{"nome": "EMPRESA FICTÍCIA DE TESTE LTDA", "documento": CNPJ}],
            },
            {"numero": "0801111-00.2024.8.20.0001"},  # dígito errado
            {"classe": "sem número"},
        ],
        etiquetas=SERVICO,
    )
    assert r["contagem"] == {"novo": 2, "recusado": 2}
    assert "seria 14" in r["recusados"][0]["motivo"]

    # As duas são fichas mínimas, com a etiqueta do serviço.
    assert _nomes(cliente, f"/v1/entidades?minima=true&etiqueta={SERVICO}") == [A, B]
    ficha = cliente.get(f"/v1/entidades/{A}?formato=md").text
    assert "Ficha mínima" in ficha

    # O que falta capturar vai para a fila dos robôs pela etiqueta.
    pedidos = cliente.post(
        "/v1/pedidos:lote", "ia", json={"etiqueta": SERVICO, "peca": "capa"}
    ).json()
    assert pedidos["criados"] == 2

    # Chega a capa de B: deixa de ser mínima, e a descoberta não briga com a captura.
    cliente.enviar(f"jusbr:{B}:captura", _capa(B))
    cliente.processar()
    assert _nomes(cliente, f"/v1/entidades?minima=true&etiqueta={SERVICO}") == [A]
    c = cliente.get(f"/v1/entidades/{B}").json()["consolidado"]
    assert c["conflitos"] == []  # classe e data da descoberta saem de cena
    assert c["campos"]["classe"]["fonte"] == "jusbr"
    # "JOÃO DA SILVA" (descoberta) não fica ao lado de "JOÃO DA SILVA SAURO" (capa).
    ativos = [p["nome"] for p in c["listas"]["partes"] if p["polo"] == "ativo"]
    assert ativos == ["JOÃO DA SILVA SAURO"]
    assert "Ficha mínima" not in cliente.get(f"/v1/entidades/{B}?formato=md").text

    descoberta = cliente.http.get("/v1/telemetria").json()["descoberta"]
    assert descoberta["minimas_abertas"] == 1 and descoberta["enriquecidas"] == 1


def test_processo_ja_capturado_so_ganha_etiqueta(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    _descobrir(cliente, [{"numero": A, "classe": "OUTRA CLASSE"}], etiquetas=SERVICO)
    assert _nomes(cliente, f"/v1/entidades?etiqueta={SERVICO}") == [A]
    assert _nomes(cliente, "/v1/entidades?minima=true") == []
    c = cliente.get(f"/v1/entidades/{A}").json()["consolidado"]
    assert c["campos"]["classe"]["valor"] == "Procedimento Comum Cível"
    assert c["conflitos"] == []


def test_pessoa_por_cpf_cnpj_e_oab(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.enviar(f"jusbr:{B}:captura", _capa(B, oab=None))
    cliente.processar()

    joao = cliente.get("/v1/pessoas/529.982.247-25", "ia").json()
    assert joao["chave"] == f"cpf:{CPF}" and joao["processos"] == 2
    assert joao["nome"] == "JOÃO DA SILVA SAURO"
    assert joao["papeis"] == {"parte (ativo)": 2}

    empresa = cliente.get(f"/v1/pessoas/cnpj:{CNPJ}/processos", "ia").json()
    assert [i["entidade"] for i in empresa["itens"]] == [A, B]
    assert empresa["itens"][0]["vinculos"][0]["polo"] == "passivo"

    maria = cliente.get("/v1/pessoas/12345-RN/processos", "ia").json()
    assert [i["entidade"] for i in maria["itens"]] == [A]
    assert maria["itens"][0]["vinculos"] == [
        {
            "papel": "advogado",
            "polo": "ativo",
            "nome": "MARIA OLIVEIRA",
            "representa": "JOÃO DA SILVA SAURO",
        }
    ]

    # Filtros da base: tabela, contagem e etiquetagem em bloco por CPF, CNPJ, OAB e polo.
    assert _nomes(cliente, f"/v1/entidades?documento={CPF}") == [A, B]
    assert _nomes(cliente, f"/v1/entidades?documento={CNPJ}&polo=ativo") == []
    assert _nomes(cliente, "/v1/entidades?oab=RN12345") == [A]
    r = cliente.post(
        "/v1/etiquetas:filtro", "ia", json={"filtro": {"oab": "RN12345"}, "etiquetas": ["maria"]}
    )
    assert r.status_code == 200, r.text
    assert _nomes(cliente, "/v1/entidades?etiqueta=maria") == [A]

    # Documento com dígito errado não é chave: não acha ninguém e diz por quê.
    r = cliente.get("/v1/pessoas/52998224724", "ia")
    assert r.status_code == 422 and "dígito verificador" in r.text
    assert cliente.get("/v1/entidades?documento=52998224724", "ia").status_code == 422
    assert cliente.get("/v1/entidades?polo=ativo", "ia").status_code == 422
    assert cliente.get("/v1/pessoas/cpf:39053344705", "ia").status_code == 404


def test_migracao_de_carteira_pela_oab(cliente: Cliente) -> None:
    # A descoberta pela OAB do advogado anterior acha dois processos; um só com o número.
    _descobrir(
        cliente,
        [{"numero": A}, {"numero": C, "segredo_justica": True}],
        busca="oab:12.345/RN",
        etiquetas="migracao_maria",
    )
    achados = cliente.get("/v1/pessoas/oab:RN12345/processos?papel=busca", "ia").json()
    assert [i["entidade"] for i in achados["itens"]] == [A, C]
    assert "Achado pela busca: oab:RN12345" in cliente.get(f"/v1/entidades/{C}?formato=md").text

    # A capa de A confirma a advogada; C continua só pela busca (segredo de justiça).
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    itens = cliente.get("/v1/pessoas/oab:RN12345/processos", "ia").json()["itens"]
    papeis = {i["entidade"]: sorted(v["papel"] for v in i["vinculos"]) for i in itens}
    assert papeis == {A: ["advogado", "busca"], C: ["busca"]}
    assert _nomes(cliente, "/v1/entidades?minima=true&etiqueta=migracao_maria") == [C]


def test_leitor_so_ve_pessoas_da_carteira(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A), etiquetas="cliente_a")
    cliente.enviar(f"jusbr:{B}:captura", _capa(B), etiquetas="cliente_b")
    cliente.processar()
    for cliente_, etiqueta in (("a", "cliente_a"), ("b", "cliente_b")):
        r = cliente.http.put(
            "/v1/visoes",
            json={"cliente": cliente_, "etiqueta": etiqueta, "ativa": True},
            headers={"Authorization": "Bearer curador-token-0123456789abcd"},
        )
        assert r.status_code == 200, r.text

    joao = cliente.get(f"/v1/pessoas/{CPF}", "leitor_a").json()
    assert joao["processos"] == 1  # o processo de B existe, mas não é da carteira de A
    processos = cliente.get(f"/v1/pessoas/{CPF}/processos", "leitor_a").json()
    assert [i["entidade"] for i in processos["itens"]] == [A]
    assert _nomes(cliente, f"/v1/entidades?documento={CPF}", "leitor_a") == [A]
    busca = cliente.get("/v1/pessoas?nome=joão da silva sauro", "leitor_a").json()["itens"]
    assert [(i["chave"], i["processos"]) for i in busca] == [(f"cpf:{CPF}", 1)]
    # Homônimos são do curador: o leitor não vê.
    assert cliente.get("/v1/pessoas/homonimos", "leitor_a").status_code == 403


def test_nome_sozinho_nao_junta_pessoas_e_homonimos_vao_para_o_curador(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.enviar(f"jusbr:{B}:captura", _capa(B, cpf="39053344705"))  # outro João
    cliente.enviar(f"jusbr:{C}:captura", _capa(C, cpf=None))  # João sem documento
    cliente.processar()
    busca = cliente.get("/v1/pessoas?nome=JOAO DA SILVA SAURO", "ia").json()["itens"]
    assert sorted((i["chave"] or "", i["processos"]) for i in busca) == [
        ("", 1),
        ("cpf:39053344705", 1),
        (f"cpf:{CPF}", 1),
    ]
    homonimos = cliente.get("/v1/pessoas/homonimos", "ia").json()["itens"]
    joao = next(h for h in homonimos if h["nome"] == "joao da silva sauro")
    assert joao["processos"] == 3
    assert {v["chave"] for v in joao["variantes"]} == {None, f"cpf:{CPF}", "cpf:39053344705"}
    # A empresa (mesmo CNPJ nos três) não é homônimo.
    assert all("empresa" not in h["nome"] for h in homonimos)

    pessoas = cliente.http.get("/v1/telemetria").json()["descoberta"]["pessoas"]
    assert pessoas["pessoas_cpf"] == 2 and pessoas["pessoas_cnpj"] == 1
    assert pessoas["advogados_oab"] == 1


def test_mcp_processos_da_pessoa_e_buscar_pessoa(cliente: Cliente) -> None:
    from .test_mcp import _ferramenta

    cliente.enviar(f"jusbr:{A}:captura", _capa(A))
    cliente.processar()
    texto = _ferramenta(cliente, "ia", "processos_da_pessoa", documento_ou_oab="12.345/RN")
    assert texto.startswith("oab:RN12345 — MARIA OLIVEIRA: 1 processo(s)")
    assert f"- {A} — Procedimento Comum Cível: advogado de JOÃO DA SILVA SAURO" in texto
    texto = _ferramenta(cliente, "ia", "processos_da_pessoa", documento_ou_oab=CPF)
    assert "parte, polo ativo" in texto
    assert "Não encontrado" in _ferramenta(
        cliente, "leitor_a", "processos_da_pessoa", documento_ou_oab=CPF
    )
    texto = _ferramenta(cliente, "ia", "buscar_pessoa", nome_completo="Maria Oliveira")
    assert "oab:RN12345 (advogado) — MARIA OLIVEIRA: 1 processo(s)" in texto
