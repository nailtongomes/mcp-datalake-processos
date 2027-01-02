"""O acervo: a lista inteira a cada busca, o que mudou, a vigia de uma vez só e o comando que roda
só as buscas (D-362 a D-365)."""

from __future__ import annotations

import csv
import io
import json
import time
from datetime import date, timedelta
from typing import Any

import pytest

from datalake.api import captura

from .conftest import Cliente, cabecalho
from .test_autonomia import _cnj
from .test_captura import SCRIPT, Mundo, mundo  # noqa: F401
from .test_coletores import _salvar, sem_env  # noqa: F401
from .test_mcp import _ferramenta
from .test_oficina import _pedir
from .test_vigia_com_fim import _cliente, _do
from .test_vigias import CNPJ, A, B, _envelhecer, _pendentes, _vigiar
from .test_vigilancia import _mudar, _pedidos, _vigia

C = _cnj(777)
ATIVO = {"situacao": "ativo", "base": "Tramitando", "ultimo_movimento": "2026-12-01"}
BAIXADO = {"situacao": "encerrado", "base": "Baixado", "ultimo_movimento": "2026-12-20"}


@pytest.fixture
def privada(cliente: Cliente) -> Cliente:
    """O coletor da API privada, ao lado do diário que já vem no serviço."""
    busca = "uv run empresa_x.py --oab {valor} --desde {desde}"
    r = _salvar(
        cliente,
        "curador",
        pecas=["capa"],
        comando="uv run empresa_x.py {numero}",
        buscas={"oab": busca, "nome": "uv run empresa_x.py --nome {valor} --desde {desde}"},
    )
    assert r.status_code == 200, r.text
    return cliente


def _pedir_acervo(c: Cliente, **extra: Any) -> int:
    r = _vigiar(c, entrega="acervo", **extra)
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _contar(
    c: Cliente, codigo: int, achados: dict[str, Any], onde: str = "empresa_x", **extra: Any
) -> dict[str, Any]:
    situacoes = {n: s for n, s in achados.items() if s}
    corpo = {"coletor": onde, "numeros": list(achados), "situacoes": situacoes, **extra}
    r = c.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    assert r.status_code == 200, r.text
    c.processar()
    d: dict[str, Any] = r.json()
    return d


def _ver(c: Cliente, codigo: int, **filtro: Any) -> dict[str, Any]:
    r = c.http.get(f"/v1/vigias/{codigo}/acervo", headers=cabecalho("ia"), params=filtro)
    assert r.status_code == 200, r.text
    d: dict[str, Any] = r.json()
    return d


def _mudou(d: dict[str, Any]) -> dict[str, str]:
    return {i["numero"]: i["mudou"] for i in d["itens"] if i["mudou"]}


# --- A lista inteira, sem captura -------------------------------------------------------------


def test_acervo_nao_pede_captura_nenhuma(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada)
    r = _contar(privada, codigo, {A: ATIVO, B: BAIXADO, C: None})
    assert r["capturas_pedidas"] == 0 and r["novos"] == [A, B, C]
    assert _pedidos(privada, codigo) == set()
    assert privada.get("/v1/pedidos?limite=100", "ia").json()["pedidos"] == []
    d = _ver(privada, codigo)
    assert (d["total"], d["ativos"], d["encerrados"], d["nao_informados"]) == (3, 1, 1, 1)
    assert _mudou(d) == {}  # a primeira é o ponto de partida: nada é novidade


def test_toda_busca_pede_a_lista_inteira(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=30)
    [b] = _pendentes(privada)["buscas"]
    assert b["comando"] == "uv run empresa_x.py --oab RN1234"  # sem data: tudo o que a fonte tem
    assert b["desde"] is None and b["entrega"] == "acervo"
    _contar(privada, codigo, {A: ATIVO})
    assert _pendentes(privada)["buscas"] == []
    _envelhecer(privada, codigo, 31)
    assert _pendentes(privada)["buscas"][0]["comando"] == b["comando"]  # e não os últimos dias
    _pedir_acervo(privada, dias=30, desde="2015-01-01")
    [b] = _pendentes(privada)["buscas"]
    assert b["comando"].endswith("--desde 2015-01-01")


def test_o_diario_fica_de_fora_a_nao_ser_que_se_peca(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada)
    assert _vigia(privada, codigo)["coletores"] == ["empresa_x"]  # o djen só diz o que se publicou
    assert _pedir_acervo(privada, fontes=["djen"]) == codigo
    assert _vigia(privada, codigo)["coletores"] == ["djen"]


