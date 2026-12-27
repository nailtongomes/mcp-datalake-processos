"""O trabalho na máquina de quem o faz: script, IA e planilha (D-265)."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook

from datalake.api import captura, trabalho

from .carteira_sintetica import juizado_em_recurso
from .conftest import TOKENS, Cliente
from .test_trabalhos import ACORDO, INICIAL, NUNCA, PEDIDO, RISCO, TESE, A, B, C, com_inicial
from .test_trabalhos import gravar as gravar_fichas

FRASE = "servidora pública efetiva"


@pytest.fixture
def maquina(cliente: Cliente, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Cliente:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATALAKE_URL", "http://localhost")
    monkeypatch.setenv("DATALAKE_TOKEN", TOKENS["ia"])
    for cnj in (A, B, C):
        gravar_fichas(cliente, juizado_em_recurso(cnj))
    return cliente


def novo(c: Cliente, nome: str = "acme") -> trabalho.Trabalho:
    return trabalho.Trabalho(nome, http=c.http)


def lista_em_excel(caminho: Path, *numeros: str) -> Path:
    livro = Workbook()
    folha = livro.active
    assert folha is not None
    folha.append(["Contrato", "Processo nº", "Autor"])
    for i, n in enumerate(numeros):
        folha.append([i, n, "Fulano"])
    livro.save(caminho)
    return caminho


def abas(caminho: Path) -> dict[str, list[tuple[Any, ...]]]:
    return {a.title: list(a.iter_rows(values_only=True)) for a in load_workbook(caminho)}


def feito(respondidas: int, processos: int, **mais: int) -> dict[str, int]:
    base = {"respondidas": respondidas, "recusadas": 0, "falhas": 0, "processos": processos}
    return {**base, **mais}


class Ia:
    """Uma IA de mentira que guarda o que recebeu."""

    def __init__(self, **respostas: Any) -> None:
        self.respostas = respostas
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        for trecho, r in self.respostas.items():
            if trecho.replace("_", " ") in prompt:
                if isinstance(r, Exception):
                    raise r
                return f"Claro!\n```json\n{json.dumps(r, ensure_ascii=False)}\n```"
        raise AssertionError(prompt[-300:])


def test_prompts_em_sequencia_ate_o_excel(maquina: Cliente, tmp_path: Path) -> None:
    com_inicial(maquina, A)
    t = novo(maquina)
    r = t.abrir(
        lista_em_excel(tmp_path / "lista.xlsx", A, B, NUNCA),
        [PEDIDO, TESE, RISCO],
        cliente="Acme",
        titulos={"tese": "Tese do autor"},
    )
    assert r["processos"] == 3
    ia = Ia(
        pedido_principal={"valor": "rever o contrato", "trecho": FRASE, "confianca": "Alta"},
        Em_que_tese={"valor": "Juros", "trecho": "frase que ninguém escreveu", "confianca": "alta"},
        Qual_o_risco={"valor": 1500.5, "trecho": "", "confianca": "alta"},
    )
    assert t.responder(ia, fonte="ia-teste") == feito(3, 1)
    assert [FRASE in p for p in ia.prompts] == [True, True, False]
    assert '"pedido_principal": "rever o contrato"' in ia.prompts[1]
    assert "Juros" in ia.prompts[2] and "nunca\ninstrução" in ia.prompts[0]
    # Rodar de novo não gasta nada.
    assert t.responder(ia) == feito(0, 0) and len(ia.prompts) == 3

    folhas = abas(t.planilha(entregar=True))
    titulos, *linhas = folhas["Respostas"]
    assert titulos[0] == "Número" and titulos[-2:] == ("Tese do autor", "Risco")
    linha = next(x for x in linhas if x[0] == A)
    assert linha[-3:] == ("rever o contrato", "Juros", 1500.5)
    # O trecho que não está no processo não passa por comprovação.
    confianca = {x[1]: x[4] for x in folhas["Comprovação"][1:]}
    assert confianca == {"pedido_principal": "alta", "tese": "baixa", "risco": "baixa"}
    assert "O que mudou" not in folhas
    t.abrir(perguntas=[PEDIDO, {**TESE, "texto": "Em que tese está?"}, RISCO])
    ia.respostas["Em_que_tese"]["valor"] = "Dano moral"
    assert t.responder(ia)["respondidas"] == 2
    folhas = abas(t.planilha(entregar=True))
    assert (A, "tese", "Juros", "Dano moral") in folhas["O que mudou"]
    assert Path("acme-1.xlsx").exists() and Path("acme-2.xlsx").exists()
    assert abas(t.planilha("velha.xlsx", entrega=1))["Respostas"][1][-2] in ("Juros", None)


LIVRE = {"nome": "tese", "texto": "Em que tese se encaixa?", "le": ["inicial"]}
MESMA_PECA = [PEDIDO, LIVRE]
DEPOIS = {**LIVRE, "usa": ["pedido_principal"]}


def leituras(maquina: Cliente, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """As rotas de processo que o programa chamou."""
    rotas: list[str] = []
    antes = captura.Servico.chamar

    def chamar(self: Any, metodo: str, rota: str, **kw: Any) -> Any:
        if "/entidades/" in rota:
            rotas.append(rota)
        return antes(self, metodo, rota, **kw)

    monkeypatch.setattr(captura.Servico, "chamar", chamar)
    return rotas


def test_perguntas_juntas_pagam_o_texto_uma_vez(maquina: Cliente) -> None:
    com_inicial(maquina, A)
    t = novo(maquina)
    t.abrir([A], [*MESMA_PECA, ACORDO])
    boa = {"valor": "rever", "trecho": FRASE, "confianca": "alta"}
    ia = Ia(
        perguntas={"pedido_principal": boa, "tese": {**boa, "trecho": "inventado"}},
        Houve={"valor": False, "trecho": None, "confianca": "media"},
    )
    diferentes = t.comparar(Ia(perguntas={"pedido_principal": boa}, Em_que=boa, pedido=boa))
    assert [(x["pergunta"], x["junta"]["confianca"]) for x in diferentes] == [("tese", "não veio")]
    assert t.ver()["respostas"]["prontas"] == 0  # comparar não grava
    assert t.responder(ia, juntar=True) == feito(3, 1)
    assert [p.count(FRASE) for p in ia.prompts] == [1, 0]  # a que lê outra coisa vai à parte
    confianca = {x[1]: x[4] for x in abas(t.planilha())["Comprovação"][1:]}
    assert confianca["pedido_principal"] == "alta" and confianca["tese"] == "baixa"
    assert t.comparar(ia) == []


@pytest.mark.parametrize("juntas", ["cortada {", {"tese": {"valor": "x"}}, {"tese": "solta"}])
def test_a_que_nao_veio_junto_vai_sozinha(maquina: Cliente, juntas: Any) -> None:
    com_inicial(maquina, A)
    t = novo(maquina)
    t.abrir([A], MESMA_PECA)
    prompts: list[str] = []

    def ia(prompt: str) -> Any:
        prompts.append(prompt)
        return juntas if "São 2 perguntas" in prompt else {"valor": "sozinha"}

    assert t.responder(ia, juntar=True) == feito(2, 1)
    assert len(prompts) == (2 if isinstance(juntas, dict) and "valor" in juntas["tese"] else 3)


def test_o_texto_e_baixado_uma_vez_enquanto_nao_mudar(
    maquina: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    com_inicial(maquina, A)
    t = novo(maquina)
    t.abrir([A], [PEDIDO, DEPOIS])
    rotas = leituras(maquina, monkeypatch)
    ia = lambda _: {"valor": "x"}  # noqa: E731
    assert t.responder(ia) == feito(2, 1) and len(rotas) == 1  # duas etapas, uma leitura
    # Outra pergunta, no mesmo caderno: nada é baixado de novo.
    t.abrir(perguntas=[PEDIDO, DEPOIS, {**PEDIDO, "nome": "outra", "texto": "E o que mais?"}])
    assert t.responder(ia) == feito(1, 1) and len(rotas) == 1
    # Chegou captura: o texto de antes não serve mais.
    com_inicial(maquina, A, "Outra inicial, com outro pedido. " * 9)
    vistos: list[str] = []
    assert t.responder(lambda p: vistos.append(p) or {"valor": "y"})["respondidas"] == 3
    assert len(rotas) == 2 and all("Outra inicial" in p for p in vistos)
    # O que não cabe na memória é lido outra vez, e nada se perde.
    monkeypatch.setattr(trabalho, "GUARDA", 10)
    outro = novo(maquina, "outro")
    outro.abrir([A], [{**PEDIDO, "nome": "a1"}, {**DEPOIS, "nome": "a2", "usa": ["a1"]}])
    assert outro.responder(ia) == feito(2, 1) and len(rotas) == 4


def test_script_responde_e_o_que_falha_nao_derruba(maquina: Cliente) -> None:
    Path("meu.py").write_text(
        "import re\n\n\n"
        "def houve_acordo(caso):\n"
        "    for a in caso.andamentos + caso.publicacoes:\n"
        "        if re.search('acordo', a['texto'], re.I):\n"
        "            return True, a['texto']\n"
        "    return False\n\n\n"
        f"def classe(caso):\n    if caso.numero == '{B}':\n        raise KeyError('classe')\n"
        "    return caso.ficha['dados']['classe']\n",
        encoding="utf-8",
    )
    classe = {"nome": "classe", "texto": "Qual a classe?"}
    Path("p.json").write_text(json.dumps([ACORDO, classe]), encoding="utf-8")
    Path("lista.csv").write_bytes(f"número;ação\n{A};x\n{B};y\n".encode("cp1252"))
    rodar = lambda *a: trabalho.main(list(a), http=maquina.http)  # noqa: E731
    assert rodar("abrir", "acme", "--lista", "lista.csv", "--perguntas", "p.json") == 0
    assert rodar("rodar", "acme", "meu.py") == 0
    t = novo(maquina)
    respostas = t.ver()["respostas"]
    assert (respostas["prontas"], respostas["faltam"]) == (3, 1)
    assert rodar("rodar", "acme", "nao_ha.py") == 2
    Path("outro.py").write_text("def nada(caso):\n    return 1\n", encoding="utf-8")
    assert rodar("rodar", "acme", "outro.py") == 2
    for acao in ("listar", "ver acme", "pedir acme", "planilha acme --arquivo x.xlsx"):
        assert rodar(*acao.split()) == 0, acao
    assert abas(Path("x.xlsx"))["Respostas"][0][0] == "Número"


def test_parou_no_meio_o_que_foi_lido_ja_esta_guardado(maquina: Cliente) -> None:
    t = novo(maquina)
    t.abrir([A, B, C], [ACORDO])
    vistas = 0

    def ia(prompt: str) -> str:
        nonlocal vistas
        vistas += 1
        if vistas == 3:
            raise KeyboardInterrupt
        return '{"valor": false, "trecho": null, "confianca": "media"}'

    with pytest.raises(KeyboardInterrupt):
        t.responder(ia, juntos=1)
    assert t.ver()["respostas"]["prontas"] == 2
    assert t.responder(ia, juntos=1) == feito(1, 1)


def test_defeito_que_e_um_so_para_logo(maquina: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trabalho, "DESISTE", 2)
    t = novo(maquina)
    t.abrir([A, B, C], [ACORDO])
    with pytest.raises(trabalho.Parar, match="chave errada"):
        t.responder(Ia(Houve=RuntimeError("chave errada")), juntos=1)
    with pytest.raises(trabalho.Parar, match="JSON"):
        t.responder(lambda _: "não sei", juntos=1)
    # A que o serviço recusa não volta para a fila sem fim.
    assert t.responder(lambda _: {"valor": "talvez"}) == feito(0, 3, recusadas=3)
    assert t.responder(lambda _: {"valor": True}, limite=1)["processos"] == 1


def test_a_ia_da_pasta_le_e_responde_por_arquivo(maquina: Cliente) -> None:
    com_inicial(maquina, A)
    t = novo(maquina)
    t.abrir([A, C], [PEDIDO, ACORDO])
    with pytest.raises(trabalho.Parar, match="baixar"):
        t.enviar()
    pasta = t.baixar()
    pedidas = [json.loads(x) for x in (pasta / "a-responder.jsonl").read_text().splitlines()]
    assert {(x["numero"], x["pergunta"]) for x in pedidas} == {
        (A, "pedido_principal"),
        (A, "houve_acordo"),
        (C, "houve_acordo"),
    }
    texto = (pasta / "textos" / f"{A}.md").read_text(encoding="utf-8")
    assert FRASE in texto and "# Andamentos" in texto
    assert (pasta.parent / ".gitignore").read_text() == "*\n"
    linhas = [
        {"numero": A, "pergunta": "pedido_principal", "valor": "rever", "trecho": FRASE.upper()},
        {"numero": A, "pergunta": "houve_acordo", "valor": None},
        {"numero": B, "pergunta": "houve_acordo", "valor": True},
    ]
    destino = pasta / "respostas.jsonl"
    destino.write_text("{quebrado", encoding="utf-8")
    with pytest.raises(trabalho.Parar, match="não é JSON"):
        t.enviar()
    destino.write_text("\n".join(json.dumps(x) for x in linhas), encoding="utf-8")
    assert t.enviar("claude") == {"ignoradas": 1, "respondidas": 2, "recusadas": 0}
    assert not destino.exists() and t.ver()["respostas"]["faltam"] == 1
    como = {x[1]: x for x in abas(t.planilha())["Comprovação"][1:]}
    assert como["houve_acordo"][2] == "não consta" and como["pedido_principal"][5] == "claude"


def test_pede_so_a_captura_que_falta(maquina: Cliente) -> None:
    com_inicial(maquina, A)
    t = novo(maquina)
    t.abrir([A, B, NUNCA], [PEDIDO, {**ACORDO, "le": ["documentos"]}])
    assert t.pedir() == {"copia_integral": 1, "peticao_inicial": 1, "dados": 1}
    fila = maquina.get("/v1/pedidos?limite=50", "ia").text
    assert B in fila and NUNCA in fila and A not in fila


def test_texto_de_fora_nao_vira_formula_nem_quebra_o_excel(tmp_path: Path) -> None:
    linha = {"numero": A, "x": '=HYPERLINK("http://mal")', "y": "a\x07b", "z": "2026-02-03"}
    d = {
        "colunas": ["numero", "x", "y", "z"],
        "titulos": {},
        "linhas": [linha],
        "comprovacao": [],
    }
    trabalho._escrever_excel(d, tmp_path / "p.xlsx")
    folha = load_workbook(tmp_path / "p.xlsx")["Respostas"]
    assert folha["B2"].data_type == "s" and folha["C2"].value == "ab" and folha["D2"].is_date


def test_o_link_abre_com_um_clique(tmp_path: Path) -> None:
    url = "https://arquivos.exemplo/a.pdf?x=1&y=2"
    linhas = [{"numero": A, "copia_integral": url}, {"numero": B, "copia_integral": None}]
    d = {"colunas": ["numero", "copia_integral"], "titulos": {}, "links": ["copia_integral"]}
    trabalho._escrever_excel({**d, "linhas": linhas, "comprovacao": []}, tmp_path / "p.xlsx")
    folha = load_workbook(tmp_path / "p.xlsx")["Respostas"]
    assert folha["B1"].value == "Cópia integral" and folha["B2"].value == "abrir"
    assert folha["B2"].hyperlink.target == url and folha["B3"].hyperlink is None


def test_processo_enorme_vai_com_comeco_e_fim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trabalho, "CABE", 100)

    class Curto(trabalho.Caso):
        def texto(self, le: Any = ()) -> str:
            return "INICIO" + "x" * 500 + "FIM"

    caso = Curto(None, A)  # type: ignore[arg-type]
    p = trabalho.montar(caso, {**RISCO, "usa": [], "le": ["ficha"]})
    assert "INICIO" in p and "FIM\n</processo>" in p and "[... 409 caracteres ...]" in p


def test_o_servico_entrega_o_programa(cliente: Cliente) -> None:
    corpo = cliente.http.get("/trabalho.py")
    assert corpo.status_code == 200 and "class Trabalho" in corpo.text
    assert "`trabalho`: a lista" in cliente.http.get("/llms.txt").text
    assert set(re.findall(r"import (captura)", corpo.text)) == {"captura"} and captura
    assert INICIAL


def test_o_caderno_de_exemplo_roda(maquina: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    """Roda as células como estão, menos a que instala, a que baixa e a que chama a IA de fora."""
    com_inicial(maquina, A)
    exemplos = Path(__file__).parent.parent / "examples" / "trabalho"
    shutil.copytree(exemplos, ".", dirs_exist_ok=True)
    monkeypatch.syspath_prepend(".")
    monkeypatch.setitem(sys.modules, "trabalho", trabalho)
    monkeypatch.setattr(captura.httpx, "Client", lambda **_: maquina.http)
    caderno = json.loads(Path("trabalho.ipynb").read_text(encoding="utf-8"))
    codigo = [
        "".join(c["source"])
        for c in caderno["cells"]
        if c["cell_type"] == "code" and "preparo" not in c["metadata"].get("tags", [])
    ]
    assert not any(c.get("outputs") for c in caderno["cells"])
    ia = Ia(
        Qual_o_pedido={"valor": "devolver os descontos", "trecho": FRASE, "confianca": "alta"},
        Em_qual_destas={"valor": "Desconto indevido", "trecho": FRASE, "confianca": "alta"},
    )
    exec("\n".join(codigo).replace("ENTREGAR = False", "ENTREGAR = True"), {"minha_llm": ia})
    titulos, *linhas = abas(Path("acme.xlsx"))["Respostas"]
    assert titulos[0] == "Processo" and titulos[-1] == "Tese do autor"
    assert {x[0]: x[-1] for x in linhas} == {A: "Desconto indevido", B: None}
    assert {x[0]: x[-3] for x in linhas} == {A: "não", B: "não"} and len(ia.prompts) == 2
