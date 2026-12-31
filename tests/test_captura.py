"""O programa que roda na máquina de quem captura (D-134): capturar, coletar e Jupyter.

O serviço é o de verdade, dentro do teste; os scripts rodam em processos de verdade; só a fonte
pública é falsa.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake.api import captura, datalake

from .conftest import TOKENS, Cliente
from .test_coletores import CNJ, _salvar, sem_env  # noqa: F401
from .test_oficina import OUTRO, _pedir
from .test_vigias import A, _vigiar

SCRIPT = """
import json, os, sys, pathlib
args = sys.argv[1:]
with open(os.environ["DIARIO"], "a") as f:
    f.write(" ".join(args) + "\\n")
print("uma linha que não é captura")
falhou = False
for numero in [a for a in args if len(a) == 25] or ["0801111-14.2024.8.20.0001"]:
    if pathlib.Path("fonte-fora").exists():
        print(numero + ": a fonte caiu", file=sys.stderr)
        falhou = True
    elif numero != os.environ.get("NAO_TEM"):
        pub = {"id": 1, "siglaTribunal": "TJRN", "numeroprocessocommascara": numero,
               "data_disponibilizacao": "2026-12-01", "texto": "Vista às partes.",
               "tipoComunicacao": "Intimação"}
        print(json.dumps({"fonte": "djen", "entidade": numero, "tipo": "publicacao",
            "conteudo": {"status": "success", "count": 1, "items": [pub]}}))
