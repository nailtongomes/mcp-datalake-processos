"""Fase, situação, estados que terminam, comarca e valor em execução (D-145 a D-148, D-330)."""

import json
import shutil
from pathlib import Path

import pytest

from datalake.analises import DESFECHOS, FASES, SITUACOES, Filtro
from datalake.biblioteca import BibliotecaInvalida, carregar
from datalake.consolidacao import Registro, consolidar, resumo
from datalake.eventos import derivar as eventos_de
from datalake.sintese import sintese

from .conftest import FIXTURES, Cliente

PACOTE = Path(__file__).parents[1] / "pacotes" / "juridico"
BIB = carregar([PACOTE])
N = "0800123-28.2024.8.20.5001"


def _registros(*andamentos: tuple[str, ...], capa: dict | None = None, pubs: tuple = ()) -> list:
    movimentos = [
        {"id": f"m{i}", "data_hora": f"{a[0]}T10:00:00", "descricao": a[1]}
        | ({"grau": a[2]} if len(a) > 2 else {})
        for i, a in enumerate(andamentos)
    ]
    saida = []
    if movimentos:
        dados = {"numero_processo": N, "movimentos": movimentos}
        saida.append(Registro(f"jusbr:{N}:movimentacao", "jusbr", "movimentacao", dados, 1))
    if capa:
        saida.append(Registro(f"jusbr:{N}:capa", "jusbr", "capa", {"numero": N, **capa}, 1))
    if pubs:
        lista = [
            {"id": f"p{i}", "data_disponibilizacao": d, "texto": t} for i, (d, t) in enumerate(pubs)
        ]
        dados = {"numero_processo": N, "publicacoes": lista}
        saida.append(Registro(f"djen:{N}:publicacao", "djen", "publicacao", dados, 1))
    return saida


def _fase(*andamentos: tuple[str, ...], **k) -> str:
    return consolidar(_registros(*andamentos, **k), BIB)["indicadores"]["fase"]["valor"]


INICIO = ("2024-01-10", "Distribuído por sorteio")
JULGADO = "Sentenciado"
SENTENCA = ("2025-02-01", "Julgado procedente o pedido")


