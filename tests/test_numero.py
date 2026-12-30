"""O que o número do processo diz, e os filtros que saem dele (D-319 a D-323)."""

from __future__ import annotations

import csv
import io
import json
import shutil
import sqlite3
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from datalake import numero, pedidos, schema, tramitacao
from datalake.api import captura, datalake
from datalake.biblioteca import carregar

from .conftest import PACOTE, Cliente
from .test_descoberta import CNPJ, _capa, _descobrir
from .test_mcp import _ferramenta


def cnj(seq: int, jtr: str, origem: str = "0001", ano: int = 2024) -> str:
    """CNJ com o dígito certo."""
    j, tr = jtr.split(".")
    dv = 98 - int(f"{seq:07d}{ano}{j}{tr}{origem}00") % 97
    return f"{seq:07d}-{dv:02d}.{ano}.{jtr}.{origem}"


@pytest.mark.parametrize(
    ("jtr", "origem", "tribunal", "uf", "nasceu"),
    [
        ("8.20", "0001", "TJRN", "RN", 1),
        ("8.20", "0000", "TJRN", "RN", 2),  # ação que começa no tribunal
        ("8.26", "9000", "TJSP", "SP", 2),  # turma recursal
        ("4.05", "8400", "TRF5", "RN", 1),
        ("4.01", "3400", "TRF1", "DF", 1),
        ("4.05", "0000", "TRF5", None, 2),  # o tribunal atende seis estados
        ("4.06", "3800", "TRF6", "MG", 1),
        ("5.21", "0001", "TRT21", "RN", 1),
        ("5.11", "0052", "TRT11", "AM ou RR", 1),
        ("6.20", "0001", "TRE-RN", "RN", 1),
        ("9.13", "0001", "TJMMG", "MG", 1),
        ("9.20", "0001", None, "RN", 1),  # sem tribunal militar próprio
        ("1.00", "0000", "STF", None, 3),
        ("2.00", "0000", "CNJ", None, 3),
        ("3.00", "0000", "STJ", None, 3),
        ("5.00", "0000", "TST", None, 3),
    ],
)
def test_o_que_o_numero_diz(
    jtr: str, origem: str, tribunal: str | None, uf: str | None, nasceu: int
) -> None:
    n = cnj(1, jtr, origem)
    dito = numero.analisar(f"Autos {n.replace('-', '').replace('.', '')} do acervo")
    esperado = {"numero": n, "ano": 2024, "codigo_tribunal": jtr, "tribunal": tribunal, "uf": uf}
    assert dito == {**esperado, "nasceu_em": nasceu, "valido": True}


def test_texto_sem_numero_e_digito_errado() -> None:
    assert set(numero.analisar("sem número").values()) == {None}
    assert numero.nasceu_em("RN12345") is None and numero.uf("") is None
    assert numero.analisar("0801234-13.2024.8.20.0001")["valido"] is False


def test_o_banco_e_o_programa_dizem_o_mesmo() -> None:
    """O filtro lê o número em SQL e a ficha em Python: os dois têm de concordar em tudo."""
    codigos = [*numero.TRIBUNAIS, "9.20", "4.09", "7.01"]
    origens = ["0000", "0001", "9000", "3400", "8400", "5001", "7100", "8500", "9999"]
    numeros = [cnj(i, c, o) for i, (c, o) in enumerate((c, o) for c in codigos for o in origens)]
    outros = ["oab:RN1234", "0801234-1", "x" * 25]
    colunas = (schema.TRIBUNAL, schema.UF, schema.ANO, schema.NASCEU_EM)
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE entidades (entidade, resumo)")
        conn.executemany("INSERT INTO entidades VALUES (?, '{}')", [(n,) for n in numeros + outros])
        lidos = conn.execute(f"SELECT entidade, {', '.join(colunas)} FROM entidades").fetchall()
    assert len(numeros) > 800
    for n, *valores in lidos:
        a = numero.analisar(n if n in numeros else "")
        assert valores == [a["tribunal"], a["uf"], a["ano"], a["nasceu_em"]], n


