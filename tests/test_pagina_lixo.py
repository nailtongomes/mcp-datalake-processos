"""Página que não traz processo é aceita, reconhecida pelo parser de lixo e descartada (D-249)."""

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from datalake import trocas
from datalake.biblioteca import LIXO, carregar, fixtures
from datalake.executor import classificar

from .conftest import Cliente
from .test_esteira import CNJ, HTML

PACOTES = Path(__file__).parents[1] / "pacotes"
CASOS = PACOTES / "juridico" / "fixtures" / "pagina_lixo"
LOGIN = (CASOS / "caso_login_pje.html").read_text(encoding="utf-8")
PJE = "tjrn-pje-1g"
RECESSO = "<body><p>Portal em recesso forense</p></body>"
TIPOS = ("capa", "movimentos", "publicacao", "captura", "documentos", "peticao-inicial", "acesso")

# Têm informação, ou podem ter: na dúvida, quem decide é a equipe.
NAO_SAO_LIXO = {
    "segredo": "<body><h1>Acesso negado</h1><p>Processo em segredo de justiça.</p></body>",
    "sigilo_json": '{"error": "processo sigiloso", "status": 403}',
    "capa_com_login": f"<body><input type='password'><p>Processo {CNJ}</p><p>Classe: X</p></body>",
    "andamento": "<body><p>Juntada de petição. Autor: acesso negado ao imóvel.</p>"
    + "<p>Decisão proferida nos autos.</p>" * 60
    + "</body>",
    "curta": "<body><p>Processo arquivado em 10/03/2024</p></body>",
    "json_com_dado": '{"message": "ok", "status": 200, "processo": {"classe": "Execução"}}',
    "json_lista": '[{"nome": "Movimentação"}]',
    "texto_longo": "Nenhum registro encontrado na vistoria. " + "O imóvel foi periciado. " * 30,
    "vara_503": "<body><p>Distribuído em 503 dias, sala 404, à 2ª Vara Cível</p></body>",
    "moldura": "<html><body><iframe src='doc.pdf'></iframe></body></html>",
    "encerrada": "<body><p>Sessão encerrada às 15h, com sentença lida em audiência.</p></body>",
}


def reconhece(texto: str) -> bool:
    bib = carregar([PACOTES / "juridico"])
    candidatos = [asdict(c) for c in bib.candidatos(LIXO, "html", None)]
    assert candidatos
    return classificar(texto, candidatos)["status"] == "ok"


@pytest.mark.parametrize("nome", NAO_SAO_LIXO)
def test_na_duvida_nao_e_lixo(nome: str) -> None:
    assert not reconhece(NAO_SAO_LIXO[nome])


def test_nenhum_caso_aprovado_da_biblioteca_e_lixo() -> None:
    bib = carregar([PACOTES / "juridico"])
    outros = [f for f in fixtures(bib) if bib.scripts[f.script].tipo != LIXO]
    assert len(outros) > 40
    assert not [f.caso for f in outros if reconhece(f.caminho.read_text(encoding="utf-8"))]


@pytest.mark.parametrize("tipo", TIPOS)
def test_lixo_e_aceito_e_descartado_em_qualquer_tipo(cliente: Cliente, tipo: str) -> None:
    casos = [p for p in sorted(CASOS.glob("caso_*")) if not p.name.endswith("esperado.json")]
    ids = {}
    for n, p in enumerate(casos):
        texto = p.read_text(encoding="utf-8")
        ids[cliente.enviar(f"fonte-{n}:{CNJ}:{tipo}", texto)["id"]] = p.name
    cliente.processar()
    itens = cliente.get("/v1/operacao/lote", "ia", params={"ids": list(ids)}).json()["itens"]
    fora = {ids[i["id"]]: i["estado"] for i in itens if i["estado"] != "descartado"}
    assert not fora
    assert not cliente.get("/v1/grupos").json()["grupos"]


def test_descarte_guarda_o_motivo_e_nao_mexe_na_ficha(cliente: Cliente) -> None:
    chave = f"{PJE}:{CNJ}:capa"
    cliente.enviar(chave, HTML)
    cliente.processar()
    antes = cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"]
    codigo = cliente.enviar(chave, LOGIN)["id"]
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{CNJ}").json()["consolidado"] == antes
    [e] = cliente.get("/v1/auditoria?acao=descartar_lixo").json()["itens"]
    assert e["alvo"] == f"bruto:{codigo}" and "login" in e["detalhes"]["motivo"]
    assert "Senha" not in json.dumps(e)


def test_acervo_historico_nunca_e_descartado(cliente: Cliente) -> None:
    quando = {"historico": True, "capturado_em": "2024-01-01T00:00:00Z"}
    codigo = cliente.enviar(f"{PJE}:{CNJ}:capa", LOGIN, **quando)["id"]
    cliente.processar()
    [i] = cliente.get(f"/v1/operacao/lote?ids={codigo}", "ia").json()["itens"]
    assert i["estado"] == "sem_script"


def test_ninguem_envia_captura_com_o_tipo_reservado(cliente: Cliente) -> None:
    r = cliente.post("/v1/brutos", "robo", json={"chave": f"pje:{CNJ}:{LIXO}", "conteudo": "x"})
    assert r.status_code == 422 and "reservado" in r.text


def proposta(cliente: Cliente, troca: str, novo: str) -> dict[str, Any]:
    codigo = (CASOS.parents[1] / "scripts" / "pagina_lixo.py").read_text(encoding="utf-8")
    codigo = re.sub(r"^VERSAO = \d+", "VERSAO = 99", codigo, flags=re.M)
    assert troca in codigo
    r = cliente.post(
        "/v1/propostas",
        "ia",
        json={
            "nome": "pagina_lixo",
            "codigo": codigo.replace(troca, novo, 1),
            "exemplos": [{"entrada": RECESSO, "esperado": {"lixo": "nao_encontrado"}}],
        },
    )
    assert r.status_code == 201, r.text
    corpo: dict[str, Any] = r.json()
    return corpo


def test_layout_novo_de_lixo_entra_por_proposta_e_o_descartado_e_revisto(cliente: Cliente) -> None:
    """Testada nas pendências de todos os tipos. Aprovada, limpa a pendência e julga de novo o que
    a versão anterior descartou."""
    pendente = cliente.enviar(f"{PJE}:{CNJ}:capa", RECESSO)["id"]
    descartado = cliente.enviar(f"outra:{CNJ}:movimentos", LOGIN)["id"]
    cliente.processar()
    p = proposta(cliente, 'r"processo (?:', 'r"recesso forense|processo (?:')
    assert p["pendencias"] == {"resolve": 1}
    assert not p["bloqueios"]
    assert "pessoa" in str(trocas.por_que_nao(p, True))
    ok = cliente.post(f"/v1/propostas/{p['id']}/aprovar", json={"motivo": "conferido"}).json()
    assert ok["reprocessados"] == 2
    cliente.processar()
    q = {"ids": [pendente, descartado]}
    itens = cliente.get("/v1/operacao/lote", "ia", params=q).json()["itens"]
    assert [i["estado"] for i in itens] == ["descartado"] * 2
    assert not cliente.get("/v1/grupos").json()["grupos"]


def test_parser_que_passaria_a_descartar_pagina_boa_e_barrado(cliente: Cliente) -> None:
    cliente.enviar(f"{PJE}:{CNJ}:capa", HTML)
    cliente.processar()
    p = proposta(cliente, "return _motivo(item) is not None", "return True")
    assert p["bloqueios"]  # os casos de lixo quebram; a capa boa continua da capa
    assert not p["backtest"]["piorou"]