@pytest.mark.parametrize(
    ("andamentos", "fase"),
    [
        ([INICIO], "Conhecimento"),
        ([INICIO, ("2024-03-01", "Extinção da execução fiscal apensa")], "Conhecimento"),
        ([INICIO, ("2024-03-01", "Manifestação de acordo com o despacho")], "Conhecimento"),
        # Agravo e embargos antes da sentença não levam à fase recursal; depois dela, levam.
        ([INICIO, ("2024-03-01", "Juntada de Petição de agravo de instrumento")], "Conhecimento"),
        ([INICIO, ("2024-03-01", "Embargos de Declaração Acolhidos")], "Conhecimento"),
        ([INICIO, SENTENCA], "Sentenciado"),
        ([INICIO, SENTENCA, ("2025-03-01", "Juntada de Petição de apelação")], "Recursal"),
        ([INICIO, SENTENCA, ("2025-03-01", "Juntada de Petição de recurso inominado")], "Recursal"),
        ([INICIO, ("2025-03-01", "Conhecido o recurso e não provido", "G2")], "Recursal"),
        ([INICIO, SENTENCA, ("2025-03-01", "Interposto recurso")], "Recursal"),
        ([INICIO, SENTENCA, ("2025-03-01", "Recurso interposto pela ré")], "Recursal"),
        ([INICIO, SENTENCA, ("2025-03-01", "Recurso interposto. Prazo em curso")], "Recursal"),
        # Prazo que correu e recurso que ninguém interpôs não são recurso.
        ([INICIO, SENTENCA, ("2025-03-01", "Decorrido prazo sem recurso interposto")], JULGADO),
        ([INICIO, SENTENCA, ("2025-03-01", "Certifico que não foi interposto recurso")], JULGADO),
        # O processo voltou do tribunal ou transitou: não está mais em recurso.
        (
            [
                INICIO,
                SENTENCA,
                ("2025-03-01", "Remetidos os autos em grau de recurso"),
                ("2025-09-01", "Recebidos os autos"),
            ],
            "Sentenciado",
        ),
        # No dia seguinte à remessa, quem recebeu foi o tribunal.
        (
            [
                INICIO,
                SENTENCA,
                ("2025-03-01", "Remetidos os autos em grau de recurso"),
                ("2025-03-02", "Recebidos os autos"),
            ],
            "Recursal",
        ),
        (
            [
                INICIO,
                SENTENCA,
                ("2025-03-01", "Juntada de Petição de apelação"),
                ("2025-09-01", "Transitado em Julgado em 01/09/2025"),
            ],
            "Transitado",
        ),
        (
            [
                INICIO,
                SENTENCA,
                ("2025-03-01", "Juntada de Petição de apelação"),
                ("2025-09-01", "Transitado em Julgado em 01/09/2025"),
                ("2025-10-01", "Iniciado o cumprimento de sentença"),
            ],
            "Cumprimento de Sentença",
        ),
        ([INICIO, ("2024-06-01", "Homologada a Transação")], "Sentenciado"),
        (
            [
                INICIO,
                ("2024-06-01", "Homologada a Transação"),
                ("2024-09-01", "Iniciado o cumprimento de sentença"),
            ],
            "Cumprimento de Sentença",
        ),
        # O acordo no meio do cumprimento é o resultado, e não outra fase.
        (
            [
                INICIO,
                ("2024-06-01", "Iniciado o cumprimento de sentença"),
                ("2024-09-01", "Homologado o acordo"),
            ],
            "Cumprimento de Sentença",
        ),
        # Arquivar não muda a fase: é a situação que muda.
        ([INICIO, SENTENCA, ("2025-04-01", "Arquivado Definitivamente")], "Sentenciado"),
        (
            [
                INICIO,
                SENTENCA,
                ("2025-04-01", "Arquivado Definitivamente"),
                ("2025-05-01", "Processo Desarquivado"),
            ],
            "Sentenciado",
        ),
        # A baixa no tribunal devolve o processo à origem, não o arquiva.
        (
            [
                (*INICIO, "G1"),
                (*SENTENCA, "G1"),
                ("2025-03-01", "Conhecido o recurso e provido", "G2"),
                ("2025-04-01", "Baixa Definitiva", "G2"),
            ],
            "Sentenciado",
        ),
        # Sentença anulada: volta a esperar outra.
        (
            [
                (*INICIO, "G1"),
                (*SENTENCA, "G1"),
                ("2025-03-01", "Juntada de Petição de apelação", "G1"),
                ("2025-06-01", "Anulada a sentença", "G2"),
                ("2025-07-01", "Transitado em Julgado", "G2"),
                ("2025-07-10", "Baixa Definitiva", "G2"),
            ],
            "Conhecimento",
        ),
        # Agravo com o processo ainda sem sentença, e julgado no tribunal com número próprio.
        ([INICIO, ("2025-03-01", "Juntada de acórdão de agravo de instrumento")], "Conhecimento"),
    ],
)
def test_fase(andamentos: list[tuple[str, ...]], fase: str) -> None:
    assert _fase(*andamentos) == fase


def test_fase_usa_a_capa_e_a_publicacao() -> None:
    assert _fase(INICIO, capa={"classe": "Cumprimento de sentença"}) == "Cumprimento de Sentença"
    assert _fase(INICIO, capa={"classe": "Procedimento Comum Cível", "grau": "G2"}) == "Recursal"
    # O processo que já nasce no tribunal é o próprio recurso, mesmo sem o grau na capa (D-242).
    assert _fase(INICIO, capa={"classe": "Agravo de Instrumento"}) == "Recursal"
    voltou = ("2025-03-01", "Transitado em Julgado em 01/03/2025")
    assert _fase(INICIO, voltou, capa={"classe": "Procedimento Comum Cível"}) == "Transitado"
    assert _fase(INICIO, capa={"classe": "Execução de Título Extrajudicial"}) == "Execução"
    # A sentença só saiu no diário; o recurso, nos andamentos.
    pubs = (("2025-02-01", "Ante o exposto, julgo improcedente o pedido inicial."),)
    assert _fase(INICIO, ("2025-02-20", "Juntada de Petição de apelação"), pubs=pubs) == "Recursal"


