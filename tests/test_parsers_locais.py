"""Os parsers na máquina de quem usa (D-262) e a volta por proposta (D-263)."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake import executor
from datalake.api import parsers
from datalake.biblioteca import carregar, fixtures
from datalake.formatos import detectar

from .conftest import PACOTE, TOKENS, Cliente
from .test_mcp import _ferramenta

EXEMPLOS = Path(__file__).parent.parent / "examples" / "parsers"
EPROC = "eproc_captura_html"
RASTRO: list[tuple[str, str, bytes]] = []


@pytest.fixture
def aqui(cliente: Cliente, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Uma pasta fora do repositório, com os exemplos e o acesso de quem programa."""
    pasta = tmp_path / "maquina"
    shutil.copytree(EXEMPLOS, pasta)
    monkeypatch.chdir(pasta)
    monkeypatch.setenv("DATALAKE_URL", "http://localhost")
    monkeypatch.setenv("DATALAKE_TOKEN", TOKENS["ia"])
    RASTRO.clear()
    original = cliente.http.request

    def request(metodo: str, url: Any, **kw: Any) -> httpx.Response:
        r = original(metodo, url, **kw)
        RASTRO.append((metodo, str(url).removeprefix("http://localhost"), r.request.content))
        return r

    monkeypatch.setattr(cliente.http, "request", request)
    return pasta


def _melhorar(p: parsers.Parsers, extra: str = "") -> Path:
    meu = p.copiar(EPROC, "meu_eproc.py")
    codigo = re.sub(r"(?m)^VERSAO = (\d+)", lambda m: f"VERSAO = {int(m[1]) + 1}", meu.read_text())
    meu.write_text(
        codigo
        + "\n_sem_comarca = extrai\n\n\ndef extrai(item):\n    r = _sem_comarca(item)\n"
        + "    no = LexborHTMLParser(item).css_first('#txtComarca')\n"
        + "    if no is not None:\n"
        + "        r['fragmentos'][0]['dados']['comarca'] = no.text(strip=True)\n"
        + extra
        + "    return r\n",
        encoding="utf-8",
    )
    return meu


def test_le_igual_ao_servico(cliente: Cliente, aqui: Path) -> None:
    """Cada caso aprovado da biblioteca: mesma escolha e mesma saída, com e sem o tipo."""
    p, bib = parsers.Parsers(http=cliente.http), carregar([PACOTE])
    vistos = set()
    for f in fixtures(bib):
        texto = f.caminho.read_text(encoding="utf-8")
        assert parsers._formato(texto) == detectar(texto), f.caminho
        tipo = bib.scripts[f.script].tipo
        candidatos = [vars(c) for c in bib.candidatos(tipo, detectar(texto), None)]
        la = executor.classificar(texto, candidatos)
        r = p.ler(f.caminho, tipo)
        if la["status"] == "ok":
            assert (r["parser"], r["dados"], r["erro"]) == (
                la["script"],
                json.loads(json.dumps(la["dados"])),
                None,
            ), f.caminho
        else:
            assert r["erro"] and r["dados"] is None, (f.caminho, la, r)
        # Sem o tipo, vale o parser do caso ou um de captura, que traz o mesmo e mais.
        sozinho = p.ler(f.caminho)
        assert sozinho["parser"] == f.script or sozinho["tipo"] == "captura", (f.caminho, sozinho)
        assert sozinho["erro"] is None
        vistos.add(f.script)
    assert vistos == bib.scripts.keys()


