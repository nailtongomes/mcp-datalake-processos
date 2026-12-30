"""Julgamentos, resultado de hoje, caminho e classe pela tabela do CNJ (D-330 a D-332)."""

import pytest

from datalake import trajeto
from datalake.consolidacao import Registro, consolidar, resumo
from datalake.ficha import ficha_markdown
from datalake.objetiva import ficha_objetiva
from datalake.simples import ficha_simples

from .conftest import FIXTURES, Cliente
from .test_fase import BIB, INICIO, N, _registros

IMPROCEDENTE = ("2025-02-01", "Julgado improcedente o pedido", "G1")
APELOU = ("2025-03-01", "Juntada de Petição de apelação", "G1")
SUBIU = ("2025-04-01", "Remetidos os autos em grau de recurso", "G1")
BAIXOU = ("2025-10-01", "Baixa Definitiva", "G2")


def _ficha(*andamentos: tuple[str, ...], **k) -> dict:
    return consolidar(_registros(*andamentos, **k), BIB)


def _julgados(c: dict) -> list[tuple]:
    return [(j["data"], j["especie"], j["resultado"]) for j in c["julgamentos"]]


def test_dois_julgamentos_um_em_cada_fase() -> None:
    """O processo é julgado na ação e, anos depois, na cobrança: são dois, e o da ação não muda."""
    c = _ficha(
        (*INICIO, "G1"),
        ("2025-02-01", "Julgado procedente o pedido", "G1"),
        ("2025-02-20", "Embargos de Declaração Não-acolhidos", "G1"),
        APELOU,
        SUBIU,
        ("2025-08-01", "Conhecido o recurso de parte e não-provido", "G2"),
        ("2025-09-20", "Transitado em Julgado em 20/09/2025", "G2"),
        BAIXOU,
        ("2025-11-01", "Execução/Cumprimento de Sentença Iniciada", "G1"),
        ("2026-02-01", "Rejeitada a impugnação ao cumprimento de sentença", "G1"),
        ("2026-06-01", "Extinta a execução ou o cumprimento da sentença", "G1"),
        ("2026-07-01", "Arquivado Definitivamente", "G1"),
    )
    assert _julgados(c) == [
        ("2025-02-01", "mérito", "procedente"),
        ("2025-02-20", "embargos de declaração", "não acolhidos"),
        ("2025-08-01", "recurso", "não provido"),
        ("2026-02-01", "impugnação ao cumprimento", "não acolhida"),
        ("2026-06-01", "extinção da execução", "extinta"),
    ]
    fases = {j["data"]: j["fase"] for j in c["julgamentos"]}
    assert (fases["2025-02-01"], fases["2026-06-01"]) == ("Conhecimento", "Cumprimento de Sentença")
    assert [j["instancia"] for j in c["julgamentos"][1:3]] == ["1º grau", "2º grau"]
    assert all(j["evidencia"] and j["lista"] == "movimentos" for j in c["julgamentos"])
    assert trajeto.em_palavras(c) == "Procedente, sentença mantida no recurso"
    assert trajeto.onde_esta(c["indicadores"]) == "Cumprimento de Sentença, arquivado"
    # O resumo, que alimenta a lista e a planilha, diz o mesmo sem a ficha inteira.
    assert trajeto.em_palavras(resumo(c, BIB)) == trajeto.em_palavras(c)


