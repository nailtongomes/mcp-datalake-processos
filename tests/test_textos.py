"""O que os textos dizem: prazo escrito, busca dentro deles e processos ligados (D-157 a D-160)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from datalake import ligacoes, prazos, textos
from datalake.api import captura
from datalake.consolidacao import sem_acento

from . import carteira_sintetica as base
from .conftest import Cliente
from .test_captura import mundo, sem_env  # noqa: F401
from .test_compartilhamentos import emitir, headers
from .test_consumo_cliente import visao
from .test_essencial import resultado
from .test_mcp import _ferramenta
from .test_resumo_do_dia import envelhecer

CNJ, AGRAVO = base.numero(501), base.agravo_de()


def _semear(cliente: Cliente) -> None:
    base.gravar(cliente, [*base.com_agravo(CNJ, AGRAVO), *base.agravo(AGRAVO, CNJ)])


def _ligar(cliente: Cliente, cnj: str, etiqueta: str = "cliente_a") -> None:
    """Põe o processo na carteira do leitor de mesmo sufixo."""
    visao(cliente, etiqueta[-1], etiqueta)
    corpo = {"entidades": [cnj], "etiquetas": [etiqueta], "avisar_clientes": False}
    assert cliente.post("/v1/etiquetas", "ia", json=corpo).status_code == 200


# --- Prazo escrito ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("Intime-se o exequente para requerer no prazo de 05 dias.", [("5 dias", "exequente")]),
        (
            "Manifeste-se a parte ré sobre os documentos, no prazo de quinze (15) dias úteis.",
            [("15 dias úteis", "parte ré")],
        ),
        (
            "Sem êxito a tentativa, CITE-SE a parte ré para, em 15 (quinze) dias, contestar.",
            [("15 dias", "parte ré")],
        ),
        (
            "INTIMO as partes, na forma do art. 203, § 4º do CPC, para no prazo comum de 10 (dez) "
            "dias requererem provas.",
            [("10 dias (comum)", "partes")],
        ),
        ("Cumpra-se em 48 horas, sob pena de multa.", [("48 horas", None)]),
        (
            "Dê-se vista às advogadas dos demandados pelo prazo de 10 dias.",
            [("10 dias", "demandados")],
        ),
        # O réu é o assunto da petição, não quem deve agir.
        (
            "Intime-se, por seu advogado, para, no prazo de 10 dias, falar da petição do réu.",
            [("10 dias", None)],
        ),
        # Duas ordens numa publicação.
        (
            "Intime-se a autora para réplica em 15 dias. Após, intime-se o perito para, no prazo "
            "de cinco dias, apresentar proposta.",
            [("15 dias", "autora"), ("5 dias", "perito")],
        ),
        # Prazo que passou, comparação, tempo de outra coisa: nada a fazer.
        ("Já decorrido o prazo de 15 dias para a parte apresentar defesa, certifique-se.", []),
        ("Junte-se comprovante atualizado (prazo inferior a 90 dias).", []),
        ("Na audiência foi concedido o prazo de 15 dias para a parte juntar a prova.", []),
        ("Apresente plano de pagamento com prazo máximo de 05 (cinco) anos.", []),
        ("Suspenso o processo pelo prazo de 30 dias. Intimem-se.", []),
        ("O autor alega que ficou 20 dias sem luz.", []),
        ("Vista às partes.", []),
        ("", []),
    ],
)
def test_prazo_escrito(texto: str, esperado: list[tuple[str, str | None]]) -> None:
    assert [(p["prazo"], p["para"]) for p in prazos.achar(texto)] == esperado
    for p in prazos.achar(texto):
        assert p["trecho"] in texto


def test_o_trecho_e_a_frase_e_nao_a_publicacao() -> None:
    longa = "Vistos. " + "Relatório do que se passou nos autos. " * 60
    [p] = prazos.achar(longa + "Intime-se a autora para, em 15 dias, falar nos autos. Cumpra-se.")
    assert p["trecho"] == "Intime-se a autora para, em 15 dias, falar nos autos."
    # Frase sem fim: o pedaço em volta do prazo.
    [p] = prazos.achar(
        "palavra " * 200 + "intime-se a autora no prazo de 15 dias " + "e mais " * 200
    )
    assert len(p["trecho"]) <= prazos.TRECHO + 2 and "15 dias" in p["trecho"]


# --- Intimações da base -----------------------------------------------------------------------


def test_intimacoes_de_todos_os_processos(cliente: Cliente) -> None:
    _semear(cliente)
    outro = base.numero(502)
    base.gravar(cliente, base.com_agravo(outro, base.agravo_de(901), dias_atras=10))
    r = cliente.get("/v1/intimacoes", "ia").json()
    assert [i["numero"] for i in r["itens"]] == [CNJ, outro] and r["processos"] == 2
    primeira = r["itens"][0]
    assert [(p["prazo"], p["para"]) for p in primeira["prazos"]] == [
        ("15 dias", "parte autora"),
        ("5 dias úteis", "réu"),
    ]
    assert primeira["intimados"] == ["CLARA MENDES SILVA"]
    assert "penhora do salário" in primeira["prazos"][0]["trecho"]
    assert not any("venc" in chave for chave in (*primeira, *primeira["prazos"][0]))

    def quais(**filtros: Any) -> list[str]:
        r = cliente.get("/v1/intimacoes", "ia", params=filtros)
        return [i["numero"] for i in r.json()["itens"]]

    assert quais(dias=5) == [CNJ]
    assert quais(oab="123456/RJ") == [CNJ, outro] and quais(oab="RJ1234") == []
    assert quais(limite=1, depois_de=1) == [outro]
    assert cliente.get("/v1/intimacoes?oab=xx", "ia").status_code == 422

    # O cliente vê as da carteira dele.
    _ligar(cliente, outro)
    r = cliente.get("/v1/intimacoes", "leitor_a").json()
    assert [i["numero"] for i in r["itens"]] == [outro] and r["processos"] == 1


def test_o_prazo_aparece_onde_se_le_o_processo(cliente: Cliente) -> None:
    _semear(cliente)
    _ligar(cliente, CNJ)
    a = emitir(cliente)
    texto = resultado(cliente, a, "agenda", ver="prazos")["content"][0]["text"]
    assert CNJ in texto and "15 dias, para parte autora" in texto and "confira o venc" in texto
    for formato in ("md", "sintese"):
        md = cliente.get(f"/v1/entidades/{CNJ}?formato={formato}", "leitor_a").text
        assert "**15 dias**, para parte autora" in md and "não é calculado" in md, formato
    ficha = cliente.get(f"/v1/entidades/{CNJ}?formato=simples", "leitor_a").json()
    assert ficha["intimacoes"][0]["prazos"][0]["prazo"] == "15 dias"
    pubs = cliente.get(f"/v1/entidades/{CNJ}/andamentos?lista=publicacoes", "ia").json()["itens"]
    assert pubs[0]["prazos"][1]["para"] == "réu" and "prazos" not in pubs[1]


def test_prazo_novo_entra_no_resumo_do_dia(cliente: Cliente) -> None:
    _semear(cliente)
    envelhecer(cliente, 48)
    pub = base.publicacoes(
        [(date.today().isoformat(), "Intime-se o réu para pagar em 15 dias.")], "2ª Vara Cível"
    )
    base.gravar(cliente, [("diario", CNJ, "publicacao", {"publicacoes": pub})])
    dia = cliente.get("/v1/eventos/resumo", "ia").json()
    [linha] = next(g["itens"] for g in dia["grupos"] if g["grupo"] == "publicacoes")
    assert "prazo escrito: 15 dias, para réu" in linha["o_que"]


# --- Busca nos textos -------------------------------------------------------------------------


def test_busca_dentro_dos_textos(cliente: Cliente) -> None:
    _semear(cliente)
    corpo = {"peca": "peticao_inicial", "texto": "O autor sofreu rescisão indireta. " * 10}
    assert cliente.post(f"/v1/entidades/{CNJ}/arquivos", "robo", json=corpo).status_code == 202
    cliente.processar()

    def achar(q: str, papel: str = "ia", **mais: Any) -> dict[str, Any]:
        r = cliente.get("/v1/textos", papel, params={"q": q, **mais})
        assert r.status_code == 200, r.text
        return dict(r.json())

    [item] = achar("PENHORA salario")["itens"]  # sem acento, em qualquer ordem
    assert item["numero"] == CNJ and item["classe"] == "Procedimento Comum Cível"
    [achado] = item["achados"]
    assert achado["onde"] == "publicacoes" and "penhora do salário" in achado["trecho"]
    assert achado["data"] == (date.today() - timedelta(days=3)).isoformat()

    [item] = achar('"rescisão indireta"')["itens"]
    assert item["achados"][0]["onde"] == "arquivos"
    assert item["achados"][0]["arquivo"] == "doc:peticao_inicial"
    assert achar('"indireta rescisão"')["itens"] == []
    assert achar("rescis*")["itens"] and not achar("rescis")["itens"]
    assert not achar("rescisão", onde="publicacoes")["itens"]
    assert not achar("penhora", desde=date.today().isoformat())["itens"]

    # Palavras em textos diferentes não são um achado; o número conta que existem.
    r = achar("penhora rescisão")
    assert r["itens"] == [] and r["candidatos"] == 1 and r["proximo"] is None

    # Aspas soltas, sinais e palavras do FTS não quebram a busca.
    for q in ('"', "a AND", "NEAR(", "penhora:", "col:x*", "'; drop table textos; --"):
        r = cliente.get("/v1/textos", "ia", params={"q": q.ljust(2)})
        assert r.status_code in (200, 422), q
    assert achar("penhora", "leitor_a")["itens"] == []
    _ligar(cliente, CNJ)
    assert len(achar("penhora", "leitor_a")["itens"]) == 1


def test_o_indice_acompanha_a_ficha(cliente: Cliente) -> None:
    _semear(cliente)
    banco = sqlite3.connect(cliente.servicos.settings.data_dir / "datalake.db")
    casar = "SELECT count(*) FROM textos_fts WHERE textos_fts MATCH ?"
    assert banco.execute(casar, ("penhora",)).fetchone() == (1,)
    antes = banco.execute("SELECT id, sha FROM textos ORDER BY id").fetchall()
    # Reenviar igual não regrava; texto novo troca a linha, sem deixar a velha.
    base.gravar(cliente, base.com_agravo(CNJ, AGRAVO))
    assert banco.execute("SELECT id, sha FROM textos ORDER BY id").fetchall() == antes
    base.gravar(
        cliente,
        [("pdpj", CNJ, "movimentacao", {"movimentos": base.andamentos(13, date(2024, 3, 1))})],
    )
    depois = banco.execute("SELECT id, sha FROM textos ORDER BY id").fetchall()
    assert [i for i, _ in depois] == [i for i, _ in antes] and depois != antes
    assert banco.execute(casar, ("penhora",)).fetchone() == (1,)
    banco.close()


def test_busca_em_paginas(cliente: Cliente) -> None:
    numeros = [base.numero(600 + i) for i in range(5)]
    base.gravar(
        cliente,
        [x for n in numeros for x in base.com_agravo(n, base.agravo_de(700))],
    )
    vistos: list[str] = []
    inicio: int | None = 0
    while inicio is not None:
        r = cliente.get(f"/v1/textos?q=penhora&limite=2&depois_de={inicio}", "ia").json()
        assert r["candidatos"] == 5
        vistos += [i["numero"] for i in r["itens"]]
        inicio = r["proximo"]
    assert sorted(vistos) == sorted(numeros)
    texto = _ferramenta(cliente, "ia", "buscar_processos", q="penhora", nos_textos=True, limite=2)
    assert 'depois_de="2"' in texto and "penhora do salário" in texto
    texto = _ferramenta(
        cliente, "ia", "buscar_processos", q="penhora", nos_textos=True, limite=5, depois_de="4"
    )
    assert "Há mais" not in texto and texto.count("- 0") == 1


def test_termos_e_trecho() -> None:
    assert textos.termos('penhora "rescisão indireta" rescis* 833-A') == [
        "penhora",
        "rescisao indireta",
        "rescis*",
        "833",
        "a",
    ]
    padroes = textos._padroes(["penhora", "salario"])
    longo = "x " * 400 + "a penhora recai sobre o salário do réu" + " y" * 400
    pedaco = textos.trecho(longo, padroes)
    assert pedaco and "penhora recai sobre o salário" in pedaco and len(pedaco) < 450
    assert pedaco.startswith("…") and pedaco.endswith("…")
    assert textos.trecho("só a penhora", padroes) is None


# --- Processos ligados ------------------------------------------------------------------------


def test_ligados_nos_dois_sentidos(cliente: Cliente) -> None:
    _semear(cliente)
    nota = base.ficha(cliente, CNJ)
    [ligado] = nota["ligados"]  # nenhum julgado citado virou ligação
    assert (ligado["numero"], ligado["relacao"]) == (AGRAVO, "recurso")
    assert ligado["certeza"] == "texto" and "por força do agravo" in sem_acento(
        ligado["trecho"]
    ).replace("forca", "força")
    assert ligado["na_base"] and ligado["classe"] == "Agravo de Instrumento" and ligado["ultimo"]
    [origem] = base.ficha(cliente, AGRAVO)["ligados"]
    assert (origem["numero"], origem["relacao"], origem["certeza"]) == (CNJ, "origem", "fonte")
    for formato in ("md", "sintese"):
        texto = cliente.get(f"/v1/entidades/{CNJ}?formato={formato}", "ia").text
        assert f"- {AGRAVO}: recurso deste processo (Agravo de Instrumento)" in texto, formato


def test_o_cliente_nao_descobre_o_que_e_dos_outros(cliente: Cliente) -> None:
    """A ficha dele cita o agravo: o número ele já lê. O resto, só se o agravo também for dele."""
    _semear(cliente)
    _ligar(cliente, CNJ)
    a = emitir(cliente)
    rota = f"/v1/entidades/{CNJ}?formato=simples"
    [ligado] = cliente.http.get(rota, headers=headers(a)).json()["ligados"]
    assert ligado["na_base"] is False and not {"classe", "ultimo", "orgao"} & set(ligado)
    # Ao contrário: quem só vê um processo não fica sabendo que outro o cita.
    citado = base.numero(503)
    base.gravar(cliente, base.com_agravo(citado, base.agravo_de(902)))
    base.gravar(cliente, base.agravo(base.agravo_de(903), citado))
    _ligar(cliente, citado, "cliente_b")
    numeros = {
        x["numero"]
        for x in cliente.get(f"/v1/entidades/{citado}?formato=simples", "leitor_b").json()[
            "ligados"
        ]
    }
    assert numeros == {base.agravo_de(902)}
    _ligar(cliente, AGRAVO)
    [ligado] = cliente.http.get(rota, headers=headers(a)).json()["ligados"]
    assert ligado["na_base"] and ligado["classe"] == "Agravo de Instrumento"


@pytest.mark.parametrize(
    ("texto", "relacao"),
    [
        ("transitou em julgado o Agravo de Instrumento de nº {0}, o qual reformou", "recurso"),
        ("distribuído por dependência ao processo {0}", "apenso"),
        ("Cumprimento de sentença autuado sob o nº {0}.", "cumprimento"),
        ("Autos principais: {0}", "origem"),
        ("Processo de origem nº {0}", "origem"),
        ("conforme decidido no {0}, arquive-se", None),  # sem dizer o que é
        ("RECURSO DESPROVIDO (AGRAVO DE INSTRUMENTO, {0}, Des. Fulano, JULGADO em 1/2/2020)", None),
        ("entendimento do E. TJRJ: {0} - AGRAVO DE INSTRUMENTO Des(a). FULANO", None),
        ("(Agravo de Instrumento, NPU {0}, Rel. FULANO, Gabinete)", None),
    ],
)
def test_ligacao_no_texto(texto: str, relacao: str | None) -> None:
    ficha = {"listas": {"movimentos": [{"descricao": texto.format(base.numero(42))}]}}
    achados = ligacoes.achar(CNJ, ficha)
    assert [x["relacao"] for x in achados] == ([relacao] if relacao else [])
    # O mesmo texto com número de outro tribunal, ou com dígito errado, não liga nada.
    for ruim in (base.numero(42, uf="26"), "0000042-00.2024.8.19.0001"):
        ficha = {"listas": {"movimentos": [{"descricao": texto.format(ruim)}]}}
        assert ligacoes.achar(CNJ, ficha) == []


# --- Texto dos PDFs, lido na máquina de quem captura -------------------------------------------


def pdf(*paginas: str) -> bytes:
    """Um PDF de verdade, pequeno, com o texto dado em cada página."""
    objetos = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    fonte = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    objetos.append(fonte)
    filhos = []
    for texto in paginas:
        linhas = "".join(f"({texto[i : i + 80]}) Tj T* " for i in range(0, len(texto), 80))
        corpo = f"BT /F1 11 Tf 14 TL 40 780 Td {linhas}ET"
        objetos.append(f"<< /Length {len(corpo)} >>\nstream\n{corpo}\nendstream")
        objetos.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objetos)} 0 R >>"
        )
        filhos.append(f"{len(objetos)} 0 R")
    objetos[1] = f"<< /Type /Pages /Kids [{' '.join(filhos)}] /Count {len(filhos)} >>"
    saida, lugares = b"%PDF-1.4\n", []
    for n, o in enumerate(objetos, 1):
        lugares.append(len(saida))
        saida += f"{n} 0 obj\n{o}\nendobj\n".encode("cp1252")
    fim = len(saida)
    saida += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
    saida += b"".join(f"{x:010d} 00000 n \n".encode() for x in lugares)
    return saida + (
        f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{fim}\n%%EOF".encode()
    )


INICIAL = "O autor pede indenizacao pelos danos que sofreu com o corte de energia. " * 6
CONTESTACAO = "O reu contesta os fatos e pede a improcedencia de todos os pedidos. " * 4


@pytest.mark.parametrize("programa", ["pdftotext", "pypdf"])
def test_ler_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, programa: str) -> None:
    if programa == "pypdf":
        monkeypatch.setattr(captura.shutil, "which", lambda _: None)
    elif not captura.shutil.which("pdftotext"):
        pytest.skip("sem o pdftotext nesta máquina; o pypdf é testado")
    (tmp_path / "a.pdf").write_bytes(pdf(INICIAL, "Nestes termos, pede deferimento. " * 3))
    lido = captura.ler_pdf(tmp_path / "a.pdf")
    assert lido["paginas"] == 2 and lido["origem"] == "pdf_texto" and len(lido["sha256"]) == 64
    assert "corte de energia" in lido["texto"] and "pede deferimento" in lido["texto"]
    (tmp_path / "b.pdf").write_bytes(pdf("", ""))
    assert "texto" not in captura.ler_pdf(tmp_path / "b.pdf")
    (tmp_path / "c.pdf").write_bytes(b"isto nao e um pdf")
    with pytest.raises(ValueError, match="não consegui abrir"):
        captura.ler_pdf(tmp_path / "c.pdf")


def test_importar_pdfs(
    mundo: Any,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    acervo = mundo.pasta / "acervo"
    (acervo / CNJ).mkdir(parents=True)
    (acervo / CNJ / "peticao_inicial.pdf").write_bytes(pdf(INICIAL))
    (acervo / CNJ / "Contestação do réu.pdf").write_bytes(pdf(CONTESTACAO))
    (acervo / f"{CNJ}.pdf").write_bytes(pdf(INICIAL, CONTESTACAO))
    (acervo / f"{CNJ}_digitalizado.pdf").write_bytes(pdf("", ""))
    (acervo / "solto.pdf").write_bytes(pdf(CONTESTACAO))
    assert mundo.rodar("importar", str(acervo)) == 0
    texto = capsys.readouterr().out
    assert "anexo (peticao-inicial): 1 captura(s)" in texto and "entende 1 de 1" in texto
    assert "digitalizado.pdf: é imagem" in texto and "solto.pdf: ponha o número" in texto
    assert mundo.rodar("importar", str(acervo), "--enviar", "--endereco", "s3://autos") == 0
    arquivos = {
        a["id"]: a
        for a in mundo.cliente.get(f"/v1/entidades/{CNJ}/arquivos", "ia").json()["arquivos"]
    }
    assert {"integral", "doc:peticao_inicial", "doc:contestacao_do_reu"} <= set(arquivos)
    assert len(arquivos) == 4  # com o endereço, o digitalizado entra sem texto
    assert not arquivos["doc:digitalizado"]["tem_texto"]
    nota = mundo.ficha(CNJ)["consolidado"]["listas"]["arquivos"]
    locais = {a["id"]: a.get("local") for a in nota}
    assert locais["integral"] == f"s3://autos/{CNJ}.pdf"
    assert locais["doc:contestacao_do_reu"].startswith(f"s3://autos/{CNJ}/Contesta")
    # E o texto já dá para ler e procurar.
    r = mundo.cliente.get("/v1/textos?q=improcedencia contesta", "ia").json()
    assert {a["arquivo"] for a in r["itens"][0]["achados"]} == {
        "integral",
        "doc:contestacao_do_reu",
    }


def test_importar_so_o_link(
    mundo: Any,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    acervo = mundo.pasta / "acervo"
    acervo.mkdir()
    (acervo / f"{CNJ}.pdf").write_bytes(pdf(INICIAL, CONTESTACAO))
    (acervo / f"{CNJ}_inicial.pdf").write_bytes(pdf(INICIAL))
    with pytest.raises(captura.Parar, match="--endereco"):
        captura.importar(None, acervo, so_link=True)  # type: ignore[arg-type]
    onde = ("--endereco", "https://arquivos.exemplo/autos", "--so-link")
    assert mundo.rodar("importar", str(acervo), "--enviar", *onde) == 0
    arquivos = mundo.cliente.get(f"/v1/entidades/{CNJ}/arquivos", "ia").json()["arquivos"]
    assert {a["peca"]: (a["link"], a["tem_texto"]) for a in arquivos} == {
        "copia_integral": (f"https://arquivos.exemplo/autos/{CNJ}.pdf", False),
        "peticao_inicial": (f"https://arquivos.exemplo/autos/{CNJ}_inicial.pdf", False),
    }
    assert "link abre: https://arquivos.exemplo/autos/" in capsys.readouterr().out


def test_o_script_baixa_o_pdf_e_o_programa_le(tmp_path: Path) -> None:
    (tmp_path / "x.pdf").write_bytes(pdf(CONTESTACAO))
    script = tmp_path / "s.py"
    script.write_text(
        "import json, sys\n"
        "for nome in ('x.pdf', 'nao-existe.pdf'):\n"
        "    print(json.dumps({'entidade': sys.argv[1], 'pdf': sys.argv[2] + '/' + nome,\n"
        "        'peca': 'documento', 'nome': 'Contestação', 'documento': '77'}))\n"
    )
    [item], erro = captura._rodar(
        [captura.sys.executable, str(script), CNJ, str(tmp_path)], {"nome": "x", "versao": 1}
    )
    assert erro is None and item["coletor"] == "x@1" and item["tipo"] == "arquivo"
    [arquivo] = item["conteudo"]["arquivos"]
    assert arquivo["documento"] == "77" and "improcedencia" in arquivo["texto"]


def test_muitos_pdfs_cabem_no_que_o_servico_aceita() -> None:
    lido = {"texto": "a" * 700_000, "paginas": 200, "sha256": "0" * 64}
    itens = [captura.anexo(CNJ, lido, peca="documento", nome=f"Doc {i}") for i in range(5)]
    juntos = captura._juntar_anexos(itens)
    assert [len(i["conteudo"]["arquivos"]) for i in juntos] == [2, 2, 1]
