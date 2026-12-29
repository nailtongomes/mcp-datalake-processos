"""Quem atua no processo: advogado ligado pelo CPF (D-315) e magistrados (D-316)."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest

from datalake import magistrados
from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar, normalizar

from .conftest import PACOTE, Cliente, cabecalho, fixture_texto

A = "0800001-77.2024.8.20.0001"
B = "0800002-62.2024.8.20.0001"
C = "0800003-47.2024.8.20.0001"
CPF, OUTRO_CPF = "00000001244", "52998224725"
NOME, CURTO = "BELTRANA ADVOGADA DE EXEMPLO", "BELTRANA EXEMPLO"
BIB = carregar([PACOTE])


def _captura(numero: str, nome: str = NOME, cpf: str = CPF) -> str:
    texto = fixture_texto("captura_jusbr_json/caso_cpf_e_magistrado.json")
    texto = texto.replace("08000017720248200001", "".join(c for c in numero if c.isdigit()))
    return texto.replace(NOME, nome).replace(str(int(CPF)), str(int(cpf)))


def _publicacao(numero: str, *advogados: tuple[str, str], texto: str = "") -> str:
    return json.dumps(
        {
            "items": [
                {
                    "id": 1,
                    "numeroprocessocommascara": numero,
                    "siglaTribunal": "TJRN",
                    "data_disponibilizacao": "2024-06-12",
                    "tipoComunicacao": "Intimação",
                    "tipoDocumento": "Sentença",
                    "nomeOrgao": "1ª Vara Cível de Exemplo",
                    "nomeClasse": "Procedimento Comum Cível",
                    "texto": texto or "Fica a parte intimada da sentença proferida nos autos.",
                    "destinatarios": [],
                    "destinatarioadvogados": [
                        {"advogado": {"nome": nome, "numero_oab": oab[2:], "uf_oab": oab[:2]}}
                        for nome, oab in advogados
                    ],
                }
            ]
        }
    )


def _enviar(cliente: Cliente, numero: str, fonte: str, conteudo: str, **extra: Any) -> None:
    cliente.enviar(f"{fonte}:{numero}:captura", conteudo, motor="jusbr", **extra)
    cliente.processar()


def _achados(cliente: Cliente, oab: str, papel: str = "ia") -> list[str]:
    r = cliente.get("/v1/entidades", papel, params={"oab": oab})
    return sorted(e["entidade"] for e in r.json()["itens"])


def _ver_so(cliente: Cliente, papel: str, numero: str) -> None:
    rotulo = f"carteira-{papel}"
    cliente.post("/v1/etiquetas", json={"entidades": [numero], "etiquetas": [rotulo]})
    corpo = {"cliente": papel, "etiqueta": rotulo}
    r = cliente.http.put("/v1/visoes", headers=cabecalho("curador"), json=corpo)
    assert r.status_code < 300, r.text


# --- Advogado -----------------------------------------------------------------------------------


def test_o_cpf_leva_a_oab_a_outros_processos(cliente: Cliente) -> None:
    _enviar(cliente, A, "pdpj", _captura(A))
    _enviar(cliente, B, "pdpj", _captura(B, nome=CURTO))  # outra grafia, mesmo CPF
    _enviar(cliente, C, "pdpj", _captura(C, cpf=OUTRO_CPF))  # mesmo nome, outra pessoa
    assert _achados(cliente, "RN12345") == []
    antes = cliente.get("/v1/pessoas", "ia", params={"nome": NOME}).json()["itens"]
    assert len(antes) == 2 and all(p["chave"].startswith("adv:") for p in antes)

    _enviar(cliente, A, "djen", _publicacao(A, (NOME, "RN12345"), (NOME, "PB54321")))
    ficha = cliente.get(f"/v1/entidades/{A}?formato=simples", "ia").json()
    [autora] = [p for p in ficha["partes"] if p["nome"] == "FULANA DE TAL"]
    assert {"nome": NOME, "oab": "RN12345"} in autora["advogados"]
    for oab in ("RN12345", "PB54321"):  # nenhuma das duas é descartada
        assert _achados(cliente, oab) == [A, B]
        p = cliente.get(f"/v1/pessoas/{oab}", "ia").json()
        assert (p["processos"], p["nome"]) == (2, NOME)
        assert sorted(p["oabs"]) == ["PB54321", "RN12345"]
    outra = next(p for p in antes if cliente.get(f"/v1/pessoas/{p['chave']}/processos", "ia"))
    assert cliente.get(f"/v1/pessoas/{outra['chave']}/perfil", "ia").status_code == 200


def test_contagem_e_tabela_por_advogado_do_autor(cliente: Cliente) -> None:
    for numero, nome in ((A, NOME), (B, CURTO)):
        _enviar(cliente, numero, "pdpj", _captura(numero, nome=nome))
    _enviar(cliente, C, "pdpj", _captura(C, cpf=OUTRO_CPF))
    _enviar(cliente, A, "djen", _publicacao(A, (NOME, "RN12345")))
    r = cliente.get("/v1/analises/contagem?por=advogado_ativo", "ia").json()
    grupos = {g["advogado_ativo"]: g["entidades"] for g in r["grupos"]}
    assert grupos[f"{NOME} (OAB RN12345)"] == 2 and grupos["CPF ERRADO ADVOGADO"] == 3
    [homonima] = [g for g in grupos if g.startswith(f"{NOME} (adv:")]
    assert grupos[homonima] == 1
    tabela = cliente.get("/v1/analises/tabela?campos=entidade,advogado_ativo", "ia").text
    linhas = {x["entidade"]: x for x in csv.DictReader(io.StringIO(tabela[1:]), delimiter=";")}
    assert linhas[B]["advogado_ativo"] == f"{NOME} (OAB RN12345); CPF ERRADO ADVOGADO"


def test_a_ligacao_segue_a_carteira(cliente: Cliente) -> None:
    """Quem só vê B não descobre, pela OAB, uma ligação feita em A."""
    _enviar(cliente, A, "pdpj", _captura(A))
    _enviar(cliente, B, "pdpj", _captura(B))
    _enviar(cliente, A, "djen", _publicacao(A, (NOME, "RN12345")))
    _ver_so(cliente, "a", A)
    _ver_so(cliente, "b", B)
    assert _achados(cliente, "RN12345", "leitor_b") == []
    assert cliente.get("/v1/pessoas/RN12345", "leitor_b").status_code == 404
    [m] = cliente.get("/v1/pessoas", "leitor_b", params={"nome": NOME}).json()["itens"]
    assert m["processos"] == 1 and m["chave"].startswith("adv:")
    assert _achados(cliente, "RN12345", "leitor_a") == [A]


def test_o_cpf_do_advogado_nao_aparece(cliente: Cliente) -> None:
    _enviar(cliente, A, "pdpj", _captura(A), clientes=["a"])
    _ver_so(cliente, "a", A)
    nome = {"nome": NOME}
    for papel in ("leitor_a", "ia", "curador"):
        textos = [
            cliente.get(f"/v1/entidades/{A}?formato={f}", papel).text
            for f in ("json", "simples", "md")
        ]
        textos.append(cliente.get("/v1/pessoas", papel, params=nome).text)
        textos.append(cliente.get("/v1/eventos", papel).text)
        textos.append(cliente.get("/v1/analises/tabela?campos=advogado_ativo", papel).text)
        assert NOME in "".join(textos)
        assert all(CPF not in t and str(int(CPF)) not in t for t in textos), papel
    sql = "SELECT * FROM partes"
    assert CPF not in cliente.post("/v1/consultas:sql", json={"sql": sql}).text
    assert CPF not in cliente.get("/v1/telemetria", "curador").text
    # Nem o próprio número serve de busca: a base só tem o código.
    assert cliente.get(f"/v1/pessoas/cpf:{CPF}", "leitor_a").status_code == 404


# --- Magistrados --------------------------------------------------------------------------------


def _mov(dia: str, texto: str, juiz: str | None = None, grau: str = "G1") -> dict[str, Any]:
    m = {"id": f"m{dia}{len(texto)}", "data_hora": f"{dia}T10:00:00", "descricao": texto}
    return m | {"grau": grau} | ({"magistrado": juiz} if juiz else {})


def _pub(dia: str, texto: str, tipo: str | None = None, **extra: Any) -> dict[str, Any]:
    p = {"id": f"p{dia}", "data_disponibilizacao": dia, "texto": texto, "tipo_documento": tipo}
    return p | extra


def _ficha(movimentos: list[Any], publicacoes: Any = (), partes: Any = ()) -> dict[str, Any]:
    capa = {"numero": A, "classe": "Cível", "orgao_julgador": "1ª Vara", "grau": "G1"}
    registros = [Registro("pdpj:x:capa", "pdpj", "capa", {**capa, "partes": list(partes)}, 1)]
    if movimentos:
        dados = {"movimentos": movimentos}
        registros.append(Registro("pdpj:x:mov", "pdpj", "movimentacao", dados, 1))
    if publicacoes:
        dados = {"publicacoes": list(publicacoes)}
        registros.append(Registro("djen:x:pub", "djen", "publicacao", dados, 1))
    return consolidar(registros, BIB)


def test_dois_juizes_contados_e_quem_sentenciou_a_parte() -> None:
    ficha = _ficha(
        [
            _mov("2024-01-05", "Conclusos para despacho", "Fulana de Tal"),
            _mov("2024-01-08", "Proferido despacho de mero expediente", "Fulana de Tal"),
            _mov("2024-02-08", "Concedida a Medida Liminar", "FULANA DE TAL"),
            _mov("2024-03-10", "Julgado procedente o pedido", "Beltrano Exemplo"),
            _mov("2024-04-10", "Publicado Sentença em 10/04/2024.", "Fulana de Tal"),
        ]
    )
    primeira, segundo = ficha["magistrados"]
    assert primeira["vezes"] == 2 and primeira["atos"] == {"decisao": 1, "despacho": 1}
    assert (primeira["ultimo"], primeira["fontes"]) == ("2024-02-08", ["pdpj"])
    assert (segundo["nome"], segundo["atos"]) == ("Beltrano Exemplo", {"sentenca": 1})
    assert normalizar(ficha["campos"]["magistrado"]["valor"]) == "fulana de tal"
    assert ficha["campos"]["magistrado_sentenca"]["valor"] == "Beltrano Exemplo"


def test_o_mesmo_ato_em_duas_fontes_conta_uma_vez() -> None:
    movimentos = [_mov("2024-06-10", "Julgado procedente o pedido", "FULANA DE TAL SOUZA")]
    texto = "Julgo procedente o pedido. Natal/RN, 10 de junho de 2024. FULANA DE TAL SOUZA "
    [juiza] = _ficha(movimentos, [_pub("2024-06-13", texto + "Juíza de Direito", "Sentença")])[
        "magistrados"
    ]
    assert (juiza["vezes"], juiza["fontes"]) == (1, ["djen", "pdpj"])
    # Sem a data da assinatura, vale a proximidade; meses depois já é outro ato.
    sem_data = "Julgo procedente. Sistema. FULANA DE TAL SOUZA Juíza de Direito"
    perto = _ficha(movimentos, [_pub("2024-06-13", sem_data, "Sentença")])
    longe = _ficha(movimentos, [_pub("2024-09-13", sem_data, "Decisão")])
    assert [f["magistrados"][0]["vezes"] for f in (perto, longe)] == [1, 2]


@pytest.mark.parametrize(
    ("texto", "nome"),
    [
        ("Intimem-se. NATAL/RN, 5 de maio de 2024. FULANA DE TAL SOUZA Juíza de Direito", 1),
        ("Intimem-se. NATAL, 5 de maio de 2024. FULANA DE TAL SOUZA Juiz Titular", 1),
        ("Cumpra-se. FULANA DE TAL SOUZA Juíza Substituta (assinado digitalmente)", 1),
        ("Cumpra-se. FULANA DE TAL SOUZA JUIZ(A) DE DIREITO", 1),
        ("PROCEDIMENTO COMUM Nº 1/RJ RELATOR : FULANA DE TAL SOUZA AUTOR : SICRANO Cite-se.", 1),
        ("AGRAVO Nº 1 RELATORA : DESEMBARGADORA FULANA DE TAL SOUZA AGRAVANTE : SICRANO x", 2),
        ("Conforme a ementa (Relator: Des. FULANA DE TAL SOUZA, Data de Julgamento: 1/2/20)", None),
        ("Homologo o projeto elaborado pelo FULANA DE TAL SOUZA Juiz Leigo. Intimem-se.", None),
        ("Audiência no FÓRUM JUIZ FULANA DE TAL SOUZA, sala 2. Intimem-se.", None),
        ("Processo 0800001-77.2024.8.20.0001 distribuido para X. FULANA SOUZA Juiz Titular", None),
    ],
)
def test_na_publicacao_so_em_lugar_seguro(texto: str, nome: int | None) -> None:
    achado = magistrados.da_publicacao(_pub("2024-06-13", texto))
    if nome is None:
        assert achado is None
    else:
        assert achado and (achado["nome"], achado["nivel"]) == ("FULANA DE TAL SOUZA", nome)


def test_cabecalho_diz_de_quem_e_e_nao_quem_sentenciou() -> None:
    texto = "PROCEDIMENTO COMUM Nº 1/RJ RELATOR : FULANO DE TAL AUTOR : X SENTENÇA Julgo procedente"
    ficha = _ficha([], [_pub("2024-06-13", texto, "Sentença")])
    assert ficha["magistrados"][0]["atos"] == {} and ficha["magistrados"][0]["vezes"] == 1
    assert "magistrado_sentenca" not in ficha["campos"]


def test_ficam_de_fora_parte_advogado_e_publicacao_cancelada() -> None:
    texto = "Intimem-se. FULANO DE TAL Juiz de Direito"
    adv = [{"nome": "Fulano de Tal", "oab": "RN1"}]
    partes = [{"polo": "ativo", "nome": "SICRANA", "advogados": adv}]
    assert "magistrados" not in _ficha([], [_pub("2024-06-13", texto)], partes)
    assert "magistrados" not in _ficha([], [_pub("2024-06-13", texto, cancelada=True)])


def test_os_graus_nao_se_misturam_e_o_curador_manda() -> None:
    movimentos = [
        _mov("2024-01-08", "Proferido despacho", "FULANA DE TAL"),
        *(_mov(f"2025-01-1{n}", "Proferido despacho", "RELATOR DE TAL", "G2") for n in (1, 2)),
    ]
    ficha = _ficha(movimentos)
    assert [(j["nome"], j["grau"]) for j in ficha["magistrados"]] == [
        ("RELATOR DE TAL", "G2"),
        ("FULANA DE TAL", "G1"),
    ]
    decidido = {"valor": "OUTRO NOME", "autor": "x", "valores_vistos": [], "criado_em": 1.0}
    capa = {"numero": A, "classe": "C", "orgao_julgador": "V", "magistrado": "CARTORIO"}
    registros = [
        Registro("eproc:x:capa", "eproc", "capa", capa, 1),
        Registro("pdpj:x:m", "pdpj", "movimentacao", {"movimentos": movimentos[:1]}, 1),
    ]
    campo = consolidar(registros, BIB)["campos"]["magistrado"]
    assert (campo["valor"], campo["conflito"]) == ("FULANA DE TAL", False)
    assert [a["valor"] for a in campo["alternativas"]] == ["CARTORIO"]
    campo = consolidar(registros, BIB, {"magistrado": decidido})["campos"]["magistrado"]
    assert campo["valor"] == "OUTRO NOME"


def test_na_api_a_lista_e_a_coluna(cliente: Cliente) -> None:
    _enviar(cliente, A, "pdpj", _captura(A))
    ficha = cliente.get(f"/v1/entidades/{A}?formato=simples", "ia").json()
    assert [j["nome"] for j in ficha["magistrados"]] == [
        "JUIZ SUBSTITUTO DE EXEMPLO",
        "JUÍZA DE EXEMPLO",
    ]
    assert OUTRO_CPF not in json.dumps(ficha)
    texto = cliente.get(f"/v1/entidades/{A}?formato=md", "ia").text
    assert "- **JUÍZA DE EXEMPLO** (G1): 1 ato: 1 despacho; último em 2024-01-08" in texto
    curta = cliente.get(f"/v1/entidades/{A}?formato=objetiva", "ia").json()
    assert curta["magistrado"] == "JUIZ SUBSTITUTO DE EXEMPLO"
    tabela = cliente.get(
        "/v1/analises/tabela?campos=magistrado,magistrado_sentenca&formato=jsonl", "ia"
    )
    assert json.loads(tabela.text) == {
        "magistrado": "JUIZ SUBSTITUTO DE EXEMPLO",
        "magistrado_sentenca": "JUIZ SUBSTITUTO DE EXEMPLO",
    }
    r = cliente.get("/v1/analises/contagem?por=magistrado_sentenca", "ia").json()
    assert r["grupos"][0]["entidades"] == 1