def test_convive_com_a_vigia_de_processo_novo(privada: Cliente) -> None:
    nova = _vigiar(privada, fontes=["empresa_x"]).json()["id"]
    codigo = _pedir_acervo(privada)
    assert codigo != nova
    buscas = _pendentes(privada)["buscas"]
    assert [b["id"] for b in buscas] == [nova, codigo] and not any(b["tambem"] for b in buscas)
    assert _contar(privada, codigo, {A: ATIVO})["tambem"] == []
    assert _vigia(privada, nova)["buscas"] == {}
    assert _mudar(privada, codigo, entrega="inicial").status_code == 409
    assert _mudar(privada, nova, entrega="acervo").status_code == 422
    r = privada.get(f"/v1/vigias/{nova}/acervo", "ia")
    assert r.status_code == 409 and "outro pedido" in r.text


# --- O que mudou ------------------------------------------------------------------------------


def test_diz_quem_entrou_encerrou_reabriu_e_sumiu(privada: Cliente) -> None:
    d, e = _cnj(778), _cnj(779)
    codigo = _pedir_acervo(privada, dias=30)
    _contar(privada, codigo, {A: ATIVO, B: BAIXADO, C: ATIVO, d: None})
    _contar(privada, codigo, {A: BAIXADO, B: ATIVO, d: None, e: ATIVO})
    visto = _ver(privada, codigo)
    assert _mudou(visto) == {A: "encerrou", B: "reabriu", C: "sumiu", e: "entrou"}
    assert visto["mudancas"] == {"entrou": 1, "encerrou": 1, "reabriu": 1, "sumiu": 1}
    assert visto["total"] == 4  # quem sumiu aparece, e não conta
    # Na busca seguinte, igual, nada é novidade, e quem sumiu sai da lista.
    _contar(privada, codigo, {A: BAIXADO, B: ATIVO, d: None, e: ATIVO})
    visto = _ver(privada, codigo)
    assert _mudou(visto) == {} and C not in {i["numero"] for i in visto["itens"]}
    # Com uma data, tudo o que mudou de lá para cá: serve ao relatório do mês.
    ontem = (date.today() - timedelta(days=2)).isoformat()
    assert len(_mudou(_ver(privada, codigo, desde=ontem))) == 4
    amanha = (date.today() + timedelta(days=2)).isoformat()
    assert _mudou(_ver(privada, codigo, desde=amanha)) == {}
    _contar(privada, codigo, {A: BAIXADO, B: ATIVO, C: ATIVO, d: None, e: ATIVO})
    assert _mudou(_ver(privada, codigo)) == {C: "entrou"}  # voltou a aparecer


def test_busca_que_falhou_nao_faz_ninguem_sumir(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=30)
    _contar(privada, codigo, {A: ATIVO, B: ATIVO})
    _contar(privada, codigo, {}, erro="HTTP 503 na página 2")
    d = _ver(privada, codigo)
    assert d["total"] == 2 and _mudou(d) == {}
    _contar(privada, codigo, {})  # esta deu certo, e não achou mais nada
    d = _ver(privada, codigo)
    assert d["total"] == 0 and _mudou(d) == {A: "sumiu", B: "sumiu"}