# --- Filtros e contagem -------------------------------------------------------------------------

ZERADOS = {
    "tjrn": cnj(1, "8.20"),
    "tjrn_no_tribunal": cnj(2, "8.20", "0000"),
    "jfce": cnj(3, "4.05", "8100", ano=2019),
    "trt11": cnj(4, "5.11", "0052"),
    "stj": cnj(5, "3.00", "0000"),
}
CHEIO = cnj(6, "8.20")


def _base(cliente: Cliente) -> None:
    """Cinco processos em que só há o número e um com captura."""
    itens = [{"numero": n} for n in ZERADOS.values()]
    r = _descobrir(cliente, itens, etiquetas="projeto_lista")
    assert r["contagem"] == {"novo": 5}
    cliente.enviar(f"tjrn-pje-1g:{CHEIO}:captura", _capa(CHEIO))
    cliente.processar()


def _achados(cliente: Cliente, **filtro: Any) -> set[str]:
    r = cliente.get("/v1/entidades", params=filtro)
    assert r.status_code == 200, r.text
    por_numero = {n: apelido for apelido, n in ZERADOS.items()} | {CHEIO: "cheio"}
    return {por_numero[i["entidade"]] for i in r.json()["itens"]}


def test_o_processo_zerado_entra_nos_filtros(cliente: Cliente) -> None:
    _base(cliente)
    todos_menos_um = {*ZERADOS}
    casos: list[tuple[dict[str, Any], set[str]]] = [
        ({"so_numero": True}, todos_menos_um),
        ({"tribunal": "tjrn"}, {"tjrn", "tjrn_no_tribunal", "cheio"}),
        ({"tribunal": "TRF5"}, {"jfce"}),
        ({"uf": "rn"}, {"tjrn", "tjrn_no_tribunal", "cheio"}),
        ({"uf": "Ceará"}, {"jfce"}),
        ({"uf": "AM"}, {"trt11"}),  # o TRT de dois estados aparece nos dois
        ({"uf": "RR"}, {"trt11"}),
        ({"ano": 2019}, {"jfce"}),
        ({"nasceu_em": 2}, {"tjrn_no_tribunal"}),
        ({"nasceu_em": 3}, {"stj"}),
        ({"so_numero": True, "uf": "RN", "nasceu_em": 1}, {"tjrn"}),
        ({"fonte": "pje"}, {"cheio"}),  # a família
        ({"fonte": "tjrn-pje-1g"}, {"cheio"}),  # o nome inteiro, como antes
        ({"fonte": "tjrn-pje"}, {"cheio"}),
        ({"fonte": "pj"}, set()),  # pedaço de palavra não vale
        ({"fonte": "!pje"}, todos_menos_um),
        ({"fonte": "pje;descoberta"}, set()),  # as duas no mesmo processo
        ({"fonte": "%"}, set()),
    ]
    for filtro, esperado in casos:
        assert _achados(cliente, **filtro) == esperado, filtro
    for errado in ({"uf": "XX"}, {"nasceu_em": 4}, {"ano": 1}, {"ufs": "RN"}):
        assert cliente.get("/v1/entidades", params=errado).status_code == 422, errado


def test_so_o_numero_e_menos_que_a_ficha_minima(cliente: Cliente) -> None:
    """``minima`` é o que só veio de uma busca, mesmo com classe e partes; ``so_numero``, nada."""
    com_classe = cnj(9, "8.20")
    _descobrir(
        cliente,
        [
            {"numero": ZERADOS["tjrn"]},
            {"numero": com_classe, "classe": "MONITÓRIA", "polo_passivo": [{"documento": CNPJ}]},
        ],
    )
    minimas = cliente.get("/v1/entidades?minima=true").json()["itens"]
    so = cliente.get("/v1/entidades?so_numero=true").json()["itens"]
    assert {i["entidade"] for i in minimas} == {ZERADOS["tjrn"], com_classe}
    assert [i["entidade"] for i in so] == [ZERADOS["tjrn"]]
    assert so[0]["resumo"] == {"tribunal": "TJRN"}
    assert (so[0]["uf"], so[0]["nasceu_em"]) == ("RN", 1)


