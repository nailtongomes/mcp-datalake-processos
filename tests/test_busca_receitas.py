"""A busca por palavras nas receitas e nos guias (D-352) e a lista do agente (D-353)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from datalake import receitas

from .conftest import Cliente
from .test_agentes_ia import agente
from .test_autonomia import INICIAR, chamar, ferramentas
from .test_compartilhamentos import headers, rpc
from .test_consumo_cliente import emitir
from .test_mcp import _base, _ferramenta

RAIZ = Path(__file__).parents[1]


@pytest.mark.parametrize(
    ("frase", "esperado"),
    [
        ("webhook", "curador.webhook"),
        ("restaurar o backup", "restaurar"),
        ("dar acesso a um cliente", "acesso"),
        ("como acompanhar um processo", "acompanhar"),
        ("o token da API venceu", "token"),
        ("processos novos de um advogado", "advogado"),
        ("exportar para planilha", "exportar"),
        ("voltar para a versão anterior", "atualizei"),
    ],
)
def test_acha_entre_os_primeiros(frase: str, esperado: str) -> None:
    achados = [i["caso"] for i in receitas.buscar(frase, equipe=True)]
    assert any(esperado in caso for caso in achados), achados
    for caso in achados:  # o que a busca mostra, a leitura abre
        assert receitas.receita(caso, equipe=True)


def test_acento_e_caixa_nao_importam_e_nada_e_nada() -> None:
    assert receitas.buscar("Petição Inicial") == receitas.buscar("peticao inicial") != []
    assert receitas.buscar("xilofone") == receitas.buscar("como fazer isso") == []


def test_como_acompanhar_vem_primeiro() -> None:
    """É a pergunta de quem monitora: a resposta, e não uma receita que cita a palavra."""
    primeiro = receitas.buscar("como acompanhar um processo", equipe=True)[0]["caso"]
    assert primeiro == "duvidas.como-digo-quais-processos-acompanhar-e-de-quanto"
    texto = receitas.receita(primeiro, equipe=True) or ""
    assert "projeto_semanal" in texto and "Manter atualizado" in texto


def test_cada_um_acha_so_o_que_e_dele(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente)
    for frase in ("webhook", "backup", "restaurar", "parser", "dar acesso"):
        for caso in receitas.buscar(frase, cliente=True):
            nome = caso["caso"]
            assert nome in receitas.CLIENTE or nome.startswith("cliente."), nome
    r = cliente.http.get("/v1/receitas?q=aviso&formato=json", headers=headers(a))
    assert r.status_code == 200 and r.json()["receitas"]
    do_curador = next(i["caso"] for i in receitas.buscar("webhook", equipe=True))
    assert do_curador.startswith("curador.")
    url = f"/v1/receitas/{do_curador}"
    assert cliente.get(url, "ia").status_code == 200
    assert cliente.http.get(url, headers=headers(a)).status_code == 404
    for papel in ("robo", "leitor_a"):
        assert cliente.get(url, papel).status_code == 404
        achados = cliente.get("/v1/receitas?q=webhook&formato=json", papel).json()["receitas"]
        assert not [i for i in achados if i["caso"].startswith(("curador.", "duvidas."))]


def test_no_mcp_a_frase_traz_o_trecho(cliente: Cliente) -> None:
    _base(cliente)
    texto = _ferramenta(cliente, "ia", "receitas", caso="restaurar o backup")
    assert "trecho mais perto" in texto and "Não era isso?" in texto
    outro = re.search(r"^- ([\w.-]+): ", texto.split("Não era isso?")[1], re.M)
    assert outro and "trecho mais perto" not in _ferramenta(
        cliente, "ia", "receitas", caso=outro[1]
    )
    nada = _ferramenta(cliente, "ia", "receitas", caso="xilofone")
    assert "/v1/" not in nada and "outras palavras" in nada
    a = emitir(cliente)
    assert "receitas" in ferramentas(cliente, a["token"])
    assert "trecho mais perto" in chamar(cliente, a, "receitas", caso="ser avisado de novidades")


def test_os_guias_vao_na_imagem() -> None:
    docker = (RAIZ / "Dockerfile").read_text(encoding="utf-8")
    ignorados = (RAIZ / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for nome in receitas.GUIAS_DA_EQUIPE:
        assert receitas._guia(nome), nome
        assert f"docs/{nome}.md" in docker and f"!docs/{nome}.md" in ignorados


# --- A lista do agente ------------------------------------------------------------------------


def test_o_agente_que_opera_comeca_pelo_dia(cliente: Cliente) -> None:
    a = agente(cliente, "braco", "operar", "capturar", "enviar", "propor", "ler")
    vistas = ferramentas(cliente, a["token"])
    todas = ferramentas(cliente, a["token"], "completo")
    assert {"o_que_fazer_hoje", "proxima_tarefa", "buscar_processos"} <= vistas < todas
    # O que o guia dele manda usar aparece, mesmo sendo de outro perfil.
    assert {"testar_captura", "testar_script", "propor_script"} <= vistas
    assert "preparar_reparo" in todas - vistas
    guia = rpc(cliente, a, "initialize", **INICIAR).json()["result"]["instructions"]
    assert "perfil=completo" in guia
    # Fora da lista, continua respondendo.
    assert "Sem permissão" not in chamar(cliente, a, "listar_referencias")
    # Quem só propõe ou captura continua vendo tudo o que pode.
    for permissao in ("propor", "capturar", "ler", "fiscalizar"):
        so = agente(cliente, f"so-{permissao}", permissao)["token"]
        assert ferramentas(cliente, so) == ferramentas(cliente, so, "completo")