@pytest.mark.parametrize(
    ("andamentos", "dito"),
    [
        ([], None),
        ([IMPROCEDENTE], "Improcedente"),
        # Quem perdeu tudo é quem recorreu: dá para dizer quem ganhou, e não manda ler.
        (
            [IMPROCEDENTE, APELOU, ("2025-08-01", "Conhecido o recurso e provido em parte", "G2")],
            "Improcedente, sentença reformada em parte no recurso",
        ),
        (
            [IMPROCEDENTE, APELOU, ("2025-08-01", "Conhecido o recurso de parte e provido", "G2")],
            "Improcedente, sentença reformada no recurso",
        ),
        (
            [
                ("2025-02-01", "Julgado procedente o pedido", "G1"),
                ("2025-08-01", "Conhecido o recurso de parte e provido", "G2"),
            ],
            "Procedente, sentença reformada no recurso: leia o acórdão",
        ),
        (
            [IMPROCEDENTE, ("2025-02-20", "Embargos de Declaração Acolhidos", "G1")],
            "Improcedente, sentença corrigida em embargos de declaração",
        ),
        # O recurso julgado antes da sentença é de outra decisão.
        (
            [("2024-06-01", "Conhecido o recurso de parte e provido", "G2"), IMPROCEDENTE],
            "Improcedente",
        ),
        # A cobrança que acaba não troca o resultado da ação; o acordo, sim.
        (
            [
                ("2025-02-01", "Julgado procedente o pedido", "G1"),
                ("2025-11-01", "Execução/Cumprimento de Sentença Iniciada", "G1"),
                ("2026-06-01", "Extinto o processo sem resolução do mérito", "G1"),
            ],
            "Procedente",
        ),
        (
            [
                ("2025-02-01", "Julgado procedente o pedido", "G1"),
                ("2025-11-01", "Execução/Cumprimento de Sentença Iniciada", "G1"),
                ("2026-06-01", "Homologada a Transação", "G1"),
            ],
            "Acordo",
        ),
        # Houve sentença, e o andamento não diz qual: isso é dito, e não adivinhado.
        (
            [("2025-02-01", "Sentença", "G1")],
            "Julgado, e o andamento não diz o resultado: leia a decisão",
        ),
        # Escrita curta de alguns tribunais.
        ([("2025-02-01", "Desistência", "G1")], "Extinto sem mérito"),
    ],
)
def test_resultado_de_hoje(andamentos: list[tuple[str, ...]], dito: str | None) -> None:
    assert trajeto.em_palavras(_ficha((*INICIO, "G1"), *andamentos)) == dito


def test_acordo_depois_do_transito_nao_desfaz_o_que_ja_houve() -> None:
    """O acordo vira o resultado; o trânsito continua, e a sentença ainda prova a citação."""
    c = _ficha(
        (*INICIO, "G1"),
        ("2025-02-01", "Julgado procedente o pedido", "G1"),
        ("2025-04-01", "Trânsito em julgado", "G1"),
        ("2025-05-01", "Homologada a Transação", "G1"),
    )
    lidos = c["indicadores"]
    assert (lidos["desfecho"]["valor"], lidos["fase"]["valor"]) == ("acordo", "Transitado")
    assert lidos["citacao"]["valor"] == "deduzida"
    assert lidos["citacao"]["evidencia"] == "Julgado procedente o pedido"


def test_o_mesmo_julgamento_no_diario_e_no_andamento_conta_uma_vez() -> None:
    longo = "Vistos os autos da ação em epígrafe. " * 12
    pubs = (("2025-02-05", longo + "Ante o exposto, julgo improcedente o pedido."),)
    c = _ficha((*INICIO, "G1"), IMPROCEDENTE, pubs=pubs)
    assert _julgados(c) == [("2025-02-01", "mérito", "improcedente")]
    assert "inferido" not in c["indicadores"]["desfecho"]
    # Só no diário: vale, e a ficha diz que saiu de texto corrido.
    c = _ficha((*INICIO, "G1"), pubs=pubs)
    assert _julgados(c) == [("2025-02-05", "mérito", "improcedente")]
    assert c["indicadores"]["desfecho"]["inferido"] is True


def test_caminho_com_reabertura() -> None:
    c = _ficha(
        (*INICIO, "G1"),
        ("2025-02-01", "Julgado procedente o pedido", "G1"),
        ("2025-05-01", "Transitado em Julgado em 01/05/2025", "G1"),
        ("2025-06-01", "Arquivado Definitivamente", "G1"),
        ("2026-03-01", "Processo Desarquivado", "G1"),
        ("2026-03-02", "Execução/Cumprimento de Sentença Iniciada", "G1"),
        ("2026-05-01", "Processo Suspenso por Execução Frustrada", "G1"),
    )
    assert [(p["desde"][:10], p["fase"], p["situacao"]) for p in c["caminho"]] == [
        ("2024-01-10", "Conhecimento", "Em andamento"),
        ("2025-02-01", "Sentenciado", "Em andamento"),
        ("2025-05-01", "Transitado", "Em andamento"),
        ("2025-06-01", "Transitado", "Arquivado"),
        ("2026-03-01", "Transitado", "Em andamento"),
        ("2026-03-02", "Cumprimento de Sentença", "Em andamento"),
        ("2026-05-01", "Cumprimento de Sentença", "Suspenso"),
    ]
    assert c["caminho"][-1]["evidencia"] == "Processo Suspenso por Execução Frustrada"
    assert trajeto.onde_esta(c["indicadores"]) == "Cumprimento de Sentença, suspenso"