def test_contagem_por_fonte_uf_ano_e_origem(cliente: Cliente) -> None:
    _base(cliente)

    def contar(por: str, **filtro: Any) -> tuple[int, dict[Any, int]]:
        r = cliente.get("/v1/analises/contagem", params={"por": por, **filtro})
        assert r.status_code == 200, r.text
        d = r.json()
        return d["total"], {g[por]: g["entidades"] for g in d["grupos"]}

    assert contar("uf") == (6, {"RN": 3, "CE": 1, "AM ou RR": 1, "": 1})
    assert contar("tribunal") == (6, {"TJRN": 3, "TRF5": 1, "TRT11": 1, "STJ": 1})
    assert contar("ano") == (6, {"2024": 5, "2019": 1})
    assert contar("nasceu_em") == (6, {"1": 4, "2": 1, "3": 1})
    assert contar("so_numero") == (6, {"sim": 5, "nao": 1})
    assert contar("fonte", uf="RN") == (3, {"descoberta": 2, "tjrn-pje-1g": 1})
    # Quem tem duas fontes está nas duas, e o total não o conta duas vezes.
    _descobrir(cliente, [{"numero": CHEIO}])
    total, grupos = contar("fonte")
    assert total == 6 and grupos == {"descoberta": 6, "tjrn-pje-1g": 1}
    # O CSV traz as mesmas colunas.
    r = cliente.get(
        "/v1/analises/tabela?formato=csv&campos=entidade,tribunal,uf,ano,nasceu_em&ano=2019"
    )
    assert ZERADOS["jfce"] + ";TRF5;CE;2019;1" in r.text.replace('"', "").replace(",", ";"), r.text


def test_o_cliente_so_conta_a_carteira_dele(cliente: Cliente) -> None:
    from .test_compartilhamentos import emitir, headers

    _base(cliente)
    corpo = {"etiquetas": ["cliente_a"], "entidades": [ZERADOS["jfce"]]}
    corpo["avisar_clientes"] = False  # type: ignore[assignment]
    assert cliente.post("/v1/etiquetas", json=corpo).status_code == 200
    h = headers(emitir(cliente))
    r = cliente.http.get("/v1/analises/contagem?por=fonte", headers=h).json()
    assert r["total"] == 1 and [g["entidades"] for g in r["grupos"]] == [1]


# --- Agir no que o filtro mostra ----------------------------------------------------------------


def test_pedir_captura_dos_zerados_do_filtro(cliente: Cliente) -> None:
    _base(cliente)
    corpo = {"filtro": {"so_numero": True, "uf": "RN"}, "simular": True}
    r = cliente.post("/v1/pedidos:lote", json=corpo).json()
    assert (r["criados"], r["restam"]) == (4, 0)  # capa e andamentos de dois
    assert cliente.get("/v1/pedidos").json()["pedidos"] == []
    r = cliente.post("/v1/pedidos:lote", json={**corpo, "simular": False}).json()
    assert r["criados"] == 4
    feitos = {p["entidade"] for p in cliente.get("/v1/pedidos").json()["pedidos"]}
    assert feitos == {ZERADOS["tjrn"], ZERADOS["tjrn_no_tribunal"]}
    # De novo: quem já está na fila não volta, e nada a pedir não é erro.
    r = cliente.post("/v1/pedidos:lote", json={**corpo, "simular": False})
    assert r.status_code == 200 and r.json()["criados"] == 0


