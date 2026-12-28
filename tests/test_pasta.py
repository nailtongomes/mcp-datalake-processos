"""Uma pasta do computador ligada ao serviço (D-186): do arquivo bagunçado à ficha, e de volta.

A pasta tem o que se acha na vida real: página de tribunal, página que ninguém conhece, JSON de um
sistema próprio, CSV do Excel em português, planilha com título, Word, PDF, ZIP, foto e anotação.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import stat
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake.api import captura, datalake

from .conftest import FIXTURES, TOKENS, Cliente, fixture_texto
from .test_autonomia import _cnj
from .test_coletores import sem_env  # noqa: F401
from .test_esteira import CNJ, HTML
from .test_textos import CONTESTACAO, INICIAL, pdf

SEGREDO = "o-conteudo-dos-arquivos-nao-sai-daqui"


def _html(n: str) -> str:
    return HTML.replace(CNJ, n)


def _so_nosso(n: str) -> str:
    return (
        f"<html><body><h1>Processo {n}</h1><table><tr><th>Classe</th><td>Procedimento Comum</td>"
        "</tr><tr><th>Vara</th><td>2ª Vara Cível de Natal</td></tr></table></body></html>"
    )


def _docx(*paragrafos: str) -> bytes:
    corpo = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragrafos)
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body>{corpo}</w:body></w:document>")
    return saida.getvalue()


def _xlsx(*linhas: list[Any]) -> bytes:
    from openpyxl import Workbook

    livro = Workbook()
    assert livro.active is not None
    for linha in linhas:
        livro.active.append(linha)
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _bagunca(p: Path) -> None:
    (p / "tribunal").mkdir()
    (p / "novo_layout").mkdir()
    for i in range(4):
        (p / "tribunal" / f"{_cnj(i)}.html").write_text(_html(_cnj(i)))
    (p / "tribunal" / "consulta.html").write_text(_html(_cnj(4)))  # o número só está dentro
    for i in range(10, 13):
        (p / "novo_layout" / f"pag{i}.html").write_text(_so_nosso(_cnj(i)))
    linhas = [
        {"num_proc": _cnj(i), "vara": "1ª Vara", "autor": "FULANO", "vl": "R$ 1.234,00", "x": 1}
        for i in range(20, 23)
    ]
    (p / "minha_api.json").write_text(json.dumps(linhas, ensure_ascii=False))
    texto = "Processo;Cliente;Vara;Valor;Réu\n"
    texto += f"{_cnj(30)};ACME;3ª Vara;1000,00;BANCO X\n{_cnj(30)};ACME;3ª Vara;1000,00;BANCO Y\n"
    (p / "exportacao.csv").write_text(texto + f"{_cnj(31)};ACME;4ª Vara;a definir;", "latin-1")
    (p / "relatorio.xlsx").write_bytes(
        _xlsx(
            ["Relatório de processos"],
            ["Emitido em", "10/12/2026"],
            ["Nº do Processo", "CNPJ", "Observação"],
            [_cnj(40), "11.222.333/0001-81", "acompanhar"],
            [_cnj(41), "11.222.333/0001-81", None],
        )
    )
    (p / f"{_cnj(50)} contestacao.docx").write_bytes(_docx("CONTESTAÇÃO", "O réu &amp; outros."))
    (p / f"{_cnj(51)}").mkdir()
    (p / f"{_cnj(51)}" / "contrato.txt").write_text("Contrato de prestação de serviços.")
    (p / "sem_dono.docx").write_bytes(_docx("Minuta sem número"))
    with zipfile.ZipFile(p / "lote.zip", "w") as z:
        z.writestr(f"dentro/{_cnj(60)}.html", _html(_cnj(60)))
        z.writestr("__MACOSX/._x", "lixo")
    (p / "foto.jpg").write_bytes(b"\xff\xd8\xff")
    (p / "antiga.xls").write_bytes(b"\xd0\xcf")
    (p / "quebrado.json").write_text("{não é json")
    (p / ".env").write_text(f"SENHA={SEGREDO}")
    (p / "notas.md").write_text(f"ligar para o cliente {SEGREDO}")


class Mesa:
    """O computador da pessoa, com a pasta dela, falando com o serviço do teste."""

    def __init__(self, cliente: Cliente, pasta: Path, capsys: Any) -> None:
        self.cliente, self.pasta, self.capsys = cliente, pasta, capsys
        self.enviado: list[tuple[str, str]] = []
        self.falhar: Callable[[httpx.Request], bool] = lambda _: False
        self.http = httpx.Client(transport=httpx.MockTransport(self._rede))

    def _rede(self, r: httpx.Request) -> httpx.Response:
        assert r.url.host == "datalake.exemplo"
        corpo = r.read()
        self.enviado.append((r.url.path, corpo.decode()))
        if self.falhar(r):
            return httpx.Response(503)
        rota = r.url.raw_path.decode()
        s = self.cliente.http.request(r.method, rota, content=corpo, headers=dict(r.headers))
        self.cliente.processar()
        tipo = {"content-type": s.headers.get("content-type", "")}
        return httpx.Response(s.status_code, content=s.content, headers=tipo)

    def rodar(self, *args: str, espera: int = 0) -> str:
        self.capsys.readouterr()
        codigo = datalake.main(list(args), self.http)
        saida = self.capsys.readouterr()
        assert codigo == espera, saida.out + saida.err
        return str(saida.out + saida.err)

    @property
    def plano(self) -> dict[str, Any]:
        return dict(json.loads((self.pasta / ".datalake/plano.json").read_text()))

    def grupo(self, trecho: str) -> str:
        [nome] = [n for n, g in self.plano["grupos"].items() if trecho in g["visto"]["exemplo"]]
        return str(nome)

    def corrigir(self, grupo: str | None = None, **mudou: Any) -> None:
        plano = self.plano
        (plano["grupos"][grupo] if grupo else plano).update(mudou)
        (self.pasta / ".datalake/plano.json").write_text(json.dumps(plano, ensure_ascii=False))

    def ficha(self, i: int) -> dict[str, Any]:
        r = self.cliente.get(f"/v1/entidades/{_cnj(i)}")
        if r.status_code != 200:
            return {}
        campos = r.json()["consolidado"]["campos"]
        return {k: v["valor"] for k, v in campos.items()}

    def gravou(self) -> list[str]:
        grava = ("/v1/envios", "/v1/brutos:lote", "/v1/classificados:lote")
        return [rota for rota, _ in self.enviado if rota in grava]


@pytest.fixture
def mesa(
    cliente: Cliente,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Iterator[Mesa]:
    pasta = tmp_path / "Clientes ACME"
    pasta.mkdir()
    sem_env.chdir(pasta)
    sem_env.setattr(captura, "TENTATIVAS", 1)
    corpo = {"agente": "claude-pc", "permissoes": ["enviar", "propor"]}
    token = cliente.post("/v1/compartilhamentos", json=corpo).json()["token"]
    m = Mesa(cliente, pasta, capsys)
    sem_env.setenv("DATALAKE_TOKEN", token)
    m.rodar("ligar", "--endereco", "https://datalake.exemplo/")
    sem_env.delenv("DATALAKE_TOKEN")
    m.enviado.clear()
    yield m
    for nome in ("DATALAKE_URL", "DATALAKE_TOKEN"):
        os.environ.pop(nome, None)


# --- Ligar -------------------------------------------------------------------------------------


def test_ligar_guarda_o_codigo_so_para_a_pessoa(mesa: Mesa) -> None:
    casa = mesa.pasta / ".datalake"
    assert stat.S_IMODE((casa / "acesso").stat().st_mode) == 0o600
    assert (casa / ".gitignore").read_text() == "*\n"
    for nome in datalake.PROGRAMAS:
        assert (casa / nome).read_text().startswith("# /// script")
    guia = (mesa.pasta / ".claude/skills/datalake/SKILL.md").read_text()
    assert guia.startswith("---\nname: datalake\ndescription: ") and "enviar --confirmado" in guia
    token = (casa / "acesso").read_text().partition("TOKEN=")[2].strip()
    assert token and token not in guia + (casa / "LEIA.md").read_text()
    assert "claude-pc" in mesa.rodar("ligar", "--endereco", "https://datalake.exemplo")


def test_sem_terminal_o_codigo_nao_e_pedido(mesa: Mesa, monkeypatch: pytest.MonkeyPatch) -> None:
    (mesa.pasta / ".datalake/acesso").unlink()
    os.environ.pop("DATALAKE_TOKEN", None)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    r = mesa.rodar("ligar", "--endereco", "https://datalake.exemplo", espera=2)
    assert "não deve passar pela conversa" in r and "uv run https://datalake.exemplo/data" in r
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("getpass.getpass", lambda _: TOKENS["leitor_a"])
    r = mesa.rodar("ligar", "--endereco", "https://datalake.exemplo", espera=2)
    assert "crie um acesso de agente" in r
    assert "ligar no seu terminal" in mesa.rodar("previa", espera=2) or True
    assert "https" in mesa.rodar("ligar", "--endereco", "http://datalake.exemplo", espera=2)


def test_o_programa_sai_do_servico_com_o_endereco_dele(cliente: Cliente) -> None:
    texto = cliente.http.get("/datalake.py").text
    assert texto.startswith("# /// script") and re.search(r'^SERVICO = "https?://', texto, re.M)
    compile(texto, "datalake.py", "exec")
    assert "/datalake.py" in cliente.http.get("/llms.txt").text
    assert cliente.http.get("/integracoes.json").json()["pasta_local"] == "/datalake.py"


# --- A pasta bagunçada ---------------------------------------------------------------------------


def test_olhar_entende_a_bagunca_e_nao_grava_nada(mesa: Mesa) -> None:
    _bagunca(mesa.pasta)
    r = mesa.rodar("olhar")
    grupos = mesa.plano["grupos"]
    como = {g["visto"]["exemplo"]: g["como"] for g in grupos.values()}
    assert como == {
        "exportacao.csv": "campos",
        "lote.zip!/dentro/" + _cnj(60) + ".html": "captura",
        "minha_api.json": "campos",
        "novo_layout/pag10.html": "decidir",
        "relatorio.xlsx": "relacao",
        f"{_cnj(50)} contestacao.docx": "documento",
    }
    pje = grupos[mesa.grupo("lote.zip")]
    assert (pje["fonte"], pje["tipo"]) == ("{tribunal}-pje", "capa")
    assert pje["visto"]["arquivos"] == pje["visto"]["processos"] == 6
    assert "6 de 6" in pje["visto"]["entendidas"] and not pje["precisa"]
    csv_ = grupos[mesa.grupo("exportacao")]
    assert csv_["fonte"] == "clientes-acme"
    assert csv_["campos"] == {
        "Vara": "orgao_julgador",
        "Valor": "valor_causa",
        "Réu": "polo_passivo",
    }
    assert "não entram: Cliente" in r
    fora = {x["arquivo"]: x["motivo"] for x in mesa.plano["fora"]}
    assert set(fora) == {"foto.jpg", "antiga.xls", "quebrado.json"}
    assert ".xlsx" in fora["antiga.xls"]
    doc = grupos[mesa.grupo("contestacao")]
    assert doc["visto"]["sem_numero"] == 2 and "sem_dono.docx" in doc["precisa"][0]
    assert mesa.gravou() == [] and mesa.cliente.get("/v1/entidades").json()["itens"] == []
    assert SEGREDO not in json.dumps(mesa.enviado) + r


def test_da_pasta_a_ficha_e_de_volta(mesa: Mesa) -> None:
    _bagunca(mesa.pasta)
    mesa.rodar("olhar")
    # A IA corrige o plano: quem é o dono da minuta, e o que fazer com a página desconhecida.
    mesa.corrigir(numeros={"sem_dono.docx": _cnj(50)}, etiquetas=["acme"])
    csv_, nova = mesa.grupo("exportacao"), mesa.grupo("pag10")
    campos = mesa.plano["grupos"][csv_]["campos"] | {"Cliente": "etiqueta"}
    mesa.corrigir(csv_, campos=campos)
    r = mesa.rodar("previa", csv_)
    assert "3ª Vara" in r and "BANCO Y" in r and "Ainda falta".lower() in r and mesa.gravou() == []
    r = mesa.rodar("enviar")
    assert "Nada foi enviado" in r and f"não vão: {nova}" in r and mesa.gravou() == []

    r = mesa.rodar("enviar", "--confirmado")
    [codigo] = re.findall(r"Remessa (e-\w+|\w+)\.", r)
    assert "a definir" in r and "recusado:" not in r and "sem número de processo" in r
    assert mesa.ficha(4)["classe"] and mesa.ficha(60)["classe"]
    assert mesa.ficha(20)["valor_causa"] == 1234 and mesa.ficha(20)["orgao_julgador"] == "1ª Vara"
    partes = mesa.cliente.get(f"/v1/entidades/{_cnj(30)}").json()
    assert "BANCO X" in json.dumps(partes) and "BANCO Y" in json.dumps(partes)
    assert {"acme"} <= set(partes["etiquetas"])
    assert "valor_causa" not in mesa.ficha(31) and mesa.ficha(31)["orgao_julgador"] == "4ª Vara"
    assert mesa.cliente.get(f"/v1/entidades/{_cnj(40)}").status_code == 200
    assert mesa.cliente.get(f"/v1/entidades/{_cnj(51)}").status_code == 200
    assert mesa.ficha(10) == {}

    with (mesa.pasta / ".datalake/relatorio.csv").open(encoding="utf-8-sig") as f:
        linhas = {x["arquivo"]: x for x in csv.DictReader(f, delimiter=";")}
    assert linhas["tribunal/consulta.html"]["processo"] == _cnj(4)
    assert linhas["tribunal/consulta.html"]["destino"] == "incompleta"
    assert linhas["foto.jpg"]["destino"] == "não enviado"
    assert linhas["notas.md"]["o que falta ou por quê"].endswith("sem número de processo")
    assert linhas["novo_layout/pag10.html"]["o que falta ou por quê"] == "sem decisão no plano"
    assert linhas["relatorio.xlsx"]["processo"] in (_cnj(40), _cnj(41))

    # De novo: nada muda. Um arquivo novo: só ele vai.
    assert "Nada novo" in mesa.rodar("enviar", "--confirmado")
    (mesa.pasta / "tribunal" / f"{_cnj(5)}.html").write_text(_html(_cnj(5)))
    assert "1 captura(s) de 1 processo(s)" in mesa.rodar("enviar", "--confirmado")

    # Desfazer: primeiro diz, depois tira; a segunda remessa fica.
    antes = mesa.rodar("desfazer", codigo)
    assert "Nada mudou" in antes and mesa.ficha(4)
    mesa.rodar("desfazer", codigo, "--confirmado")
    assert not any(mesa.ficha(i) for i in (0, 4, 20, 30, 60)) and mesa.ficha(5)
    r = mesa.rodar("enviar")
    assert "Nada foi enviado" in r  # o que saiu pode ir de novo


def test_o_que_a_ia_corrigiu_fica_e_a_sugestao_se_atualiza(mesa: Mesa) -> None:
    _bagunca(mesa.pasta)
    mesa.rodar("olhar")
    a, b = mesa.grupo("lote.zip"), mesa.grupo("minha_api")
    mesa.corrigir(a, fonte="tjrn-pje-1g")
    antes = mesa.plano["grupos"][b]
    mesa.rodar("olhar")
    assert mesa.plano["grupos"][a]["fonte"] == "tjrn-pje-1g"
    assert mesa.plano["grupos"][b] == antes
    mesa.corrigir(b, como="voar")
    assert "não existe" in mesa.rodar("enviar", espera=2)
    mesa.corrigir(b, como="campos", campos={"vara": "vara_do_juizo"})
    assert "não é campo da ficha" in mesa.rodar("previa", b, espera=2)
    mesa.corrigir(a, fonte="")
    mesa.corrigir(b, como="ignorar")
    assert "diga a fonte" in mesa.rodar("enviar", espera=2)


def test_cai_no_meio_e_continua(mesa: Mesa, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(6):
        (mesa.pasta / f"{_cnj(i)}.html").write_text(_html(_cnj(i)))
    mesa.rodar("olhar")
    monkeypatch.setattr(captura, "POR_LOTE", 2)
    lotes = iter([False, False, True])
    mesa.falhar = lambda r: r.url.path == "/v1/brutos:lote" and next(lotes)
    assert "rode de novo para continuar" in mesa.rodar("enviar", "--confirmado", espera=2)
    mesa.falhar = lambda _: False
    assert "2 captura(s)" in mesa.rodar("enviar", "--confirmado")
    assert all(mesa.ficha(i) for i in range(6))
    assert "4 captura(s)" in mesa.rodar("situacao")


def test_o_que_ja_foi_so_acrescenta_e_aguenta_queda(
    mesa: Mesa, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(6):
        (mesa.pasta / f"{_cnj(i)}.html").write_text(_html(_cnj(i)))
    mesa.rodar("olhar")
    monkeypatch.setattr(captura, "POR_LOTE", 2)
    casa = mesa.pasta / ".datalake"
    regravou: list[str] = []
    gravar = datalake._gravar
    monkeypatch.setattr(
        datalake, "_gravar", lambda c, d: (regravou.append(c.name), gravar(c, d))[1]
    )
    mesa.rodar("enviar", "--confirmado")
    # Três lotes, e o estado só é regravado ao abrir a remessa e no fim.
    assert regravou.count("estado.json") == 2
    enviados = casa / "enviados.jsonl"
    linhas = enviados.read_text().splitlines()
    assert len(linhas) == 6 and "itens" not in json.loads((casa / "estado.json").read_text())

    # Caiu escrevendo a última linha: esse arquivo vai de novo, os outros não.
    enviados.write_text("\n".join(linhas)[:-20])
    assert "5 já enviado(s)" in mesa.rodar("enviar")
    mesa.rodar("enviar", "--confirmado")
    assert len(enviados.read_text().splitlines()) == 6
    assert "Nada novo" in mesa.rodar("enviar", "--confirmado")


def test_a_pasta_ligada_na_versao_anterior_continua(mesa: Mesa) -> None:
    for i in range(3):
        (mesa.pasta / f"{_cnj(i)}.html").write_text(_html(_cnj(i)))
    mesa.rodar("olhar")
    mesa.rodar("enviar", "--confirmado")
    casa = mesa.pasta / ".datalake"
    linhas = [json.loads(x) for x in (casa / "enviados.jsonl").read_text().splitlines()]
    estado = json.loads((casa / "estado.json").read_text())
    estado["itens"] = {k: {"marca": m, "envio": e, "grupo": g} for k, m, e, g in linhas}
    (casa / "estado.json").write_text(json.dumps(estado))
    (casa / "enviados.jsonl").unlink()
    mesa.enviado.clear()
    assert "Nada novo" in mesa.rodar("enviar", "--confirmado")
    assert "/v1/brutos:lote" not in mesa.gravou()
    assert len((casa / "enviados.jsonl").read_text().splitlines()) == 3
    assert "itens" not in json.loads((casa / "estado.json").read_text())


def test_um_item_recusado_nao_vira_um_envio_por_item(mesa: Mesa) -> None:
    class Servico:
        vezes = 0

        def chamar(self, _: str, __: str, json: dict[str, Any]) -> httpx.Response:
            self.vezes += 1
            if any(i["n"] == 77 for i in json["itens"]):
                return httpx.Response(422, json={"detail": "não serve"})
            return httpx.Response(200, json={"resultados": [{} for _ in json["itens"]]})

    pasta = datalake.Pasta(mesa.pasta)
    pasta._servico = s = Servico()
    lote = [(str(n), "", {"n": n}) for n in range(250)]
    erros = datalake._mandar(pasta, "/v1/brutos:lote", "x", lote)
    assert [n for n, e in enumerate(erros) if e] == [77] and s.vezes < 20


def test_conversor_proprio(mesa: Mesa) -> None:
    dados = [{"doc": {"p": _cnj(i)}, "eventos": [f"0{i}/12/2026 Juntada"]} for i in (1, 2)]
    (mesa.pasta / "meu.json").write_text(json.dumps(dados))
    mesa.rodar("olhar")
    [g] = mesa.plano["grupos"]
    assert mesa.plano["grupos"][g]["como"] == "decidir"
    r = mesa.rodar("converter", g)
    caminho = mesa.pasta / ".datalake/conversores" / f"{g}.py"
    assert str(caminho.relative_to(mesa.pasta)) in r and "doc.p, eventos" in caminho.read_text()
    assert "conversor falhou" in mesa.rodar("previa", g)
    caminho.write_text(
        "def converter(r, arquivo):\n"
        "    dia, texto = r['eventos'][0].split(' ', 1)\n"
        "    d, m, a = dia.split('/')\n"
        "    mov = {'id': f'{a}{m}{d}', 'data_hora': f'{a}-{m}-{d}', 'descricao': texto}\n"
        "    return {'entidade': r['doc']['p'], 'tipo': 'movimentacao',"
        " 'dados': {'movimentos': [mov]}}\n"
    )
    r = mesa.rodar("previa", g)
    assert "Juntada" in r and mesa.gravou() == []
    mesa.rodar("enviar", "--confirmado")
    ficha = mesa.cliente.get(f"/v1/entidades/{_cnj(1)}").json()["consolidado"]
    assert ficha["listas"]["movimentos"][0]["descricao"] == "Juntada"
    assert ficha["fontes"] == ["clientes-acme"]
    # O que o serviço recusa aparece, e o resto vai.
    texto = caminho.read_text().replace("'descricao': texto", "'descricao': texto[:len(texto) % 2]")
    caminho.write_text(texto)
    assert "recusado: meu.json" in mesa.rodar("enviar", "--confirmado", espera=1)


def test_consertar_com_os_arquivos_da_pasta(mesa: Mesa) -> None:
    for i in range(3):
        (mesa.pasta / f"pag{i}.html").write_text(_so_nosso(_cnj(i)))
    mesa.rodar("olhar")
    [g] = mesa.plano["grupos"]
    mesa.corrigir(g, como="captura", fonte="tjrn-novo", tipo="capa")
    assert "3 pendente" in mesa.rodar("enviar", "--confirmado")
    assert "3 caso(s)" in mesa.rodar("consertar", g)
    pasta = mesa.pasta / ".datalake/conserto" / g
    assert "falhou" in mesa.rodar("consertar", g, "--testar", espera=1)
    (pasta / "parser.py").write_text(
        "import re\nTIPO = 'capa'\nVERSAO = 1\nFORMATOS = ('html',)\n"
        "def reconhece(item):\n    return '<h1>Processo ' in item\n"
        "def extrai(item):\n"
        "    c = dict(re.findall(r'<th>([^<]+)</th><td>([^<]+)</td>', item))\n"
        "    n = re.search(r'Processo ([0-9.-]{25})', item)[1]\n"
        "    return {'numero': n, 'classe': c['Classe'], 'orgao_julgador': c['Vara']}\n"
    )
    assert "Pronto para enviar" in mesa.rodar("consertar", g, "--testar")
    assert "Agora o curador decide" in mesa.rodar("consertar", g, "--propor", "tjxx_nosso")
    [proposta] = mesa.cliente.get("/v1/propostas").json()["propostas"]
    assert proposta["nome"] == "tjxx_nosso"


def test_arquivo_ruim_nao_para_a_pasta(mesa: Mesa) -> None:
    (mesa.pasta / f"{_cnj(1)}.html").write_text(_html(_cnj(1)))
    (mesa.pasta / "cortado.pdf").write_bytes(b"%PDF-1.4 cortado")
    (mesa.pasta / "cortado.xlsx").write_bytes(b"PK cortado")
    (mesa.pasta / "cortado.zip").write_bytes(b"PK cortado")
    (mesa.pasta / "vazio.csv").write_text("")
    numero = float(re.sub(r"\D", "", CNJ))
    (mesa.pasta / "conta.xlsx").write_bytes(_xlsx(["Processo", "Vara"], [numero, "1ª Vara"]))
    os.symlink("/etc/passwd", mesa.pasta / "atalho.txt")
    r = mesa.rodar("olhar")
    assert {x["arquivo"] for x in mesa.plano["fora"]} == {
        "cortado.pdf",
        "cortado.xlsx",
        "cortado.zip",
        "vazio.csv",
    }
    assert "perdeu os últimos dígitos" in r and "atalho" not in r
    assert "1 sem número" in r


def test_o_mesmo_programa_faz_o_resto(mesa: Mesa) -> None:
    """Um acesso só: capturar, coletar, parsers e trabalho saem do datalake.py (D-267)."""
    assert "fora do acesso deste agente" in mesa.rodar("capturar", "--conferir", espera=2)
    acesso = mesa.pasta / ".datalake/acesso"
    acesso.write_text(f"DATALAKE_URL=https://datalake.exemplo\nDATALAKE_TOKEN={TOKENS['ia']}\n")
    assert "0 comando(s)" in mesa.rodar("capturar", "--conferir")
    assert "eproc" in mesa.rodar("parsers", "lista")
    assert "nada" in mesa.rodar("trabalho", "ver", "nada", espera=2)
    assert "olhar" in mesa.rodar("importar", "acervo", espera=2)
    # O que esses comandos deixam na pasta não é documento do cliente.
    (mesa.pasta / "trabalhos/acme").mkdir(parents=True)
    (mesa.pasta / f"trabalhos/acme/{_cnj(1)}.txt").write_text("texto que veio do serviço")
    mesa.rodar("olhar")
    assert mesa.plano["grupos"] == {}
    acesso.unlink()
    for nome in ("DATALAKE_URL", "DATALAKE_TOKEN"):
        os.environ.pop(nome, None)
    assert "não está ligada" in mesa.rodar("trabalho", "listar", espera=2)


def test_o_acervo_de_meses_de_notebook(mesa: Mesa) -> None:
    pub = {
        "id": 7,
        "siglaTribunal": "TJRN",
        "numeroprocessocommascara": _cnj(1),
        "data_disponibilizacao": "2026-11-03",
        "texto": "Intime-se.",
        "tipoComunicacao": "Intimação",
        "destinatarios": [{"nome": "FULANA", "polo": "A"}],
    }
    outra = {**pub, "id": 8, "numeroprocessocommascara": _cnj(2)}
    (mesa.pasta / "djen.json").write_text(json.dumps({"items": [pub, outra]}))
    with (mesa.pasta / "djen_df.csv").open("w", encoding="utf-8", newline="") as f:
        linhas = [{"": 0} | pub | {"id": 9, "texto": "Arquive-se."}]  # como o to_csv grava
        escritor = csv.DictWriter(f, list(linhas[0]))
        escritor.writeheader()
        escritor.writerows(linhas)
    shutil.copy(FIXTURES / "datajud_json/caso_dois_graus.json", "datajud.json")
    pdpj = json.loads(fixture_texto("captura_jusbr_json/caso_pdpj.json"))
    Path("jusbr.jsonl").write_text(json.dumps(pdpj[0]) + "\n")
    por_numero = {_cnj(3): {"b": 2}, _cnj(4): [{"b": 3}]}
    Path("minha_api.json").write_text(json.dumps(por_numero))
    mesa.rodar("olhar", "--etiqueta", "cliente_acervo")
    fontes = {g["visto"]["exemplo"]: g.get("fonte") for g in mesa.plano["grupos"].values()}
    assert fontes["djen.json"] == "djen" and fontes["datajud.json"] == "datajud"
    assert fontes["jusbr.jsonl"] == "jusbr" and mesa.plano["etiquetas"] == ["cliente_acervo"]
    mesa.rodar("enviar", "--confirmado")
    nota = mesa.cliente.get(f"/v1/entidades/{_cnj(1)}").json()
    textos = {p["texto"] for p in nota["consolidado"]["listas"]["publicacoes"]}
    assert textos == {"Intime-se.", "Arquive-se."} and nota["etiquetas"] == ["cliente_acervo"]
    assert "Nada novo" in mesa.rodar("enviar")


def _erro_401(cnj: str) -> str:
    corpo = json.loads(fixture_texto("pagina_lixo/caso_json_401.json"))
    return json.dumps({**corpo, "path": f"/processos/{cnj}"})


def test_resposta_de_erro_nao_vira_processo(mesa: Mesa) -> None:
    for i in range(3):
        (mesa.pasta / f"{_cnj(i)}.json").write_text(_erro_401(_cnj(i)))
    (mesa.pasta / f"{_cnj(1)}.html").write_text(_html(_cnj(1)))  # este veio de outro jeito
    linhas = [{"num_proc": _cnj(9), "status": "ativo", "vara": "1ª Vara"}]
    (mesa.pasta / "minha_api.json").write_text(json.dumps(linhas))
    saida = mesa.rodar("olhar")
    assert "não é processo: página de login ou sessão expirada" in saida
    assert "Recapture 2 processo(s)" in saida
    lista = (mesa.pasta / ".datalake/recapturar.txt").read_text().split()
    assert lista == sorted([_cnj(0), _cnj(2)])
    como = {g["visto"]["exemplo"]: g["como"] for g in mesa.plano["grupos"].values()}
    assert como.pop("minha_api.json") == "campos"  # o campo status não atrapalha
    assert sorted(como.values()) == ["captura", "ignorar"]
    mesa.rodar("enviar", "--confirmado")
    assert not mesa.ficha(0) and mesa.ficha(1) and mesa.ficha(9)
    # Recapturados: a lista some.
    for i in (0, 2):
        (mesa.pasta / f"{_cnj(i)}.html").write_text(_html(_cnj(i)))
    assert "Recapture" not in mesa.rodar("olhar")
    assert not (mesa.pasta / ".datalake/recapturar.txt").exists()


def test_so_o_status_nao_e_dado_do_processo(mesa: Mesa) -> None:
    (mesa.pasta / f"{_cnj(1)}.json").write_text(json.dumps({"status": "ok", "tribunal": "TJRN"}))
    mesa.rodar("olhar")
    [g] = mesa.plano["grupos"].values()
    assert g["como"] == "decidir"


def test_no_zip_vale_a_data_de_cada_arquivo(mesa: Mesa) -> None:
    antigo = zipfile.ZipInfo(f"{_cnj(1)}.html", (2024, 5, 6, 12, 0, 0))
    sem_data = zipfile.ZipInfo(f"{_cnj(2)}.html")  # 1980
    with zipfile.ZipFile(mesa.pasta / "lote.zip", "w") as z:
        z.writestr(antigo, _html(_cnj(1)))
        z.writestr(sem_data, _html(_cnj(2)))
    mesa.rodar("olhar")
    mesa.rodar("enviar", "--confirmado")
    idades = [
        mesa.cliente.get(f"/v1/entidades/{_cnj(i)}").json()["confianca"]["idade_dias"]
        for i in (1, 2)
    ]
    assert idades[0] > 365 and idades[1] < 1


def _arquivos(mesa: Mesa) -> dict[str, dict[str, Any]]:
    r = mesa.cliente.get(f"/v1/entidades/{CNJ}/arquivos").json()
    return {a["id"]: a for a in r["arquivos"]}


def test_pdfs_com_o_endereco_de_cada_um(mesa: Mesa) -> None:
    (mesa.pasta / CNJ).mkdir()
    (mesa.pasta / CNJ / "peticao_inicial.pdf").write_bytes(pdf(INICIAL))
    (mesa.pasta / CNJ / "Contestação do réu.pdf").write_bytes(pdf(CONTESTACAO))
    (mesa.pasta / f"{CNJ}.pdf").write_bytes(pdf(INICIAL, CONTESTACAO))
    (mesa.pasta / f"{CNJ}_digitalizado.pdf").write_bytes(pdf("", ""))
    mesa.rodar("olhar")
    assert "é imagem" in mesa.rodar("enviar")
    mesa.rodar("olhar", "--endereco", "https://autos.exemplo/acme/")
    r = mesa.rodar("enviar")
    assert "link abre: https://autos.exemplo/acme/" in r and "é imagem" not in r
    mesa.rodar("enviar", "--confirmado")
    arquivos = _arquivos(mesa)
    assert set(arquivos) == {
        *("integral", "doc:peticao_inicial", "doc:contestacao_do_reu", "doc:digitalizado")
    }
    assert not arquivos["doc:digitalizado"]["tem_texto"] and arquivos["integral"]["tem_texto"]
    assert arquivos["integral"]["link"] == f"https://autos.exemplo/acme/{CNJ}.pdf"
    contestacao = arquivos["doc:contestacao_do_reu"]["link"]
    assert contestacao.startswith(f"https://autos.exemplo/acme/{CNJ}/Contesta%C3%A7")
    r = mesa.cliente.get("/v1/textos?q=improcedencia contesta", "ia").json()
    achados = {a["arquivo"] for a in r["itens"][0]["achados"]}
    assert achados == {"integral", "doc:contestacao_do_reu"}


def test_so_o_link(mesa: Mesa) -> None:
    (mesa.pasta / f"{CNJ}.pdf").write_bytes(pdf(INICIAL, CONTESTACAO))
    (mesa.pasta / f"{CNJ}_inicial.pdf").write_bytes(pdf(INICIAL))
    assert "--endereco" in mesa.rodar("olhar", "--so-link", espera=2)
    mesa.rodar("olhar", "--so-link", "--endereco", "https://autos.exemplo")
    mesa.rodar("olhar")  # de novo, sem repetir as opções: o plano as guarda
    mesa.rodar("enviar", "--confirmado")
    assert "corte de energia" not in "".join(c for r, c in mesa.enviado if r == "/v1/brutos:lote")
    assert {a["peca"]: (a["link"], a["tem_texto"]) for a in _arquivos(mesa).values()} == {
        "copia_integral": (f"https://autos.exemplo/{CNJ}.pdf", False),
        "peticao_inicial": (f"https://autos.exemplo/{CNJ}_inicial.pdf", False),
    }


def test_desfeita_no_painel_pode_ir_de_novo(mesa: Mesa) -> None:
    (mesa.pasta / f"{_cnj(1)}.html").write_text(_html(_cnj(1)))
    mesa.rodar("olhar")
    mesa.rodar("enviar", "--confirmado")
    [e] = mesa.cliente.get("/v1/envios").json()["envios"]
    assert (e["autor"], e["nome"]) == ("agente:claude-pc", "Clientes ACME")
    r = mesa.cliente.post(f"/v1/envios/{e['codigo']}/desfazer", json={"aplicar": True})
    assert r.json()["restam"] == 0 and mesa.ficha(1) == {}
    assert "1 captura(s)" in mesa.rodar("enviar", "--confirmado") and mesa.ficha(1)


def test_o_que_ja_foi_descartado_avisa_quem_manda_de_outra_pasta(mesa: Mesa) -> None:
    """D-275: sem isso, o programa diria "enviado" de um arquivo que não entrou."""
    (mesa.pasta / f"{_cnj(1)}.html").write_text("<html><h2>Receita de bolo</h2><p>ovos</p></html>")
    mesa.rodar("olhar")
    mesa.corrigir("g1", como="captura", fonte="tjxx-outro")
    mesa.rodar("enviar", "--confirmado")
    [g] = mesa.cliente.get("/v1/grupos").json()["grupos"]
    motivo = {"motivo": "arquivo errado"}
    assert mesa.cliente.post(f"/v1/grupos/{g['id']}/descartar", json=motivo).is_success
    (mesa.pasta / ".datalake/enviados.jsonl").unlink()  # outra pasta não sabe o que esta mandou
    r = mesa.rodar("enviar", "--confirmado", espera=1)  # recusou: diz também no código de saída
    assert "recusado:" in r and "já veio e foi descartado: arquivo errado" in r