def test_classe_original_atual_e_a_que_ficou_para_tras() -> None:
    trocou = (
        "2025-11-01",
        "Evoluída a classe de PROCEDIMENTO COMUM CÍVEL (7) para CUMPRIMENTO DE SENTENÇA (156)",
        "G1",
    )
    c = _ficha((*INICIO, "G1"), trocou, capa={"classe": "Cumprimento de Sentença"})
    assert c["classes"]["atual"]["codigo"] == "156"
    assert c["classes"]["atual"]["grupo"] == "cumprimento"
    assert c["classes"]["original"]["codigo"] == "7"
    assert "desatualizada" not in c["classes"]
    # A cobrança começou e ninguém trocou a classe.
    c = _ficha(
        (*INICIO, "G1"),
        ("2025-02-01", "Julgado procedente o pedido", "G1"),
        ("2025-11-01", "Execução/Cumprimento de Sentença Iniciada", "G1"),
        capa={"classe": "Procedimento Comum Cível"},
    )
    assert c["classes"]["desatualizada"] is True
    # A classe do recurso não é a da ação, e a que ninguém guardou não se inventa.
    c = _ficha(("2025-01-01", "Distribuído por sorteio", "G2"), capa={"classe": "Apelação Cível"})
    assert "original" not in c["classes"]
    # Nome que a tabela não tem: nada se afirma.
    assert not _ficha((*INICIO, "G1"), capa={"classe": "Ação Inventada"}).get("classes")


def test_as_fichas_contam_a_mesma_historia(cliente: Cliente) -> None:
    """A completa, a simples, a objetiva, a lista e a planilha leem do mesmo lugar."""
    movimentos = [
        {"id": f"m{i}", "data_hora": f"{d}T10:00:00", "descricao": t, "grau": g}
        for i, (d, t, g) in enumerate(
            [
                (*INICIO, "G1"),
                IMPROCEDENTE,
                APELOU,
                SUBIU,
                ("2025-08-01", "Conhecido o recurso de parte e provido em parte", "G2"),
                ("2025-08-10", "Processo suspenso", "G2"),
            ]
        )
    ]
    registros = [
        Registro(
            f"jusbr:{N}:movimentacao",
            "jusbr",
            "movimentacao",
            {"numero_processo": N, "movimentos": movimentos},
            1,
        )
    ]
    c = consolidar(registros, BIB)
    dito = "Improcedente, sentença reformada em parte no recurso"
    nota = {
        "entidade": N,
        "consolidado": c,
        "fontes": ["jusbr"],
        "tipos": ["movimentacao"],
        "atualizado_em": 0.0,
        "etiquetas": [],
        "registros": [],
    }
    texto = ficha_markdown(nota)
    assert f"**Fase:** Recursal, suspenso. **Resultado:** {dito}." in texto
    assert "| 2025-08-01 | recurso | provido em parte | Recursal | 2º grau | Conhecido" in texto
    assert "- 2025-08-10: Recursal, suspenso: “Processo suspenso”" in texto
    simples = ficha_simples(nota)
    assert (simples["resultado"], len(simples["julgamentos"])) == (dito, 2)
    assert simples["caminho"][-1]["situacao"] == "Suspenso"
    objetiva = ficha_objetiva(nota)
    assert objetiva["situacao"]["resultado"] == dito
    assert objetiva["situacao"]["situacao"] == "Suspenso"
    assert [j["especie"] for j in objetiva["julgamentos"]] == ["recurso", "mérito"]