def test_sem_andamento_nao_ha_fase() -> None:
    c = consolidar(_registros(capa={"classe": "Procedimento Comum Cível"}), BIB)
    assert "fase" not in c["indicadores"]


def test_estado_que_terminou_sai_dos_indicadores() -> None:
    arquivado = ("2025-04-01", "Arquivado Definitivamente")
    suspenso = ("2024-02-01", "Processo suspenso por decisão judicial")
    c = consolidar(_registros(INICIO, suspenso, arquivado), BIB)
    assert {"arquivamento", "suspensao"} <= set(c["indicadores"])
    c = consolidar(
        _registros(
            INICIO,
            suspenso,
            ("2024-08-01", "Levantada a suspensão do processo"),
            arquivado,
            ("2025-05-01", "Processo Desarquivado"),
        ),
        BIB,
    )
    assert not {"arquivamento", "suspensao"} & set(c["indicadores"])
    # Nada some: a história toda fica nos marcos.
    assert [m["marco"] for m in c["marcos"]] == [
        "distribuição",
        "suspensão",
        "fim da suspensão",
        "arquivamento",
        "desarquivamento",
    ]


@pytest.mark.parametrize(
    ("texto", "suspenso"),
    [
        ("Cumprimento de Suspensão ou Sobrestamento", True),
        ("Suspensão por Incidente de Resolução de Demandas Repetitivas", True),
        ("Suspensão por Decisão do Presidente do STJ - IRDR", True),
        ("Processo Suspenso ou Sobrestado por Recurso Especial Repetitivo", True),
        ("Outras decisões - Suspensão por decisão judicial", True),
        ("Suspensão/Sobrestamento", True),
        ("Suspensão", True),
        ("Suspenso o feito", True),
        ("Autos suspensos por 90 dias", True),
        ("Suspensão do Prazo - feriado", False),
        ("Certidão - motivo: Suspensão de Prazos", False),
        ("Recebido o recurso sem efeito suspensivo", False),
        ("Juntada de Petição de suspensão do processo", False),
        ("Indeferida a suspensão do processo", False),
        ("Suspensa a liminar", False),
        ("Revogada a suspensão do processo", False),
        ("Levantada a suspensão ou sobrestamento dos autos", False),
    ],
)
def test_marco_e_indicador_de_suspensao_concordam(texto: str, suspenso: bool) -> None:
    """A ficha dizia "suspensão" na linha do tempo e nada nos indicadores (issue 127)."""
    c = consolidar(_registros(INICIO, ("2024-02-01", texto)), BIB)
    assert ("suspensao" in c["indicadores"]) == suspenso
    assert ("suspensão" in [m["marco"] for m in c["marcos"]]) == suspenso
    fim = ("2024-08-01", "Levantada a suspensão ou sobrestamento dos autos")
    c = consolidar(_registros(INICIO, ("2024-02-01", texto), fim), BIB)
    assert "suspensao" not in c["indicadores"]


@pytest.mark.parametrize("texto", ["Encerramento da suspensão", "Revogada a suspensão"])
def test_outras_formas_de_acabar_a_suspensao(texto: str) -> None:
    c = consolidar(_registros(("2024-02-01", "Processo suspenso"), ("2024-08-01", texto)), BIB)
    assert "suspensao" not in c["indicadores"]


def test_mudanca_de_fase_vira_evento_e_a_primeira_nao() -> None:
    def res(*andamentos: tuple[str, ...]) -> dict:
        return resumo(consolidar(_registros(*andamentos), BIB), BIB)

    def mudou(antes: dict, depois: dict) -> list[dict]:
        linhas = [e["detalhes"] for e in eventos_de(N, antes, depois, set(), set())]
        return [d for d in linhas if d.get("campo") in ("fase", "situacao")]

    antes, depois = res(INICIO), res(INICIO, SENTENCA, ("2025-04-01", "Arquivado"))
    assert mudou(antes, depois) == [
        {"campo": "fase", "antes": "Conhecimento", "depois": "Sentenciado"},
        {"campo": "situacao", "antes": "Em andamento", "depois": "Arquivado"},
    ]
    # A ficha feita antes da 0.62 não tinha situação, e a lista de fases era outra: refazer a base
    # inteira não é notícia de processo nenhum.
    antes["indicadores"]["fase"]["valor"] = "Arquivado"
    del antes["indicadores"]["situacao"]
    assert mudou(antes, depois) == []


