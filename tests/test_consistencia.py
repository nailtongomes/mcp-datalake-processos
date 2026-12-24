"""Consistência da saída e das consultas (issue 65): AB2L, contagem, bordas do MCP e fontes."""

from __future__ import annotations

from typing import Any

import pytest

from datalake.ab2l import exportar, midia
from datalake.biblioteca import carregar
from datalake.consolidacao import Registro, consolidar
from datalake.pipeline import _mesclar

from .conftest import FIXTURES, PACOTE, Cliente
from .test_esteira import CNJ
from .test_mcp import _base, _ferramenta

BIB = carregar([PACOTE])


def _reg(fonte: str, tipo: str, dados: dict[str, Any], quando: float = 1.0) -> Registro:
    assert not BIB.schemas[tipo].erros(dados), BIB.schemas[tipo].erros(dados)
    return Registro(f"{fonte}:{CNJ}:{tipo}", fonte, tipo, dados, quando)


def _capa(**extra: Any) -> dict[str, Any]:
    return {"numero": CNJ, "classe": "Cível", "orgao_julgador": "1ª Vara Cível", **extra}


# --- AB2L -----------------------------------------------------------------------------------


def test_ab2l_uf_e_a_da_oab_escolhida() -> None:
    advogado = {"nome": "ANA TESTE", "oab": "MA12345", "oabs": ["MA12345", "RJ67890"], "uf": "RJ"}
    ficha = consolidar([], BIB)
    ficha["listas"]["partes"] = [{"nome": "AUTOR", "polo": "ativo", "advogados": [advogado]}]
    [saida] = exportar(CNJ, ficha)[0]["advogados"]
    assert (saida["oab"], saida["ufOab"]) == ("12345", "MA")
    assert [d["valor"] for d in saida["dadosComplementares"]] == ["RJ67890"]
    # Sem UF na inscrição, vale a que a fonte declarou.
    advogado.update(oab="12345", oabs=[])
    [saida] = exportar(CNJ, ficha)[0]["advogados"]
    assert (saida["oab"], saida["ufOab"]) == ("12345", "RJ")


@pytest.mark.parametrize(
    ("veio", "sai"),
    [
        ("APPLICATION_PDF", "application/pdf"),
        ("PDF", "application/pdf"),
        ("TEXT_HTML", "text/html"),
        ("application/pdf", "application/pdf"),
        ("IMAGE_JPEG", "image/jpeg"),
        (None, ""),
        ("coisa", "coisa"),
    ],
)
def test_ab2l_mime_e_tipo_de_midia(veio: str | None, sai: str) -> None:
    assert midia(veio) == sai


def test_contrato_ab2l_documento_status_e_instancia() -> None:
    """O que a 0.7 entregava e o cliente lê: id_pdpj, mimeType, instância e situação."""
    documento = {
        "id": "9001",
        "nome": "Sentença",
        "tipo": "Sentença",
        "mime": "APPLICATION_PDF",
        "ids": {"pdpj": "0f0e-uuid"},
    }
    ficha = consolidar(
        [
            _reg("tjrn-1g-eproc", "capa", _capa(status="MOVIMENTO")),
            _reg("pdpj", "documentos", {"documentos": [documento]}),
        ],
        BIB,
    )
    [ab] = exportar(CNJ, ficha)
    assert ab["capa"]["status"] == "MOVIMENTO"
    assert ab["capa"]["orgao"]["instancia"] == "G1"  # a capa do eproc não declara o grau
    [doc] = ab["documentos"]
    assert doc["mimeType"] == "application/pdf"
    assert {"tipo": "id_pdpj", "tipoDado": "texto", "valor": "0f0e-uuid"} in doc[
        "dadosComplementares"
    ]


def test_instancia_pelo_andamento_mais_recente() -> None:
    movs = [
        {"id": f"m{i}", "data_hora": f"2026-0{i}-01T10:00:00", "descricao": f"ato {i}", "grau": g}
        for i, g in ((1, "G1"), (2, "G2"))
    ]
    ficha = consolidar(
        [_reg("eproc", "capa", _capa()), _reg("pdpj", "movimentacao", {"movimentos": movs})], BIB
    )
    assert exportar(CNJ, ficha)[0]["capa"]["orgao"]["instancia"] == "G2"


def test_captura_sem_o_id_do_pdpj_nao_apaga_o_que_ja_se_tinha() -> None:
    schema = BIB.schemas["documentos"]
    base = {"id": "9001", "nome": "Sentença", "tipo": "Sentença"}
    antes = {"documentos": [{**base, "ids": {"pdpj": "uuid", "codex": "7"}}]}
    depois = {"documentos": [{**base, "ids": {"codex": "8"}, "links": {"texto": "https://x/t"}}]}
    [doc] = _mesclar(antes, depois, schema)["documentos"]
    assert doc["ids"] == {"pdpj": "uuid", "codex": "8"}