def test_filtro_errado_nao_vira_a_base_inteira(cliente: Cliente) -> None:
    _base(cliente)
    for corpo, diz in (
        ({"filtro": {}}, "base inteira"),
        ({"filtro": {"so_numero": False}}, "base inteira"),
        ({"filtro": {"estado": "RN"}}, "estado"),
        ({"filtro": {"uf": "RN"}, "etiqueta": "projeto_lista"}, "sozinho"),
        ({"filtro": {"uf": "RN"}, "numeros": [CHEIO], "pecas": ["capa"]}, "sozinho"),
        ({"filtro": {"tem": ["nao_existe"]}}, "nao_existe"),
    ):
        r = cliente.post("/v1/pedidos:lote", json=corpo)
        assert r.status_code == 422 and diz in r.text, (corpo, r.text)
    corpo = {"filtro": {"ufs": "RN"}, "etiquetas": ["projeto_x"]}
    assert cliente.post("/v1/etiquetas:filtro", json=corpo).status_code == 422
    # O cliente pede pelo número, não por um filtro da base.
    assert cliente.post(
        "/v1/pedidos:lote", "leitor_a", json={"filtro": {"uf": "RN"}}
    ).status_code in (
        403,
        422,
    )


def test_o_lote_grande_continua_de_onde_parou(cliente: Cliente) -> None:
    from datalake.analises import Filtro

    _base(cliente)

    async def ler(limite: int) -> tuple[list[str], int]:
        async with cliente.servicos.db.leitura() as conn:
            return await pedidos.sem_pedido(conn, Filtro(so_numero=True), ["capa"], limite)

    portal: Any = cliente.http.portal
    primeiros, restam = portal.call(ler, 2)
    assert len(primeiros) == 2 and restam == 3
    itens = {"numeros": primeiros, "pecas": ["capa"]}
    assert cliente.post("/v1/pedidos:lote", json=itens).status_code == 200
    seguintes, restam = portal.call(ler, 2)
    assert restam == 1 and not {*primeiros} & {*seguintes}


# --- Onde procurar ------------------------------------------------------------------------------

BIB = carregar([PACOTE])


def test_o_que_nasceu_no_tribunal_vai_ao_segundo_grau() -> None:
    def vai(n: str, *nao: str, peca: str = "capa") -> str | None:
        return pedidos.rotear(BIB, n, None, [], list(nao), None, peca).sistema

    assert vai(ZERADOS["tjrn"]) == "tjrn-1g-pje"
    assert vai(ZERADOS["tjrn_no_tribunal"]) == "tjrn-2g-pje"
    assert vai(ZERADOS["tjrn_no_tribunal"], peca="peticao_inicial") == "tjrn-2g-pje"
    # Não está lá? O outro continua na fila.
    assert vai(ZERADOS["tjrn_no_tribunal"], "tjrn-2g-pje") == "tjrn-1g-pje"
    # A Justiça Federal do Rio e a do Espírito Santo são do mesmo tribunal.
    do_rio, capixaba = cnj(1, "4.02", "5101"), cnj(1, "4.02", "5001")
    assert "jfes" not in str(vai(do_rio)) and vai(do_rio, "jfrj-1g-eproc") != "jfes-1g-eproc"
    assert vai(capixaba, "trf2-2g-eproc") == "jfes-1g-eproc"
    assert not tramitacao.do_estado("jfes-1g-eproc", do_rio)


def test_o_catalogo_tem_o_eproc_do_segundo_grau_de_sergipe() -> None:
    n = cnj(1, "8.25", "0000")
    assert pedidos.rotear(BIB, n, None, [], []).sistema == "tjse-2g-eproc"
    dito = tramitacao.pelo_numero(BIB, n)
    assert dito and dito["sistemas"][0] == {
        "sistema": "tjse-2g-eproc",
        "link": "https://eproc2g.tjse.jus.br/eproc/",
    }


