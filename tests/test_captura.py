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


def test_o_ritmo_e_por_fonte(sem_env: pytest.MonkeyPatch) -> None:  # noqa: F811
    esperas: list[float] = []
    sem_env.setattr(captura.time, "sleep", esperas.append)
    sem_env.setattr(captura.time, "monotonic", lambda: 1000.0)
    ritmo = captura.Ritmo(30)
    for fonte, n in (("a", 10), ("a", 1), ("b", 1), ("a", 1)):
        ritmo.esperar(fonte, n)
    assert esperas == [0, 20, 0, 22]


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