# --- Fontes que discordam -------------------------------------------------------------------


def test_sim_explicito_vence_o_nao_de_outra_fonte() -> None:
    """O PDPJ manda ``false`` quando não sabe; a divergência continua à vista."""
    ficha = consolidar(
        [
            _reg("pdpj", "capa", _capa(justica_gratuita=False, segredo_justica=False)),
            _reg("tjrn-1g-eproc", "capa", _capa(justica_gratuita=True)),
        ],
        BIB,
    )
    campo = ficha["campos"]["justica_gratuita"]
    assert campo["valor"] is True and campo["fonte"] == "tjrn-1g-eproc"
    assert campo["conflito"] and campo["alternativas"][0]["valor"] is False
    assert [c["criterio"] for c in ficha["conflitos"]] == ["o sim explícito"]
    assert ficha["campos"]["segredo_justica"]["valor"] is False


def test_captura_parcial_do_pje_mantem_a_autuacao(cliente: Cliente) -> None:
    chave = f"tjrn-pje-1g:{CNJ}:captura"
    pasta = FIXTURES / "pje_autos_html"
    completa, parcial = (
        (pasta / f"{n}.html").read_text(encoding="utf-8").replace("0801234-12.2024.8.20.0001", CNJ)
        for n in ("caso_detalhes", "caso_parcial")
    )
    for corpo in (completa, parcial):
        cliente.enviar(chave, corpo, motor="pje")
        cliente.processar()
    campos = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()["consolidado"]["campos"]
    assert campos["data_autuacao"]["valor"] == "2024-01-15"
    assert campos["valor_causa"]["valor"] == 15000.5
    assert campos["justica_gratuita"]["valor"] is True


# --- Contagem -------------------------------------------------------------------------------


def test_contar_por_etiqueta(cliente: Cliente) -> None:
    _base(cliente)  # um processo com cliente_a e interno_x, outro com cliente_b
    r = cliente.get("/v1/analises/contagem?por=etiqueta", "ia").json()
    grupos = {g["etiqueta"]: g["entidades"] for g in r["grupos"]}
    assert grupos == {"cliente_a": 1, "interno_x": 1, "cliente_b": 1}
    assert r["total"] == 2  # quem tem duas etiquetas conta uma vez no total
    cruzado = cliente.get("/v1/analises/contagem?por=etiqueta,dias_parado", "ia").json()
    assert cruzado["total"] == 2 and len(cruzado["grupos"]) == 3
    texto = _ferramenta(cliente, "ia", "contar_processos", por="etiqueta")
    assert "| cliente_a | 1 |" in texto and "Total: 2" in texto
    # Etiqueta é organização interna: o cliente não conta por ela.
    assert "para leitor" in _ferramenta(cliente, "leitor_a", "contar_processos", por="etiqueta")


def test_contar_sem_etiqueta_e_coluna_inexistente(cliente: Cliente) -> None:
    from .test_esteira import CAPA, HTML

    cliente.enviar(CAPA, HTML)
    cliente.processar()
    assert "| — | 1 |" in _ferramenta(cliente, "ia", "contar_processos", por="etiqueta")
    r = cliente.get("/v1/analises/contagem?por=tribunall", "ia")
    assert r.status_code == 422 and "quis dizer tribunal" in r.json()["detail"]
    texto = _ferramenta(cliente, "ia", "contar_processos", por="inexistente")
    assert (
        "coluna desconhecida: inexistente" in texto and "contar_processos sem argumentos" in texto
    )
    assert cliente.get("/v1/analises/contagem?por=qtd_nada", "ia").status_code == 422


# --- Bordas do MCP --------------------------------------------------------------------------


def test_argumentos_ruins_no_mcp_voltam_curtos(cliente: Cliente) -> None:
    for formato in ("texto", "perfil"):
        for vazio in ("", "   "):
            texto = _ferramenta(
                cliente, "ia", "processos_da_pessoa", documento_ou_oab=vazio, formato=formato
            )
            assert "veio vazio" in texto and "CPF" in texto and "307" not in texto
    for limite in (0, -3):
        texto = _ferramenta(cliente, "ia", "buscar_processos", limite=limite)
        assert "limite: use 1 ou mais" in texto
    casos = [
        _ferramenta(cliente, "ia", "buscar_processos", limite="muitos", formato="xml"),
        _ferramenta(cliente, "ia", "processos_da_pessoa", documento_ou_oab="RN1", polo="lado"),
        _ferramenta(cliente, "ia", "ficha_processo"),
    ]
    assert "limite: precisa ser um número inteiro" in casos[0] and "formato: use um" in casos[0]
    assert "polo: use um destes" in casos[1] and "é obrigatório" in casos[2]
    for texto in casos:
        assert "pydantic" not in texto and "input_value" not in texto and len(texto) < 400