def test_a_ficha_diz_o_que_o_numero_diz(cliente: Cliente) -> None:
    _base(cliente)
    n = ZERADOS["tjrn_no_tribunal"]
    simples = cliente.get(f"/v1/entidades/{n}?formato=simples").json()["pelo_numero"]
    assert simples["tribunal"] == "TJRN" and simples["nasceu_em"] == "2ª instância"
    assert simples["sistemas"][0]["sistema"] == "tjrn-2g-pje"
    md = cliente.get(f"/v1/entidades/{n}?formato=md").text
    assert (
        "**Pelo número:** TJRN, RN, 2024, nasceu em: 2ª instância. Procure em [tjrn-2g-pje]" in md
    )
    # Com captura vale o que ela mostra, e o endereço vai junto.
    md = cliente.get(f"/v1/entidades/{CHEIO}?formato=md").text
    assert "Pelo número" not in md
    # Sem captura nenhuma nem número de processo, nada a dizer.
    assert tramitacao.pelo_numero(BIB, "oab:RN1234") is None


# --- Pela IA --------------------------------------------------------------------------------------


def test_pelo_mcp(cliente: Cliente) -> None:
    _base(cliente)
    texto = _ferramenta(cliente, "ia", "buscar_processos", so_numero=True, uf="RN")
    assert "2 processo(s)" in texto and "nasceu em: 2ª instância" in texto
    texto = _ferramenta(cliente, "ia", "buscar_processos", nasceu_em=3)
    assert ZERADOS["stj"] in texto and "STJ" in texto
    texto = _ferramenta(cliente, "ia", "contar_processos", por="uf", filtro={"so_numero": True})
    assert "Total: 5" in texto and "| RN | 2 |" in texto
    pedido = {"filtro": {"so_numero": True}, "etiqueta": "projeto_lista", "pecas": ["capa"]}
    assert "5 pedido(s) seriam criados" in _ferramenta(cliente, "ia", "pedir_capturas", **pedido)
    texto = _ferramenta(cliente, "ia", "pedir_capturas", **pedido, aplicar=True)
    assert texto.startswith("5 pedido(s) na fila")
    assert "sozinho" in _ferramenta(cliente, "ia", "pedir_capturas", **pedido, parciais=True)
    sql = "SELECT cnj, tribunal, uf, nasceu_em, ano FROM processos WHERE uf = 'CE'"
    r = cliente.post("/v1/consulta", json={"sql": sql})
    if r.status_code == 200:  # a consulta SQL pode estar desligada
        assert r.json()["linhas"][0] == [ZERADOS["jfce"], "TRF5", "CE", 1, 2019]


def test_a_ia_recebe_o_pedido_pronto_para_o_servidor(cliente: Cliente) -> None:
    texto = _ferramenta(cliente, "ia", "coletores", nome="datajud")
    linha = next(x for x in texto.splitlines() if "shutup-and-run" in x)
    pedido = json.loads(linha[linha.index("{") :])
    assert pedido["script_url"].endswith("/captura.py")
    assert pedido["env"]["DATALAKE_FONTES"] == "datajud"
    assert pedido["env"]["DATALAKE_TOKEN"] == "<token de um robô>"
    assert set(pedido) <= {"script_url", "env", "timeout"}  # só o que o /api/run aceita
    # O que não se consulta por número não vira job.
    assert "shutup-and-run" not in _ferramenta(cliente, "ia", "coletores", nome="modelo_privado")


# --- Na máquina de quem usa ----------------------------------------------------------------------


