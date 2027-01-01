"""O trabalho para um cliente, do pedido à planilha, e o próximo que o aproveita (D-264)."""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from typing import Any

import pytest

from .carteira_sintetica import andamentos, ficha, gravar, juizado_em_recurso, numero
from .conftest import FIXTURES, Cliente, cabecalho
from .test_mcp import _ferramenta

A, B, C, NUNCA = (numero(i) for i in (610, 611, 612, 613))
INICIAL = (FIXTURES / "autos_peticao_inicial/caso_ocr_rodape.txt").read_text(encoding="utf-8")
URL = "/v1/trabalhos"
ACORDO = {"nome": "houve_acordo", "texto": "Houve acordo?", "tipo": "sim_nao", "le": ["andamentos"]}
PEDIDO = {"nome": "pedido_principal", "texto": "Qual o pedido principal?", "le": ["inicial"]}
TESE = {
    "nome": "tese",
    "texto": "Em que tese o pedido se encaixa?",
    "tipo": "opcao",
    "opcoes": ["Juros", "Dano moral"],
    "le": ["inicial"],
    "usa": ["pedido_principal"],
}
RISCO = {"nome": "risco", "texto": "Qual o risco, em reais?", "tipo": "numero", "usa": ["tese"]}


def abrir(c: Cliente, nome: str, papel: str = "ia", **corpo: Any) -> dict[str, Any]:
    r = c.post(URL, papel, json={"nome": nome, **corpo})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def faltam(c: Cliente, nome: str, **params: Any) -> dict[str, Any]:
    dados: dict[str, Any] = c.get(f"{URL}/{nome}/faltam", "ia", params=params).json()
    return dados