def test_filtros_pela_api_e_pelo_mcp(cliente: Cliente) -> None:
    texto = (FIXTURES / "captura_jusbr_json" / "caso_migrado_pje_eproc.json").read_text("utf-8")
    numero = "0800321-02.2025.8.19.0202"
    cliente.enviar(f"pdpj:{numero}:captura", texto, formato="json")
    cliente.processar()
    em_andamento = {"situacao": "Em andamento", "fase": "conhecimento"}
    achados = cliente.get("/v1/entidades", params=em_andamento).json()["itens"]
    assert [i["entidade"] for i in achados] == [numero]
    assert cliente.get("/v1/entidades", params={"desfecho": "acordo"}).json()["itens"] == []
    r = cliente.get("/v1/entidades", params={"desfecho": "ganhou"})
    assert r.status_code == 422 and "procedente em parte" in r.text
    colunas = cliente.get("/v1/analises/colunas").json()
    assert "o juiz negou" in colunas["tipos"]["desfecho"]["improcedente"]
    assert {"fase", "situacao", "sentenca_revista"} <= set(colunas["indicadores"])
    assert {"resultado", "classe_original"} <= set(colunas["fixas"])


# --- Quem ganhou (D-334) ----------------------------------------------------------------------

PROCEDENTE = ("2025-02-01", "Julgado procedente o pedido", "G1")
EM_PARTE = ("2025-02-01", "Julgado procedente em parte do pedido", "G1")
AUTORA, RE = "FULANA DE TAL", "BANCO EXEMPLO S.A."
PARTES = [
    {"polo": "ativo", "nome": AUTORA},
    {"polo": "passivo", "nome": RE},
]


def _venceu(*andamentos: tuple[str, ...], partes: list | None = None) -> tuple:
    capa = {"partes": PARTES if partes is None else partes}
    g = trajeto.quem_ganhou(_ficha((*INICIO, "G1"), *andamentos, capa=capa))
    return (g["quem"], g["certeza"], g.get("nomes")) if g else (None, None, None)


def _acordao(dito: str) -> tuple[str, str, str]:
    return ("2025-08-01", dito, "G2")


@pytest.mark.parametrize(
    ("sentenca", "acordao", "quem", "certeza"),
    [
        (PROCEDENTE, None, "parte autora", "lida"),
        (IMPROCEDENTE, None, "parte ré", "lida"),
        (EM_PARTE, None, "em parte", "lida"),
        (PROCEDENTE, "Conhecido o recurso de parte e não-provido", "parte autora", "lida"),
        # Quem perdeu tudo é quem tinha por que recorrer.
        (IMPROCEDENTE, "Conhecido o recurso de parte e provido", "parte autora", "deduzida"),
        (IMPROCEDENTE, "Conhecido o recurso e provido em parte", "em parte", "deduzida"),
        # Aqui os dois lados podiam ter recorrido: sem o nome, não se diz.
        (PROCEDENTE, "Conhecido o recurso de parte e provido", "a conferir", "a conferir"),
        (EM_PARTE, "Conhecido o recurso de parte e provido", "a conferir", "a conferir"),
        (PROCEDENTE, f"Conhecido o recurso de {RE} e provido", "parte ré", "lida"),
        (PROCEDENTE, f"Conhecido o recurso de {RE} e provido em parte", "em parte", "lida"),
        (PROCEDENTE, f"Conhecido o recurso de {AUTORA} e provido", "parte autora", "lida"),
        (EM_PARTE, f"Conhecido o recurso de {AUTORA} e provido", "parte autora", "lida"),
        # O réu que ganhou pode recorrer dos honorários: continua tendo ganhado.
        (IMPROCEDENTE, f"Conhecido o recurso de {RE} e provido", "parte ré", "lida"),
        # Os dois nomes no mesmo andamento não dizem de quem foi o recurso provido.
        (PROCEDENTE, f"Conhecido o recurso de {AUTORA} e {RE} e provido", "a conferir", None),
        (PROCEDENTE, "Conhecido o recurso do autor e provido", "parte autora", "lida"),
        (PROCEDENTE, "Conhecido o recurso da parte ré e provido", "parte ré", "lida"),
        (PROCEDENTE, "Anulada a sentença", "sem vencedor", "lida"),
        # Recurso contra decisão do meio do caminho não mexe na sentença.
        (PROCEDENTE, f"Conhecido o recurso de Agravo de Instrumento de {RE} e provido", None, None),
    ],
)
def test_quem_ganhou(sentenca: tuple, acordao: str | None, quem: str | None, certeza: str) -> None:
    lido = _venceu(sentenca, *([_acordao(acordao)] if acordao else []))
    esperado = quem or "parte autora"
    assert lido[0] == esperado
    if certeza:
        assert lido[1] == certeza
    nomes = {"parte autora": [AUTORA], "parte ré": [RE]}.get(esperado)
    assert lido[2] == nomes


