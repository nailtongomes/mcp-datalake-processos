"""Regressões da issue 57: OAB suplementar, rótulo de documento e melhorias de operação."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from datalake import cli
from datalake.biblioteca import carregar
from datalake.config import Settings
from datalake.consolidacao import Registro, consolidar
from datalake.db import current_revision, make_sync_engine, migrate
from datalake.pessoas import vinculos_de

from .conftest import PACOTE, Cliente, cabecalho, fixture_texto
from .test_descoberta import _capa
from .test_mcp import _ferramenta

A = "0800001-77.2024.8.20.0001"
B = "0800002-62.2024.8.20.0001"
C = "0800003-47.2024.8.20.0001"
RN, PB = "RN12345", "PB54321"


def _advogada(cliente: Cliente, numero: str, *oabs: str, **extra: Any) -> None:
    """Uma captura por OAB, cada uma de uma fonte: é assim que a suplementar aparece."""
    for fonte, oab in zip(("jusbr", "pdpj", "pje"), oabs, strict=False):
        cliente.enviar(f"{fonte}:{numero}:captura", _capa(numero, oab=oab), motor="jusbr", **extra)
    cliente.processar()


def _pessoas(cliente: Cliente, papel: str = "ia", nome: str = "maria oliveira") -> Any:
    return cliente.get("/v1/pessoas", papel, params={"nome": nome}).json()["itens"]


# --- OAB suplementar ---------------------------------------------------------------------------


def test_um_registro_achado_por_qualquer_oab(cliente: Cliente) -> None:
    _advogada(cliente, A, RN, PB)
    [m] = _pessoas(cliente)
    assert m == {
        "chave": f"oab:{RN}",
        "papel": "advogado",
        "nome": "MARIA OLIVEIRA",
        "processos": 1,
        "oabs": [RN, PB],
    }
    for oab in (RN, PB):
        p = cliente.get(f"/v1/pessoas/{oab}", "ia").json()
        assert (p["chave"], p["processos"], p["oabs"]) == (f"oab:{oab}", 1, [RN, PB])
        r = cliente.get(f"/v1/pessoas/{oab}/processos", "ia").json()
        [item] = r["itens"]
        assert item["entidade"] == A and len(item["vinculos"]) == 1
        achados = cliente.get("/v1/entidades", "ia", params={"oab": oab}).json()["itens"]
        assert [e["entidade"] for e in achados] == [A]
    texto = _ferramenta(cliente, "ia", "processos_da_pessoa", nome="Maria Oliveira")
    assert texto.startswith("1 registro(s)") and f"OABs: {RN}, {PB}" in texto
    assert PB in _ferramenta(cliente, "ia", "processos_da_pessoa", documento_ou_oab=PB)


def test_junta_os_processos_de_cada_oab(cliente: Cliente) -> None:
    """A ligação feita em A vale para B, que só tem a OAB suplementar, e para o perfil."""
    _advogada(cliente, A, RN, PB)
    _advogada(cliente, B, PB)
    _advogada(cliente, C, RN)
    [m] = _pessoas(cliente)
    assert (m["chave"], m["processos"], m["oabs"]) == (f"oab:{RN}", 3, [RN, PB])
    for oab in (RN, PB):
        perfil = cliente.get(f"/v1/pessoas/{oab}/perfil", "ia").json()
        assert perfil["na_base"]["processos"] == 3
        assert [c["processos"] for c in perfil["clientes"]] == [3]
    parte = cliente.get("/v1/pessoas/52998224725/perfil", "ia").json()
    assert [(a["chave"], a["processos"]) for a in parte["advogados_do_lado_dela"]] == [
        (f"oab:{RN}", 3)
    ]
    assert cliente.get("/v1/pessoas/homonimos", "ia").json()["itens"] == []


def test_ligacao_de_outra_carteira_nao_aparece(cliente: Cliente) -> None:
    """O cliente b só vê B: não pode saber que PB e RN são a mesma pessoa, nem contar A."""
    _advogada(cliente, A, RN, PB, clientes=["a"])
    _advogada(cliente, B, PB, clientes=["b"])
    for papel, etiqueta, numero in (("a", "carteira-a", A), ("b", "carteira-b", B)):
        cliente.post("/v1/etiquetas", json={"entidades": [numero], "etiquetas": [etiqueta]})
        r = cliente.http.put(
            "/v1/visoes",
            headers=cabecalho("curador"),
            json={"cliente": papel, "etiqueta": etiqueta},
        )
        assert r.status_code < 300, r.text
    [m] = _pessoas(cliente, "leitor_b")
    assert (m["chave"], m["processos"]) == (f"oab:{PB}", 1) and "oabs" not in m
    assert "oabs" not in cliente.get(f"/v1/pessoas/{PB}", "leitor_b").json()
    assert cliente.get(f"/v1/pessoas/{RN}", "leitor_b").status_code == 404
    [m] = _pessoas(cliente, "leitor_a")
    assert (m["processos"], m["oabs"]) == (1, [RN, PB])


def test_homonimos_de_verdade_continuam_separados(cliente: Cliente) -> None:
    """Mesmo nome em processos diferentes, sem ficha que ligue as OABs: são duas pessoas."""
    _advogada(cliente, A, RN)
    _advogada(cliente, B, PB)
    assert sorted(i["chave"] for i in _pessoas(cliente)) == [f"oab:{PB}", f"oab:{RN}"]
    [h] = cliente.get("/v1/pessoas/homonimos", "ia").json()["itens"]
    assert {v["chave"] for v in h["variantes"]} == {f"oab:{PB}", f"oab:{RN}"}


def test_contatos_e_eliminacao_valem_para_todas_as_oabs(cliente: Cliente) -> None:
    _advogada(cliente, A, RN, PB)
    itens = [
        {"pessoa": oab, "tipo": "email", "valor": f"{oab}@exemplo.com", "fonte": "planilha"}
        for oab in (RN, PB)
    ]
    assert cliente.post("/v1/contatos:lote", "ia", json={"itens": itens}).json()["novos"] == 2
    assert len(cliente.get(f"/v1/pessoas/{PB}/contatos", "ia").json()["contatos"]) == 2
    apagados = cliente.http.delete(
        f"/v1/pessoas/{PB}/contatos", headers=cabecalho("curador")
    ).json()
    assert apagados["apagados"] == 2
    assert cliente.get(f"/v1/pessoas/{RN}/contatos", "ia").json()["contatos"] == []


def test_visao_sql_partes(cliente: Cliente) -> None:
    _advogada(cliente, A, RN, PB)
    sql = "SELECT chave, outras_oabs FROM partes WHERE papel = 'advogado'"
    r = cliente.post("/v1/consultas:sql", json={"sql": sql})
    assert r.status_code == 200, r.text
    assert r.json()["linhas"] in ([[f"oab:{RN}", PB]], [{"chave": f"oab:{RN}", "outras_oabs": PB}])


def test_vinculos_sem_oab_principal() -> None:
    """Inscrição principal ilegível: a primeira válida assume, sem apelido solto."""
    adv = {"nome": "ANA", "oab": "sem número", "oabs": ["sem número", PB, RN, PB]}
    ficha = {"listas": {"partes": [{"nome": "X", "polo": "ativo", "advogados": [adv]}]}}
    linhas = [v for v in vinculos_de(A, ficha) if v["papel"] == "advogado"]
    assert [(v["chave"], v["principal"]) for v in linhas] == [
        (f"oab:{PB}", None),
        (f"oab:{RN}", f"oab:{PB}"),
    ]


def test_base_antiga_se_corrige_ao_subir(cliente: Cliente) -> None:
    """O que a 0.7.0 gravou (duas linhas soltas) vira um registro na primeira subida."""
    _advogada(cliente, A, RN, PB)
    engine = make_sync_engine(cliente.servicos.settings)
    with engine.begin() as conn:
        conn.execute(text("UPDATE vinculos SET principal = NULL"))
        conn.execute(text("UPDATE entidades SET regras_sha = 'da-0.7.0'"))
        eventos = conn.execute(text("SELECT count(*) FROM eventos")).scalar_one()
    assert len(_pessoas(cliente)) == 2
    assert cliente.post("/v1/biblioteca/recarregar").json()["reconsolidadas"] == 1
    assert len(_pessoas(cliente)) == 1
    with engine.connect() as conn:  # corrigir o índice não é novidade para ninguém
        assert conn.execute(text("SELECT count(*) FROM eventos")).scalar_one() == eventos
    engine.dispose()


def test_migracao_0011_preserva_vinculos(settings: Settings) -> None:
    migrate(settings, "0010")
    engine = make_sync_engine(settings)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO vinculos (entidade, papel, chave) VALUES ('x','busca','k')"))
    migrate(settings)
    with engine.connect() as conn:
        linha = conn.execute(text("SELECT entidade, chave, principal FROM vinculos")).one()
    engine.dispose()
    assert tuple(linha) == ("x", "k", None) and current_revision(settings) == "0029"


# --- Rótulo de documento -----------------------------------------------------------------------


def _documento(*fontes: tuple[str, str, str], ident: str = "123") -> dict[str, Any]:
    registros = [
        Registro(f, f, "documentos", {"documentos": [{"id": ident, "nome": n, "tipo": t}]}, 1)
        for f, n, t in fontes
    ]
    [doc] = consolidar(registros, carregar([PACOTE]))["listas"]["documentos"]
    return doc


@pytest.mark.parametrize("invertido", [False, True])
@pytest.mark.parametrize(
    ("pje", "pdpj", "nome", "tipo", "arquivo"),
    [
        (  # rótulo do PJe contra nome de arquivo do PDPJ: o caso da issue
            ("Petição (Petição inicial)", "Petição (Petição inicial)"),
            ("inicial_assinada.pdf", "Petição"),
            "Petição (Petição inicial)",
            "Petição (Petição inicial)",
            "inicial_assinada.pdf",
        ),
        (("Certidão", "Certidão"), ("DOC0012", "Certidão"), "Certidão", "Certidão", "DOC0012"),
        (  # o rótulo só repete o tipo; o título diz mais
            ("Documento", "Documento"),
            ("Contrato social", "Documento"),
            "Contrato social",
            "Documento",
            None,
        ),
    ],
)
def test_rotulo_nao_vira_divergencia(
    pje: tuple[str, str],
    pdpj: tuple[str, str],
    nome: str,
    tipo: str,
    arquivo: str | None,
    invertido: bool,
) -> None:
    fontes = [("pje", *pje), ("pdpj", *pdpj)]
    if invertido:  # tanto faz quem vem primeiro na prioridade
        fontes = [("pje", *pdpj), ("pdpj", *pje)]
    doc = _documento(*fontes)
    assert "divergencias" not in doc and sorted(doc["fontes"]) == ["pdpj", "pje"]
    assert (doc["nome"], doc["tipo"], doc.get("nome_arquivo")) == (nome, tipo, arquivo)


def test_divergencia_de_verdade_continua() -> None:
    doc = _documento(("pje", "Sentença", "Sentença"), ("pdpj", "Decisão", "Decisão"))
    assert set(doc["divergencias"]) == {"nome", "tipo"}
    doc = _documento(("pje", "a.pdf", "Petição"), ("pdpj", "b.pdf", "Petição"))
    assert set(doc["divergencias"]) == {"nome"}
    # "seq3" é a posição na lista de uma fonte: a mesma posição não prova que é o mesmo.
    doc = _documento(("pje", "Ofício", "Ofício"), ("jusbr", "x.pdf", "Ofício"), ident="seq3")
    assert set(doc["divergencias"]) == {"nome"}


# --- QW-1: script local sobre a biblioteca -----------------------------------------------------


def _local(cliente: Cliente, nome: str, codigo: str) -> dict[str, Any]:
    pasta = cliente.servicos.settings.pacote_local / "scripts"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"{nome}.py").write_text(codigo, encoding="utf-8")
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200
    achados = cliente.servicos.biblioteca.sobreposicoes
    return {x["script"]: x for x in achados}


def test_sem_script_local_nao_ha_aviso(cliente: Cliente) -> None:
    assert "aviso" not in cliente.http.get("/health").json()
    codigos = {m["codigo"] for m in cliente.get("/v1/telemetria", "ia").json()["melhorias"]}
    assert not {c for c in codigos if c.startswith("script_")}


def test_local_com_mesmo_layout_e_avisado(cliente: Cliente) -> None:
    base = cliente.servicos.biblioteca.scripts["djen_publicacao_json"]
    achados = _local(cliente, "djen_captura_json", base.codigo)
    x = achados["djen_captura_json"]
    assert (x["situacao"], x["com"]) == ("concorre", f"djen_publicacao_json@{base.versao}")
    assert x["tentado_primeiro"] in ("djen_captura_json", "djen_publicacao_json")
    aviso = cliente.http.get("/health").json()["aviso"]
    assert "1 disputa o mesmo layout" in aviso and "djen" not in aviso
    texto = _ferramenta(cliente, "ia", "ver_operacao", visao="situacao")
    assert "reconhecem o mesmo layout" in texto and "djen_captura_json" in texto


def test_local_de_outro_layout_nao_e_avisado(cliente: Cliente) -> None:
    codigo = 'TIPO="captura"\nVERSAO=1\nFORMATOS=("json",)\n'
    codigo += "def reconhece(item):\n    return 'layout-so-daqui' in item\n"
    codigo += "def extrai(item):\n    return {}\n"
    assert _local(cliente, "outro_json", codigo) == {}


def test_correcao_local_e_correcao_vencida(cliente: Cliente) -> None:
    s = cliente.servicos.biblioteca.scripts["pje_capa_html"]
    nova = s.codigo.replace(f"VERSAO = {s.versao}", f"VERSAO = {s.versao + 1}")
    assert _local(cliente, s.nome, nova)[s.nome]["situacao"] == "substitui"
    assert _local(cliente, s.nome, s.codigo)[s.nome]["situacao"] == "ignorado"
    assert cliente.servicos.biblioteca.scripts[s.nome].pacote == "juridico"


def test_conferencia_que_falha_nao_derruba(cliente: Cliente, monkeypatch: Any) -> None:
    from datalake import sobreposicao

    def quebra(_: Any) -> Any:
        raise OSError("sem disco")

    base = cliente.servicos.biblioteca.scripts["djen_publicacao_json"]
    monkeypatch.setattr(sobreposicao, "fixtures", quebra)
    assert _local(cliente, "djen_captura_json", base.codigo) == {}


# --- QW-2: reprocessar depois de atualizar -----------------------------------------------------


def _autos(caso: str) -> str:
    """Autos do PJe com o número de ``A``: o da fixture é outro processo."""
    return fixture_texto(f"pje_autos_html/{caso}.html").replace("0801234-12.2024.8.20.0001", A)


def _defasar(cliente: Cliente, *numeros: str) -> None:
    for n in numeros:
        cliente.enviar(f"jusbr:{n}:captura", _capa(n), motor="jusbr")
    cliente.enviar(f"pje:{A}:captura", _autos("caso_parcial"))
    cliente.processar()
    engine = make_sync_engine(cliente.servicos.settings)
    with engine.begin() as conn:
        conn.execute(text("UPDATE limpos SET script_versao = 1"))
    engine.dispose()


def test_reanalise_em_lote_por_fonte_e_cursor(cliente: Cliente) -> None:
    _defasar(cliente, A, B, C)
    corpo = {"script": "captura_jusbr_json", "limite": 2}
    r = cliente.post("/v1/reanalises:lote", "ia", json=corpo).json()
    assert [i["entidade"] for i in r["itens"]] == [A, B]
    assert (r["aplicado"], r["total"], r["proximo"]) == (False, 3, B)
    r = cliente.post("/v1/reanalises:lote", "ia", json={**corpo, "depois_de": B}).json()
    assert [i["entidade"] for i in r["itens"]] == [C] and r["proximo"] is None
    r = cliente.get("/v1/qualidade/defasadas", "ia", params={"fonte": "pje"}).json()
    assert r["entidades"] == [A]
    assert cliente.post("/v1/reanalises:lote", "ia", json={}).status_code == 422
    # Lista explícita com filtro continua somando, como antes.
    r = cliente.post(
        "/v1/reanalises:lote", "ia", json={"entidades": [C], "script": "captura_jusbr_json"}
    ).json()
    assert [i["entidade"] for i in r["itens"]] == [C, A, B]


def test_reanalisar_defasadas_no_mcp(cliente: Cliente) -> None:
    _defasar(cliente, B)
    args = {"script": "captura_jusbr_json"}
    r = json.loads(_ferramenta(cliente, "ia", "reanalisar", defasadas=True, **args))
    assert r["aplicado"] is False and [i["entidade"] for i in r["itens"]] == [B]
    recusa = _ferramenta(cliente, "ia", "reanalisar", defasadas=True, aplicar=True, **args)
    assert "Sem permissão" in recusa
    r = json.loads(
        _ferramenta(cliente, "curador", "reanalisar", defasadas=True, aplicar=True, **args)
    )
    assert r["aplicado"] is True


def test_cli_percorre_todos_os_lotes(
    cliente: Cliente, monkeypatch: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _defasar(cliente, A, B, C)
    monkeypatch.setattr(cli, "get_settings", lambda: cliente.servicos.settings)
    base = ["datalake", "reanalisar", "--script", "captura_jusbr_json", "--limite", "1"]
    monkeypatch.setattr(sys, "argv", base)
    cli.main()
    assert f"--depois-de {A}" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", [*base, "--tudo", "--json"])
    cli.main()
    r = json.loads(capsys.readouterr().out)
    assert r["entidades"] == 3 and r["proximo"] is None and not r["aplicado"]
    assert sum(r["resumo"].values()) == sum(sum(i["resumo"].values()) for i in r["itens"])


# --- QW-3: data da captura ---------------------------------------------------------------------


def test_sem_capturado_em_usa_a_chegada(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{A}:captura", _capa(A), motor="jusbr")
    cliente.enviar(
        f"jusbr:{B}:captura", _capa(B), motor="jusbr", capturado_em="2025-01-02T12:00:00Z"
    )
    cliente.processar()
    ficha = _ferramenta(cliente, "ia", "ficha_processo", numero=A)
    assert "(estimado: chegada)" in ficha and "| sem data |" not in ficha
    ficha = _ferramenta(cliente, "ia", "ficha_processo", numero=B)
    assert "2025-01-02 12:00:00 UTC |" in ficha and "estimado" not in ficha
    bruto = cliente.get(f"/v1/entidades/{A}", "ia").json()["registros"][0]["bruto"]
    assert bruto["capturado_em"] is None and bruto["recebido_em"] > 0


# --- QW-4: captura parcial ---------------------------------------------------------------------


def test_parciais_contam_filtram_e_saem_quando_completa(cliente: Cliente) -> None:
    parcial, unica = _autos("caso_parcial"), _autos("caso_pagina_unica")

    def contar() -> int:
        return int(cliente.get("/v1/operacao/resumo", "ia").json()["capturas_parciais"])

    def filtrar() -> list[dict[str, Any]]:
        params = {"apenas_parciais": True}
        return list(cliente.get("/v1/entidades", "ia", params=params).json()["itens"])

    cliente.enviar(f"jusbr:{B}:captura", _capa(B), motor="jusbr")
    cliente.enviar(f"pje:{A}:captura", parcial)
    cliente.processar()
    [item] = filtrar()
    assert contar() == 1 and item["entidade"] == A and "1 de 2" in item["aviso_captura"]
    texto = _ferramenta(cliente, "ia", "buscar_processos", apenas_parciais=True)
    assert "1 processo(s)" in texto and "captura parcial: PJe parcial, página 1 de 2" in texto

    # Outra tela do mesmo sistema, sem contagem de páginas, não prova que veio tudo.
    sem_contagem = parcial.replace('id="totalPaginas"', 'id="outro"')
    cliente.enviar(f"pje:{A}:captura", sem_contagem)
    cliente.processar()
    assert contar() == 1

    cliente.enviar(f"pje:{A}:captura", unica)
    cliente.processar()
    assert contar() == 0 and filtrar() == []
    campos = cliente.get(f"/v1/entidades/{A}", "ia").json()["consolidado"]["campos"]
    assert "aviso_captura" not in campos and campos["classe"]["valor"] == "Procedimento comum"


# --- QW-5: o bruto é guardado como veio --------------------------------------------------------


@pytest.mark.parametrize("fim", ["\r\n", "\n", "\r"])
def test_fim_de_linha_preservado(cliente: Cliente, fim: str) -> None:
    html = f"<html>{fim}<body><p>ação</p>{fim}</body></html>{fim}"
    pelo_envelope = cliente.enviar(f"x:{A}:captura", html)["id"]
    r = cliente.post(f"/v1/brutos/y/{A}/captura", "robo", content=html.encode())
    assert r.status_code == 202, r.text
    for bid in (pelo_envelope, r.json()["id"]):
        b = cliente.get(f"/v1/brutos/{bid}?conteudo=true", "ia").json()
        assert b["conteudo"] == html
        assert b["hash_bruto"] == hashlib.sha256(html.encode()).hexdigest()


def test_importar_arquivo_nao_troca_crlf(tmp_path: Path, monkeypatch: Any) -> None:
    import httpx

    (tmp_path / "p.html").write_bytes(b"<p>a</p>\r\n<p>b</p>\r\n")
    manifesto = tmp_path / "m.jsonl"
    manifesto.write_text(json.dumps({"chave": f"x:{A}:captura", "arquivo": "p.html"}) + "\n")
    enviados: list[Any] = []

    def responder(pedido: httpx.Request) -> httpx.Response:
        enviados.extend(json.loads(pedido.content)["itens"])
        return httpx.Response(200, json={"resultados": [{"status": "novo"}]})

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(responder), **kw)
    )
    monkeypatch.setenv("DATALAKE_INGESTAO_TOKEN", "t")
    monkeypatch.setattr(sys, "argv", ["datalake", "ingerir", str(manifesto), "--url", "http://x"])
    cli.main()
    assert enviados[0]["conteudo"] == "<p>a</p>\r\n<p>b</p>\r\n"
