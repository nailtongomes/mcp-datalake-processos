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
        ("voltar para a versão anterior", "voltar-a-versao"),
    ],
)
def test_acha_entre_os_primeiros(frase: str, esperado: str) -> None:
    achados = [i["caso"] for i in receitas.buscar(frase, equipe=True)]
    assert any(esperado in caso for caso in achados), achados
    for caso in achados:  # o que a busca mostra, a leitura abre
        assert receitas.receita(caso, equipe=True)


# O que gente pergunta, e onde está a resposta (D-369). Achou outra sem resposta? Ponha aqui.
DA_EQUIPE = {
    "cliente mandou planilha com números": "relacao duvidas.tenho-uma-lista",
    "capturar só publicações": "duvidas.como-capturo-so-as-publicacoes",
    "pegar petição inicial": "duvidas.quais-processos-ja-tem-a-peticao pedidos",
    "monitorar CPF": "vigiar",
    "monitorar CNPJ de empresa": "vigiar",
    "acervo ativo de advogado": "acervo",
    "processos novos de uma OAB": "vigiar cliente.acompanhar-e-descobrir",
    "agendar script no cron": "capturar",
    "renovar token da fonte": "emergencia.uma-fonte-parou",
    "restaurar backup": "curador.restaurar",
    "servidor caiu o que fazer": "emergencia.o-servidor-caiu",
    "disco cheio": "emergencia.disco-cheio",
    "atualizar a versão": "curador.atualizar",
    "voltar versão anterior": "emergencia.a-versao-nova",
    "dar acesso a cliente": "curador.dar-acesso",
    "revogar acesso": "emergencia.um-codigo etiquetas.remover-um-cliente",
    "remover cliente": "etiquetas.remover-um-cliente",
    "trocar código vazado": "emergencia.um-codigo",
    "como cobrar cliente": "preco.como-cobrar",
    "quanto cada cliente usou": "preco.quanto-cada",
    "webhook parou": "curador.webhook",
    "cliente travado": "curador.cliente-travado",
    "excluir dados de uma pessoa LGPD": "sucessor.uma-pessoa-pediu",
    "segredo de justiça": "etiquetas.segredo",
    "parser quebrou": "curador.aprovar-um-parser duvidas.algo-quebrou",
    "agente de IA cuidar do serviço": "curador.a-ia-que-cuida",
    "receber alerta no whatsapp": "curador.alertas emergencia.saber-da-queda",
    "servidor lento": "emergencia.o-servidor-esta-lento",
    "limite de requisições": "cliente.quando-algo",
    "manter atualizado com frequência": "pedidos duvidas.como-digo-quais",
}
DO_CLIENTE = {
    "consultar um processo": "cliente.pedir-um-processo carteira",
    "acompanhar meus processos": "cliente.acompanhar",
    "receber aviso webhook": "cliente.ser-avisado",
    "pedir petição inicial": "solicitar",
    "mandar dados do meu sistema": "cliente.mandar",
    "publicações do dia": "cliente.mandar novidades",
    "limite de chamadas": "cliente.quando-algo",
    "meu código não funciona": "cliente.quando-algo",
    "quanto custa": "cliente.quanto-custa",
    "baixar planilha": "cliente.ganhou-ou-perdeu",
    "processo não encontrado": "cliente.quando-algo cliente",
    "descobrir processos novos do meu cliente": "cliente.acompanhar",
}


def test_a_resposta_esta_entre_as_tres_primeiras() -> None:
    """Eram 29 de 42. Mudou um título ou um guia e caiu? Conserte o texto, e não a lista."""
    perdidas = []
    for perguntas, do_cliente in ((DA_EQUIPE, False), (DO_CLIENTE, True)):
        for frase, certas in perguntas.items():
            vistas = receitas.buscar(frase, do_cliente, not do_cliente, limite=3)
            casos = [i["caso"] for i in vistas]
            if not any(
                c == certa or ("." in certa and c.startswith(certa))
                for c in casos
                for certa in certas.split()
            ):
                perdidas.append((frase, casos))
    assert len(DA_EQUIPE) + len(DO_CLIENTE) == 42
    assert len(perdidas) <= 3, perdidas


def test_toda_receita_tem_um_assunto() -> None:
    casos = [c for lista in receitas.ASSUNTOS.values() for c in lista]
    assert sorted(casos) == sorted(receitas._secoes())
    assert {i["caso"] for i in receitas.indice(cliente=True)} == set(receitas.CLIENTE)
    lista = receitas.em_lista(receitas.indice())
    assert lista.startswith("Começar:\n- onboarding") and "\nAnalisar e entregar:\n" in lista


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
