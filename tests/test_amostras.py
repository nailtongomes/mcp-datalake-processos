"""Amostras da produção no ambiente de desenvolvimento, do link à comparação (D-120)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import subprocess
import time
import zipfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from datalake import amostras, cli, desenvolvimento
from datalake.api.app import create_app
from datalake.schema import links_amostras

from .conftest import FIXTURES, PACOTE, Cliente, cabecalho
from .test_esteira import CAPA, CNJ, HTML, HTML_NOVO, SCRIPT_NOVO

OUTRO = "0805678-25.2023.8.20.0001"


@pytest.fixture
def producao(cliente: Cliente, settings: Any) -> Cliente:
    """Uma base com ficha, pendência e um script que só existe nela, como na produção."""
    local = settings.pacote_local / "scripts"
    local.mkdir(parents=True)
    (local / "capa_nova.py").write_text(SCRIPT_NOVO, encoding="utf-8")
    cliente.http.portal.call(cliente.servicos.recarregar_biblioteca)  # type: ignore[union-attr]
    cliente.enviar(CAPA, HTML, etiquetas="carteira_x")
    cliente.enviar(f"eproc:{OUTRO}:capa", HTML_NOVO.replace(CNJ, OUTRO))
    cliente.enviar(f"n8n:{OUTRO}:captura", '{"nada": "reconhece"}')
    cliente.processar()
    return cliente


def _link(cliente: Cliente, horas: int = 24) -> str:
    r = cliente.post("/v1/amostras/links", json={"horas": horas})
    assert r.status_code == 201, r.text
    return "http://testserver" + str(r.json()["caminho"])


def _baixar(cliente: Cliente, pasta: Path, link: str | None = None) -> Path:
    def repassar(r: httpx.Request) -> httpx.Response:
        x = cliente.http.get(
            r.url.raw_path.decode(), headers={"Authorization": r.headers["authorization"]}
        )
        return httpx.Response(x.status_code, content=x.content)

    http = httpx.Client(transport=httpx.MockTransport(repassar))
    return desenvolvimento.baixar(link or _link(cliente), pasta, http)


@pytest.fixture
def pacote_baixado(producao: Cliente, tmp_path: Path) -> Path:
    return _baixar(producao, tmp_path / "amostras")


def _comparar(pacote: Path, *pacotes: Path) -> dict[str, Any]:
    return asyncio.run(desenvolvimento.comparar(pacote, list(pacotes), processos=1))


# --- O link ---------------------------------------------------------------------------------


def test_link_so_do_curador_e_so_para_o_pacote(producao: Cliente) -> None:
    for papel in ("ia", "robo", "leitor_a", "supervisor"):
        assert producao.post("/v1/amostras/links", papel, json={}).status_code == 403
        assert producao.get("/v1/amostras/pacote", papel).status_code == 403
    chave = _link(producao).partition("#")[2]
    cab = {"Authorization": f"Bearer {chave}"}
    for rota in ("/v1/entidades", "/v1/quem-sou", "/v1/coletores", "/v1/amostras", "/v1/auditoria"):
        assert producao.http.get(rota, headers=cab).status_code == 401
    assert producao.http.post("/mcp", headers=cab, json={}).status_code == 401
    r = producao.http.get("/v1/amostras/pacote")
    assert r.status_code == 401 and "#" in r.json()["detail"]


def test_link_guarda_so_o_resumo_conta_usos_e_revoga(producao: Cliente) -> None:
    link = _link(producao)
    chave = link.partition("#")[2]
    cab = {"Authorization": f"Bearer {chave}"}
    assert producao.http.get("/v1/amostras/pacote", headers=cab).status_code == 200
    (item,) = producao.get("/v1/amostras/links").json()["links"]
    assert item["usos"] == 1 and item["ultimo_uso"] and chave not in json.dumps(item)
    banco = producao.servicos.settings.arquivo_banco
    assert banco is not None and chave.encode() not in banco.read_bytes()
    (feito,) = producao.get("/v1/auditoria?acao=baixar_amostras").json()["itens"]
    assert feito["quem"] == f"link:{item['id']}"
    assert producao.post(f"/v1/amostras/links/{item['id']}/revogar").status_code == 200
    assert producao.post(f"/v1/amostras/links/{item['id']}/revogar").status_code == 404
    assert producao.http.get("/v1/amostras/pacote", headers=cab).status_code == 401
    assert producao.get("/v1/amostras/links").json()["links"] == []


def test_link_vencido_diz_o_que_fazer(producao: Cliente, tmp_path: Path) -> None:
    link = _link(producao)

    async def vencer() -> None:
        async with producao.servicos.db.escrita() as conn:
            await conn.execute(update(links_amostras).values(expira=time.time() - 1))

    producao.http.portal.call(vencer)  # type: ignore[union-attr]
    with pytest.raises(desenvolvimento.ErroAmostras, match="link vencido: gere outro"):
        _baixar(producao, tmp_path / "amostras", link)
    assert not list((tmp_path / "amostras").iterdir())  # nada pela metade


@pytest.mark.parametrize("link", ["https://dl.exemplo/v1/amostras/pacote", "#dla_x", ""])
def test_link_incompleto(link: str, tmp_path: Path) -> None:
    with pytest.raises(desenvolvimento.ErroAmostras, match="incompleto"):
        desenvolvimento.baixar(link, tmp_path)


def test_link_sem_https_e_recusado(tmp_path: Path) -> None:
    with pytest.raises(desenvolvimento.ErroAmostras, match="https"):
        desenvolvimento.baixar("http://dl.exemplo/v1/amostras/pacote#dla_x", tmp_path)


# --- O pacote -------------------------------------------------------------------------------


def _linhas(pacote: Path, sql: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(pacote / "datalake.db")
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_pacote_traz_os_processos_inteiros_e_sem_mascara(
    producao: Cliente, pacote_baixado: Path
) -> None:
    m = desenvolvimento.ler_manifesto(pacote_baixado)
    assert (m["processos"], m["processos_na_base"]) == (2, 2)
    assert m["capturas"] == m["capturas_com_conteudo"] == 3
    assert m["pacote_local"] == "pacote-local" and m["migration"] == "0013"
    assert {c["script"] for c in m["cobertura"]} == {"pje_capa_html", "capa_nova", None}
    ficha = producao.get(f"/v1/entidades/{CNJ}").json()["consolidado"]
    ((la,),) = _linhas(
        pacote_baixado, f"SELECT consolidado FROM entidades WHERE entidade = '{CNJ}'"
    )
    assert json.loads(la) == ficha
    assert _linhas(pacote_baixado, "SELECT etiqueta FROM etiquetas") == [("carteira_x",)]
    # Nada sobrou no volume da produção.
    assert not list(producao.servicos.settings.data_dir.glob(f"{amostras.PREFIXO}*"))


def test_acesso_e_auditoria_ficam_de_fora(producao: Cliente, tmp_path: Path) -> None:
    producao.post("/v1/compartilhamentos", json={"cliente": "acme", "acesso": "geral"})
    producao.http.put(
        "/v1/coletores/meu",
        json={"codigo": "x = 1", "descricao": "meu script", "acesso": "publica"},
        headers=cabecalho("curador"),
    )
    pacote = _baixar(producao, tmp_path / "amostras")
    for tabela in amostras.FORA:
        assert _linhas(pacote, f"SELECT count(*) FROM {tabela}") == [(0,)], tabela
    # Tabela nova precisa de uma decisão: entra no pacote ou fica de fora.
    from datalake.schema import metadata

    copiadas = {*amostras.POR_PROCESSO, "conteudos", "scripts", "grupos", "referencias"}
    assert {t.name for t in metadata.sorted_tables} == copiadas | set(amostras.FORA)


def test_escolhe_por_variedade_e_por_numero(producao: Cliente) -> None:
    for i in range(1, 6):  # cinco capas iguais na forma: bastam as mais novas
        producao.enviar(f"tjrn-pje-1g:000000{i}-0{i}.2024.8.20.0001:capa", f"texto solto {i}")

    def manifesto(**filtros: Any) -> dict[str, Any]:
        r = producao.get("/v1/amostras/pacote", params=filtros)
        assert r.status_code == 200, r.text
        dados: dict[str, Any] = json.loads(
            zipfile.ZipFile(BytesIO(r.content)).read("manifesto.json")
        )
        return dados

    m = manifesto(por_formato=1)
    assert m["processos"] == 3 and m["processos_na_base"] == 7
    texto = next(c for c in m["cobertura"] if c["formato"] == "texto")
    assert (texto["na_base"], texto["no_pacote"]) == (5, 1)
    assert manifesto(processos=1)["processos"] == 1
    assert manifesto(numeros=OUTRO.replace("-", "").replace(".", ""))["capturas"] == 2
    r = producao.get("/v1/amostras/pacote", params={"numeros": "0000009-09.2024.8.20.0001"})
    assert r.status_code == 404


def test_limite_de_tamanho_e_arquivo_frio(producao: Cliente, tmp_path: Path) -> None:
    s = producao.servicos.settings
    r = amostras.recortar(s, tmp_path / "pequeno.db", [], max_bytes=600)
    assert r["fora_por_tamanho"] >= 1 and r["capturas"] == 3
    assert r["capturas_com_conteudo"] == 3 - r["fora_por_tamanho"]
    # Corpo que a retenção já tirou do banco vem do arquivo frio.
    banco = s.arquivo_banco
    assert banco is not None
    frio = tmp_path / "frio"
    with sqlite3.connect(banco) as conn:
        for hash_, compressao, corpo in conn.execute(
            "SELECT hash, compressao, corpo FROM conteudos"
        ):
            amostras.arquivo_frio.guardar(frio, hash_, corpo, compressao)
        conn.execute("DELETE FROM conteudos")
    conn.close()
    sem = amostras.recortar(s, tmp_path / "sem.db", [CNJ])
    com = amostras.recortar(s.model_copy(update={"arquivo_frio": frio}), tmp_path / "com.db", [CNJ])
    assert (sem["capturas_com_conteudo"], com["capturas_com_conteudo"]) == (0, 1)


# --- Do lado de quem desenvolve ---------------------------------------------------------------


def test_nao_baixa_para_dentro_do_git(producao: Cliente, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("amostras/\n", encoding="utf-8")
    with pytest.raises(desenvolvimento.ErroAmostras, match="dados reais"):
        _baixar(producao, repo / "dados")
    assert not (repo / "dados").exists()
    assert (_baixar(producao, repo / "amostras") / "datalake.db").is_file()


def test_comparar_mostra_o_script_que_so_a_producao_tem(pacote_baixado: Path) -> None:
    antes = (pacote_baixado / "datalake.db").read_bytes()
    r = _comparar(pacote_baixado, PACOTE)
    assert r["regressao"] and r["capturas"]["contagem"] == {"igual": 1, "ignorado": 1, "piorou": 1}
    (so_la,) = r["so_na_producao"]
    assert so_la["script"] == "capa_nova" and Path(so_la["arquivo"]).read_text() == SCRIPT_NOVO
    assert r["fichas"] == {"total": 2, "mudaram": 0, "perdeu_dado": 0, "exemplos": []}
    texto = desenvolvimento.texto(r)
    assert texto.startswith("REGRESSÃO") and "Só na produção: capa_nova@" in texto
    assert (pacote_baixado / "datalake.db").read_bytes() == antes


@pytest.fixture
def daqui(tmp_path: Path) -> Path:
    """O pacote do repositório já com o script que faltava."""
    destino = tmp_path / "daqui" / "juridico"
    shutil.copytree(PACOTE, destino)
    (destino / "scripts" / "capa_nova.py").write_text(SCRIPT_NOVO, encoding="utf-8")
    return destino


def _mexer(pacote: Path, script: str, troca: Callable[[str], str]) -> None:
    arquivo = pacote / "scripts" / f"{script}.py"
    velho = arquivo.read_text(encoding="utf-8")
    novo = troca(velho)
    assert novo != velho
    arquivo.write_text(novo, encoding="utf-8")


def test_comparar_igual_quando_nada_mudou(pacote_baixado: Path, daqui: Path) -> None:
    r = _comparar(pacote_baixado, daqui)
    assert not r["regressao"] and r["capturas"]["contagem"] == {"igual": 2, "ignorado": 1}
    assert r["so_na_producao"] == [] and desenvolvimento.texto(r).startswith("Sem regressão")


def test_comparar_acusa_campo_perdido_e_versao_repetida(pacote_baixado: Path, daqui: Path) -> None:
    def perder(codigo: str) -> str:
        return re.sub(r"\ndef extrai\(item\):", "\ndef _antes(item):", codigo) + (
            "\n\ndef extrai(item):\n    d = _antes(item)\n    d.pop('classe', None)\n    return d\n"
        )

    _mexer(daqui, "pje_capa_html", perder)
    r = _comparar(pacote_baixado, daqui)
    assert r["regressao"] and r["capturas"]["perdeu_dado"] == 1
    assert [v.split("@")[0] for v in r["versao_repetida"]] == ["pje_capa_html"]
    (exemplo,) = r["capturas"]["exemplos"]["perdeu_dado"]
    assert exemplo["processo"] == CNJ
    assert exemplo["diferencas"]["caminhos"] == [{"campo": "$.classe", "efeito": "removido"}]
    texto = desenvolvimento.texto(r)
    assert "removido: $.classe" in texto and "Aumente a VERSAO" in texto


def test_comparar_acusa_regra_que_tira_dado_da_ficha(pacote_baixado: Path, daqui: Path) -> None:
    capa = max((daqui / "schemas").glob("capa.v*.json"))
    schema = json.loads(capa.read_text(encoding="utf-8"))
    del schema["x-entidade"]["orgao_julgador"]
    capa.write_text(json.dumps(schema), encoding="utf-8")
    r = _comparar(pacote_baixado, daqui)
    assert r["regressao"] and r["capturas"]["perdeu_dado"] == 0
    assert r["fichas"]["perdeu_dado"] >= 1
    assert "orgao_julgador" in desenvolvimento.texto(r)


def test_subir_abre_o_servico_com_os_dados_da_producao(pacote_baixado: Path) -> None:
    s = desenvolvimento.ambiente(pacote_baixado, [PACOTE], 8100, recomecar=False)
    assert s.host == "127.0.0.1" and s.data_dir.is_relative_to(pacote_baixado.resolve())
    cab = {"Authorization": "Bearer " + s.tokens[0].partition(":")[2]}
    with TestClient(create_app(s, tarefas=False)) as http:
        assert http.get(f"/v1/entidades/{CNJ}", headers=cab).status_code == 200
        achados = http.get("/v1/entidades", params={"q": CNJ}, headers=cab).json()
        assert [e["entidade"] for e in achados["itens"]] == [CNJ]
        nomes = [x["nome"] for x in http.get("/v1/biblioteca", headers=cab).json()["scripts"]]
        assert "capa_nova" in nomes  # o script que só a produção tem continua valendo
        http.post("/v1/etiquetas", headers=cab, json={"entidades": [CNJ], "etiquetas": ["teste"]})
    # O pacote original não muda; o ambiente guarda o que foi feito até recomeçar.
    assert _linhas(pacote_baixado, "SELECT etiqueta FROM etiquetas") == [("carteira_x",)]
    dados = pacote_baixado / "ambiente"
    sql = "SELECT count(*) FROM etiquetas"
    desenvolvimento.ambiente(pacote_baixado, [PACOTE], 8100, recomecar=False)
    assert _linhas(dados, sql) == [(2,)]
    desenvolvimento.ambiente(pacote_baixado, [PACOTE], 8100, recomecar=True)
    assert _linhas(dados, sql) == [(1,)]


def test_linha_de_comando(
    pacote_baixado: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from datalake.config import get_settings

    monkeypatch.setenv("DATALAKE_PACOTES", str(PACOTE))
    get_settings.cache_clear()
    pasta = str(pacote_baixado.parent)
    assert cli.main(["amostras", "comparar", "--pasta", pasta]) == 1
    assert "Só na produção: capa_nova" in capsys.readouterr().out
    assert cli.main(["amostras", "comparar", "--pasta", pasta + "/nada"]) == 2
    assert "link do dia" in capsys.readouterr().err
    assert cli.main(["amostras", "baixar", "https://sem-chave.exemplo"]) == 2
    get_settings.cache_clear()


def test_queda_de_rede_nao_deixa_pasta(tmp_path: Path) -> None:
    def cair(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rede")

    http = httpx.Client(transport=httpx.MockTransport(cair))
    with pytest.raises(desenvolvimento.ErroAmostras, match="ConnectError"):
        desenvolvimento.baixar("https://dl.exemplo/x#dla_1", tmp_path / "a", http)
    assert not list((tmp_path / "a").iterdir())


def test_hoje_avisa_do_script_que_so_a_producao_tem(producao: Cliente) -> None:
    itens = producao.get("/v1/curadoria/hoje").json()["itens"]
    (item,) = [i for i in itens if i["tipo"] == "scripts_fora_do_repositorio"]
    assert item["exemplos"] == ["capa_nova"] and item["argumentos"] == {"nome": "capa_nova"}


# --- O repositório é público: nada real entra nele ---------------------------------------------


def _dv(numeros: str, pesos: range | list[int]) -> str:
    resto = sum(int(n) * p for n, p in zip(numeros, pesos, strict=True)) % 11
    return "0" if resto < 2 else str(11 - resto)


def _documento_valido(n: str) -> bool:
    if len(set(n)) == 1:
        return False
    if len(n) == 11:
        return n[9] == _dv(n[:9], range(10, 1, -1)) and n[10] == _dv(n[:10], range(11, 1, -1))
    pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return n[12] == _dv(n[:12], pesos[1:]) and n[13] == _dv(n[:13], pesos)


# Exemplos conhecidos, usados em documentação e geradores de teste.
_DE_EXEMPLO = {"52998224725", "11222333000181"}
_DOCUMENTO = re.compile(
    r"(?<![\d.\-/])(?:\d{3}\.?\d{3}\.?\d{3}-?\d{2}|\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})(?![\d\-/])"
)
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+\.[\w.-]+)")
_TELEFONE = re.compile(r"\(\d{2}\)\s?(?:9\s?)?\d{4}-?\d{4}")


def dados_que_parecem_reais(texto: str) -> list[str]:
    """CPF ou CNPJ com dígito certo (fora os de exemplo e os que começam por zeros), e-mail fora
    de domínio de exemplo e telefone. Nome de pessoa não dá para reconhecer: fica com a revisão."""
    achados = []
    for m in _DOCUMENTO.finditer(texto):
        n = re.sub(r"\D", "", m[0])
        if _documento_valido(n) and n not in _DE_EXEMPLO and not n.startswith("0000000"):
            achados.append(f"documento {m[0][:4]}…")
    achados += [f"e-mail em {d}" for d in _EMAIL.findall(texto) if "exempl" not in d.lower()]
    achados += ["telefone" for t in _TELEFONE.findall(texto) if len(set(re.sub(r"\D", "", t))) > 3]
    return achados


def test_fixtures_sem_dado_real() -> None:
    ruins = {}
    for f in sorted(FIXTURES.rglob("*.*")):
        if achados := dados_que_parecem_reais(f.read_text(encoding="utf-8")):
            ruins[str(f.relative_to(FIXTURES))] = achados
    assert not ruins, "anonimize antes de commitar (o repositório é público)"


def test_a_trava_reconhece_dado_real() -> None:
    assert dados_que_parecem_reais('{"cpf": "111.444.777-35", "e": "ana@gmail.com"}') == [
        "documento 111.…",
        "e-mail em gmail.com",
    ]
    assert dados_que_parecem_reais("tel. (84) 99876-1234") == ["telefone"]
    assert dados_que_parecem_reais("CNPJ 33.000.167/0001-01") == ["documento 33.0…"]
    assert dados_que_parecem_reais("CPF 000.000.001-91, processo 0801234-12.2024.8.20.0001") == []


def test_amostras_nunca_versionadas() -> None:
    raiz = PACOTE.parent.parent
    assert "amostras/" in (raiz / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "amostras" in (raiz / ".dockerignore").read_text(encoding="utf-8").splitlines()
