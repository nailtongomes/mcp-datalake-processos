"""O que uma pessoa pede ao agente dela, do começo ao fim, com teto de chamadas e de tokens (D-142).

Cada jornada faz as chamadas que um agente faria com o que leu até ali, e só com as ferramentas
que o cliente recebe. O teto quebra quando a lista de ferramentas ou uma resposta engorda, ou
quando uma tarefa passa a pedir mais voltas: aí é decidir se vale, não só aumentar o número.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import date, timedelta
from typing import Any

import pytest

from . import carteira_sintetica as cs
from .conftest import FIXTURES, TOKENS, Cliente
from .test_autonomia import _cnj
from .test_compartilhamentos import rpc
from .test_consumo_cliente import emitir
from .test_entrega import capturar_capa
from .test_esteira import CNJ
from .test_mcp import _base, _ferramenta

FORA = "0000001-13.2024.8.20.0001"
POR_TOKEN = 3.2  # caracteres por token em português com JSON, arredondado contra nós


class Agente:
    """Conta as chamadas e o que entrou no contexto, e só usa o que a lista oferece."""

    def __init__(self, c: Cliente, acesso: dict[str, Any], perfil: str = "") -> None:
        self.c, self.acesso = c, acesso
        self.chamadas = self.lidos = 0
        lista = rpc(c, acesso, "tools/list", perfil=perfil).json()["result"]["tools"]
        self.lista = {t["name"] for t in lista}

    def usar(self, nome: str, /, erro: bool = False, **args: Any) -> str:
        assert nome in self.lista, f"{nome} não está na lista do cliente"
        r = rpc(self.c, self.acesso, "tools/call", name=nome, arguments=args).json()["result"]
        texto = "\n".join(p["text"] for p in r["content"])
        assert bool(r.get("isError")) == erro, texto
        self.chamadas += 1
        self.lidos += len(texto) + len(json.dumps(args, ensure_ascii=False))
        return texto

    def seguir(self, texto: str) -> str:
        """Copia a chamada que a resposta sugeriu, do jeito que veio."""
        achada = re.search(r"(\w+)\((\w+)=(\[.*?\]|\"[^\"]*\")\)", texto)
        assert achada, texto
        return self.usar(achada[1], **{achada[2]: ast.literal_eval(achada[3])})

    def gastou(self, chamadas: int, tokens: int) -> None:
        usados = round(self.lidos / POR_TOKEN)
        assert self.chamadas <= chamadas and usados <= tokens, (self.chamadas, usados)


@pytest.fixture
def agente(cliente: Cliente) -> Agente:
    """Um cliente com um processo que tem capa, partes e publicações do DJEN."""
    _base(cliente)
    djen = (FIXTURES / "djen_captura_json" / "caso_varias_publicacoes.json").read_text("utf-8")
    assert CNJ in djen
    cliente.enviar(f"djen:{CNJ}:captura", djen, formato="json")
    cliente.processar()
    return Agente(cliente, emitir(cliente, pedidos="direto"))


def test_chegar(agente: Agente) -> None:
    """O que todo agente carrega antes da primeira pergunta."""
    inicio = rpc(
        agente.c,
        agente.acesso,
        "initialize",
        protocolVersion="2025-06-18",
        capabilities={},
        clientInfo={"name": "agente", "version": "1"},
    ).json()["result"]["instructions"]
    lista = rpc(agente.c, agente.acesso, "tools/list").json()["result"]["tools"]
    tokens = (len(inicio) + len(json.dumps(lista, ensure_ascii=False))) / POR_TOKEN
    assert tokens <= 4_000, tokens
    # Tudo o que as instruções mandam usar está na lista.
    assert set(re.findall(r"\b[a-z]+(?:_[a-z]+)+(?=\()", inicio)) <= agente.lista


def test_como_esta_o_processo(agente: Agente) -> None:
    texto = agente.usar("obter_processos", numeros=[CNJ])
    assert "Julgo procedente" in texto or "SENTENÇA" in texto.upper()
    assert "FULANA DE TAL" in texto
    # A sentença veio do diário: foi lida, e não deduzida.
    assert "**Quem ganhou:** parte autora; ainda pode mudar." in texto
    agente.gastou(1, 1_400)


def test_so_sei_o_comeco_do_numero(agente: Agente) -> None:
    achado = agente.usar("buscar_processos", q=CNJ[:7])
    agente.usar(
        "obter_processos", numeros=re.findall(r"\d{7}-\d\d\.\d{4}\.\d\.\d\d\.\d{4}", achado)
    )
    agente.gastou(2, 1_500)


def test_processos_da_empresa(agente: Agente) -> None:
    assert CNJ in agente.usar("buscar_processos", q="empresa exemplo")
    agente.gastou(1, 150)


def test_processos_do_advogado(agente: Agente) -> None:
    assert CNJ in agente.usar("processos_da_pessoa", documento_ou_oab="RN12345")
    agente.gastou(1, 100)


def test_o_que_saiu_no_diario(agente: Agente) -> None:
    texto = agente.usar("andamentos_processo", numero=CNJ, lista="publicacoes")
    assert "Julgo procedente" in texto and "15 dias" in texto
    agente.gastou(1, 300)


def test_o_que_mudou(agente: Agente) -> None:
    assert CNJ in agente.usar("o_que_mudou")
    agente.gastou(1, 500)


def test_falta_pedir_e_receber(agente: Agente) -> None:
    texto = agente.usar("obter_processos", numeros=[FORA])
    assert "capturando" in agente.seguir(texto)
    capturar_capa(agente.c, FORA)
    assert "Partes" in agente.usar("obter_processos", numeros=[FORA])
    agente.gastou(3, 1_000)


def test_peticao_inicial(agente: Agente) -> None:
    pedido = agente.usar("solicitar_captura", numeros=[CNJ], pecas=["peticao_inicial"])
    assert "capturando" in pedido
    pdf = {"link": "https://exemplo.test/inicial.pdf", "peca": "peticao_inicial"}
    agente.c.post(f"/v1/entidades/{CNJ}/arquivos", "robo", json=pdf).raise_for_status()
    agente.c.processar()
    [arquivo] = json.loads(agente.usar("documentos_processo", numero=CNJ))["arquivos"]
    assert arquivo["baixar"].startswith("/v1/")
    agente.gastou(2, 600)


def test_avise_de_processo_novo(agente: Agente) -> None:
    """Vigiar é de quem liga todas as ferramentas (D-218)."""
    agente = Agente(agente.c, agente.acesso, "completo")
    assert "RN1234" in agente.usar("vigiar", alvo="RN1234")
    [v] = agente.c.get("/v1/vigias", "ia").json()["itens"]
    achado = {"coletor": "djen", "numeros": [FORA]}
    agente.c.post(f"/v1/vigias/{v['id']}/achados", "robo", json=achado).raise_for_status()
    agente.c.processar()
    assert FORA in agente.usar("o_que_mudou")
    agente.gastou(2, 600)


def test_uma_planilha_de_processos(agente: Agente) -> None:
    """Trinta números de uma vez: uma chamada diz o que há, outra pede o que falta."""
    lista = [CNJ, *(_cnj(n) for n in range(100, 129))]
    texto = agente.usar("obter_processos", numeros=lista)
    assert "29 processos: falta capturar" in texto
    assert json.loads(agente.seguir(texto))["contagem"] == {"capturando": 30}
    agente.gastou(2, 4_300)


def test_errei_o_argumento(agente: Agente) -> None:
    texto = agente.usar("buscar_processos", erro=True, nome="empresa exemplo")
    certo = re.search(r"nome não existe \(seria (\w+)\?\)", texto)
    assert certo and CNJ in agente.usar("buscar_processos", **{certo[1]: "empresa exemplo"})
    agente.gastou(2, 300)


# --- As perguntas em que dois agentes tropeçaram (D-242) --------------------------------------

EXECUCAO, RECURSO, PEDIDO, NOVO = (cs.numero(3000 + i) for i in range(4))
AGRAVO = cs.agravo_de(2900)


@pytest.fixture
def escritorio(cliente: Cliente) -> Agente:
    """A carteira de um escritório: execução, juizado em recurso, ação com agravo e audiência."""
    hoje = date.today()
    capa = cs._capa(NOVO, "4ª Vara Cível da Comarca da Capital", valor_causa=50_000.0)
    marcada = f"Audiência de conciliação designada para {hoje + timedelta(5):%d/%m/%Y} às 14:00"
    movimentos = [
        {"id": "m0", "data_hora": f"{hoje - timedelta(60)}T10:00:00", "descricao": "Distribuído"},
        {"id": "m1", "data_hora": f"{hoje - timedelta(4)}T10:00:00", "descricao": marcada},
    ]
    itens = [
        *cs.execucao_antiga(EXECUCAO),
        *cs.juizado_em_recurso(RECURSO),
        *cs.com_agravo(PEDIDO, AGRAVO),
        *cs.agravo(AGRAVO, PEDIDO),
        ("pdpj", NOVO, "capa", capa),
        ("pdpj", NOVO, "movimentacao", {"movimentos": movimentos}),
    ]
    corpo = [
        {"fonte": f, "entidade": n, "tipo": t, "dados": d, "etiquetas": ["cliente_a"]}
        for f, n, t, d in itens
    ]
    r = cliente.post("/v1/classificados:lote", "ia", json={"itens": corpo})
    assert r.status_code == 200 and not r.json()["recusados"], r.text
    cliente.processar()
    return Agente(cliente, emitir(cliente, pedidos="direto"))


def test_tenho_audiencia_esta_semana(escritorio: Agente) -> None:
    texto = escritorio.usar("agenda", ver="audiencias")
    assert "às 14:00" in texto and NOVO in texto
    escritorio.gastou(1, 300)


def test_que_prazos_estao_abertos_e_para_quem(escritorio: Agente) -> None:
    """Os intimados são da publicação inteira: colados no prazo, pareciam os donos dele."""
    texto_da_publicacao = "Intime-se a parte autora para se manifestar no prazo de 15 dias."
    [p] = cs.publicacoes([(str(date.today()), texto_da_publicacao)], "4ª Vara Cível")
    p["destinatarios"] = ["BANCO EXEMPLO S.A."]
    cs.gravar(escritorio.c, [("djen", NOVO, "publicacao", {"publicacoes": [p]})])
    escritorio.c.processar()
    linhas = escritorio.usar("agenda", ver="prazos").splitlines()
    [n] = [n for n, x in enumerate(linhas) if NOVO in x]
    assert "15 dias" in linhas[n + 1] and "Intimados" not in linhas[n + 1]
    assert linhas[n + 2].strip().startswith("Intimados na publicação: BANCO EXEMPLO")
    escritorio.gastou(1, 900)


def test_houve_recurso(escritorio: Agente) -> None:
    texto = escritorio.usar("obter_processos", numeros=[RECURSO], formato="sintese")
    assert "Recursal" in texto and "recurso: “Interposto recurso”" in texto
    assert "formato=completa" in texto
    assert "## " in escritorio.usar("obter_processos", numeros=[RECURSO], formato="completa")


def test_o_que_esta_em_recurso(escritorio: Agente) -> None:
    """O agravo é ele mesmo um recurso; a ação de onde ele saiu segue no primeiro grau."""
    texto = escritorio.usar("buscar_processos", fase="Recursal")
    assert RECURSO in texto and AGRAVO in texto and PEDIDO not in texto
    escritorio.gastou(1, 400)


def test_de_que_lado_esta_o_banco(escritorio: Agente) -> None:
    texto = escritorio.usar("buscar_processos", q="banco exemplo")
    assert "BANCO EXEMPLO S.A. (passivo)" in texto
    com_polo = escritorio.usar("buscar_processos", q="banco exemplo", polo="passivo")
    assert "polo só filtra documento ou oab" in com_polo and "(passivo)" in com_polo
    escritorio.gastou(2, 1_000)


def test_o_que_esta_parado_e_desde_quando(escritorio: Agente) -> None:
    texto = escritorio.usar("buscar_processos", parado_ha_dias=90)
    achados = [x for x in texto.splitlines() if x.startswith("- ")]
    assert achados and all("último andamento ou publicação: 20" in x for x in achados)
    assert NOVO not in texto
    escritorio.gastou(1, 700)


def test_posso_confiar(escritorio: Agente) -> None:
    """Em dia está a captura: o agente lia que o processo estava em dia."""
    texto = escritorio.usar("obter_processos", numeros=[NOVO], formato="sintese")
    assert "está em dia" not in texto or "a captura está em dia" in texto


def test_pedi_e_nenhum_robo_atende(escritorio: Agente) -> None:
    um = json.loads(escritorio.usar("solicitar_captura", numero=FORA))
    assert um["situacao"] == "capturando" and "nenhum robô" in um["aviso"]
    assert "copia_integral" in escritorio.usar("documentos_processo", numero=NOVO)
    varios = json.loads(escritorio.usar("solicitar_captura", numeros=[FORA, _cnj(100)]))
    assert list(varios["parados"].values()) == [2]
    escritorio.gastou(3, 600)


def test_o_que_entrou_na_base(escritorio: Agente) -> None:
    """Entrar na base não é fato novo no processo."""
    texto = escritorio.usar("o_que_mudou", resumo=True)
    assert "com algo novo na base" in texto and "## Entraram na base (5)" in texto
    escritorio.gastou(1, 900)


def test_a_equipe_pergunta_o_que_falta_e_em_quais(escritorio: Agente) -> None:
    dados = [{"numero": FORA}]
    _ferramenta(escritorio.c, "ia", "enviar_relacao", dados=dados, fonte="planilha", aplicar=True)
    escritorio.c.processar()
    faltas = _ferramenta(escritorio.c, "ia", "o_que_falta").splitlines()[1:]
    assert faltas and all(x.endswith(f": {FORA}") for x in faltas), faltas


def test_a_equipe_quer_a_previa_do_que_ja_separou(escritorio: Agente) -> None:
    """Dado já separado não é captura: a resposta diz por onde ele entra, e lá há prévia."""
    dados = {"numero": FORA, "classe": "Execução", "valor da causa": "10,00"}
    texto = _ferramenta(
        escritorio.c,
        "ia",
        "ingerir_bruto",
        chave=f"planilha:{FORA}:capa",
        conteudo={"feito": FORA, "rito": "x"},
        simular=True,
    )
    assert "enviar_relacao" in texto
    texto = _ferramenta(escritorio.c, "ia", "enviar_relacao", dados=[dados], fonte="planilha")
    assert "Simulação, nada gravado" in texto and FORA in texto


def test_a_equipe_pergunta_o_que_ninguem_usa(escritorio: Agente) -> None:
    escritorio.usar("buscar_processos", q="banco")
    uso = json.loads(_ferramenta(escritorio.c, "ia", "ver_operacao", visao="uso"))
    assert isinstance(uso["sem_uso"]["rotas"], int) and "não quer dizer" in uso["aviso"]
    assert "buscar_processos" not in uso["sem_uso"]["ferramentas"]


# --- Onde o modelo pequeno travava (D-248) ----------------------------------------------------


def test_filtro_da_equipe_nao_vai_na_lista_do_cliente(escritorio: Agente) -> None:
    """Ligados à toa, zeravam a busca. Quem já os mandava continua atendido."""
    lista = rpc(escritorio.c, escritorio.acesso, "tools/list").json()["result"]["tools"]
    [busca] = [t for t in lista if t["name"] == "buscar_processos"]
    campos = busca["inputSchema"]["properties"]
    for campo in ("conflitos", "minima", "apenas_parciais", "falta", "sem_atualizacao_dias"):
        assert campo not in campos and f"``{campo}``" not in busca["description"]
    assert "Recursal" in campos["fase"]["enum"] and campos["polo"]["enum"][0] == "ativo"
    texto = escritorio.usar("buscar_processos", q="clara mendes", minima=True)
    assert "Nenhum processo com q=clara mendes, minima=true" in texto and NOVO in texto
    completo = rpc(escritorio.c, _da_equipe(escritorio.c), "tools/list").json()["result"]["tools"]
    [busca] = [t for t in completo if t["name"] == "buscar_processos"]
    assert "conflitos" in busca["inputSchema"]["properties"]


def _da_equipe(c: Cliente) -> dict[str, Any]:
    return {"token": TOKENS["ia"]}


@pytest.mark.parametrize("dita", ["Recurso", "recursal", "em grau de recurso"])
def test_fase_como_a_pessoa_fala(escritorio: Agente, dita: str) -> None:
    assert RECURSO in escritorio.usar("buscar_processos", fase=dita)
    assert "Use uma destas" in escritorio.usar("buscar_processos", erro=True, fase="xyz")


def test_busca_vazia_diz_onde_esta(escritorio: Agente) -> None:
    assert RECURSO in escritorio.usar("buscar_processos", q="recurso")  # é uma fase
    texto = escritorio.usar("buscar_processos", q="penhora")  # só está nas publicações
    assert PEDIDO in texto and "nos_textos=true" in texto
    # Classe muda o assunto da pergunta: conta, mas não responde outra coisa.
    texto = escritorio.usar("buscar_processos", q="banco exemplo", classe="Monitória")
    assert "Sem classe há" in texto and NOVO not in texto
    texto = escritorio.usar("buscar_processos", q="zeferino")
    assert "Repetir não muda" in texto
    escritorio.gastou(4, 1_200)


def test_numero_e_cpf_escritos_de_outro_jeito(escritorio: Agente) -> None:
    for jeito in (f'"{NOVO}"', f'["{NOVO}"]', f"{NOVO}, {RECURSO}", re.sub(r"\D", "", NOVO)):
        assert NOVO in escritorio.usar("obter_processos", numeros=jeito, formato="resumo")
        assert "inválido" not in escritorio.usar("obter_processos", numeros=jeito, formato="resumo")
    assert NOVO in escritorio.usar("processos_da_pessoa", nome="000.000.001-91")
    assert NOVO in escritorio.usar("buscar_processos", q="000.000.001-91")
    texto = escritorio.usar("obter_processos", erro=True, numeros=["000.000.001-91"])
    assert 'processos_da_pessoa(documento_ou_oab="000.000.001-91")' in texto
    assert "cpf:" in escritorio.usar(
        "processos_da_pessoa", nome="clara mendes silva", formato="perfil"
    )
    parte = escritorio.usar("processos_da_pessoa", nome="clara mendes")
    assert 'buscar_processos(q="clara mendes")' in parte


def test_ja_pedi_e_ja_chegou(escritorio: Agente) -> None:
    """O PDF pedido aparecia como "falta capturar", e o agente pedia de novo."""
    feito = escritorio.usar("solicitar_captura", numeros=[FORA], pecas=["copia_integral"])
    assert "Terminou aqui" in json.loads(feito)["proximo_passo"]
    texto = escritorio.usar("obter_processos", numeros=[FORA])
    assert "já pedido: copia_integral" in texto and "falta capturar" not in texto
    chegou = json.loads(escritorio.usar("listar_solicitacoes", estado="recusada"))
    assert chegou["itens"] and "Nenhum pedido" in chegou["aviso"]
    escritorio.gastou(3, 700)


def test_o_que_mudou_em_um_processo_com_resumo(escritorio: Agente) -> None:
    assert NOVO in escritorio.usar("o_que_mudou", numero=NOVO, resumo=True)


def test_documento_que_nao_existe_diz_que_o_filtro_e_do_nome(escritorio: Agente) -> None:
    texto = escritorio.usar("documentos_processo", numero=RECURSO, q="honorários")
    assert "não no texto" in json.loads(texto)["aviso"]


def test_a_equipe_erra_e_sabe_o_que_fazer(escritorio: Agente) -> None:
    c = escritorio.c
    r = rpc(c, _da_equipe(c), "tools/call", name="vigiar", arguments={"alvo": NOVO, "dias": 7})
    texto = r.json()["result"]["content"][0]["text"]
    assert f'manter_atualizado(numero="{NOVO}", dias=7)' in texto
    pedido = {"numeros": [FORA], "etiqueta": "projeto_novo"}
    r = rpc(c, _da_equipe(c), "tools/call", name="pedir_capturas", arguments=pedido)
    assert "enviar_relacao" in r.json()["result"]["content"][0]["text"]
    aviso = {"texto": "classe errada", "categoria": "dado_errado", "numero": NOVO, "sinal_id": 0}
    assert "categoria e numero" not in _ferramenta(c, "ia", "reportar_problema", **aviso)