def _rodar(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[list[dict[str, str]], str]:
    assert numero.main(list(args)) == 0
    saida = capsys.readouterr()
    return list(csv.DictReader(io.StringIO(saida.out), delimiter=";")), saida.err


def test_a_lista_do_computador(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lista = tmp_path / "lista.csv"
    corridos = ZERADOS["jfce"].replace("-", "").replace(".", "")
    linhas = ["processo;nome", f"{corridos};A", f"{ZERADOS['tjrn']};B", f"{ZERADOS['tjrn']};C"]
    lista.write_text("\n".join([*linhas, "sem número;D", "0801234-13.2024.8.20.0001;E"]))
    itens, resumo = _rodar(capsys, str(lista))
    assert [i["numero"] for i in itens][-1] == ZERADOS["jfce"]  # do mais novo ao mais antigo
    assert {i["numero"]: i["vezes"] for i in itens}[ZERADOS["tjrn"]] == "2"
    assert "3 processo(s), 1 repetido(s) na lista, 1 com dígito errado" in resumo
    itens, _ = _rodar(capsys, str(lista), "--uf", "ce", "--tribunal", "trf5")
    assert [i["numero"] for i in itens] == [ZERADOS["jfce"]]
    itens, _ = _rodar(capsys, str(lista), "--contar", "tribunal")
    assert itens == [
        {"tribunal": "TJRN", "processos": "2"},
        {"tribunal": "TRF5", "processos": "1"},
    ]
    assert numero.main(["planilha.xlsx"]) == 2 and "CSV" in capsys.readouterr().err


def test_o_dataframe_ganha_as_colunas() -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"processo": [ZERADOS["jfce"], ZERADOS["tjrn"], ZERADOS["tjrn"], None]})
    novo = numero.analisar_dataframe(df, "processo")
    assert len(novo) == 4 and list(df.columns) == ["processo"]  # o seu não muda
    assert novo["tribunal"].tolist()[:3] == ["TJRN", "TJRN", "TRF5"]
    assert novo["vezes"].tolist() == [2, 2, 1, 0]
    assert len(numero.analisar_dataframe(df, "processo", tribunal="TJRN")) == 2


def test_o_mesmo_arquivo_no_servico_e_na_maquina(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    baixado = cliente.http.get("/numero.py")
    assert baixado.status_code == 200 and 'filename="numero.py"' in str(baixado.headers)
    assert baixado.text == Path(numero.__file__).read_text(encoding="utf-8")
    sozinho = types.ModuleType("numero_sozinho")
    exec(compile(baixado.text, "numero.py", "exec"), sozinho.__dict__)
    assert sozinho.analisar(ZERADOS["jfce"]) == numero.analisar(ZERADOS["jfce"])
    assert "numero.py" in datalake.PROGRAMAS and "/numero.py" in cliente.http.get("/llms.txt").text
    vistos: list[Any] = []
    monkeypatch.setattr(datalake, "_acesso", dict)
    monkeypatch.setattr(numero, "main", lambda argv, _h: vistos.append(argv) or 0)
    assert datalake.main(["numeros", "lista.csv", "--uf", "RN"]) == 0
    assert vistos == [["lista.csv", "--uf", "RN"]]


def test_o_job_roda_sem_o_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "coletor.py"
    monkeypatch.setattr(shutil, "which", lambda _nome: None)
    script.write_text('# /// script\n# dependencies = ["httpx>=0.27,<1"]\n# ///\nprint(1)\n')
    assert captura._executor(script) == [sys.executable]
    script.write_text("print(1)\n")
    assert captura._executor(script) == [sys.executable]
    script.write_text(
        '# /// script\n# dependencies = [\n#   "httpx",\n#   "nao-existe>=1",\n# ]\n# ///\n'
    )
    with pytest.raises(captura.Parar, match=r"coletor\.py pede nao-existe, .*Instale o uv"):
        captura._executor(script)
    monkeypatch.setattr(shutil, "which", lambda _nome: "/bin/uv")
    assert captura._executor(script) == captura.EXECUTOR


def test_o_ambiente_diz_o_que_o_job_faz(monkeypatch: pytest.MonkeyPatch) -> None:
    """O /api/run não passa argumento: só variáveis."""
    vistos: list[str] = []
    monkeypatch.setattr(captura, "rodar", lambda a, _h: vistos.append(a.acao) or 0)
    for nome in captura.NO_AMBIENTE:
        monkeypatch.delenv(f"DATALAKE_{nome.upper()}", raising=False)
    captura.main([])
    monkeypatch.setenv("DATALAKE_PROCESSOS", ZERADOS["tjrn"])
    captura.main([])
    captura.main(["--conferir"])
    captura.main(["capturar"])
    assert vistos == ["capturar", "consultar", "consultar", "capturar"]
