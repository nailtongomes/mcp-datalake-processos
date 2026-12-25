"""O cliente como consumidor: acesso, pedidos, formato próprio e PDFs (D-104 a D-106)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text, update

from datalake.api.app import create_app
from datalake.config import Settings
from datalake.db import make_sync_engine, migrate
from datalake.schema import compartilhamentos, solicitacoes
from datalake.servicos import Servicos

from .conftest import Cliente, cabecalho
from .test_compartilhamentos import FILA, URL, headers, rpc
from .test_esteira import CAPA, CNJ, HTML
from .test_mcp import OUTRO, _base, _ferramenta

MODELO = "/v1/modelo"
SCHEMA = {
    "type": "object",
    "required": ["numeroProcesso", "codigoInterno"],
    "properties": {
        "numeroProcesso": {"type": "string"},
        "vara": {"type": "string"},
        "natureza": {"type": "string", "x-origem": "campos.classe"},
        "codigoInterno": {"type": "string"},
        "autores": {
            "type": "array",
            "items": {"type": "object", "properties": {"nome": {"type": "string"}}},
        },
    },
}


def emitir(c: Cliente, cliente: str = "a", **extra: Any) -> dict[str, Any]:
    r = c.post(URL, json={"cliente": cliente, **extra})
    assert r.status_code == 201, r.text
    dados: dict[str, Any] = r.json()
    return dados


def visao(c: Cliente, cliente: str, etiqueta: str, ativa: bool = True) -> None:
    c.http.put(
        "/v1/visoes",
        headers=cabecalho("curador"),
        json={"cliente": cliente, "etiqueta": etiqueta, "ativa": ativa},
    ).raise_for_status()


def pedir(c: Cliente, h: dict[str, str], numero: str, *pecas: str, **extra: Any) -> dict[str, Any]:
    r = c.http.post(FILA, headers=h, json={"numero": numero, "pecas": list(pecas), **extra})
    assert r.status_code == 202, r.text
    dados: dict[str, Any] = r.json()
    return dados


def abertos(c: Cliente) -> list[tuple[str, str]]:
    itens = c.get("/v1/pedidos", "ia").json()["pedidos"]
    return sorted((p["entidade"], p["peca"]) for p in itens if p["estado"] == "aberto")


# --- Acesso (D-104) ---------------------------------------------------------------------------


def test_cliente_novo_em_uma_chamada(cliente: Cliente) -> None:
    r = emitir(cliente, "Acme")
    assert (r["acesso"], r["etiquetas"], r["pedidos"]) == ("etiqueta", ["cliente_acme"], "nao")
    assert r["token"] in r["conexao"]["cabecalho"]
    h = headers(r)
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=h).status_code == 404
    cliente.enviar(CAPA, HTML, etiquetas="cliente_acme")
    cliente.processar()
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=h).status_code == 200


def test_acesso_nao_amplia_por_engano(cliente: Cliente) -> None:
    _base(cliente)
    # Etiqueta diferente num cliente que existe costuma ser nome trocado: não vira acesso.
    assert cliente.post(URL, json={"cliente": "a", "etiqueta": "cliente_b"}).status_code == 409
    r = emitir(cliente, "a", etiqueta="cliente_a")
    assert cliente.http.get(f"/v1/entidades/{OUTRO}", headers=headers(r)).status_code == 404
    emitir(cliente, "a", acesso="geral")
    r = cliente.post(URL, json={"cliente": "a", "acesso": "etiqueta"})
    assert r.status_code == 409


def test_visao_geral_le_tudo_sem_o_que_e_interno(cliente: Cliente) -> None:
    _base(cliente)
    cliente.enviar("fonte:0801234-56.2024.8.20.0001:estranho", "formato que ninguém conhece")
    cliente.processar()
    r = emitir(cliente, "parceiro", acesso="geral")
    assert (r["acesso"], r["etiquetas"]) == ("geral", [])
    h = headers(r)
    assert cliente.http.get("/v1/quem-sou", headers=h).json()["geral"] is True
    for numero in (CNJ, OUTRO):
        ficha = cliente.http.get(f"/v1/entidades/{numero}", headers=h)
        assert ficha.status_code == 200
        assert "interno_x" not in ficha.text and "cliente_" not in ficha.text
        assert not ficha.json().get("pendentes")
    lista = cliente.http.get("/v1/entidades", headers=h)
    assert CNJ in lista.text and OUTRO in lista.text
    assert "interno_x" not in lista.text and "cliente_" not in lista.text
    # Filtrar por etiqueta alheia não revela quem é de quem.
    assert CNJ not in cliente.http.get("/v1/entidades?etiqueta=interno_x", headers=h).text
    for url in [
        "/v1/visoes",
        "/v1/etiquetas",
        "/v1/grupos",
        "/v1/pedidos",
        "/v1/consultas/esquema",
        "/v1/pessoas/oab:RN123/contatos",
    ]:
        resposta = cliente.http.get(url, headers=h)
        assert resposta.status_code == 403 or "interno_x" not in resposta.text, url
    eventos = cliente.http.get("/v1/eventos?recentes=true", headers=h).json()["itens"]
    assert {e["entidade"] for e in eventos} >= {CNJ, OUTRO}
    assert "interno_x" not in json.dumps(eventos)
    carteira = cliente.http.get("/v1/carteira", headers=h).json()
    assert carteira["geral"] and carteira["processos"] == 2 and carteira["etiquetas"] == []
    texto = rpc(
        cliente, r, "tools/call", name="ficha_processo", arguments={"numero": OUTRO}
    ).json()["result"]["content"][0]["text"]
    assert OUTRO in texto

    visao(cliente, "parceiro", "*", ativa=False)
    assert cliente.http.get(f"/v1/entidades/{CNJ}", headers=h).status_code == 404
    vazia = cliente.http.get("/v1/entidades", headers=h).text
    assert CNJ not in vazia and OUTRO not in vazia


def test_visao_geral_vale_para_token_de_ambiente(cliente: Cliente) -> None:
    _base(cliente)
    assert cliente.get(f"/v1/entidades/{OUTRO}", "leitor_a").status_code == 404
    visao(cliente, "a", "*")
    assert cliente.get(f"/v1/entidades/{OUTRO}", "leitor_a").status_code == 200
    assert cliente.get(f"/v1/entidades/{CNJ}", "leitor_b").status_code == 404


def test_renova_sem_trocar_o_token(cliente: Cliente) -> None:
    _base(cliente)
    r = emitir(cliente, "a", nome="ERP")
    h = headers(r)

    async def vencer() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(update(compartilhamentos).values(expira=1))

    cliente.http.portal.call(vencer)
    assert cliente.http.get("/v1/quem-sou", headers=h).status_code == 401
    lista = cliente.get(URL).json()
    assert not lista["ativos"] and lista["vencidos"][0]["nome"] == "ERP"
    url = f"{URL}/{r['id']}"
    curador = cabecalho("curador")
    assert cliente.http.patch(url, headers=curador, json={}).status_code == 422
    assert cliente.http.patch(url, headers=cabecalho("ia"), json={"dias": 9}).status_code == 403
    assert cliente.http.patch(url, headers=h, json={"dias": 9}).status_code == 401
    texto = _ferramenta(
        cliente, "curador", "compartilhar", codigo=r["id"], dias=90, pedidos="direto"
    )
    assert json.loads(texto)["pedidos"] == "direto"
    assert cliente.http.get("/v1/quem-sou", headers=h).json()["pedidos"] == "direto"
    assert cliente.http.patch(url, headers=h, json={"dias": 9}).status_code == 403
    cliente.post(f"{url}/revogar", json={}).raise_for_status()
    assert cliente.http.patch(url, headers=curador, json={"dias": 9}).status_code == 404


# --- Pedidos (D-104) --------------------------------------------------------------------------


def test_pedido_direto_vai_ao_robo_e_entra_na_carteira(cliente: Cliente) -> None:
    _base(cliente)
    novo = "0801235-94.2024.8.20.0001"
    h = headers(emitir(cliente, "a", pedidos="direto"))
    r = pedir(cliente, h, novo, "dados", "copia_integral")
    assert r["situacao"] == "capturando"
    assert [i["peca"] for i in r["itens"]] == ["capa", "movimentos", "copia_integral"]
    assert abertos(cliente) == [(novo, "capa"), (novo, "copia_integral"), (novo, "movimentos")]
    # Repetir devolve os mesmos protocolos e não duplica a fila.
    assert pedir(cliente, h, novo, "dados", "copia_integral")["itens"] == r["itens"]
    assert len(abertos(cliente)) == 3
    cliente.enviar(f"tjrn-pje-1g:{novo}:capa", HTML.replace(CNJ, novo))
    cliente.processar()
    assert cliente.http.get(f"/v1/entidades/{novo}", headers=h).status_code == 200
    situacoes = {
        i["peca"]: i["situacao"] for i in cliente.http.get(FILA, headers=h).json()["itens"]
    }
    assert situacoes["capa"] == "pronto" and situacoes["copia_integral"] == "capturando"
    # O outro cliente não ganhou nada com isso.
    b = headers(emitir(cliente, "b"))
    assert cliente.http.get(f"/v1/entidades/{novo}", headers=b).status_code == 404
    assert cliente.http.get(FILA, headers=b).json()["itens"] == []


def test_o_que_a_base_ja_tem_volta_disponivel(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, "a", pedidos="direto"))
    r = pedir(cliente, h, CNJ, "capa")
    assert r["situacao"] == "pronto" and not abertos(cliente)
    assert pedir(cliente, h, CNJ, "capa", atualizar=True)["situacao"] == "capturando"
    assert abertos(cliente) == [(CNJ, "capa")]


def test_limite_diario_cai_na_revisao(cliente: Cliente) -> None:
    _base(cliente)
    cliente.servicos.settings.solicitacoes_diretas_por_dia = 2
    h = headers(emitir(cliente, "a", pedidos="direto"))
    assert pedir(cliente, h, OUTRO, "dados", atualizar=True)["situacao"] == "capturando"
    r = pedir(cliente, h, "0801235-94.2024.8.20.0001", "capa")
    assert r["situacao"] == "em_analise" and "limite" in r["aviso"]
    assert len(abertos(cliente)) == 2


def test_pedido_direto_com_varias_etiquetas(cliente: Cliente) -> None:
    _base(cliente)
    visao(cliente, "a", "extra")
    h = headers(emitir(cliente, "a", pedidos="direto"))
    corpo = {"numero": OUTRO, "pecas": ["capa"]}
    assert cliente.http.post(FILA, headers=h, json=corpo).status_code == 422
    # A etiqueta de outro cliente não serve de atalho.
    alheia = cliente.http.post(FILA, headers=h, json={**corpo, "etiqueta": "cliente_b"})
    assert alheia.status_code == 422 and not abertos(cliente)
    assert cliente.http.get(f"/v1/entidades/{OUTRO}", headers=h).status_code == 404
    pedir(cliente, h, OUTRO, "capa", etiqueta="extra")
    assert cliente.http.get(f"/v1/entidades/{OUTRO}", headers=h).status_code == 200


def test_revisao_por_peca_e_liberar(cliente: Cliente) -> None:
    _base(cliente)
    novo = "0801235-94.2024.8.20.0001"  # o que a base já tem não passa pela revisão (D-236)
    h = headers(emitir(cliente, "a", pedidos="revisar"))
    corpo = {"numero": novo, "pecas": ["inventada"]}
    r = cliente.http.post(FILA, headers=h, json=corpo)
    assert r.status_code == 422 and "copia_integral" in r.text
    r = pedir(cliente, h, novo, "peticao_inicial", "copia_integral")
    assert r["situacao"] == "em_analise" and len(r["itens"]) == 2 and not abertos(cliente)
    primeira, segunda = (i["id"] for i in r["itens"])
    url = f"{FILA}/{primeira}/decidir"
    assert cliente.post(url, "ia", json={"acao": "encaminhar"}).status_code == 200
    assert abertos(cliente) == [(novo, "peticao_inicial")]  # a peça que o cliente pediu
    cliente.enviar(f"tjrn-pje-1g:{novo}:capa", HTML.replace(CNJ, novo))
    cliente.processar()
    assert cliente.http.get(f"/v1/entidades/{novo}", headers=h).status_code == 404
    _ferramenta(
        cliente, "ia", "decidir_solicitacao", codigo=segunda, acao="encaminhar", liberar=True
    )
    assert cliente.http.get(f"/v1/entidades/{novo}", headers=h).status_code == 200


def test_sem_permissao_de_pedir(cliente: Cliente) -> None:
    _base(cliente)
    h = headers(emitir(cliente, "a"))
    assert cliente.http.post(FILA, headers=h, json={"numero": CNJ}).status_code == 403


# --- Formato próprio (D-105) ------------------------------------------------------------------


def test_formato_ensaia_grava_e_consome(cliente: Cliente) -> None:
    _base(cliente)
    r = emitir(cliente, "a")
    h = headers(r)
    http = cliente.http
    ficha = f"/v1/entidades/{CNJ}?formato=modelo"
    assert http.get(MODELO, headers=h).status_code == 404
    ensaio = http.put(MODELO, headers=h, json={"esquema": SCHEMA}).json()
    assert ensaio["gravado"] is False and ensaio["sem_origem"] == ["codigoInterno"]
    assert ensaio["mapeados"]["natureza"] == "campos.classe"
    assert ensaio["exemplo"]["numeroProcesso"] == CNJ
    assert any("codigoInterno" in a for a in ensaio["avisos"])
    assert http.get(ficha, headers=h).status_code == 404  # ensaio não grava
    texto = rpc(
        cliente,
        r,
        "tools/call",
        name="definir_formato",
        arguments={"esquema": SCHEMA, "aplicar": True},
    ).json()["result"]["content"][0]["text"]
    assert json.loads(texto)["gravado"] is True
    saida = http.get(ficha, headers=h)
    assert saida.json() == ensaio["exemplo"] and saida.headers["x-datalake-avisos"] == "1"
    assert saida.json()["autores"][0]["nome"]
    via_mcp = rpc(
        cliente,
        r,
        "tools/call",
        name="ficha_processo",
        arguments={"numero": CNJ, "formato": "modelo"},
    ).json()["result"]["content"][0]["text"]
    assert json.loads(via_mcp) == saida.json()
    lote = http.get("/v1/analises/fichas?formato=modelo", headers=h).text
    assert CNJ in lote and OUTRO not in lote
    # A ficha padrão não muda, e o formato não fura a carteira.
    assert "consolidado" in http.get(f"/v1/entidades/{CNJ}", headers=h).json()
    assert http.get(f"/v1/entidades/{OUTRO}?formato=modelo", headers=h).status_code == 404
    fora = http.put(MODELO, headers=h, json={"esquema": SCHEMA, "numero": OUTRO})
    assert fora.status_code == 404
    assert http.delete(MODELO, headers=h).status_code == 200
    assert http.get(ficha, headers=h).status_code == 404


def test_formato_e_so_do_dono(cliente: Cliente) -> None:
    _base(cliente)
    a, b = (headers(emitir(cliente, n)) for n in ("a", "b"))
    corpo = {"esquema": SCHEMA, "aplicar": True}
    http = cliente.http
    # Pedir pelo cliente b com o token de a grava no de a.
    http.put(MODELO + "?cliente=b", headers=a, json=corpo).raise_for_status()
    assert http.get(MODELO, headers=b).status_code == 404
    assert http.get(MODELO, headers=a).json()["cliente"] == "a"
    assert http.put(MODELO, headers=cabecalho("ia"), json=corpo).status_code == 422
    assert http.put(MODELO + "?cliente=b", headers=cabecalho("ia"), json=corpo).status_code == 200
    assert http.get(MODELO, headers=b).status_code == 200
    assert http.put(MODELO, headers=cabecalho("robo"), json=corpo).status_code == 403


@pytest.mark.parametrize(
    "esquema",
    [
        {"type": "array", "items": {"type": "string"}},
        {"type": "object", "properties": {"filho": {"$ref": "#"}, "numero": {"type": "string"}}},
        {"type": "object", "properties": {"numero": {"$ref": "https://exemplo.com/x.json"}}},
        {"type": "object", "properties": {"a": {"type": "string", "x-origem": "senha.banco"}}},
        {"type": "object", "properties": {"codigoInterno": {"type": "string"}}},
        {"type": "object", "properties": {f"numero{i}": {"type": "string"} for i in range(500)}},
    ],
)
def test_formato_recusado(cliente: Cliente, esquema: dict[str, Any]) -> None:
    _base(cliente)
    h = headers(emitir(cliente, "a"))
    r = cliente.http.put(MODELO, headers=h, json={"esquema": esquema, "aplicar": True})
    assert r.status_code == 422, r.text
    assert cliente.http.get(MODELO, headers=h).status_code == 404


# --- PDFs (D-106) -----------------------------------------------------------------------------


@pytest.fixture
def com_pasta(settings: Settings, tmp_path: Path) -> Iterator[tuple[Cliente, Path]]:
    pasta = tmp_path / "pdfs"
    pasta.mkdir()
    ajustado = settings.model_copy(update={"arquivos_dir": pasta})
    servicos = Servicos(ajustado)
    with TestClient(create_app(ajustado, servicos, tarefas=False)) as http:
        yield Cliente(http, servicos), pasta


def anexar(c: Cliente, numero: str, papel: str = "robo", **corpo: Any) -> Any:
    return c.post(f"/v1/entidades/{numero}/arquivos", papel, json=corpo)


def test_pdf_atende_o_pedido_e_e_baixado(com_pasta: tuple[Cliente, Path]) -> None:
    cliente, pasta = com_pasta
    _base(cliente)
    h = headers(emitir(cliente, "a", pedidos="direto"))
    pedir(cliente, h, CNJ, "peticao_inicial", "copia_integral")
    (pasta / "integral.pdf").write_bytes(b"%PDF-1.4 integral")
    link = f"file://{pasta}/integral.pdf"
    url = "https://arquivos.exemplo.com/inicial.pdf"
    # Dois anexos seguidos, antes de a esteira rodar: os dois ficam na ficha.
    assert anexar(cliente, CNJ, link=link, peca="copia_integral", paginas=3).status_code == 202
    r = _ferramenta(cliente, "ia", "anexar_arquivo", numero=CNJ, link=url, peca="peticao_inicial")
    assert json.loads(r)["entidade"] == CNJ
    cliente.processar()
    base = f"/v1/entidades/{CNJ}/arquivos"
    itens = cliente.http.get(base, headers=h).json()["arquivos"]
    assert {i["peca"]: i.get("link") for i in itens} == {
        "copia_integral": None,
        "peticao_inicial": url,
    }
    protocolos = cliente.http.get(FILA, headers=h).json()["itens"]
    assert {i["situacao"] for i in protocolos} == {"pronto"}
    por_peca = {i["peca"]: i["baixar"] for i in protocolos}
    r = cliente.http.get(por_peca["copia_integral"], headers=h)
    assert r.content == b"%PDF-1.4 integral" and "attachment" in r.headers["content-disposition"]
    r = cliente.http.get(por_peca["peticao_inicial"], headers=h, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == url
    # Quem não tem o processo na carteira não vê nem baixa.
    b = headers(emitir(cliente, "b"))
    for caminho in (base, por_peca["copia_integral"]):
        assert cliente.http.get(caminho, headers=b).status_code == 404
        assert cliente.http.get(caminho).status_code == 401


def test_pdf_so_sai_da_pasta_liberada(com_pasta: tuple[Cliente, Path]) -> None:
    cliente, pasta = com_pasta
    _base(cliente)
    segredo = pasta.parent / "segredo.pdf"
    segredo.write_bytes(b"segredo")
    (pasta / "atalho.pdf").symlink_to(segredo)
    fora = [
        f"file://{segredo}",
        f"file://{pasta}/../segredo.pdf",
        f"file://{pasta}/%2e%2e/segredo.pdf",
        f"file://{pasta}/atalho.pdf",
        f"file://{pasta}/nao_existe.pdf",
        "s3://balde/x.pdf",
    ]
    for i, link in enumerate(fora):
        r = anexar(cliente, CNJ, link=link, nome=f"doc {i}", documento=str(i))
        assert r.status_code == 202, r.text
    cliente.processar()
    itens = cliente.get(f"/v1/entidades/{CNJ}/arquivos").json()["arquivos"]
    assert len(itens) == len(fora)
    for item in itens:
        r = cliente.get(item["baixar"])
        assert r.status_code == 409 and r.content != b"segredo", item
    assert cliente.get(f"/v1/entidades/{CNJ}/arquivos/copia_integral").status_code == 404


def test_anexo_recusado(cliente: Cliente) -> None:
    _base(cliente)
    ok = {"link": "https://exemplo.com/a.pdf", "peca": "copia_integral"}
    assert anexar(cliente, CNJ, "leitor_a", **ok).status_code == 403
    assert anexar(cliente, CNJ, link="javascript:alert(1)").status_code == 422
    assert anexar(cliente, CNJ, link="https://exemplo.com/a.pdf").status_code == 422  # sem nome
    assert anexar(cliente, "0000000-00.2024.8.20.0001", **ok).status_code == 422


def test_pasta_nao_pode_conter_o_banco(settings: Settings, tmp_path: Path) -> None:
    dados = settings.model_dump()
    with pytest.raises(ValueError, match="arquivos_dir"):
        Settings(**{**dados, "arquivos_dir": tmp_path})


# --- Banco em produção ------------------------------------------------------------------------


def test_migracao_preserva_credenciais_e_solicitacoes(settings: Settings) -> None:
    """Uma base da 0.5.0 com dados chega à versão nova sem perder nem mudar linhas."""
    migrate(settings, "0008")
    engine = make_sync_engine(settings)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO compartilhamentos (id, cliente, digest, expira, solicitar,"
                    " revogado) VALUES (1, 'a', 'x', 4102444800, 1, 0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO solicitacoes (id, cliente, numero, estado, criado_em, aberta)"
                    " VALUES (7, 'a', :n, 'pendente', 1.0, :chave)"
                ),
                {"n": CNJ, "chave": f"a:{CNJ}"},
            )
    finally:
        engine.dispose()
    migrate(settings)
    engine = make_sync_engine(settings)
    try:
        with engine.connect() as conn:
            c = conn.execute(compartilhamentos.select()).one()
            s = conn.execute(solicitacoes.select()).one()
    finally:
        engine.dispose()
    assert (c.id, c.cliente, c.solicitar, c.nome) == (1, "a", 1, None)
    assert (s.id, s.estado, s.aberta, s.peca) == (7, "pendente", f"a:{CNJ}", None)


# --- Processo administrativo ------------------------------------------------------------------


@pytest.mark.parametrize("numero", ["SEI-0012.003/2024-11", "10467.720123/2024-55"])
def test_processo_administrativo_com_barra_no_numero(cliente: Cliente, numero: str) -> None:
    url = "https://arquivos.exemplo.com/autos.pdf"
    visao(cliente, "a", "cliente_a")
    texto = _ferramenta(
        cliente,
        "ia",
        "anexar_arquivo",
        numero=numero,
        link=url,
        peca="copia_integral",
        etiquetas="cliente_a",
    )
    nome = json.loads(texto)["entidade"]
    cliente.processar()
    h = headers(emitir(cliente, "a"))
    ficha = f"/v1/entidades/{quote(numero, safe='')}"
    assert cliente.http.get(ficha, headers=h).json()["entidade"] == nome
    [arquivo] = cliente.http.get(f"{ficha}/arquivos", headers=h).json()["arquivos"]
    r = cliente.http.get(arquivo["baixar"], headers=h, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == url
    assert cliente.http.get(f"{ficha}/documentos", headers=h).status_code == 200