def test_baixa_so_o_que_mudou_e_segue_sem_rede(
    cliente: Cliente, aqui: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    p = parsers.Parsers(http=cliente.http)
    codigos = [u for _, u, _ in RASTRO if "/operacao/scripts/" in u]
    assert len(codigos) == len(p.lista()) and (aqui / ".parsers/.gitignore").read_text() == "*\n"
    RASTRO.clear()
    assert parsers.Parsers(http=cliente.http).lista() == p.lista()
    assert [u for _, u, _ in RASTRO] == ["/v1/operacao/parsers"]

    monkeypatch.setattr(parsers.time, "sleep", lambda _: None)

    def caiu(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rede")

    fora = httpx.Client(transport=httpx.MockTransport(caiu))
    capsys.readouterr()
    sem = parsers.Parsers(http=fora)
    assert "Vale a cópia de" in capsys.readouterr().out
    assert sem.ler("capturas/pje_exemplo.html") == p.ler("capturas/pje_exemplo.html")
    (aqui / ".parsers/biblioteca.json").write_text("{pela met")  # cópia estragada: baixa tudo
    assert parsers.Parsers(http=cliente.http).lista() == p.lista()
    with pytest.raises(parsers.Parar, match="ConnectError"):
        parsers.Parsers("outra", http=fora)


def test_ler_arquivo_texto_json_e_pasta(cliente: Cliente, aqui: Path, capsys: Any) -> None:
    p = parsers.Parsers(http=cliente.http)
    pje, djen = Path("capturas/pje_exemplo.html"), Path("capturas/djen_exemplo.json")
    assert p.ler(str(pje)) == p.ler(pje) == p.ler(pje.read_text(encoding="utf-8"))
    assert p.ler(pje.read_bytes()) == p.ler(pje)
    assert p.ler("x" * 5_000)["tipo"] == "peticao-inicial"  # texto solto, sem arquivo
    assert p.ler(json.loads(djen.read_text()))["parser"] == "djen_captura_json"
    assert p.ler(djen, "publicacao")["parser"] == "djen_publicacao_json"
    assert p.ler("<p>nada</p>")["erro"] == "nenhum parser reconhece"
    with pytest.raises(parsers.Parar, match="não achei"):
        p.ler("nao_existe.html")
    # Página antiga em Latin-1, um PDF que não é daqui e um arquivo escondido.
    antiga = pje.read_text(encoding="utf-8").replace("Certidão", "Petição")
    Path("capturas/antiga.html").write_bytes(antiga.encode("cp1252"))
    Path("capturas/autos.pdf").write_bytes(b"%PDF")
    Path("capturas/.oculto.html").write_text("x")
    capsys.readouterr()
    linhas = {x["arquivo"]: x for x in p.ler_pasta("capturas")}
    assert "1 arquivo(s) de fora" in capsys.readouterr().out
    assert len(linhas) == 5 and not any(x["erro"] for x in linhas.values())
    vara = linhas["eproc_vara_exemplo.html"]
    assert (vara["parser"], vara["numero"]) == (EPROC, "5000123-24.2025.8.24.0023")
    assert (vara["partes"], vara["movimentos"]) == (2, 2)
    assert "Petição" in json.dumps(linhas["antiga.html"]["dados"], ensure_ascii=False)


def test_da_comparacao_a_versao_nova(cliente: Cliente, aqui: Path, capsys: Any) -> None:
    p = parsers.Parsers(http=cliente.http)
    versao = next(x["versao"] for x in p.lista() if x["nome"] == EPROC)
    meu = _melhorar(p)
    with pytest.raises(parsers.Parar, match="compare antes"):
        p.propor(EPROC, meu, "lê a comarca")
    r = p.comparar(EPROC, meu, "capturas")
    assert r["pronto"] and {x["situacao"] for x in r["casos"]} == {"mudou", "ignorado"}
    RASTRO.clear()
    feito = p.propor(EPROC, meu, "lê a comarca no layout novo")
    assert feito["aprovavel"], feito["bloqueios"]
    [(metodo, rota, corpo)] = RASTRO
    assert (metodo, rota) == ("POST", "/v1/propostas")
    for segredo in ("FULANA", "5000123", "Vila Exemplo", "eproc_vara_exemplo"):
        assert segredo.encode() not in corpo
    a = cliente.get(f"/v1/propostas/{feito['id']}").json()["avaliacao"]
    assert a["motivo"] == "lê a comarca no layout novo"
    assert a["comparacao"]["ganhou"] == {"fragmentos[].dados.comarca": 2}
    assert a["comparacao"]["arquivos"] == 4 and a["comparacao"]["perdeu"] == {}
    ok = cliente.post(f"/v1/propostas/{feito['id']}/aprovar", json={"motivo": "ok"})
    assert ok.status_code == 200, ok.text
    # O que foi dito na proposta continua lá, e a versão nova chega sem atualizar o serviço.
    assert cliente.get(f"/v1/propostas/{feito['id']}").json()["avaliacao"]["motivo"]
    assert p.atualizar() == [f"{EPROC} v{versao + 1}"]
    lido = p.ler("capturas/eproc_vara_exemplo.html")
    assert lido["dados"]["fragmentos"][0]["dados"]["comarca"] == "Vila Exemplo"


def test_perda_nao_vai_sem_dizer(cliente: Cliente, aqui: Path) -> None:
    p = parsers.Parsers(http=cliente.http)
    meu = _melhorar(p, "    r['fragmentos'][0]['dados'].pop('classe', None)\n")
    assert not p.comparar(EPROC, meu, "capturas")["pronto"]
    with pytest.raises(parsers.Parar, match="assim_mesmo"):
        p.propor(EPROC, meu, "tira a classe")
    feito = p.propor(EPROC, meu, "tira a classe", assim_mesmo=True)
    assert not feito["aprovavel"]
    a = cliente.get(f"/v1/propostas/{feito['id']}").json()["avaliacao"]
    assert a["comparacao"]["perdeu"] == {"fragmentos[].dados.classe": 2}
    with pytest.raises(parsers.Parar, match="já existe"):
        p.copiar(EPROC, meu)
    with pytest.raises(parsers.Parar, match="não há parser"):
        p.copiar("nada")


NOVO = '''"""Capa do e-SAJ."""

TIPO = "capa"
VERSAO = 1
FORMATOS = ("html",)


def reconhece(item):
    return "numeroProcessoEsaj" in item


def extrai(item):
    return {"numero": item.split('numeroProcessoEsaj">')[1][:25], "classe": "Agravo"}
'''


def test_sistema_novo_com_exemplo(cliente: Cliente, aqui: Path) -> None:
    """O primeiro parser de um sistema: vai com um exemplo, e o sistema passa a ter quem o leia."""
    assert "e-SAJ" in _ferramenta(cliente, "ia", "consultar_script").split("Sem parser ainda")[1]
    pasta = aqui / "esaj"
    pasta.mkdir()
    pagina = pasta / "a.html"
    pagina.write_text("<html><b id='numeroProcessoEsaj'>1000001-52.2026.8.26.0001</b></html>")
    (aqui / "esaj_capa_html.py").write_text(NOVO, encoding="utf-8")
    p = parsers.Parsers(http=cliente.http)
    r = p.comparar("esaj_capa_html", "esaj_capa_html.py", "esaj")
    assert r["pronto"] and r["casos"][0]["situacao"] == "leu"
    assert not p.propor("esaj_capa_html", "esaj_capa_html.py", "primeira capa")["aprovavel"]
    with pytest.raises(parsers.Parar, match="não lê"):
        p.propor("esaj_capa_html", "esaj_capa_html.py", "x", "capturas/pje_exemplo.html")
    feito = p.propor("esaj_capa_html", "esaj_capa_html.py", "primeira capa", pagina)
    assert feito["aprovavel"], feito["bloqueios"]
    assert cliente.post(f"/v1/propostas/{feito['id']}/aprovar").status_code == 200
    texto = _ferramenta(cliente, "ia", "consultar_script", sistema="e-SAJ")
    assert "esaj_capa_html v1" in texto and "Capa do e-SAJ" in texto and "Sem parser" not in texto


def test_pelo_terminal(cliente: Cliente, aqui: Path, capsys: Any) -> None:
    def rodar(*args: str) -> tuple[int, str, str]:
        codigo = parsers.main(list(args), cliente.http)
        saida = capsys.readouterr()
        return codigo, saida.out, saida.err

    codigo, saida, _ = rodar("lista")
    assert codigo == 0 and re.search(rf"^eproc +{EPROC} v\d+: Consulta", saida, re.M)
    codigo, saida, _ = rodar("ler", "capturas")
    lidos = [json.loads(x) for x in saida.splitlines()]  # só JSON na saída, para outro programa
    assert codigo == 0 and len(lidos) == 4
    assert json.loads(rodar("ler", "capturas/pje_exemplo.html")[1])["parser"] == "pje_autos_html"
    Path("capturas/estranho.html").write_text("<html><p>oi</p></html>")
    assert rodar("ler", "capturas")[0] == 1
    assert rodar("copiar", EPROC)[1].strip() == f"{EPROC}.py"
    igual = [EPROC, f"{EPROC}.py", "capturas"]
    codigo, saida, _ = rodar("comparar", *igual)
    assert codigo == 1 and "aumente VERSAO" in saida
    codigo, _, erro = rodar("propor", *igual, "--motivo", "nada")
    assert codigo == 2 and "não enviei" in erro
    Path(f"{EPROC}.py").unlink()
    _melhorar(parsers.Parsers(http=cliente.http)).rename(f"{EPROC}.py")
    codigo, saida, _ = rodar("propor", *igual, "--motivo", "lê a comarca")
    assert codigo == 0 and "Agora o curador decide" in saida
    Path("quebrado.py").write_text("def (")
    assert "não abre" in rodar("comparar", EPROC, "quebrado.py", "capturas")[2]


def test_o_caderno_de_exemplo_roda(
    cliente: Cliente, aqui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Roda as células como estão, menos a que instala e a que baixa o programa."""
    monkeypatch.setitem(sys.modules, "parsers", parsers)
    monkeypatch.setattr(parsers.httpx, "Client", lambda **_: cliente.http)
    caderno = json.loads(Path("ler_e_melhorar.ipynb").read_text(encoding="utf-8"))
    codigo = [
        "".join(c["source"])
        for c in caderno["cells"]
        if c["cell_type"] == "code" and "preparo" not in c["metadata"].get("tags", [])
    ]
    assert not any(c.get("outputs") for c in caderno["cells"])  # saída de alguém não vai ao Git
    mundo: dict[str, Any] = {"Path": Path}
    exec("\n".join(codigo), mundo)
    assert mundo["comparacao"]["pronto"] and len(mundo["tabela"]) == 4
    assert cliente.get("/v1/propostas").json()["propostas"] == []  # o exemplo não propõe sozinho
    exec("\n".join(codigo).replace("PROPOR = False", "PROPOR = True"), mundo)
    [proposta] = cliente.get("/v1/propostas").json()["propostas"]
    assert proposta["aprovavel"]


def test_o_script_do_sistema_pelo_mcp(cliente: Cliente) -> None:
    cliente.enviar("tjsc-1g-eproc:5000123-24.2025.8.24.0023:captura", _exemplo_eproc())
    cliente.processar()
    for pedido in ("eproc", "EPROC", "tjsc-1g-eproc"):
        texto = _ferramenta(cliente, "ia", "consultar_script", sistema=pedido)
        assert f"{EPROC} v" in texto and "acertou 100.0% de 1" in texto and "pje_" not in texto
    assert "datalake.py parsers ler" in texto and "/tree/main/examples/parsers" in texto
    assert "captura_jusbr_json" in _ferramenta(cliente, "ia", "consultar_script", sistema="PDPJ")
    assert "Sem parser ainda" in _ferramenta(cliente, "ia", "consultar_script", sistema="projudi")
    assert "são apicnj, datajud" in _ferramenta(cliente, "ia", "consultar_script", sistema="xpto")
    assert "sistema vai sozinho" in _ferramenta(
        cliente, "ia", "consultar_script", sistema="pje", nome=EPROC
    )
    tudo = _ferramenta(cliente, "ia", "consultar_script")
    assert "De nenhum sistema em especial" in tudo and "arquivo_json" in tudo


def test_so_quem_programa_baixa(cliente: Cliente) -> None:
    assert cliente.get("/v1/operacao/parsers", "leitor_a").status_code == 403
    assert cliente.get("/v1/operacao/parsers", "robo").status_code == 403
    assert cliente.http.get("/v1/operacao/parsers").status_code == 401
    ruim = {"nome": "x", "codigo": NOVO, "comparacao": {"arquivos": 1, "valores": ["Fulano"]}}
    assert cliente.post("/v1/propostas", "ia", json=ruim).status_code == 422
    # O endereço antigo entrega o mesmo programa.
    assert cliente.http.get("/reparo.py").text == cliente.http.get("/parsers.py").text


def _exemplo_eproc() -> str:
    return (EXEMPLOS / "capturas" / "eproc_vara_exemplo.html").read_text(encoding="utf-8")