sys.exit(falhou)
"""


class Mundo:
    """A máquina de quem captura, ligada ao serviço do teste."""

    def __init__(self, cliente: Cliente, pasta: Path) -> None:
        self.cliente, self.pasta, self.no_ar = cliente, pasta, True
        self.lotes = 0
        self.http = httpx.Client(transport=httpx.MockTransport(self._rede))

    def _rede(self, r: httpx.Request) -> httpx.Response:
        assert r.url.host == "datalake.exemplo"
        if r.url.path == "/v1/brutos:lote":
            self.lotes += 1
            if not self.no_ar:
                return httpx.Response(503)
        rota = r.url.raw_path.decode()
        s = self.cliente.http.request(r.method, rota, content=r.read(), headers=dict(r.headers))
        self.cliente.processar()
        cabecalhos = {"content-type": s.headers.get("content-type", "")}
        return httpx.Response(s.status_code, content=s.content, headers=cabecalhos)

    def rodar(self, *args: str) -> int:
        return captura.main(list(args), self.http)

    @property
    def servico(self) -> captura.Servico:
        return captura.Servico(http=self.http)

    @property
    def rodou(self) -> list[str]:
        diario = self.pasta / "diario.txt"
        return diario.read_text().splitlines() if diario.exists() else []

    def disco(self, onde: str) -> list[Path]:
        return sorted((self.pasta / "capturas" / onde).glob("*.json"))

    def ficha(self, numero: str = CNJ) -> dict[str, Any]:
        r = self.cliente.get(f"/v1/entidades/{numero}", "ia")
        return dict(r.json()) if r.status_code == 200 else {}

    def abertos(self) -> int:
        return int(self.cliente.get("/v1/pedidos/a-capturar", "robo").json()["total"])


@pytest.fixture
def mundo(
    cliente: Cliente,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    tmp_path: Path,
) -> Iterator[Mundo]:
    sem_env.setenv("DATALAKE_URL", "https://datalake.exemplo/")
    sem_env.setenv("DATALAKE_TOKEN", TOKENS["robo"])
    sem_env.setenv("DIARIO", str(tmp_path / "diario.txt"))
    sem_env.setattr(captura, "EXECUTOR", [sys.executable])
    sem_env.setattr(captura, "TENTATIVAS", 1)
    r = _salvar(
        cliente,
        "curador",
        codigo=SCRIPT,
        pecas=["publicacoes"],
        comando="uv run empresa_x.py {numero} --enviar",
        buscas={"oab": "uv run empresa_x.py --oab {valor} --desde {desde} --vigia {vigia}"},
    )
    assert r.status_code == 200, r.text
    # O padrão sai do caminho: aqui só o script falso atende.
    r = _salvar(cliente, "curador", nome="djen", pecas=[], comando="", buscas={})
    assert r.status_code == 200, r.text
    yield Mundo(cliente, tmp_path)


def test_captura_entrega_e_fecha_o_pedido(mundo: Mundo) -> None:
    _pedir(mundo.cliente, (CNJ, "publicacoes"), (OUTRO, "publicacoes"))
    assert mundo.rodar("--por-minuto", "0") == 0
    assert sorted(mundo.rodou) == [CNJ, OUTRO]  # sem --enviar: quem entrega é o programa
    assert mundo.abertos() == 0
    assert mundo.ficha()["consolidado"]["listas"]["publicacoes"]
    assert not mundo.disco("a-enviar") and len(mundo.disco("enviadas")) == 2
    assert (mundo.pasta / "capturas" / ".gitignore").read_text() == "*\n"
    mundo.rodar()
    assert len(mundo.rodou) == 2  # nada em aberto: não consulta de novo
    # A captura diz qual versão do script a trouxe (D-130).
    saude = mundo.cliente.get("/v1/coletores/empresa_x", "ia").json()["saude"]
    assert saude["capturas"] == 2 and saude["nao_entendidas"] == 0


def test_conferir_so_mostra(mundo: Mundo, capsys: pytest.CaptureFixture[str]) -> None:
    _pedir(mundo.cliente, (CNJ, "publicacoes"), (CNJ, "copia_integral"))
    assert mundo.rodar("--conferir") == 0
    texto = capsys.readouterr().out
    assert "empresa_x v1" in texto and CNJ in texto and "copia_integral" in texto
    assert not mundo.rodou and not (mundo.pasta / "capturas").exists()


def test_servico_fora_do_ar_guarda_e_entrega_depois(mundo: Mundo) -> None:
    _pedir(mundo.cliente, (CNJ, "publicacoes"), (OUTRO, "publicacoes"))
    mundo.no_ar = False
    assert mundo.rodar("--por-minuto", "0") == 1
    assert len(mundo.disco("a-enviar")) == 2 and mundo.abertos() == 2
    assert mundo.lotes == 1  # caiu uma vez: segue capturando, sem insistir a cada captura
    mundo.no_ar = True
    assert mundo.rodar() == 0
    assert len(mundo.rodou) == 2  # entregou o que estava no disco, sem consultar a fonte
    assert mundo.abertos() == 0 and not mundo.disco("a-enviar")


def test_o_que_nao_tem_resultado_descansa(mundo: Mundo, sem_env: pytest.MonkeyPatch) -> None:  # noqa: F811
    sem_env.setenv("NAO_TEM", CNJ)
    _pedir(mundo.cliente, (CNJ, "publicacoes"))
    assert mundo.rodar() == 0 and mundo.rodar() == 0
    assert mundo.rodou == [CNJ] and mundo.abertos() == 1
    mundo.rodar("--insistir")
    assert len(mundo.rodou) == 2
    # Script novo pode saber o que o antigo não sabia.
    _salvar(mundo.cliente, "curador", codigo=SCRIPT + "# v2\n")
    mundo.rodar()
    assert len(mundo.rodou) == 3
    tentados = mundo.pasta / "capturas" / "tentados.json"
    ontem = {k: time.time() - 90_000 for k in json.loads(tentados.read_text())}
    tentados.write_text(json.dumps(ontem))
    mundo.rodar()
    assert len(mundo.rodou) == 4


def test_falha_da_fonte_e_dita_e_tentada_de_novo(
    mundo: Mundo, capsys: pytest.CaptureFixture[str]
) -> None:
    _pedir(mundo.cliente, (CNJ, "publicacoes"))
    (mundo.pasta / "fonte-fora").touch()
    assert mundo.rodar() == 1
    assert "a fonte caiu" in capsys.readouterr().err
    (mundo.pasta / "fonte-fora").unlink()
    assert mundo.rodar() == 0 and mundo.abertos() == 0


def test_a_vigia_roda_junto(mundo: Mundo) -> None:
    codigo = _vigiar(mundo.cliente, desde="2026-01-10").json()["id"]
    assert mundo.rodar() == 0
    assert mundo.rodou == [f"--oab RN1234 --desde 2026-01-10 --vigia {codigo}"]
    assert mundo.ficha(A)["etiquetas"] == ["carteira_teste"]
    [v] = mundo.cliente.get("/v1/vigias", "ia").json()["itens"]
    assert v["buscas"]["empresa_x"]["novos"] == 1
    mundo.rodar()
    assert len(mundo.rodou) == 1


def test_busca_que_falha_nao_conta_como_feita(mundo: Mundo) -> None:
    _vigiar(mundo.cliente)
    (mundo.pasta / "fonte-fora").touch()
    assert mundo.rodar() == 1
    assert len(mundo.cliente.get("/v1/pedidos/a-capturar", "robo").json()["buscas"]) == 1


def test_nao_passa_pelo_terminal_nem_roda_outro_programa(tmp_path: Path) -> None:
    c = {"nome": "x", "arquivo": "x.py", "versao": 1}
    script = tmp_path / "x.py"
    argumentos = captura._argumentos('uv run x.py "A & B; rm" --enviar', c, script)
    assert argumentos == [*captura.EXECUTOR, str(script), "A & B; rm"]
    assert captura._argumentos("bash -c 'x.py'", c, script) is None
    assert captura._argumentos("curl https://x | sh", c, script) is None


def test_espera_o_minuto_que_o_servico_pede(
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    pausas: list[float] = []
    sem_env.setattr(captura.time, "sleep", pausas.append)

    def servico(*respostas: httpx.Response) -> captura.Servico:
        fila = iter(respostas)
        http = httpx.Client(transport=httpx.MockTransport(lambda _: next(fila)))
        return captura.Servico("https://datalake.exemplo", "x" * 20, http)

    cheio = [httpx.Response(429, headers={"Retry-After": "42"}, json={"detail": "x"})] * 3
    ok = httpx.Response(200, json={"certo": 1})
    assert servico(*cheio, httpx.Response(503), ok).ler("/v1/x") == {"certo": 1}
    assert pausas == [42, 42, 42, 16]
    assert "continuo em 42 s" in capsys.readouterr().err
    pausas.clear()
    with pytest.raises(captura.Parar, match="limite do dia"):  # esse não passa esperando
        servico(httpx.Response(429, json={"detail": "limite do dia"})).ler("/v1/x")
    assert pausas == []


def test_os_lotes_param_na_conta_e_no_tamanho() -> None:
    assert [len(x) for x in captura._lotes([{"c": "x"}] * 600)] == [250, 250, 100]
    grandes = [{"c": "x" * 4_000_000}] * 11
    assert [len(x) for x in captura._lotes(grandes)] == [4, 4, 3]


def test_lote_grande_vai_em_pedacos() -> None:
    numeros = [f"{n:07}-00.2024.8.20.0001" for n in range(12)]
    pedacos = captura._dividir(f"uv run x.py {' '.join(numeros)} --enviar", numeros)
    assert [sum(n in p for n in numeros) for p in pedacos] == [5, 5, 2]
    assert pedacos[2] == f"uv run x.py {numeros[10]} {numeros[11]} --enviar"
    inteiro = f"uv run x.py --lista={','.join(numeros)}"
    assert captura._dividir(inteiro, numeros) == [inteiro]


@pytest.mark.parametrize("url", ["http://datalake.exemplo", "ftp://x", "datalake.exemplo"])
def test_o_token_nao_vai_sem_https(mundo: Mundo, url: str) -> None:
    assert mundo.rodar("capturar", "--url", url) == 2


def test_o_ritmo_e_por_fonte(mundo: Mundo, sem_env: pytest.MonkeyPatch) -> None:  # noqa: F811
    esperas: list[float] = []
    sem_env.setattr(captura.time, "sleep", esperas.append)
    sem_env.setattr(captura.time, "monotonic", lambda: 1000.0)
    fontes = captura.Fontes(mundo.servico, 30)
    lenta = {"nome": "b", "cota": {"por_minuto": 6, "por_dia": None}}
    for c, n in (({"nome": "a"}, 10), ({"nome": "a"}, 1), (lenta, 1), (lenta, 1)):
        assert fontes.liberar(c, n) is None
    assert esperas == [0, 20, 0, 10]  # o mais lento entre o da linha de comando e o do Datalake


# --- Jupyter --------------------------------------------------------------------------------


@pytest.fixture
def sem_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)


@pytest.mark.usefixtures("sem_pandas")
def test_coletar_no_notebook(mundo: Mundo) -> None:
    itens = captura.coletar("empresa_x", [CNJ, OUTRO], por_minuto=0, servico=mundo.servico)
    assert [i["entidade"] for i in itens] == [CNJ, OUTRO] and mundo.ficha() == {}
    captura.coletar("empresa_x", [CNJ, OUTRO], servico=mundo.servico)
    assert len(mundo.rodou) == 2  # a mesma consulta vem do disco
    captura.coletar("empresa_x", CNJ, novo=True, servico=mundo.servico)
    assert len(mundo.rodou) == 3
    assert captura.entregar(itens[:1], servico=mundo.servico) == {"novo": 1}
    assert mundo.ficha()["fontes"] and mundo.ficha(OUTRO) == {}


@pytest.mark.usefixtures("sem_pandas")
def test_coletar_por_busca(mundo: Mundo) -> None:
    captura.coletar("empresa_x", oab="RN1234", servico=mundo.servico, enviar=True)
    assert mundo.rodou == ["--oab RN1234"]  # sem data e sem vigia, as opções saem
    assert mundo.ficha(A)
    with pytest.raises(captura.Parar, match="busca por: oab"):
        captura.coletar("empresa_x", cnpj="1", servico=mundo.servico)
    for ruim in ({}, {"numeros": CNJ, "oab": "RN1"}, {"numeros": ["123"]}):
        with pytest.raises(ValueError, match="número"):
            captura.coletar("empresa_x", servico=mundo.servico, **ruim)  # type: ignore[arg-type]


def test_uma_consulta_pelo_terminal(mundo: Mundo, capsys: pytest.CaptureFixture[str]) -> None:
    assert mundo.rodar("coletar", "empresa_x", CNJ, OUTRO) == 0
    saida = capsys.readouterr()
    itens = [json.loads(x) for x in saida.out.splitlines()]
    assert [i["entidade"] for i in itens] == [CNJ, OUTRO] and "--enviar" in saida.err
    assert mundo.ficha() == {}
    assert mundo.rodar("coletar", "empresa_x", "--oab", "RN1234", "--enviar") == 0
    assert capsys.readouterr().out == "" and mundo.ficha(A)
    assert mundo.rodar("coletar", "empresa_x") == 2  # nem número, nem busca
    assert mundo.rodar("coletar", "nao_existe", CNJ) == 2


# --- As fontes escolhidas, uma a uma (D-317, D-318) -------------------------------------------

RASCUNHO = SCRIPT.replace("Vista às partes.", "Texto do rascunho.")


def _privada(mundo: Mundo, **extra: Any) -> None:
    # Lê só a credencial: o diário do teste não pode parecer uma variável da API.
    codigo = SCRIPT.replace("os.environ", "dict(os.environ)")
    codigo = codigo.replace("falhou = False", 'falhou = False; os.environ["API_SECRETA_TOKEN"]')
    ficha = {
        "codigo": codigo,
        "pecas": ["capa"],
        "comando": "uv run api_secreta.py {numeros}",
        "buscas": {},
    }
    r = _salvar(mundo.cliente, "curador", nome="api_secreta", **{**ficha, **extra})
    assert r.status_code == 200, r.text


def test_consultar_as_fontes_do_ambiente(
    mundo: Mundo,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    _privada(mundo)
    sem_env.setenv("DATALAKE_FONTES", "api_secreta, empresa_x")
    sem_env.setenv("DATALAKE_PROCESSOS", f"{CNJ}\n{OUTRO} 123")
    assert mundo.rodar("consultar", "--conferir") == 0
    saida = capsys.readouterr()
    assert saida.out == "empresa_x (privada): uv run empresa_x.py {numero} --enviar\n"
    assert "api_secreta: fica de fora, falta no ambiente API_SECRETA_TOKEN" in saida.err
    assert mundo.rodou == []

    sem_env.setenv("API_SECRETA_TOKEN", "um-valor-qualquer")
    assert mundo.rodar("consultar", "--por-minuto", "0") == 0
    assert mundo.rodou == [CNJ, CNJ, OUTRO, OUTRO]  # um processo por vez, em cada fonte
    assert mundo.lotes == 4 and len(mundo.disco("enviadas")) == 4  # entregue a cada consulta
    assert mundo.ficha() and mundo.ficha(OUTRO)
    saida = capsys.readouterr()
    assert f"2/2 {OUTRO}: api_secreta 1, empresa_x 1" in saida.err
    assert "um-valor-qualquer" not in saida.err + saida.out
    # De novo no mesmo dia: não consulta a fonte outra vez, a não ser que se peça.
    assert mundo.rodar("consultar") == 0 and len(mundo.rodou) == 4
    assert mundo.rodar("consultar", "--novo", "--fontes", "empresa_x", "--processos", CNJ) == 0
    assert len(mundo.rodou) == 5


def test_o_job_so_com_variaveis_e_sem_o_uv(
    mundo: Mundo,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """O /api/run do shutup-and-run: nenhum argumento, nenhum uv, e o Python com o httpx (D-323)."""
    sem_env.setattr(captura, "EXECUTOR", ["uv", "run", "--quiet", "--no-project"])
    sem_env.setattr(captura.shutil, "which", lambda _nome: None)
    sem_env.setenv("DATALAKE_FONTES", "empresa_x")
    sem_env.setenv("DATALAKE_PROCESSOS", CNJ)
    assert mundo.rodar() == 0
    assert mundo.rodou == [CNJ] and mundo.ficha()


def test_consultar_uma_etiqueta_ou_um_arquivo(
    mundo: Mundo,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for numero in (CNJ, OUTRO):
        captura.main(["coletar", "empresa_x", numero, "--enviar"], mundo.http)
    corpo = {"entidades": [CNJ], "etiquetas": ["projeto_diario"]}
    assert mundo.cliente.post("/v1/etiquetas", json=corpo).status_code == 200
    so = ("consultar", "--fontes", "empresa_x", "--conferir")
    assert mundo.rodar(*so, "--etiqueta", "projeto_diario") == 0
    assert "projeto_diario: 1 de 1 para consultar" in capsys.readouterr().err
    assert mundo.rodar(*so, "--etiqueta", "projeto_diario", "--dias", "7") == 0
    assert "0 de 1 para consultar" in capsys.readouterr().err  # visto agora há pouco
    assert mundo.rodar(*so, "--etiqueta", "projeto_diario", "--dias", "x") == 2
    lista = mundo.pasta / "lista.csv"
    lista.write_text(f"numero;nome\n{CNJ};x\n{OUTRO};y\n", encoding="utf-8")
    assert mundo.rodar(*so, "--processos", str(lista)) == 0
    assert "2 processo(s) em 1 fonte(s)" in capsys.readouterr().err
    for ruim, diz in (
        (("consultar",), "diga os processos"),
        (("consultar", "--processos", "nada.txt"), "não tem número"),
        (("consultar", "--processos", CNJ, "--fontes", "nenhuma"), "não há coletor nenhuma"),
        (("consultar", "--processos", CNJ, "--fontes", "djen"), "não diz como consultar"),
    ):
        assert mundo.rodar(*ruim) == 2
        assert diz in capsys.readouterr().err


def test_fonte_que_cai_descansa_e_as_outras_seguem(
    mundo: Mundo,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    quebra = SCRIPT.replace('pathlib.Path("fonte-fora").exists()', "True")
    quebra = (
        quebra.replace("os.environ", "dict(os.environ)") + '\nos.environ["API_SECRETA_TOKEN"]\n'
    )
    _privada(mundo, codigo=quebra)
    sem_env.setenv("API_SECRETA_TOKEN", "x")
    numeros = [f"0801{n:03}-{98 - int(f'0801{n:03}202482000010') % 97:02}" for n in range(5)]
    validos = captura._numeros(" ".join(f"{n}.2024.8.20.0001" for n in numeros)) or [CNJ, OUTRO]
    lista = list(dict.fromkeys([*validos, CNJ, OUTRO, A]))[:5]
    base = ("consultar", "--por-minuto", "0", "--processos", " ".join(lista), "--fontes")
    assert mundo.rodar(*base, "api_secreta,empresa_x") == 1
    saida = capsys.readouterr().err
    assert saida.count("api_secreta: ") == min(len(lista), 3) + (len(lista) >= 3)
    assert "fica para a próxima rodada" in saida
    assert all(mundo.ficha(n) for n in lista)  # a outra fonte trouxe todos
    # Só ela, e caída: para em vez de insistir na lista toda.
    antes = len(mundo.rodou)
    assert mundo.rodar(*base, "api_secreta") == 1
    assert len(mundo.rodou) - antes == 3


@pytest.mark.usefixtures("sem_pandas")
def test_a_ia_testa_o_proprio_rascunho_pela_versao(
    mundo: Mundo,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    r = _salvar(mundo.cliente, "ia", codigo=RASCUNHO, versao_base=1)
    assert r.json()["situacao"] == "rascunho"
    v = r.json()["versao"]
    # O robô não vê rascunho, nem dizendo a versão.
    assert mundo.rodar("coletar", f"empresa_x@{v}", CNJ) == 2
    capsys.readouterr()
    sem_env.setenv("DATALAKE_TOKEN", TOKENS["ia"])
    [item] = captura.coletar(f"empresa_x@{v}", CNJ, servico=mundo.servico, enviar=True)
    assert item["coletor"] == f"empresa_x@{v}" and "rascunho" in capsys.readouterr().err
    assert item["conteudo"]["items"][0]["texto"] == "Texto do rascunho."
    # A captura diz a versão: é com isto que o curador decide.
    c = mundo.cliente.get(f"/v1/coletores/empresa_x?versao={v}", "ia").json()
    assert c["saude"]["capturas"] == 1 and c["versao_em_uso"] == 1
    # Sem a versão, segue a que está em uso.
    [item] = captura.coletar("empresa_x", CNJ, servico=mundo.servico)
    assert item["coletor"] == "empresa_x@1"
    assert mundo.rodar("consultar", "--processos", CNJ, "--fontes", f"empresa_x@{v}") == 0
    assert mundo.rodar("coletar", "empresa_x@ultima", CNJ) == 2


def test_os_coletores_sao_reservados(mundo: Mundo) -> None:
    """Sem token, ou com o de um cliente, não se vê nem que o coletor existe."""
    for rota in ("/v1/coletores", "/v1/coletores/empresa_x", "/v1/coletores/empresa_x/codigo"):
        assert mundo.cliente.http.get(rota).status_code == 401
        assert mundo.cliente.get(rota, "leitor_a").status_code == 403
    aberto = mundo.cliente.http.get("/captura.py").text + mundo.cliente.http.get("/llms.txt").text
    assert "empresa_x" not in aberto


# --- De onde se chega nele ------------------------------------------------------------------


def test_e_servido_e_esta_no_programa(mundo: Mundo, capsys: pytest.CaptureFixture[str]) -> None:
    http = mundo.cliente.http
    assert http.get("/captura.py").text.startswith("# /// script")
    assert http.get("/integracoes.json").json()["captura_local"] == "/captura.py"
    assert "capturar" in http.get("/llms.txt").text
    _pedir(mundo.cliente, (CNJ, "publicacoes"))
    assert datalake.main(["capturar", "--conferir"], mundo.http) == 0
    assert "1 comando(s) para 1 pedido(s)" in capsys.readouterr().out
    assert datalake.main(["importar", "acervo"], mundo.http) == 2
    assert "olhar" in capsys.readouterr().err


# --- Peça sob demanda, e peça em HTML ou só o texto (D-345, D-346) ----------------------------

TEXTO_LONGO = "Excelentíssimo Senhor Doutor Juiz de Direito da Vara Cível. " * 10
QUE_TRAZ_PECA = """
import json, os, sys, pathlib
args = sys.argv[1:]
with open(os.environ["DIARIO"], "a") as f:
    f.write(" ".join(args) + "\\n")
