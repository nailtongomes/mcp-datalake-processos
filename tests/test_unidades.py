from __future__ import annotations

from pathlib import Path

import pytest

from datalake.biblioteca import BibliotecaInvalida, carregar
from datalake.chaves import ChaveInvalida, parse_chave
from datalake.formatos import assinatura, detectar, trecho
from datalake.hashing import hash_limpo

from .conftest import fixture_texto


def test_chave_normaliza_cnj_com_e_sem_mascara() -> None:
    a = parse_chave("tjrn-pje-1g:08012341220248200001:capa")
    b = parse_chave("DJEN:0801234-12.2024.8.20.0001:Publicacao")
    assert a.entidade == b.entidade == "0801234-12.2024.8.20.0001"
    assert a.texto == "tjrn-pje-1g:0801234-12.2024.8.20.0001:capa"
    assert b.fonte == "djen" and b.tipo == "publicacao"


@pytest.mark.parametrize(
    "texto", ["sem-dois-pontos", "a:b", "a:b:c:d", "fonte::capa", "fo nte:x:capa", "f:x:9tipo"]
)
def test_chave_invalida(texto: str) -> None:
    with pytest.raises(ChaveInvalida):
        parse_chave(texto)


def test_hash_limpo_ignora_ordem_e_volateis() -> None:
    a = {"x": 1, "y": [1, 2], "consultado_em": "ontem", "itens": [{"v": 1, "visto": "a"}]}
    b = {"itens": [{"visto": "b", "v": 1}], "consultado_em": "hoje", "y": [1, 2], "x": 1}
    volateis = ["consultado_em", "itens.[].visto"]
    assert hash_limpo(a, volateis) == hash_limpo(b, volateis)
    assert hash_limpo(a) != hash_limpo(b)
    assert "consultado_em" in a  # não altera o original


def test_detectar_formato() -> None:
    assert detectar('{"a": 1}') == "json"
    assert detectar("[1, 2]") == "json"
    assert detectar("{não é json") == "texto"
    assert detectar("<html><body>x</body></html>") == "html"
    assert detectar("Processo: 123\nVara: 1ª") == "texto"


def test_assinatura_html_ignora_texto_e_quantidade_de_linhas() -> None:
    base = fixture_texto("pje_capa_html/caso_basico.html")
    outro = (
        base.replace("MARIA DE TESTE", "JOAO OUTRO")
        .replace("sess-8812", "sess-9999")
        .replace(
            '</tbody></table>\n<table class="polo-passivo">',
            '<tr><td><span class="parte">X - CPF: 1 (AUTOR)</span></td></tr></tbody></table>\n'
            '<table class="polo-passivo">',
        )
    )
    assert assinatura(base, "html") == assinatura(outro, "html")
    layout_novo = base.replace('class="propertyView"', 'class="campo-processo"')
    assert assinatura(base, "html") != assinatura(layout_novo, "html")


def test_assinatura_json_por_caminhos() -> None:
    a = '{"items": [{"id": 1, "texto": "a"}, {"id": 2, "texto": "b"}]}'
    b = '{"items": [{"id": 9, "texto": "zzz"}]}'
    c = '{"items": [{"id": 9, "conteudo": "zzz"}]}'
    assert assinatura(a, "json") == assinatura(b, "json") != assinatura(c, "json")


def test_assinatura_texto_por_rotulos() -> None:
    a = "Processo: 1\nÓrgão: 3ª Vara\nIntimação: prazo de 15 dias"
    b = "Processo: 2\nÓrgão: 1ª Vara\nIntimação: outro texto qualquer"
    assert assinatura(a, "texto") == assinatura(b, "texto")


def test_trecho_html_sem_script_e_truncado() -> None:
    html = fixture_texto("pje_capa_html/caso_basico.html")
    t = trecho(html, "html", 60)
    assert "sessao" not in t and len(t) == 60 and t.endswith("…")


def _escrever(pasta: Path, nome: str, codigo: str) -> None:
    (pasta / "scripts" / f"{nome}.py").write_text(codigo, encoding="utf-8")


def test_biblioteca_nao_executa_o_script_ao_carregar(pacote: Path) -> None:
    _escrever(
        pacote,
        "efeito_colateral",
        'raise SystemExit("executou")\nTIPO = "capa"\nVERSAO = 1\n'
        "def reconhece(item):\n    return False\n"
        "def extrai(item):\n    return {}\n",
    )
    bib = carregar([pacote])
    assert "efeito_colateral" in bib.scripts


@pytest.mark.parametrize(
    ("codigo", "erro"),
    [
        (
            'TIPO = "capa"\ndef reconhece(i):\n    return 1\ndef extrai(i):\n    return {}\n',
            "VERSAO",
        ),
        ('TIPO = "capa"\nVERSAO = 1\ndef extrai(i):\n    return {}\n', "reconhece"),
        (
            'TIPO = "x"\nVERSAO = 1\ndef reconhece(i):\n    return 1\n'
            "def extrai(i):\n    return {}\n",
            "schema",
        ),
        (
            'TIPO = "capa"\nVERSAO = 1\nFORMATOS = ("pdf",)\ndef reconhece(i):\n    return 1\n'
            "def extrai(i):\n    return {}\n",
            "FORMATOS",
        ),
        ("def (:", "sintaxe"),
    ],
)
def test_biblioteca_recusa_contrato_quebrado(pacote: Path, codigo: str, erro: str) -> None:
    _escrever(pacote, "quebrado", codigo)
    with pytest.raises(BibliotecaInvalida, match=erro):
        carregar([pacote])


def test_schema_valida_formato_cnj() -> None:
    from .conftest import PACOTE

    bib = carregar([PACOTE])
    capa = bib.schemas["capa"]
    ok = {
        "numero": "0801234-12.2024.8.20.0001",
        "classe": "Classe X",
        "orgao_julgador": "Vara",
        "partes": [{"polo": "ativo", "nome": "Fulano"}],
    }
    assert capa.erros(ok) == []
    assert any("numero" in e for e in capa.erros({**ok, "numero": "123"}))