def test_sintese_diz_a_fase() -> None:
    c = consolidar(_registros(INICIO, SENTENCA), BIB)
    texto = sintese({"entidade": N, "consolidado": c})
    assert "Fase: Sentenciado (lida dos andamentos)." in texto
    assert "Resultado: Procedente." in texto
    assert ": fase" not in texto  # não se repete entre os sinais


@pytest.mark.parametrize(
    ("a", "b", "valor", "conflito"),
    [
        ("Comarca da Capital", "Capital", "Comarca da Capital", False),
        ("Capital", "Comarca da Capital", "Comarca da Capital", False),
        ("Comarca de Natal", "NATAL", "Comarca de Natal", False),
        ("Foro de Campinas", "Campinas/SP", "Foro de Campinas", False),
        ("Subseção Judiciária de Mossoró", "Mossoró - RN", "Subseção Judiciária de Mossoró", False),
        ("Comarca de Natal", "Comarca de Mossoró", "Comarca de Natal", True),
        # Um nome dentro do outro não é o mesmo lugar.
        ("Santo Antônio", "Santo Antônio de Pádua", "Santo Antônio", True),
    ],
)
def test_comarca(a: str, b: str, valor: str, conflito: bool) -> None:
    capa = {"numero": N, "classe": "Procedimento Comum Cível"}
    c = consolidar(
        [
            Registro(f"jusbr:{N}:capa", "jusbr", "capa", {**capa, "comarca": a}, 1),
            Registro(f"zzz:{N}:capa", "zzz", "capa", {**capa, "comarca": b}, 1),
        ],
        BIB,
    )
    comarca = c["campos"]["comarca"]
    assert (comarca["valor"], comarca["conflito"]) == (valor, conflito)
    assert comarca["fontes"] == (["jusbr"] if conflito else ["jusbr", "zzz"])


@pytest.mark.parametrize(
    ("texto", "montante"),
    [
        (
            "Aberta a audiência de conciliação (superendividamento), o Banco Beta apresentou "
            "proposta para quitação total do débito em atraso por R$ 4.457,27 à vista ou "
            "parcelado em 24x.",
            None,
        ),
        (
            "Alega descumprimento da tutela de urgência pela ré diante da realização de débitos "
            "diretamente na conta-corrente da autora, nos valores de R$ 453,77 e R$ 1.312,72.",
            None,
        ),
        ("Conforme os cálculos da contadoria, a parte recebeu R$ 1.000,00.", None),
        (
            "Intime-se o executado para pagamento do débito em cumprimento de sentença no valor "
            "atualizado de R$ 18.450,32, sob pena de multa de 10%.",
            18450.32,
        ),
        ("Homologo a memória de débito de fls. 20, no total de R$ 2.310,00.", 2310.0),
    ],
)
def test_valor_em_execucao(texto: str, montante: float | None) -> None:
    c = consolidar(_registros(pubs=(("2026-05-01", texto),)), BIB)
    assert (c["indicadores"].get("valor_execucao") or {}).get("montante") == montante