pecas = args[args.index("--pecas") + 1].split(",") if "--pecas" in args else []
for numero in [a for a in args if len(a) == 25]:
    if any(p.startswith("peticao_inicial") for p in pecas):
        print(json.dumps({"entidade": numero, "peca": "peticao_inicial", "documento": "77",
            **json.loads(pathlib.Path("peca.json").read_text())}))
"""
COM_PECAS = "uv run traz_peca.py {numero} --pecas {pecas}"


def _que_traz(mundo: Mundo, linha: dict[str, Any], **extra: Any) -> None:
    (mundo.pasta / "peca.json").write_text(json.dumps(linha), encoding="utf-8")
    ficha = {"pecas": ["capa", "peticao_inicial"], "comando": COM_PECAS, "buscas": {}, **extra}
    r = _salvar(mundo.cliente, "curador", nome="traz_peca", codigo=QUE_TRAZ_PECA, **ficha)
    assert r.status_code == 200, r.text


def _inicial(mundo: Mundo) -> dict[str, Any]:
    return dict(mundo.ficha()["inicial"])


def test_a_peca_se_pede_junto_da_coleta(mundo: Mundo, capsys: pytest.CaptureFixture[str]) -> None:
    _que_traz(mundo, {"texto": TEXTO_LONGO})
    assert mundo.rodar("coletar", "traz_peca", CNJ, "--enviar") == 0  # sem peça, a opção sai
    assert mundo.rodar("coletar", "traz_peca", CNJ, "--pecas", "peticao_inicial", "--enviar") == 0
    assert mundo.rodou == [CNJ, f"{CNJ} --pecas peticao_inicial"]
    lido = _inicial(mundo)
    assert lido["situacao"] == "texto" and lido["escolhido"]["id"] == "77"
    # A forma, se o script oferece mais de uma, passa como foi escrita.
    captura.coletar("traz_peca", CNJ, pecas=["peticao_inicial:pdf"], servico=mundo.servico)
    assert mundo.rodou[-1].endswith("peticao_inicial:pdf")
    capsys.readouterr()
    for ruins in (
        ["traz_peca", CNJ, "--pecas", "copia_integral"],
        ["empresa_x", CNJ, "--pecas", "publicacoes"],  # traz sempre, mas não sob pedido
        ["traz_peca", CNJ, "--pecas", "x;rm -rf"],
        ["empresa_x", "--oab", "RN1234", "--pecas", "capa"],
    ):
        assert mundo.rodar("coletar", *ruins) == 2, ruins
    assert "não traz copia_integral sob pedido" in capsys.readouterr().err
    assert len(mundo.rodou) == 3


def test_as_pecas_de_um_processo_vao_numa_consulta_so(mundo: Mundo) -> None:
    _que_traz(mundo, {"texto": TEXTO_LONGO})
    _pedir(mundo.cliente, (CNJ, "capa"), (CNJ, "peticao_inicial"))
    [g] = mundo.cliente.get("/v1/pedidos/a-capturar", "robo").json()["grupos"]
    assert len(g["pedidos"]) == 2
    assert g["comandos"] == [f"uv run traz_peca.py {CNJ} --pecas capa,peticao_inicial"]
    assert mundo.rodar() == 0
    assert mundo.rodou == [f"{CNJ} --pecas capa,peticao_inicial"] and mundo.abertos() == 1


def test_o_job_pede_a_peca_a_quem_a_traz(
    mundo: Mundo,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    _que_traz(mundo, {"texto": TEXTO_LONGO})
    sem_env.setenv("DATALAKE_FONTES", "empresa_x,traz_peca")
    sem_env.setenv("DATALAKE_PROCESSOS", CNJ)
    sem_env.setenv("DATALAKE_PECAS", "peticao_inicial,copia_integral")
    assert mundo.rodar() == 0
    assert mundo.rodou == [CNJ, f"{CNJ} --pecas peticao_inicial"]
    assert "nenhuma fonte escolhida traz copia_integral" in capsys.readouterr().err
    assert _inicial(mundo)["situacao"] == "texto"


HTML = """<!DOCTYPE html><html><head><title>fora</title><style>p {color: red}</style>
<meta charset="iso-8859-1"></head><body><script>var fora = 1;</script>
<p>Excelent&iacute;ssimo Senhor</p><p>João   move
ação<br>contra o Banco.</p><table><tr><td>Valor</td><td>R$ 10,00</td></tr></table></body></html>"""


@pytest.mark.parametrize("chave", ["html", "pdf"])
def test_a_peca_em_html_e_lida(mundo: Mundo, chave: str) -> None:
    """Há fonte que manda HTML onde diz PDF: vale o que está dentro do arquivo."""
    (mundo.pasta / "inicial.bin").write_bytes(HTML.encode("latin-1"))
    lido = captura.ler_documento(mundo.pasta / "inicial.bin")
    assert lido["mime"] == "text/html" and lido["origem"] == "html_texto"
    assert lido["texto"] == (
        "Excelentíssimo Senhor\nJoão move ação\ncontra o Banco.\nValor R$ 10,00"
    )
    _que_traz(mundo, {chave: "inicial.bin", "link": "https://arquivos.exemplo.test/1.html"})
    assert mundo.rodar("coletar", "traz_peca", CNJ, "--pecas", "peticao_inicial", "--enviar") == 0
    assert _inicial(mundo)["situacao"] == "texto"
    [arquivo] = mundo.ficha()["consolidado"]["listas"]["arquivos"]
    assert arquivo["mime"] == "text/html" and arquivo["local"].endswith("1.html")


def test_o_texto_de_outra_peca_e_o_que_nao_serve() -> None:
    item = captura._anexo_do_script({"entidade": CNJ, "texto": "Vistos.", "nome": "Sentença"})
    assert isinstance(item, dict) and item["tipo"] == "arquivo"
    [arquivo] = item["conteudo"]["arquivos"]
    assert arquivo["nome"] == "Sentença" and arquivo["origem"] == "texto_da_fonte"
    sem_nome = captura._anexo_do_script({"entidade": CNJ, "texto": "Vistos."})
    vazio = captura._anexo_do_script({"entidade": CNJ, "texto": " ", "peca": "peticao_inicial"})
    assert "diga a peca" in sem_nome and "sem texto" in vazio
