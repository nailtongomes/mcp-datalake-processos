"""Da produção para o repositório (D-139): o parser vem com casos de teste sem dado real."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from datalake import cli, promover
from datalake.anonimizar import Anonimizador, conferir, dados_que_parecem_reais, nomes_em
from datalake.chaves import problema_cnj
from datalake.desenvolvimento import ErroAmostras

from .conftest import FIXTURES, PACOTE, Cliente
from .test_amostras import OUTRO, _baixar, producao  # noqa: F401
from .test_esteira import CNJ, HTML_NOVO, SCRIPT_NOVO

REAL = """<html><title>Consulta</title><b>Processo 0801234-12.2024.8.20.0001</b>
Autora: Maria Quitéria   dos Anjos, CPF 111.444.777-35, RG nº 1.234.567, nascida em 03/04/1975,
CEP 59.012-345, (84) 98765-4321, quiteria@gmail.com. R&eacute;: BANCO DO SERTÃO S/A
(CNPJ 12.345.678/0001-95). Adv. JOS&Eacute; PEREIRA NETO (OAB/RN 4.321 e RN4321).
MARIA QUITÉRIA DOS ANJOS reside em Natal. Referência: 08012341220248200001.
Assinado eletronicamente por: CLÓVIS BEVILÁQUA FILHO em 2026. Réu: Município de Natal.</html>"""


def test_troca_o_que_e_pessoal_e_guarda_a_forma() -> None:
    a = Anonimizador(["MARIA QUITERIA DOS ANJOS", "Banco do Sertão S/A", "Jose Pereira Neto"])
    t = a.texto(REAL)
    for real in ("quit", "sertão", "pereira", "clóvis", "111.444", "12.345.678", "4321", "4.321"):
        assert real not in t.lower(), real
    for real in ("1.234.567", "1975", "59.012", "98765", "gmail", "0801234"):
        assert real not in t, real
    assert not dados_que_parecem_reais(t)
    # A forma fica: é ela que o parser lê. O mesmo dado vira sempre o mesmo valor.
    assert t.count("Pessoa Teste A") == 1 and t.count("PESSOA TESTE A") == 1
    assert "EMPRESA TESTE B LTDA" in t and "PESSOA TESTE C" in t and "Município de Natal" in t
    [com_mascara] = re.findall(r"\d{7}-\d{2}\.2024\.8\.20\.0001", t)
    assert problema_cnj(com_mascara) is None and re.sub(r"\D", "", com_mascara) in t
    assert "OAB/RN 9.001 e RN9001" in t and "RG nº 0.000.000" in t and "01/01/1980" in t


def test_em_json_o_campo_diz_o_que_e() -> None:
    a = Anonimizador(["Maria Quitéria dos Anjos"])
    d = a.dados(
        {
            "numeroProcesso": "08012341220248200001",
            "id": 123456,
            "polos": [{"nome": "MARIA QUITÉRIA DOS ANJOS", "cpf": 11144477735, "email": "a@b.co"}],
            "advogado": {"numero_oab": "4321", "uf_oab": "RN", "endereco": "Rua Tal, 5"},
            "sigiloso": False,
            "dataHora": "20260414000000",
            "valor": 1500.5,
        }
    )
    assert (
        d["dataHora"] == "20260414000000"
        and d["id"] == 123456
        and d["sigiloso"] is False
        and d["valor"] == 1500.5
    )
    assert d["polos"][0]["nome"] == "PESSOA TESTE A" and d["polos"][0]["cpf"] == 1
    assert d["advogado"] == {
        "numero_oab": "9001",
        "uf_oab": "RN",
        "endereco": "RUA DE TESTE, 1",
    }
    assert d["polos"][0]["email"] == "teste@exemplo.com.br" and len(d["numeroProcesso"]) == 20


def test_o_que_sobrou_com_cara_de_nome_e_listado() -> None:
    assert conferir("Falou com Tarcísio Gurgel sobre Ação Cível", {"acao", "civel"}) == [
        "Tarcísio Gurgel"
    ]


def test_anonimizar_nao_atrapalha_nenhum_parser(tmp_path: Path) -> None:
    """Cada caso do repositório, anonimizado, continua sendo lido pelo mesmo parser."""
    from datalake.biblioteca import carregar, fixtures
    from datalake.executor import Executor

    bib = carregar([PACOTE])

    async def rodar() -> list[str]:
        executor, ruins = Executor(2, 10), []
        try:
            for fx in fixtures(bib):
                a = Anonimizador(nomes_em(fx.esperado))
                cru = fx.caminho.read_text(encoding="utf-8")
                novo = (
                    json.dumps(a.dados(json.loads(cru))) if fx.formato == "json" else a.texto(cru)
                )
                tipo = bib.scripts[fx.script].tipo
                # Um formato pode ter dois leitores, e o mais específico ganha: vale o do original.
                antes = await promover._rodar(bib, executor, tipo, fx.formato, cru)
                r = await promover._rodar(bib, executor, tipo, fx.formato, novo)
                if r.motivo or not r.script or r.script != antes.script:
                    ruins.append(f"{fx.script}/{fx.caso}: {r.motivo} {r.erro}")
        finally:
            executor.fechar()
        return ruins

    assert asyncio.run(rodar()) == []


# --- Do pacote de amostras ao repositório ---------------------------------------------------


@pytest.fixture
def pacote_baixado(producao: Cliente, tmp_path: Path) -> Path:  # noqa: F811
    producao.enviar(f"eproc:{CNJ}:capa", HTML_NOVO)
    producao.processar()
    return _baixar(producao, tmp_path / "amostras")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    destino = tmp_path / "repo" / "juridico"
    shutil.copytree(PACOTE, destino)
    return destino


def _promover(pacote: Path, repo: Path, nome: str = "capa_nova", **extra: Any) -> dict[str, Any]:
    return asyncio.run(promover.promover(pacote, repo, nome, **extra))


def test_traz_o_parser_e_um_caso_que_passa(pacote_baixado: Path, repo: Path) -> None:
    r = _promover(pacote_baixado, repo)
    assert (repo / "scripts/capa_nova.py").read_text() == SCRIPT_NOVO
    assert r["de"] is None and not r["falhas"] and r["testes"] > 30
    [caso] = r["casos"]  # a segunda captura não exercita nada a mais
    texto = caso["arquivo"].read_text()
    esperado = (repo / "fixtures/capa_nova/caso_producao_1.esperado.json").read_text()
    assert CNJ not in texto + esperado and OUTRO not in texto + esperado
    assert "Os " in promover.texto(r) and "público" in promover.texto(r)
    with pytest.raises(ErroAmostras, match="já está no repositório"):
        _promover(pacote_baixado, repo)


def test_nao_passa_por_cima_do_que_o_repositorio_tem(pacote_baixado: Path, repo: Path) -> None:
    mais_novo = re.sub(r"VERSAO = \d+", "VERSAO = 9", SCRIPT_NOVO)
    (repo / "scripts/capa_nova.py").write_text(mais_novo)
    with pytest.raises(ErroAmostras, match="VERSAO 10"):
        _promover(pacote_baixado, repo)
    assert (repo / "scripts/capa_nova.py").read_text() == mais_novo
    assert not (repo / "fixtures/capa_nova").exists()


def test_diz_o_que_so_existe_na_producao(pacote_baixado: Path, repo: Path) -> None:
    with pytest.raises(ErroAmostras, match="Só existem lá: capa_nova"):
        _promover(pacote_baixado, repo, "inexistente")


def test_caso_aprovado_que_muda_e_apontado(pacote_baixado: Path, repo: Path) -> None:
    """O parser novo lê diferente um caso daqui: aparece, e o caso não é tocado."""
    pasta = repo / "fixtures/capa_nova"
    pasta.mkdir()
    (repo / "scripts/capa_nova.py").write_text(SCRIPT_NOVO)
    [na_producao] = (pacote_baixado / "biblioteca").rglob("capa_nova.py")
    na_producao.write_text(SCRIPT_NOVO.replace("VERSAO = 1", "VERSAO = 2"))
    (pasta / "caso_antigo.html").write_text(HTML_NOVO)
    (pasta / "caso_antigo.esperado.json").write_text('{"numero": "x"}')
    r = _promover(pacote_baixado, repo)
    assert (r["de"], r["para"]) == (1, 2)
    assert [f["caso"] for f in r["falhas"]] == ["capa_nova/caso_antigo"]
    assert (pasta / "caso_antigo.esperado.json").read_text() == '{"numero": "x"}'
    assert "caso_antigo" in promover.texto(r)


def test_pela_linha_de_comando(
    pacote_baixado: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from datalake.config import Settings

    monkeypatch.setattr(cli, "get_settings", lambda: Settings(pacotes=[repo]))
    args = ["amostras", "promover", "capa_nova", "--pasta", str(pacote_baixado)]
    assert cli.main(args) == 0
    assert "novo aqui" in capsys.readouterr().out
    assert cli.main(args) == 2


def test_as_fixtures_do_repositorio_nao_mudaram_de_lugar() -> None:
    assert FIXTURES == PACOTE / "fixtures"