def responder(c: Cliente, nome: str, valores: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Responde tudo o que já dá, como faz o programa local: ``valores`` por pergunta."""
    itens = [
        {"numero": i["numero"], "pergunta": p, "valor": valores[p], "marca": marca, **extra}
        for i in faltam(c, nome)["itens"]
        for p, marca in i["perguntas"].items()
        if p in valores
    ]
    r = c.post(f"{URL}/{nome}/respostas", "ia", json={"fonte": "ia-teste", "itens": itens})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def planilha(c: Cliente, nome: str, **params: Any) -> dict[str, Any]:
    dados: dict[str, Any] = c.get(
        f"{URL}/{nome}/planilha", "ia", params={"formato": "json", **params}
    ).json()
    return dados


def com_inicial(c: Cliente, cnj: str, texto: str = INICIAL) -> None:
    r = c.post(
        f"/v1/entidades/{cnj}/arquivos", "robo", json={"peca": "peticao_inicial", "texto": texto}
    )
    assert r.status_code == 202, r.text
    c.processar()


@pytest.fixture
def base(cliente: Cliente) -> Cliente:
    for cnj in (A, B, C):
        gravar(cliente, juizado_em_recurso(cnj))
    return cliente


def test_da_lista_a_planilha_e_o_proximo_aproveita(base: Cliente) -> None:
    r = abrir(
        base, "revisao_x", cliente="Cliente X", texto=f"{A}\n{B};x\n{NUNCA}", perguntas=[ACORDO]
    )
    assert r["processos"] == 3 and r["etiqueta"] == "projeto_revisao_x"
    assert r["captura"] == {
        "em_dia": 2,
        "velha": 0,
        "nunca": 1,
        "sem_texto": {"inicial": 0, "documentos": 0, "publicacoes": 0},
    }
    assert r["respostas"]["faltam"] == 2 and r["respostas"]["esperam"] == 1
    assert faltam(base, "revisao_x", o_que="capturas")["itens"] == [
        {"numero": NUNCA, "captura": "nunca", "dados": True, "pecas": []}
    ]
    # O número continua o mesmo ao repetir o pedido, e o que não veio não se perde.
    assert abrir(base, "revisao_x", texto=A)["processos"] == 3

    assert responder(base, "revisao_x", {"houve_acordo": "Não"}, trecho="sem acordo") == {
        "gravadas": 2,
        "recusadas": [],
    }
    assert faltam(base, "revisao_x")["itens"] == []

    outro = abrir(
        base, "revisao_y", cliente="Cliente Y", processos=[A, C], perguntas=["houve_acordo"]
    )
    assert outro["respostas"] == {
        "prontas": 1,
        "aproveitadas": 1,
        "faltam": 1,
        "rever": 0,
        "esperam": 0,
    }
    lista = base.get(URL, "ia").json()
    assert {t["nome"] for t in lista["trabalhos"]} == {"revisao_x", "revisao_y"}
    assert [(p["nome"], p["respostas"]) for p in lista["perguntas"]] == [("houve_acordo", 2)]


def test_uma_pergunta_usa_a_resposta_da_outra(base: Cliente) -> None:
    com_inicial(base, A)
    r = abrir(base, "teses", processos=[A, B], perguntas=[PEDIDO, TESE, RISCO])
    # B não tem a inicial: só ele é pedido.
    assert faltam(base, "teses", o_que="capturas")["itens"] == [
        {"numero": B, "captura": "em_dia", "dados": False, "pecas": ["inicial"]}
    ]
    assert r["captura"]["sem_texto"]["inicial"] == 1
    valores = {"pedido_principal": "rever os juros", "tese": "juros", "risco": "R$ 1.500,50"}
    for espera in ("pedido_principal", "tese", "risco"):
        (item,) = faltam(base, "teses")["itens"]
        assert list(item["perguntas"]) == [espera]
        assert responder(base, "teses", valores)["gravadas"] == 1
    assert item["respostas"] == {"pedido_principal": "rever os juros", "tese": "Juros"}
    linha = next(x for x in planilha(base, "teses")["linhas"] if x["numero"] == A)
    assert (linha["tese"], linha["risco"]) == ("Juros", 1500.5)

    # Mudou o segundo prompt: o primeiro fica, e só dele em diante se refaz.
    abrir(base, "teses", perguntas=[PEDIDO, {**TESE, "texto": "Qual a tese?"}, RISCO])
    (item,) = faltam(base, "teses")["itens"]
    assert list(item["perguntas"]) == ["tese"]
    # A mesma tese de novo: o risco, que só usa a resposta, continua valendo.
    responder(base, "teses", valores)
    assert faltam(base, "teses")["itens"] == []
    abrir(base, "teses", perguntas=[PEDIDO, {**TESE, "texto": "E a tese?"}, RISCO])
    responder(base, "teses", {**valores, "tese": "Dano moral"})
    assert list(faltam(base, "teses")["itens"][0]["perguntas"]) == ["risco"]
    # A pergunta de antes fica na auditoria.
    feitos = base.get("/v1/auditoria?acao=trabalho").text
    assert "Em que tese o pedido se encaixa?" in feitos
    # Trocar o destino da resposta não é mudar a pergunta.
    abrir(base, "teses", perguntas=[{**PEDIDO, "na_ficha": True}])
    assert faltam(base, "teses")["itens"] == []


def test_dado_novo_pede_so_as_respostas_que_o_leem(base: Cliente) -> None:
    com_inicial(base, A)
    com_inicial(base, B)
    abrir(base, "refazer", processos=[A, B], perguntas=[ACORDO, PEDIDO])
    responder(base, "refazer", {"houve_acordo": False, "pedido_principal": "x"})
    # Capturou de novo e veio igual: nada a refazer.
    gravar(base, juizado_em_recurso(A))
    assert faltam(base, "refazer")["itens"] == []
    primeira = base.post(f"{URL}/refazer/entregas", "ia").json()
    assert (primeira["entrega"], primeira["repetida"]) == (1, False)

    novos = andamentos(1, date(2026, 11, 3), {0: "Homologado o acordo entre as partes"})
    gravar(base, [("projudi-tjrj", A, "movimentacao", {"movimentos": novos})])
    r = base.get(f"{URL}/refazer", "ia").json()
    assert r["respostas"]["rever"] == 1 and r["respostas"]["prontas"] == 3
    assert planilha(base, "refazer")["rever"] == [{"numero": A, "pergunta": "houve_acordo"}]
    responder(base, "refazer", {"houve_acordo": True})

    assert base.post(f"{URL}/refazer/entregas", "ia").json()["entrega"] == 2
    segunda = planilha(base, "refazer", entrega=2)
    mudou = [m for m in segunda["mudou"] if m["coluna"] == "houve_acordo"]
    assert mudou == [{"numero": A, "coluna": "houve_acordo", "antes": "não", "agora": "sim"}]
    # A primeira continua como o cliente recebeu, e repetir não cria outra.
    antiga = planilha(base, "refazer", entrega=1)
    assert next(x for x in antiga["linhas"] if x["numero"] == A)["houve_acordo"] == "não"
    repetida = base.post(f"{URL}/refazer/entregas", "ia").json()
    assert (repetida["entrega"], repetida["repetida"]) == (2, True)
    assert base.get(f"{URL}/refazer", "ia").json()["proximo"] == "tudo respondido e entregue"
    assert [e["numero"] for e in base.get(f"{URL}/refazer", "ia").json()["entregas"]] == [2, 1]


def test_quem_respondeu_com_o_dado_de_antes_volta_para_rever(base: Cliente) -> None:
    """A captura chegou enquanto a IA lia: a resposta entra, mas não passa por atual."""
    com_inicial(base, A)
    abrir(base, "corrida", processos=[A], perguntas=[PEDIDO])
    (antes,) = faltam(base, "corrida")["itens"]
    com_inicial(base, A, INICIAL + "\n\nAditamento: inclui o pedido de dano moral.")
    item = {
        "numero": A,
        "pergunta": "pedido_principal",
        "valor": "juros",
        "marca": antes["perguntas"]["pedido_principal"],
    }
    r = base.post(f"{URL}/corrida/respostas", "ia", json={"fonte": "ia", "itens": [item]})
    assert r.json()["gravadas"] == 1
    assert base.get(f"{URL}/corrida", "ia").json()["respostas"]["rever"] == 1


def test_a_resposta_que_nao_serve_volta_com_o_motivo(base: Cliente) -> None:
    perguntas = [
        {"nome": "quando", "texto": "Quando sentenciou?", "tipo": "data"},
        {"nome": "quanto", "texto": "Quanto condenou?", "tipo": "numero"},
        {"nome": "tese", "texto": "Qual a tese?", "tipo": "opcao", "opcoes": ["Juros"]},
        ACORDO,
        {**RISCO, "usa": ["tese"]},
        PEDIDO,
    ]
    abrir(base, "tipos", processos=[A], perguntas=perguntas)

    def mandar(pergunta: str, valor: Any, n: str = A) -> Any:
        itens = [{"numero": n, "pergunta": pergunta, "valor": valor}]
        r = base.post(f"{URL}/tipos/respostas", "ia", json={"fonte": "ia", "itens": itens}).json()
        return r["recusadas"][0]["motivo"] if r["recusadas"] else r["gravadas"]

    assert "trabalho" in mandar("quando", "2026-01-01", B)
    assert "não tem esta pergunta" in mandar("outra", "x")
    assert "ainda não dá" in mandar("risco", 1) and "ainda não dá" in mandar(
        "pedido_principal", "x"
    )
    assert "AAAA-MM-DD" in mandar("quando", "ontem") and "número" in mandar("quanto", "muito")
    assert "Juros" in mandar("tese", "Outra") and "sim" in mandar("houve_acordo", "talvez")
    assert mandar("quando", "03/02/2026") == mandar("quanto", "40 mil") == 1
    assert mandar("tese", "JUROS") == mandar("houve_acordo", None) == 1
    (linha,) = planilha(base, "tipos")["linhas"]
    assert (linha["quando"], linha["quanto"], linha["tese"]) == ("2026-02-03", 40000, "Juros")
    assert linha["houve_acordo"] == "não consta" and linha["risco"] is None


@pytest.mark.parametrize(
    ("corpo", "diz"),
    [
        ({"perguntas": ["nao_existe"]}, "ainda não existe"),
        ({"perguntas": [TESE, PEDIDO]}, "antes na lista"),
        ({"perguntas": [ACORDO, ACORDO]}, "duas vezes"),
        ({"perguntas": [{**ACORDO, "opcoes": ["a"]}]}, "opcao"),
        ({"colunas": ["classse"]}, "coluna desconhecida"),
        ({"nome": "Revisão X"}, "nome"),
    ],
)
def test_pedido_errado_diz_o_que_corrigir_e_nada_grava(
    cliente: Cliente, corpo: dict[str, Any], diz: str
) -> None:
    r = cliente.post(URL, "ia", json={"nome": "errado", **corpo})
    assert r.status_code == 422 and diz in r.text
    vazio = cliente.get(URL, "ia").json()
    assert vazio == {"trabalhos": [], "perguntas": []}


def test_a_resposta_de_um_cliente_nao_aparece_a_outro(base: Cliente) -> None:
    abrir(
        base,
        "sigilo",
        processos=[A],
        perguntas=[ACORDO, {**PEDIDO, "na_ficha": True, "le": ["ficha"]}],
    )
    responder(base, "sigilo", {"houve_acordo": True, "pedido_principal": "rever juros"})
    nota = ficha(base, A)["consolidado"]
    assert "houve_acordo" not in str(nota) and "rever juros" in str(nota)
    for metodo, caminho in (
        ("GET", ""),
        ("POST", ""),
        ("GET", "/sigilo"),
        ("GET", "/sigilo/faltam"),
        ("GET", "/sigilo/planilha"),
        ("POST", "/sigilo/respostas"),
        ("POST", "/sigilo/entregas"),
    ):
        for papel in ("leitor_a", "robo"):
            r = base.http.request(
                metodo,
                URL + caminho,
                headers=cabecalho(papel),
                json={} if metodo == "POST" else None,
            )
            assert r.status_code == 403, (papel, caminho)


def test_o_link_da_copia_vai_na_planilha(base: Cliente) -> None:
    abrir(base, "copias", processos=[A, B, C])
    sem = planilha(base, "copias")
    assert sem["links"] == [] and "copia_integral" not in sem["colunas"]
    for cnj, peca, link in (
        (A, "copia_integral", "https://arquivos.exemplo/a.pdf"),
        (A, "peticao_inicial", "s3://autos/a-inicial.pdf"),  # não abre no navegador do cliente
        (B, "copia_integral", "file:///home/eu/b.pdf"),
    ):
        corpo = {"peca": peca, "link": link}
        base.post(f"/v1/entidades/{cnj}/arquivos", "robo", json=corpo).raise_for_status()
    base.processar()
    d = planilha(base, "copias")
    assert d["links"] == ["copia_integral"] and "peticao_inicial" not in d["colunas"]
    assert {x["numero"]: x["copia_integral"] for x in d["linhas"]} == {
        A: "https://arquivos.exemplo/a.pdf",
        B: None,
        C: None,
    }
    abrir(base, "copias", colunas=["classe"])  # o cliente não quer o link
    assert planilha(base, "copias")["colunas"] == ["numero", "classe"]


def test_planilha_em_csv_abre_no_excel_sem_virar_formula(base: Cliente) -> None:
    abrir(base, "csv", processos=[A], colunas=["classe"], perguntas=[{**PEDIDO, "le": ["ficha"]}])
    responder(base, "csv", {"pedido_principal": '=HYPERLINK("http://x")'})
    r = base.get(f"{URL}/csv/planilha", "ia")
    assert "csv-" in r.headers["content-disposition"] and r.text.startswith("\ufeff")
    titulos, linha = csv.reader(io.StringIO(r.text[1:]), delimiter=";")
    assert titulos == ["numero", "classe", "pedido_principal"]
    assert linha[0] == A and linha[2].startswith("'=")
    abrir(
        base,
        "csv",
        colunas=["pedido_principal", "classe"],
        titulos={"pedido_principal": "O que o autor pede", "numero": "Processo"},
    )
    r = base.get(f"{URL}/csv/planilha", "ia")
    assert r.text[1:].splitlines()[0] == "Processo;O que o autor pede;classe"
    assert base.get(f"{URL}/csv/planilha?entrega=9", "ia").status_code == 404
    assert base.get(f"{URL}/nenhum", "ia").status_code == 404
    abrir(base, "vazio")
    assert base.post(f"{URL}/vazio/entregas", "ia").status_code == 422


def test_o_trabalho_inteiro_pelo_mcp(base: Cliente) -> None:
    def usar(**args: Any) -> str:
        return _ferramenta(base, "ia", "trabalho", **args)

    com_inicial(base, A)
    assert "houve_acordo" not in usar()
    aberto = json.loads(usar(nome="mcp", processos=[A, NUNCA], perguntas=[ACORDO, PEDIDO]))
    assert aberto["respostas"]["faltam"] == 2
    assert NUNCA in usar(nome="mcp", ver="capturas")
    (item,) = json.loads(usar(nome="mcp", ver="respostas"))["itens"]
    respostas = [
        {"numero": A, "pergunta": p, "valor": None, "marca": m}
        for p, m in item["perguntas"].items()
    ]
    assert json.loads(usar(nome="mcp", respostas=respostas))["gravadas"] == 2
    assert "não consta" in usar(nome="mcp", ver="planilha")
    assert json.loads(usar(nome="mcp", entregar=True))["entrega"] == 1
    assert json.loads(usar(nome="mcp"))["entregas"][0]["numero"] == 1
    assert '"houve_acordo"' in usar() and "não há trabalho" in usar(nome="outro")


# --- Só as publicações (D-360) ----------------------------------------------------------------

INTIMACAO = {
    "nome": "intimado",
    "texto": "Há intimação com prazo?",
    "tipo": "sim_nao",
    "le": ["publicacoes"],
}


def _publicar(c: Cliente, cnj: str, *textos: str) -> None:
    itens = [
        {"numero_processo": cnj, "siglaTribunal": "TJRN", "texto": t}
        | {"data_disponibilizacao": "2026-12-10", "nomeClasse": "MONITÓRIA"}
        for t in textos
    ]
    conteudo = {"status": "success", "count": len(itens), "items": itens}
    c.enviar(f"djen:{cnj}:captura", conteudo)
    c.processar()


def test_trabalho_so_de_publicacoes_pede_e_espera_so_elas(cliente: Cliente) -> None:
    c = cliente
    r = abrir(c, "diario", processos=[A, B], perguntas=[INTIMACAO])
    assert r["captura"]["nunca"] == 2 and r["respostas"]["esperam"] == 2
    assert r["proximo"] == "busque o que falta capturar"  # nada para responder ainda
    assert faltam(c, "diario", o_que="capturas")["itens"] == [
        {"numero": n, "captura": "nunca", "dados": False, "pecas": ["publicacoes"]} for n in (A, B)
    ]
    # Um tem publicação; o outro foi procurado, e não há nada: também é resposta.
    c.post("/v1/pedidos:lote", "ia", json={"numeros": [A, B], "pecas": ["publicacoes"]})
    _publicar(c, A, "Fica a parte ré intimada para se manifestar em 15 dias.")
    _publicar(c, B)
    r = c.get(f"{URL}/diario", "ia").json()
    assert r["captura"]["em_dia"] == 2 and r["respostas"]["faltam"] == 2, r
    assert faltam(c, "diario", o_que="capturas")["itens"] == []
    responder(c, "diario", {"intimado": "sim"})
    assert c.get(f"{URL}/diario", "ia").json()["respostas"]["prontas"] == 2
    # Andamento novo não muda o que a pergunta lê; publicação nova, sim.
    novo = {"data": "2026-12-11", "descricao": "Conclusos para decisão"}
    c.enviar(f"robo:{A}:captura", {"formato": "padrao/1", "numero": A, "andamentos": [novo]})
    c.processar()
    assert c.get(f"{URL}/diario", "ia").json()["respostas"]["prontas"] == 2
    _publicar(c, A, "Publicada a sentença que julgou procedente o pedido.")
    assert c.get(f"{URL}/diario", "ia").json()["respostas"]["rever"] == 1
    # Procurar de novo e continuar sem nada também fecha o pedido.
    for _ in range(2):
        c.post("/v1/pedidos:lote", "ia", json={"numeros": [B], "pecas": ["publicacoes"]})
        _publicar(c, B)
        assert c.get("/v1/pedidos?limite=100", "ia").json()["pedidos"][0]["estado"] == "atendido"


def test_junto_de_outra_pergunta_pede_tambem_a_ficha(base: Cliente) -> None:
    abrir(base, "misto", processos=[A, NUNCA], perguntas=[ACORDO, INTIMACAO])
    itens = {i["numero"]: i for i in faltam(base, "misto", o_que="capturas")["itens"]}
    assert A not in itens  # a ficha já trouxe as publicações dele
    assert itens[NUNCA]["dados"] and itens[NUNCA]["pecas"] == ["publicacoes"]


def test_so_o_numero_nao_e_captura(base: Cliente) -> None:
    """A planilha cria a ficha mínima: sem dado nenhum, não há o que a IA responder."""
    dados = {"dados": f"numero\n{NUNCA}", "etiquetas": "projeto_lista"}
    assert base.post("/v1/relacoes", "ia", json=dados).status_code == 200
    base.processar()
    r = abrir(base, "lista", perguntas=[ACORDO])
    assert r["captura"]["nunca"] == 1 and r["captura"]["velha"] == 0
    assert r["respostas"]["faltam"] == 0 and r["respostas"]["esperam"] == 1
