"""Ficha objetiva: o fato mais recente vence onde a lei do campo manda (D-22), marcos (D-23),
dado da IA abaixo do script (D-24) e a ficha em Markdown (D-25)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datalake.biblioteca import BibliotecaInvalida, carregar
from datalake.consolidacao import Registro, consolidar

from .conftest import PACOTE, Cliente, fixture_texto

CNJ = "1000003-05.2020.8.20.0001"
JUSBR = json.loads(fixture_texto("captura_jusbr_json/caso_jusbr_v2.json"))
DJEN = json.loads(fixture_texto("captura_jusbr_json/caso_djen_avulso.json"))


def _capa(classe: str, consultado_em: str | None = None, **extra: Any) -> dict[str, Any]:
    dados: dict[str, Any] = {
        "numero": CNJ,
        "classe": classe,
        "orgao_julgador": "9ª Vara Cível da Comarca de Exemplo",
        "partes": [{"polo": "ativo", "nome": "EMPRESA EXEMPLO LTDA."}],
        **extra,
    }
    if consultado_em:
        dados["consultado_em"] = consultado_em
    return dados


def _pub(data: str, classe: str) -> dict[str, Any]:
    return {
        "numero_processo": CNJ,
        "publicacoes": [
            {
                "id": "t" + "0" * 16,
                "data_disponibilizacao": data,
                "classe": classe,
                "texto": "x" * 20,
            }
        ],
    }


def _mov(*itens: tuple[str, str]) -> dict[str, Any]:
    return {
        "numero_processo": CNJ,
        "movimentos": [
            {"id": f"m{i:016x}", "data_hora": d, "descricao": t} for i, (d, t) in enumerate(itens)
        ],
    }


def test_classe_mais_recente_e_transicao_vencem_a_capa_desatualizada() -> None:
    """O caso real que motivou D-22: o portal mostra a classe antiga, o DJEN e um andamento
    mostram a nova. Por prioridade de fonte a ficha mostraria a classe errada."""
    bib = carregar([PACOTE])
    registros = [
        Registro(
            "jusbr:x:capa", "jusbr", "capa", _capa("Procedimento Comum Cível", "2026-12-10"), 3
        ),
        Registro(
            "djen:x:publicacao",
            "djen",
            "publicacao",
            _pub("2026-11-24", "CUMPRIMENTO DE SENTENçA"),
            2,
        ),
        Registro(
            "jusbr:x:movimentacao",
            "jusbr",
            "movimentacao",
            _mov(
                (
                    "2022-11-30T08:37:52",
                    "Evoluída a classe de PROCEDIMENTO COMUM CÍVEL (7) para "
                    "CUMPRIMENTO DE SENTENÇA (156)",
                ),
                ("2021-04-07T17:06:16", "Julgado procedente o pedido"),
                ("2021-04-07T21:09:53", "Expedição de Outros documentos."),
            ),
            1,
        ),
    ]
    c = consolidar(registros, bib)
    classe = c["campos"]["classe"]
    assert classe["valor"] == "CUMPRIMENTO DE SENTENÇA"  # grafia da fonte prioritária do grupo
    assert classe["fontes"] == ["jusbr", "djen"]
    assert classe["criterio"] == "recente"
    assert classe["data"] == "2026-11-24"
    assert classe["conflito"] is False
    (antiga,) = classe["alternativas"]
    assert antiga["valor"] == "Procedimento Comum Cível"
    assert antiga["substituido_em"] == "2022-11-30T08:37:52"
    assert c["conflitos"] == []
    # Marcos: o que importa, sem o ruído.
    assert [(m["marco"], m["data"][:10]) for m in c["marcos"]] == [
        ("sentença", "2021-04-07"),
        ("mudança de classe", "2022-11-30"),
    ]
    assert "marco" not in c["listas"]["movimentos"][1]  # "Expedição de Outros documentos."


def test_recente_sem_transicao_e_empate() -> None:
    bib = carregar([PACOTE])
    antiga = Registro(
        "djen:x:publicacao", "djen", "publicacao", _pub("2019-05-01", "Procedimento Comum Cível"), 1
    )
    capa = Registro(
        "jusbr:x:capa", "jusbr", "capa", _capa("Cumprimento de Sentença", "2026-12-10"), 2
    )
    c = consolidar([antiga, capa], bib)["campos"]["classe"]
    # Datas diferentes: evolução, não briga.
    assert (c["valor"], c["conflito"]) == ("Cumprimento de Sentença", False)
    assert c["alternativas"][0]["data"] == "2019-05-01"

    # Mesma data, valores diferentes, nenhum andamento explicando: dúvida de verdade.
    outra = Registro("pje:x:capa", "pje", "capa", _capa("Execução Fiscal", "2026-12-10"), 3)
    c2 = consolidar([capa, outra], bib)
    assert c2["campos"]["classe"]["conflito"] is True
    assert c2["conflitos"][0]["criterio"] == "mais recente"

    # Campo com critério de prioridade continua como antes (D-20).
    a = Registro("jusbr:x:capa", "jusbr", "capa", _capa("A", valor_causa=10.0), 1)
    b = Registro("autos:x:capa", "autos", "capa", _capa("A", valor_causa=20.0), 2)
    v = consolidar([a, b], bib)["campos"]["valor_causa"]
    assert (v["valor"], v["conflito"], "criterio" in v) == (10.0, True, False)


def test_dado_publicado_pela_ia_fica_abaixo_do_script() -> None:
    bib = carregar([PACOTE])
    ia = Registro("jusbr:x:capa", "jusbr", "capa", _capa("A", valor_causa=99.0), 2, externo=True)
    script = Registro("djen:x:capa", "djen", "capa", _capa("A", valor_causa=10.0), 1)
    v = consolidar([ia, script], bib)["campos"]["valor_causa"]
    # jusbr vem antes de djen na prioridade, mas o valor da IA perde para o de um script.
    assert (v["valor"], v["fonte"], v["conflito"]) == (10.0, "djen", True)


def test_pacote_invalido_e_recusado(tmp_path: Path) -> None:
    pasta = tmp_path / "p"
    (pasta / "schemas").mkdir(parents=True)
    (pasta / "pacote.json").write_text(
        json.dumps(
            {
                "prioridade_fontes": ["a"],
                "transicoes": [
                    {"campo": "c", "lista": "l", "texto": "t", "data": "d", "padrao": "sem grupos"}
                ],
            }
        )
    )
    with pytest.raises(BibliotecaInvalida, match="grupos de e para"):
        carregar([pasta])
    (pasta / "pacote.json").write_text(
        json.dumps({"prioridade_fontes": [], "criterios": {"c": "x"}})
    )
    with pytest.raises(BibliotecaInvalida, match="criterios"):
        carregar([pasta])


def test_capturas_separadas_viram_ficha_objetiva(cliente: Cliente) -> None:
    """JusBR (formato v2) e um item cru do DJEN chegam separados, pela mesma porta."""
    cliente.enviar(f"n8n:{CNJ}:captura", JUSBR, etiquetas=["Campanha-X"])
    cliente.enviar(f"n8n:{CNJ}:captura", DJEN)
    # Uma terceira coisa sem script (o resumo .md do n8n): fica pendente, não some.
    cliente.enviar(f"n8n:{CNJ}:resumo-md", "# Processo\n\nresumo gerado pelo n8n", formato="texto")
    cliente.processar()

    nota = cliente.get(f"/v1/entidades/{CNJ}").json()
    assert {r["chave"] for r in nota["registros"]} == {
        f"jusbr:{CNJ}:capa",
        f"jusbr:{CNJ}:movimentacao",
        f"jusbr:{CNJ}:documentos",
        f"djen:{CNJ}:publicacao",
    }
    c = nota["consolidado"]
    assert c["campos"]["classe"]["valor"] == "CUMPRIMENTO DE SENTENÇA"
    assert c["conflitos"] == []
    assert nota["pendentes"] == {f"n8n:{CNJ}:resumo-md": 1}
    assert [d["id"] for d in c["listas"]["documentos"]] == [
        "doc-0001",
        "doc-0002",
        "doc-0003",
        "doc-0004",
    ]

    r = cliente.get(f"/v1/entidades/{CNJ}?formato=md")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    md = r.text
    assert md.startswith(f"# Processo {CNJ}\n")
    assert "| Classe | CUMPRIMENTO DE SENTENÇA | jusbr, djen |" in md
    assert "substitui “Procedimento Comum Cível”" in md
    assert "| Valor da causa | R$ 10.000,00 | jusbr |" in md
    assert "**trânsito em julgado**" in md and "**retorno do 2º grau**" in md
    assert "Expedição de Outros documentos" not in md  # ruído fica fora da ficha
    assert md.count("| Acórdão.html |") == 1  # juntado duas vezes no mesmo dia
    assert "Petição inicial: está nos documentos do processo, sem o texto: peça a peça." in md
    assert "adv.: BELTRANO ADVOGADO (RN0001), CICLANO ADVOGADO (RN0002)" in md  # do diário (D-315)
    assert "Etiquetas: campanha-x." in md
    assert f"`n8n:{CNJ}:resumo-md`: 1 captura(s) aguardando padronização" in md

    # A mesma publicação de novo, agora pelo script do DJEN (motor djen): mesmo item, sem versão.
    cliente.enviar(f"djen:{CNJ}:publicacao", DJEN, motor="djen")
    cliente.processar()
    versoes = cliente.get(f"/v1/chaves/djen:{CNJ}:publicacao/versoes").json()["versoes"]
    assert len(versoes) == 1

    resumo = cliente.get("/v1/resumo", "ia").json()
    assert (resumo["entidades"], resumo["entidades_com_conflito"]) == (1, 0)
    assert resumo["grupos_abertos"] == 1

    # O leitor sem acesso não lê a ficha; a UI é a esteira.
    assert cliente.get(f"/v1/entidades/{CNJ}?formato=md", "leitor_a").status_code == 404
    assert "Padronização" in cliente.http.get("/ui").text