def test_quem_ganhou_sem_sentenca_de_merito() -> None:
    assert _venceu(APELOU) == (None, None, None)
    assert _venceu(("2025-02-01", "Extinto o processo por desistência", "G1"))[0] == "sem vencedor"
    assert _venceu(("2025-02-01", "Homologada a Transação", "G1"))[0] == "acordo"
    # Julgado, sem dizer o resultado: a ficha manda ler a decisão, e não inventa quem ganhou.
    assert _venceu(("2025-02-01", "Proferida Sentença", "G1"))[0] is None


def test_o_mesmo_acordao_em_dois_andamentos_conta_uma_vez() -> None:
    """Contado duas vezes, o segundo "provido" desfaria o primeiro."""
    dois = (
        _acordao("Conhecido o recurso de parte e provido"),
        ("2025-08-20", "Conhecido o recurso e provido", "G2"),
    )
    assert _venceu(IMPROCEDENTE, *dois)[0] == "parte autora"
    # Um deles diz o nome: é esse que vale.
    com_nome = ("2025-08-20", f"Conhecido o recurso de {AUTORA} e provido", "G2")
    assert _venceu(IMPROCEDENTE, dois[0], com_nome) == ("parte autora", "lida", [AUTORA])


def test_o_tribunal_superior_devolve_a_vitoria() -> None:
    assert _venceu(
        PROCEDENTE,
        _acordao(f"Conhecido o recurso de {RE} e provido"),
        ("2026-05-01", f"Conhecido o recurso de {AUTORA} e provido", "SUP"),
    )[:2] == ("parte autora", "lida")


def test_capa_do_recurso_nao_diz_quem_e_autor() -> None:
    """No 2º grau, o primeiro polo é quem recorreu: pode ser o réu."""
    capa = [
        {"polo": "ativo", "nome": RE, "papel": "Apelante"},
        {"polo": "passivo", "nome": AUTORA, "papel": "Apelado"},
    ]
    acordao = _acordao(f"Conhecido o recurso de {RE} e provido")
    assert _venceu(PROCEDENTE, acordao, partes=capa) == ("a conferir", "a conferir", None)
    assert _venceu(PROCEDENTE, partes=capa) == ("parte autora", "lida", None)


def test_pedido_negado_e_mesmo_assim_cobrado_fica_a_conferir() -> None:
    """Visto num processo real: "improcedente", e quem cobra depois é o autor."""
    cobranca = ("2026-01-10", "Execução/Cumprimento de Sentença Iniciada", "G1")
    assert _venceu(IMPROCEDENTE, cobranca) == ("a conferir", "a conferir", None)
    assert _venceu(PROCEDENTE, cobranca)[0] == "parte autora"
    g = trajeto.quem_ganhou(_ficha((*INICIO, "G1"), IMPROCEDENTE, cobranca))
    assert g is not None and "começou a cobrança" in g["por_que"]


def test_quem_ganhou_diz_o_porque_e_se_pode_mudar() -> None:
    andamentos = [(*INICIO, "G1"), IMPROCEDENTE, _acordao("Conhecido o recurso e provido")]
    aberto = trajeto.quem_ganhou(_ficha(*andamentos))
    assert aberto is not None
    assert aberto["definitivo"] is False
    assert aberto["por_que"].startswith("Sentença: improcedente; depois, recurso provido.")
    assert "não diz de quem era o recurso" in aberto["por_que"]
    fim = _ficha(*andamentos, ("2025-10-01", "Transitado em Julgado em 01/10/2025", "G2"))
    fechado = trajeto.quem_ganhou(fim)
    assert fechado is not None and fechado["definitivo"] is True
    # O resultado só manda ler o acórdão quando não se sabe quem ganhou.
    assert trajeto.em_palavras(fim) == "Improcedente, sentença reformada no recurso"
    # E a lista e a planilha, que só têm o resumo, dizem o mesmo.
    assert trajeto.quem_ganhou(resumo(fim, BIB)) == fechado
