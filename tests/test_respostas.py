"""Toda resposta do MCP cabe na conversa, e o agente entende o que recebe (D-217 a D-220)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from datalake.api.comandos import PRECISA
from datalake.api.declaracao import FERRAMENTAS, titulo
from datalake.api.respostas import TETO, partes

from .base_grande import volumoso
from .carteira_sintetica import carteira, gravar, numero
from .conftest import Cliente
from .test_agentes_ia import agente
from .test_compartilhamentos import headers, rpc
from .test_consumo_cliente import emitir
from .test_esteira import CNJ
from .test_mcp import ACEITA, _base, _rpc

FOLGA = 600  # a linha do "continue daqui", o link da ficha
GRANDE = numero(7777)
NOVO = "2026-07-28"


def usar(c: Cliente, nome: str, papel: str = "curador", /, **args: Any) -> dict[str, Any]:
    r = _rpc(c, papel, "tools/call", {"name": nome, "arguments": args}).json()["result"]
    dados: dict[str, Any] = r
    return dados


def texto(r: dict[str, Any]) -> str:
    return "\n".join(p.get("text", "") for p in r["content"])


@pytest.fixture
def cheio(cliente: Cliente) -> list[str]:
    familias = carteira(8)
    gravar(cliente, [*(x for itens in familias.values() for x in itens), *volumoso(GRANDE)])
    for i in range(30):
        corpo = {"categoria": "erro", "texto": f"{i} " + "comprido " * 400}
        cliente.post("/v1/sinais", "ia", json=corpo).raise_for_status()
    inicial = {"peca": "peticao_inicial", "texto": "Dos fatos e do direito. " * 5_000}
    cliente.post(f"/v1/entidades/{GRANDE}/arquivos", "robo", json=inicial).raise_for_status()
    cliente.processar()
    return [GRANDE, *familias]


def _pedidos_largos(todos: list[str]) -> dict[str, list[dict[str, Any]]]:
    g = {"numero": GRANDE}
    formatos = [{"formato": "texto"}, {"formato": "json"}]
    return {
        "buscar_processos": [
            *({"limite": 100, **f} for f in formatos),
            *({"q": "sentença", "nos_textos": True, "limite": 100, **f} for f in formatos),
        ],
        "o_que_mudou": [
            {"limite": 500, "resumo": resumo, **f} for f in formatos for resumo in (True, False)
        ],
        "ficha_processo": [
            *({**g, "formato": f} for f in ("sintese", "resumo", "json", "ab2l", "md")),
            *({"numero": todos, "formato": f} for f in ("json", "md")),
        ],
        "obter_processos": [
            {"numeros": todos, "formato": f} for f in ("sintese", "resumo", "json", "completa")
        ],
        "andamentos_processo": [
            {**g, "limite": 200, "lista": lista, **f}
            for lista in ("andamentos", "publicacoes")
            for f in formatos
        ],
        "documentos_processo": [{**g, "limite": 500}],
        "ler_documento": [g],
        "agenda": [
            {"ver": v, "dias": 400, **f} for v in ("prazos", "audiencias") for f in formatos
        ],
        "listar_conflitos": [{"limite": 200}],
        "capturas_pendentes": [{"limite": 200}],
        "casos_para_ia": [{"limite": 50}],
        "inspecionar_captura": [{"entidade": GRANDE}],
        "consultar_sql": [{"sql": "SELECT * FROM itens", "limite": 2000}, {}],
        "consultar_script": [{}, {"nome": "djen_captura_json"}],
        "listar_sinais": [{}, {"sinal_id": 1}],
        "ver_operacao": [
            {"visao": v}
            for v in ("situacao", "resumo", "diagnostico", "falhas", "radar", "notas", "auditoria")
        ],
        "listar_solicitacoes": [{"limite": 100}],
    }


def test_nenhuma_leitura_passa_do_teto(cliente: Cliente, cheio: list[str]) -> None:
    """Todas as ferramentas de leitura, sobre uma base com um processo de 200 KB."""
    largos = _pedidos_largos(cheio)
    assert largos.keys() <= FERRAMENTAS.keys()
    responderam = 0
    for nome, f in FERRAMENTAS.items():
        if f.tipo != "leitura":
            continue
        for args in largos.get(nome, [{}]):
            r = usar(cliente, nome, **args)
            if r.get("isError"):
                assert nome not in largos, (nome, args, texto(r))
                continue
            responderam += 1
            assert len(texto(r)) <= TETO + FOLGA, (nome, args, len(texto(r)))
            dados = json.dumps(r.get("structuredContent"), ensure_ascii=False)
            assert len(dados) <= TETO + FOLGA, (nome, args, len(dados))
    assert responderam > 50
    # O que grava e devolve trabalho pronto também cabe: não dá para pedir a parte 2 dele.
    tarefa = usar(cliente, "proxima_tarefa", "ia", tipo="leitura", n=20)
    assert len(texto(tarefa)) <= TETO + FOLGA, texto(tarefa)[:300]


def test_as_partes_juntas_sao_o_todo(cliente: Cliente, cheio: list[str]) -> None:
    args: dict[str, Any] = {"sql": "SELECT * FROM itens", "limite": 2000}
    inteiro = ""
    parte, total = 1, 0
    while True:
        r = usar(cliente, "consultar_sql", **args, **({"parte": parte} if parte > 1 else {}))
        corpo, _, fim = texto(r).rpartition("\n\n[parte ")
        achado = re.match(r"(\d+) de (\d+)\](.*)", fim, re.S)
        assert achado and int(achado[1]) == parte, fim
        total = int(achado[2])
        inteiro += corpo
        if parte == total:
            assert "Continue" not in fim
            break
        assert f"parte={parte + 1}" in fim
        parte += 1
    assert total > 2 and len(inteiro) > 2 * TETO
    demais = usar(cliente, "consultar_sql", **args, parte=total + 1)
    assert demais["isError"] and "só tem" in texto(demais) and "next_action" in texto(demais)
    for ruim in (0, "dois", True):
        assert usar(cliente, "consultar_sql", parte=ruim)["isError"]


def test_cortar_nao_perde_nem_repete() -> None:
    linhas = "\n".join(f"linha {i} " + "x" * (i % 90) for i in range(3_000))
    for t in (linhas, "a" * 70_001, json.dumps(list(range(20_000))), "curto", ""):
        pedacos = partes(t)
        assert "".join(pedacos) == t and all(len(p) <= TETO for p in pedacos)
    assert all(p.endswith("\n") for p in partes(linhas)[:-1])


def test_lista_em_json_continua_do_ponto_certo(cliente: Cliente, cheio: list[str]) -> None:
    """A lista encolhe em vez de ser cortada: o ``proximo`` percorre tudo, sem furo."""
    vistos: list[str] = []
    args: dict[str, Any] = {"numero": GRANDE, "limite": 200, "formato": "json"}
    paginas = 0
    while True:
        d = json.loads(texto(usar(cliente, "andamentos_processo", **args)))
        vistos += [json.dumps(x, sort_keys=True) for x in d["itens"]]
        paginas += 1
        if not d["proximo"]:
            break
        args["antes_de"] = d["proximo"]
    assert paginas > 2 and len(vistos) == len(set(vistos)) == d["total"] >= 400

    docs: list[Any] = []
    inicio = 0
    while inicio is not None:
        r = usar(cliente, "documentos_processo", numero=GRANDE, limite=7, inicio=inicio)
        d = r["structuredContent"]
        docs += d["documentos"]
        inicio = d["proximo"]
    assert len(docs) == d["total"]


def test_varios_processos_dizem_como_seguir(cliente: Cliente, cheio: list[str]) -> None:
    lidos: list[str] = []
    faltam = cheio
    for _ in range(len(cheio)):
        r = usar(cliente, "obter_processos", numeros=faltam, formato="json")
        d = r["structuredContent"]
        lidos += [i["numero"] for i in d["itens"] if "ficha" in i]
        faltam = d.get("faltam", [])
        if not faltam:
            break
    assert sorted(lidos) == sorted(cheio)
    em_texto = texto(usar(cliente, "obter_processos", numeros=cheio, formato="completa"))
    assert "continue daqui, com numeros=[" in em_texto
    # Pela API o teto continua o de antes.
    corpo = {"numeros": cheio, "formato": "json", "pecas": []}
    assert cliente.post("/v1/processos", json=corpo).json().get("faltam", []) == []


# --- O que a pessoa vê ------------------------------------------------------------------------


def test_cada_ferramenta_tem_titulo_em_portugues(cliente: Cliente) -> None:
    lista = _rpc(cliente, "curador", "tools/list", {}, "completo").json()["result"]["tools"]
    titulos = [t["title"] for t in lista]
    assert len(set(titulos)) == len(titulos) and all(t[0].isupper() for t in titulos)
    assert titulo("ver_operacao") == "Ver operação" and titulo("consultar_sql") == "Consultar SQL"
    sem_acento = r"_|\w(cao|coes|encia|encias)\b|\b(versao|proxima|plantao|ia|sql)\b"
    assert not re.search(sem_acento, " ".join(titulos))


def test_comandos_prontos_por_publico(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")

    def nomes(r: Any) -> set[str]:
        lista = r.json()["result"]["prompts"]
        assert all(p["title"] and p["description"] for p in lista)
        return {p["name"] for p in lista}

    do_cliente = nomes(rpc(cliente, a, "prompts/list"))
    assert do_cliente == {"resumo_do_dia", "situacao_do_processo", "preparar_audiencia"}
    equipe = nomes(_rpc(cliente, "curador", "prompts/list", {}, "completo"))
    assert equipe == PRECISA.keys() and do_cliente < equipe
    operador = nomes(rpc(cliente, agente(cliente, "op", "operar"), "prompts/list"))
    assert "tocar_o_dia" in operador and "plantao_operacional" not in operador
    assert all(ferramentas <= FERRAMENTAS.keys() for ferramentas in PRECISA.values())

    # O roteiro só cita ferramenta que existe, com argumento que ela aceita.
    lista = rpc(cliente, a, "tools/list").json()["result"]["tools"]
    aceitos = {t["name"]: t["inputSchema"]["properties"].keys() for t in lista}
    for nome in do_cliente:
        args = {} if nome == "resumo_do_dia" else {"numero": CNJ}
        r = rpc(cliente, a, "prompts/get", name=nome, arguments=args).json()["result"]
        roteiro = r["messages"][0]["content"]["text"]
        for ferramenta, dentro in re.findall(r"(\w+)\(([^)]*)\)", roteiro):
            assert set(re.findall(r"(\w+)=", dentro)) <= aceitos[ferramenta], (nome, ferramenta)


def test_o_link_abre_a_ficha_no_painel(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente)

    def ler(nome: str, **args: Any) -> str:
        r = rpc(cliente, a, "tools/call", name=nome, arguments=args).json()["result"]
        return texto(r)

    link = f"http://testserver/ui#processo={CNJ}"
    assert ler("obter_processos", numeros=[CNJ]).endswith(link)
    assert ler("ficha_processo", numero=CNJ).endswith(link)
    assert ler("buscar_processos").endswith("/ui#processo=NUMERO")
    d = json.loads(ler("obter_processos", numeros=[CNJ], formato="json"))
    assert d["painel"] == "http://testserver/ui#processo=NUMERO"
    # Sem ficha, não há o que abrir.
    assert "/ui#" not in ler("obter_processos", numeros=[numero(1)])


# --- As duas versões do protocolo -------------------------------------------------------------


def _novo(c: Cliente, a: dict[str, Any], metodo: str, **params: Any) -> Any:
    prefixo = "io.modelcontextprotocol/"
    meta = {
        prefixo + "protocolVersion": NOVO,
        prefixo + "clientInfo": {"name": "t", "version": "1"},
        prefixo + "clientCapabilities": {},
    }
    h = {**ACEITA, **headers(a), "MCP-Protocol-Version": NOVO, "Mcp-Method": metodo}
    if "name" in params:
        h["Mcp-Name"] = params["name"]
    corpo = dict(jsonrpc="2.0", id=1, method=metodo, params={"_meta": meta, **params})
    return c.http.post("/mcp", headers=h, json=corpo)


def test_protocolo_novo_e_antigo_dao_o_mesmo(cliente: Cliente) -> None:
    _base(cliente)
    a = emitir(cliente, pedidos="direto")
    inicio = rpc(
        cliente,
        a,
        "initialize",
        protocolVersion="2025-06-18",
        capabilities={},
        clientInfo={"name": "t", "version": "1"},
    ).json()["result"]
    achado = _novo(cliente, a, "server/discover").json()["result"]
    assert inicio["protocolVersion"] == "2025-06-18" and NOVO in achado["supportedVersions"]
    assert achado["instructions"] == inicio["instructions"]
    # Sem sessão não há como avisar mudança: não se promete, e a escuta não fica pendurada.
    for r in (inicio, achado):
        for parte in r["capabilities"].values():
            assert not {k for k in ("listChanged", "subscribe") if parte.get(k)}, r["capabilities"]
    escuta = _novo(cliente, a, "subscriptions/listen", notifications={"toolsListChanged": True})
    assert "error" in escuta.json(), escuta.text

    velha = rpc(cliente, a, "tools/list").json()["result"]["tools"]
    nova = _novo(cliente, a, "tools/list").json()["result"]
    assert nova["tools"] == velha and nova["ttlMs"] == 300_000
    assert achado["ttlMs"] == 300_000
    # A lista muda com o acesso: pode guardar, mas não dividir com outra pessoa.
    assert nova["cacheScope"] == "private"
    args = {"name": "obter_processos", "arguments": {"numeros": [CNJ]}}
    antiga = rpc(cliente, a, "tools/call", **args).json()["result"]
    assert _novo(cliente, a, "tools/call", **args).json()["result"]["content"] == antiga["content"]


def test_conectar_abre_o_claude_ja_preenchido(cliente: Cliente) -> None:
    pagina = cliente.http.get("/conectar").text
    assert "connectorUrl=http%3A%2F%2Ftestserver%2Fmcp" in pagina and "Deu certo?" in pagina
    assert "Claude Tag" in pagina and "{mcp" not in pagina and "{base}" not in pagina