def test_lista_no_tamanho_maximo_nao_faz_ninguem_sumir(
    privada: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("datalake.acervo.MAX_ACHADOS", 2)
    codigo = _pedir_acervo(privada, dias=30)
    _contar(privada, codigo, {A: ATIVO})
    _contar(privada, codigo, {B: ATIVO, C: ATIVO})  # pode ter sido cortada no caminho
    d = _ver(privada, codigo)
    assert d["total"] == 3 and _mudou(d) == {B: "entrou", C: "entrou"}


def test_fonte_que_se_calou_nao_apaga_o_que_se_sabia(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=30)
    _contar(privada, codigo, {A: ATIVO})
    _contar(privada, codigo, {A: None})
    [i] = _ver(privada, codigo)["itens"]
    assert (i["situacao"], i["base"], i["mudou"]) == ("ativo", "Tramitando", None)
    _contar(privada, codigo, {A: BAIXADO})
    assert _mudou(_ver(privada, codigo)) == {A: "encerrou"}


def test_em_dois_lugares_vale_o_que_tramita_e_so_some_se_sumir_dos_dois(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=30, fontes=["empresa_x", "site_do_tribunal"])
    [b] = _pendentes(privada)["buscas_a_mao"]
    assert b["desde"] is None
    assert "a lista inteira" in _ferramenta(privada, "ia", "capturas_pendentes", buscas=True)
    _contar(privada, codigo, {A: BAIXADO, B: None})
    _contar(privada, codigo, {A: ATIVO}, "site_do_tribunal")
    itens = {i["numero"]: i for i in _ver(privada, codigo)["itens"]}
    assert itens[A]["situacao"] == "ativo" and itens[A]["onde"] == "empresa_x, site_do_tribunal"
    _contar(privada, codigo, {B: None})
    assert _mudou(_ver(privada, codigo)) == {}  # o outro lugar ainda o tem
    _contar(privada, codigo, {}, "site_do_tribunal")
    assert _mudou(_ver(privada, codigo)) == {A: "sumiu"}


def test_retirado_a_pedido_sai_do_acervo_e_nao_volta(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=30)
    _contar(privada, codigo, {A: ATIVO, B: ATIVO})
    corpo = {"motivo": "pedido do titular", "aplicar": True}
    r = privada.post(f"/v1/entidades/{A}/retirar", "curador", json=corpo)
    assert r.status_code == 200, r.text
    assert [i["numero"] for i in _ver(privada, codigo)["itens"]] == [B]
    _contar(privada, codigo, {A: ATIVO, B: ATIVO})
    d = _ver(privada, codigo)
    assert [i["numero"] for i in d["itens"]] == [B] and _mudou(d) == {}


# --- Uma vez, ou na frequência contratada ------------------------------------------------------


def test_sem_dias_o_acervo_e_de_uma_vez(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada)
    v = _vigia(privada, codigo)
    assert v["uma_vez"] and v["estado"] == "ativa"
    _contar(privada, codigo, {}, erro="token vencido")
    assert _vigia(privada, codigo)["estado"] == "ativa"  # só termina quando dá certo
    _contar(privada, codigo, {A: ATIVO})
    v = _vigia(privada, codigo)
    assert v["estado"] == "encerrada" and not v["atrasada"]
    _envelhecer(privada, codigo, 400)
    assert _pendentes(privada)["buscas"] == []
    # Pedir de novo, meses depois, compara com a anterior.
    time.sleep(0.01)
    assert _pedir_acervo(privada) == codigo
    v = _vigia(privada, codigo)
    assert v["estado"] == "ativa" and not v["atrasada"]
    assert len(_pendentes(privada)["buscas"]) == 1
    _contar(privada, codigo, {A: BAIXADO, B: ATIVO})
    assert _mudou(_ver(privada, codigo)) == {A: "encerrou", B: "entrou"}
    # Retomar é o mesmo; dizer os dias a torna recorrente.
    time.sleep(0.01)
    assert _mudar(privada, codigo, pausar=False).json()["estado"] == "ativa"
    assert len(_pendentes(privada)["buscas"]) == 1
    _contar(privada, codigo, {A: BAIXADO, B: ATIVO})
    r = _mudar(privada, codigo, dias=90).json()
    assert r["estado"] == "ativa" and not r["uma_vez"] and r["dias"] == 90


def test_uma_vez_espera_dar_certo_em_cada_lugar(privada: Cliente) -> None:
    """A migração de uma carteira: vale também para a vigia de processo novo (issue 165)."""
    codigo = _vigiar(privada, uma_vez=True, desde="2020-01-01").json()["id"]
    assert {b["coletor"]["nome"] for b in _pendentes(privada)["buscas"]} == {"djen", "empresa_x"}
    _contar(privada, codigo, {A: None}, "djen")
    assert [b["coletor"]["nome"] for b in _pendentes(privada)["buscas"]] == ["empresa_x"]
    assert _vigia(privada, codigo)["estado"] == "ativa"
    _contar(privada, codigo, {A: None})
    assert _vigia(privada, codigo)["estado"] == "encerrada"


def test_a_frequencia_vai_ate_um_ano(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=365)
    _contar(privada, codigo, {A: ATIVO})
    _envelhecer(privada, codigo, 364)
    assert _pendentes(privada)["buscas"] == []
    _envelhecer(privada, codigo, 365)
    assert len(_pendentes(privada)["buscas"]) == 1
    assert _vigiar(privada, entrega="acervo", dias=366).status_code == 422


def test_cada_cliente_recebe_na_frequencia_que_contratou(privada: Cliente) -> None:
    """Uma consulta serve aos dois quando vence para os dois; fora disso, só a quem venceu."""
    a, b = _cliente(privada, "silva"), _cliente(privada, "souza")
    todo_dia = _do(privada, a, "RN1234", entrega="acervo", dias=1)["id"]
    mensal = _do(privada, b, "RN1234", entrega="acervo", dias=30)["id"]
    [busca] = _pendentes(privada)["buscas"]
    assert [x["id"] for x in busca["tambem"]] == [mensal]
    assert _contar(privada, todo_dia, {A: ATIVO})["tambem"] == [mensal]
    _envelhecer(privada, todo_dia, 2)
    _envelhecer(privada, mensal, 2)
    [busca] = _pendentes(privada)["buscas"]
    assert busca["id"] == todo_dia and busca["tambem"] == []
    assert _contar(privada, todo_dia, {A: ATIVO, B: ATIVO})["tambem"] == []
    assert _ver(privada, todo_dia)["total"] == 2 and _ver(privada, mensal)["total"] == 1


# --- O cliente ---------------------------------------------------------------------------------


def test_o_cliente_pede_e_ve_so_o_dele(privada: Cliente) -> None:
    a, b = _cliente(privada, "silva"), _cliente(privada, "souza")
    v = _do(privada, a, "RN1234", entrega="acervo")
    assert v["estado"] == "ativa" and v["uma_vez"] and v["busca_automatica"]
    _contar(privada, v["id"], {A: ATIVO})
    rota = f"/v1/vigias/{v['id']}/acervo"
    r = privada.http.get(rota, headers=a["cab"])
    assert r.status_code == 200 and r.json()["ativos"] == 1, r.text
    assert "empresa_x" not in r.text  # onde se pesquisa é assunto da equipe
    assert privada.http.get(rota, headers=b["cab"]).status_code == 404
    [dele] = privada.http.get("/v1/vigias", headers=a["cab"]).json()["itens"]
    assert dele["estado"] == "encerrada" and "unica_em" not in dele


def test_os_limites_do_cliente_valem_no_acervo(privada: Cliente) -> None:
    a = _cliente(privada, "silva")
    livres = privada.servicos.settings.vigias_por_cliente
    codigos = [
        _do(privada, a, f"RN{1000 + i}", entrega="acervo", uma_vez=True)["id"]
        for i in range(livres)
    ]
    assert _do(privada, a, "RN2000", entrega="acervo")["estado"] == "em_analise"
    # A que rodou a sua vez só abre vaga no dia seguinte: senão o limite não limitaria nada.
    _contar(privada, codigos[0], {A: ATIVO})
    assert _do(privada, a, "RN2001", entrega="acervo")["estado"] == "em_analise"
    _envelhecer(privada, codigos[0], 2)
    assert _do(privada, a, "RN2002", entrega="acervo")["estado"] == "ativa"


def test_acervo_grande_demais_espera_a_equipe(
    privada: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(privada.servicos.settings, "vigia_processos_sem_aprovacao", 1)
    a = _cliente(privada, "silva")
    codigo = _do(privada, a, "RN1234", entrega="acervo")["id"]
    assert _contar(privada, codigo, {A: ATIVO, B: ATIVO})["suspensa"]
    assert _vigia(privada, codigo)["estado"] == "em_analise" and _ver(privada, codigo)["total"] == 0
    r = privada.post(f"/v1/vigias/{codigo}/decidir", "curador", json={"acao": "aprovar"})
    assert r.status_code == 200
    _contar(privada, codigo, {A: ATIVO, B: ATIVO})
    d = _ver(privada, codigo)
    assert d["total"] == 2 and _mudou(d) == {}


# --- A planilha e o MCP -------------------------------------------------------------------------


def test_a_planilha_traz_tudo_numa_lista_so(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, dias=30)
    _contar(privada, codigo, {A: ATIVO, B: ATIVO, C: None})
    formula = {"situacao": "encerrado", "base": '=HYPERLINK("x")'}
    _contar(privada, codigo, {A: ATIVO, B: formula, C: None})
    r = privada.get(f"/v1/vigias/{codigo}/acervo?formato=csv", "ia")
    assert 'filename="acervo-rn1234.csv"' in r.headers["content-disposition"]
    linhas = list(csv.DictReader(io.StringIO(r.text.removeprefix("\ufeff")), delimiter=";"))
    vistas = [(x["Processo"], x["Situação"], x["O que mudou"]) for x in linhas]
    assert vistas == [(A, "ativo", ""), (C, "não informado", ""), (B, "encerrado", "encerrou")]
    assert linhas[0]["Último movimento"] == "2026-12-01"
    assert linhas[2]["De onde saiu a situação"].startswith("'=")  # não vira fórmula


def test_no_mcp_pede_ve_e_recebe_so_as_buscas(privada: Cliente) -> None:
    _pedir(privada, (A, "movimentos"))
    texto = _ferramenta(
        privada, "ia", "vigiar", alvo="RN1234", etiqueta="carteira_teste", entrega="acervo"
    )
    assert "uma vez" in texto and "acervo" in texto
    [b] = _pendentes(privada)["buscas"]
    assert "ainda sem busca" in _ferramenta(privada, "ia", "vigiar", ver=b["id"])
    so_buscas = _ferramenta(privada, "ia", "capturas_pendentes", buscas=True)
    assert "capturar --buscas" in so_buscas and b["comando"] in so_buscas
    assert "em aberto" not in so_buscas and A not in so_buscas
    _contar(privada, b["id"], {A: ATIVO})
    visto = _ferramenta(privada, "ia", "vigiar", ver=b["id"])
    assert "1 ativo(s)" in visto and "formato=csv" in visto and "O que mudou: nada" in visto
    assert "Nenhuma busca por fazer" in _ferramenta(
        privada, "ia", "capturas_pendentes", buscas=True
    )


# --- O programa: a fila inteira com um comando ---------------------------------------------------

# A API privada de mentira: uma linha por processo, com a resposta crua.
API = """
import json, os, pathlib, sys
with open(os.environ["DIARIO"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
for d in json.loads(pathlib.Path("resposta.json").read_text()):
    print(json.dumps({"fonte": "apicnj", "entidade": d["numeroProcesso"], "tipo": "captura",
                      "conteudo": [d]}))
sys.exit(pathlib.Path("pela-metade").exists())
"""


def _da_api(numero: str, **extra: Any) -> dict[str, Any]:
    tramitacao = {
        "grau": {"sigla": "G1"},
        "classe": [{"codigo": 7, "descricao": "Procedimento Comum Cível"}],
        "orgaoJulgador": {"id": 77, "nome": "3ª Vara Cível de Natal"},
    }
    return {
        "numeroProcesso": numero,
        "siglaTribunal": "TJRN",
        "dataHoraUltimoMovimento": "2026-11-30T10:00:00",
        "tramitacoes": [tramitacao],
        **extra,
    }


def test_um_comando_esvazia_as_buscas_e_deixa_os_pedidos(
    mundo: Mundo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    c = mundo.cliente
    r = _salvar(
        c,
        "curador",
        codigo=API,
        pecas=["capa", "movimentos"],
        comando="uv run empresa_x.py {numero}",
        buscas={"oab": "uv run empresa_x.py --oab {valor} --desde {desde}"},
    )
    assert r.status_code == 200, r.text
    resposta = mundo.pasta / "resposta.json"
    dados = [_da_api(A, situacaoAtual="Tramitando"), _da_api(B, situacaoAtual="Baixado")]
    resposta.write_text(json.dumps([*dados, _da_api(C)]))
    _pedir(c, (_cnj(780), "movimentos"))
    codigo = _pedir_acervo(c, dias=30)
    assert mundo.rodar("--buscas", "--conferir") == 0
    assert "--oab RN1234" in capsys.readouterr().out and mundo.rodou == []
    assert mundo.rodar("--buscas") == 0
    assert mundo.rodou == ["--oab RN1234"] and mundo.abertos() == 1  # o pedido continua lá
    d = _ver(c, codigo)
    assert (d["ativos"], d["encerrados"], d["nao_informados"]) == (1, 1, 1)
    do_a = next(i for i in d["itens"] if i["numero"] == A)
    assert do_a["base"] == "Tramitando" and do_a["ultimo_movimento"] == "2026-11-30"
    assert do_a["tribunal"] == "TJRN" and do_a["orgao_julgador"] == "3ª Vara Cível de Natal"
    assert mundo.rodar("--buscas") == 0 and len(mundo.rodou) == 1  # nada venceu
    # Cortada no meio (o teto de consultas, o token): entrega o que veio, e ninguém some.
    _envelhecer(c, codigo, 31)
    resposta.write_text(json.dumps(dados[:1]))
    (mundo.pasta / "pela-metade").touch()
    assert mundo.rodar("--buscas") == 1
    d = _ver(c, codigo)
    assert d["total"] == 3 and _mudou(d) == {} and len(_pendentes(c)["buscas"]) == 1
    (mundo.pasta / "pela-metade").unlink()
    assert mundo.rodar("--buscas") == 0
    assert _mudou(_ver(c, codigo)) == {B: "sumiu", C: "sumiu"}
    assert c.get("/v1/pedidos?limite=100", "ia").json()["pedidos"][1:] == []


def test_buscas_nao_combina_com_filtro_de_pedido(mundo: Mundo) -> None:  # noqa: F811
    assert mundo.rodar("--buscas", "--peca", "capa") == 2


def _lida(conteudo: Any, **linha: Any) -> tuple[Any, Any]:
    s = captura.situacao({"entidade": A, "conteudo": conteudo, **linha})
    return s.get("situacao"), s.get("base")


@pytest.mark.parametrize(
    ("dito", "situacao"),
    [
        ("Tramitando", "ativo"),
        ("Em andamento", "ativo"),
        ("SUSPENSO", "ativo"),
        ("Arquivado provisoriamente", "ativo"),
        ("Desarquivado", "ativo"),
        ("Reativado", "ativo"),
        ("Julgado", "ativo"),
        ("Ativo", "ativo"),
        ("Inativo", "encerrado"),
        ("Baixado", "encerrado"),
        ("Baixa Definitiva", "encerrado"),
        ("Arquivado definitivamente", "encerrado"),
        ("Extinto", "encerrado"),
        ("Situação 42", None),  # não se adivinha: fica o que a fonte escreveu, para conferir
    ],
)
def test_le_a_situacao_que_a_fonte_escreveu(dito: str, situacao: str | None) -> None:
    assert _lida({"situacaoAtual": dito}) == (situacao, dito)
    assert _lida([{"tramitacaoAtual": {"situacao": {"descricao": dito}}}]) == (situacao, dito)
    assert _lida({}, situacao=dito) == (situacao, dito)  # o script pode dizer na própria linha


def test_sem_a_situacao_escrita_vale_a_baixa_e_depois_a_marca() -> None:
    baixa = {"ultimoMovimento": {"descricao": "Baixa Definitiva", "dataHora": "2026-10-05T08:00"}}
    visto = captura.situacao({"entidade": A, "conteudo": {"tramitacaoAtual": baixa}})
    assert visto == {
        "situacao": "encerrado",
        "base": "último movimento: Baixa Definitiva",
        "ultimo_movimento": "2026-10-05",
    }
    # A baixa é mais forte do que a marca da tramitação.
    assert _lida({"tramitacaoAtual": {**baixa, "ativo": True}})[0] == "encerrado"
    juntada = {"ultimoMovimento": {"descricao": "Juntada de Petição"}}
    assert _lida({"tramitacaoAtual": juntada}) == (None, None)
    marca = _lida({"tramitacaoAtual": {**juntada, "ativo": True}})
    assert marca == ("ativo", "tramitação marcada como ativa")
    duas = [{"situacao": "Baixado"}, {"situacao": "Em grau de recurso, em andamento"}]
    assert _lida({"tramitacoes": duas})[0] == "ativo"  # basta uma tramitando
    assert _lida({"tramitacoes": [{"ativo": False}, {"ativo": False}]})[0] == "encerrado"


@pytest.mark.parametrize("conteudo", [None, "texto", [], [{}, {}], {"tramitacoes": "x"}, {"a": 1}])
def test_resposta_estranha_fica_sem_situacao(conteudo: Any) -> None:
    assert captura.situacao({"entidade": A, "conteudo": conteudo}) == {}
    assert captura.situacao({"entidade": A, "conteudo": {"dataHoraUltimoMovimento": "ontem"}}) == {}


def test_cnpj_sem_coletor_de_cnpj_vai_pela_razao_social(privada: Cliente) -> None:
    codigo = _pedir_acervo(privada, alvo=CNPJ, empresa="EMPRESA EXEMPLO LTDA")
    [b] = _pendentes(privada)["buscas"]
    assert b["id"] == codigo and b["pelo_nome"] == "EMPRESA EXEMPLO LTDA"
    assert b["comando"] == 'uv run empresa_x.py --nome "EMPRESA EXEMPLO LTDA"'
