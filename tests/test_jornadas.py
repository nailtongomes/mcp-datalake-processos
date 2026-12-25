"""O que uma pessoa pede ao agente dela, do começo ao fim, com teto de chamadas e de tokens (D-142).

Cada jornada faz as chamadas que um agente faria com o que leu até ali, e só com as ferramentas
que o cliente recebe. O teto quebra quando a lista de ferramentas ou uma resposta engorda, ou
quando uma tarefa passa a pedir mais voltas: aí é decidir se vale, não só aumentar o número.
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any

import pytest

from .conftest import FIXTURES, Cliente
from .test_autonomia import _cnj
from .test_compartilhamentos import rpc
from .test_consumo_cliente import emitir
from .test_entrega import capturar_capa
from .test_esteira import CNJ
from .test_mcp import _base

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