@pytest.mark.parametrize(
    ("caminho", "novo", "erro"),
    [
        (("fase", "passos", 0, "entra"), ["arquivamentos"], "não há marco nem indicador"),
        (("fase", "passos", 0, "entra"), ["classe:nada disso"], "fase.passos"),
        (("fase", "passos", 0, "de"), "Conhecimento", "fase.passos"),
        (("fase", "passos", 0, "para"), "Acordo", "fase.passos"),
        (("fase", "indicador"), "Fase!", "fase.indicador"),
        (("fase", "passos"), [], "fase.passos"),
        (("situacao", "inicial"), "Parado", "situacao"),
        (("julgamentos", "especies"), {"nada": {"": "mérito"}}, "não há marco nem indicador"),
        (("julgamentos", "encerra"), "acordo", "julgamentos"),
        (("tipos", "desfecho"), {"procedente": "o autor ganhou"}, "falta dizer o que é"),
        (("tipos", "julgamento"), {"mérito": "sentença"}, "tipos.julgamento"),
        (("tipos", "liminar"), {}, "tipos: lista"),
        (("indicadores", "encerra"), {"suspensao": ["nada disso"]}, "encerra.suspensao"),
        (("indicadores", "encerra"), ["suspensao"], "indicadores.encerra"),
    ],
)
def test_regra_de_fase_errada_nao_carrega(
    tmp_path: Path, caminho: tuple, novo: object, erro: str
) -> None:
    pasta = tmp_path / "juridico"
    shutil.copytree(PACOTE, pasta)
    dados = json.loads((pasta / "pacote.json").read_text())
    alvo = dados
    for passo in caminho[:-1]:
        alvo = alvo[passo]
    alvo[caminho[-1]] = novo
    (pasta / "pacote.json").write_text(json.dumps(dados))
    with pytest.raises(BibliotecaInvalida, match=erro):
        carregar([pasta])


def test_filtro_conhece_as_listas_do_pacote() -> None:
    assert BIB.fase and tuple(BIB.fase.valores) == FASES
    assert BIB.situacao and tuple(BIB.situacao.valores) == SITUACOES
    assert set(BIB.tipos["desfecho"]) == set(DESFECHOS)
    f = Filtro(fase="cumprimento de sentenca", situacao="arquivado", desfecho="PROCEDENTE")
    f.validar()
    assert (f.fase, f.situacao, f.desfecho) == (
        *("Cumprimento de Sentença", "Arquivado"),
        "procedente",
    )
    with pytest.raises(ValueError, match="fase: Conhecimento"):
        Filtro(fase="Encerrado").validar()
    with pytest.raises(ValueError, match="situacao: Em andamento"):
        Filtro(situacao="Recursal").validar()
    # Até a 0.61, estas duas eram fases: quem já filtra assim continua achando.
    velho = Filtro(fase="Arquivado")
    assert (velho.fase, velho.situacao) == (None, "Arquivado")
    velho = Filtro(fase="Acordo")
    assert (velho.fase, velho.desfecho) == (None, "acordo")


def test_fase_na_busca_na_tabela_e_no_historico(cliente: Cliente) -> None:
    texto = (FIXTURES / "captura_jusbr_json" / "caso_migrado_pje_eproc.json").read_text("utf-8")
    numero = "0800321-02.2025.8.19.0202"

    def achados(fase: str) -> list[str]:
        r = cliente.get("/v1/entidades", params={"fase": fase})
        assert r.status_code == 200, r.text
        return [i["entidade"] for i in r.json()["itens"]]

    cliente.enviar(f"pdpj:{numero}:captura", texto, formato="json")
    cliente.processar()
    assert achados("Conhecimento") == [numero] and achados("Arquivado") == []

    dados = json.loads(texto)
    dados[0]["tramitacoes"][0]["movimentos"].append(
        {"descricao": "Arquivado Definitivamente", "dataHora": "2026-10-01T09:00:00.000000"}
    )
    cliente.enviar(f"pdpj:{numero}:captura", json.dumps(dados), formato="json")
    cliente.processar()
    assert achados("Arquivado") == [numero] == achados("Conhecimento")
    r = cliente.get("/v1/entidades", params={"situacao": "arquivado"}).json()["itens"]
    assert [(i["fase"], i["situacao"]) for i in r] == [("Conhecimento", "Arquivado")]
    colunas = "entidade,fase,situacao,classe_grupo,classe_desatualizada"
    tabela = cliente.get("/v1/analises/tabela", params={"campos": colunas})
    assert tabela.text.splitlines()[1] == f"{numero};Conhecimento;Arquivado;conhecimento;nao"
    assert cliente.get("/v1/entidades", params={"fase": "Encerrado"}).status_code == 422
    eventos = cliente.get("/v1/eventos", params={"entidade": numero}).json()["itens"]
    mudou = [e["detalhes"] for e in eventos if e["detalhes"].get("campo") == "situacao"]
    assert mudou == [{"campo": "situacao", "antes": "Em andamento", "depois": "Arquivado"}]
