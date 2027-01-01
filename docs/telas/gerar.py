"""Gera as capturas de tela do painel que aparecem no README (D-79).

Sobe o serviço num diretório temporário com tokens e dados **sintéticos** (nada real),
semeia uma base pequena, abre o painel no Chromium (Playwright) como curador e como cliente
(``leitor@a``) e grava os PNG na pasta pedida. O workflow ``site`` roda isto e publica as
imagens no site, de onde o README as lê: no repositório elas não entram (D-243).

Uso: ``uv run --group telas python docs/telas/gerar.py PASTA`` (com o Chromium do Playwright).
"""

# ruff: noqa: S310, S607 - script local: só localhost e o comando `datalake`

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ))

from tests.conftest import fixture_texto  # noqa: E402
from tests.test_esteira import CNJ, HTML_NOVO, SCRIPT_NOVO, _cnj  # noqa: E402

# Tokens só deste processo efêmero: nunca valem em lugar nenhum.
TOKENS = {
    "robo": "robo-telas-0123456789abcdefXY",
    "ia": "ia-telas-0123456789abcdefghij",
    "curador": "curador-telas-0123456789abcd",
    "leitor@a": "leitor-a-telas-0123456789abc",
    "leitor@b": "leitor-b-telas-0123456789abc",
}


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta: int = s.getsockname()[1]
        return porta


class Api:
    def __init__(self, url: str) -> None:
        self.url = url

    def __call__(self, metodo: str, caminho: str, papel: str, corpo: Any = None) -> Any:
        dados = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(
            self.url + caminho,
            method=metodo,
            data=dados,
            headers={
                "Authorization": f"Bearer {TOKENS[papel]}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{metodo} {caminho}: {exc.code} {exc.read()[:200]!r}") from exc


def semear(api: Api) -> None:
    """Processos fictícios com etiquetas de dois clientes, uma compartilhada e uma interna."""
    html = fixture_texto("pje_capa_html/caso_basico.html")
    etiquetas = [
        "cliente_a;servico_cobranca",
        "cliente_a",
        "cliente_a;compartilhada",
        "compartilhada",
        "cliente_b",
        "interno_revisar",
    ]
    for i, rotulo in enumerate(etiquetas):
        cnj = _cnj(f"08{i:05d}", "2024.8.20.0001")
        corpo = {"chave": f"tjrn-pje-1g:{cnj}:capa", "conteudo": html.replace(CNJ, cnj)}
        api("POST", "/v1/brutos", "robo", {**corpo, "etiquetas": rotulo})
    outro = "0809999-69.2024.8.20.0001"
    api(
        "POST",
        "/v1/brutos",
        "robo",
        {"chave": f"tjrn-pje-2g:{outro}:capa", "conteudo": HTML_NOVO.replace(CNJ, outro)},
    )
    # Outro robô discorda do órgão e traz o valor da causa sem a vírgula, 100 vezes o da capa.
    divergente = {
        "numero_processo": _cnj("0800002", "2024.8.20.0001"),
        "tribunal": "TJRN",
        "classe": "Procedimento Comum Cível",
        "valor_acao": 1_500_000,
        "orgao_julgador": "1ª Vara Cível de Natal",
        "partes": [{"polo": "ATIVO", "nome": "MARIA DE TESTE", "documento": ""}],
        "movimentos": [],
    }
    chave = f"jusbr:{divergente['numero_processo']}:captura"
    api("POST", "/v1/brutos", "robo", {"chave": chave, "conteudo": divergente})
    # O primeiro tem história: julgado, recorrido, em cobrança, e a classe ficou para trás (D-330).
    primeiro = _cnj("0800000", "2024.8.20.0001")
    movimentos = [
        {"dataHora": f"{dia}T10:00:00", "descricao": dito, "grau": grau}
        for dia, dito, grau in (
            ("2024-03-05", "Distribuído por sorteio", "G1"),
            ("2024-03-06", "Expedição de Outros documentos.", "G1"),
            ("2024-04-02", "Decorrido prazo de EMPRESA EXEMPLO LTDA em 01/04/2024 23:59.", "G1"),
            ("2024-04-03", "Juntada de Petição de petição", "G1"),
            ("2024-08-30", "Conclusos para julgamento", "G1"),
            ("2024-09-10", "Julgado procedente o pedido", "G1"),
            ("2024-09-11", "Publicado Sentença em 11/09/2024.", "G1"),
            ("2024-10-01", "Juntada de Petição de apelação", "G1"),
            ("2024-11-05", "Remetidos os autos em grau de recurso", "G1"),
            ("2025-06-20", "Conhecido o recurso de EMPRESA EXEMPLO LTDA e não-provido", "G2"),
            ("2025-08-01", "Transitado em Julgado em 01/08/2025", "G2"),
            ("2025-08-10", "Baixa Definitiva", "G2"),
            ("2025-09-15", "Execução/Cumprimento de Sentença Iniciada", "G1"),
            ("2026-03-02", "Processo Suspenso por Execução Frustrada", "G1"),
        )
    ]
    classe = [{"codigo": "7", "descricao": "Procedimento Comum Cível"}]
    por_grau = [
        {
            "grau": {"sigla": g},
            "classe": classe,
            "movimentos": [m for m in movimentos if m["grau"] == g],
        }
        for g in ("G1", "G2")
    ]
    historia = [
        {
            "numeroProcesso": primeiro,
            "siglaTribunal": "TJRN",
            "tramitacaoAtual": por_grau[0],
            "tramitacoes": por_grau,
        }
    ]
    api("POST", "/v1/brutos", "robo", {"chave": f"pdpj:{primeiro}:captura", "conteudo": historia})
    # Só o número, vindo de uma lista; a origem 0000 é a do tribunal.
    so_numero = [{"numero": _cnj("0800004", "2024.8.20.0000")}]
    api("POST", "/v1/descobertas:lote", "robo", {"itens": so_numero})
    for _ in range(60):  # o worker classifica em segundo plano
        if api("GET", "/v1/resumo", "curador")["na_fila"] == 0:
            break
        time.sleep(0.5)
    exemplo = [{"entrada": HTML_NOVO}]
    api(
        "POST",
        "/v1/propostas",
        "ia",
        {"nome": "capa_2g_html", "codigo": SCRIPT_NOVO, "exemplos": exemplo},
    )
    rascunho = SCRIPT_NOVO.replace("def extrai(item):\n", "def extrai(item):\n    open('x', 'w')\n")
    api(
        "POST",
        "/v1/propostas",
        "ia",
        {
            "nome": "capa_2g_rascunho",
            "codigo": rascunho,
            "exemplos": exemplo,
            "motivo": "lê a comarca no layout novo",
            "comparacao": {
                "arquivos": 12,
                "situacoes": {"mudou": 9, "igual": 3},
                "ganhou": {"comarca": 9},
            },
        },
    )
    cnj = _cnj("0800001", "2024.8.20.0001")
    api(
        "POST",
        "/v1/sinais",
        "ia",
        {"categoria": "dado_errado", "texto": "classe sem o código", "entidade": cnj},
    )
    for cliente, etiqueta in [
        ("a", "cliente_a"),
        ("a", "compartilhada"),
        ("b", "cliente_b"),
        ("b", "compartilhada"),
    ]:
        api(
            "PUT",
            "/v1/visoes",
            "curador",
            {"cliente": cliente, "etiqueta": etiqueta, "ativa": True},
        )
    for i in range(2):
        numero = _cnj(f"082000{i}", "2025.8.20.0001")
        api("POST", "/v1/solicitacoes", "leitor@a", {"numero": numero})
    acordo = {"nome": "houve_acordo", "texto": "Houve acordo?", "tipo": "sim_nao"}
    trabalho = {"nome": "revisao_acme", "cliente": "Acme", "perguntas": [acordo]}
    numeros = [_cnj(f"08{i:05d}", "2024.8.20.0001") for i in range(4)]
    api("POST", "/v1/trabalhos", "ia", {**trabalho, "processos": numeros})
    lidas = [{"numero": n, "pergunta": "houve_acordo", "valor": False} for n in numeros[:3]]
    api("POST", "/v1/trabalhos/revisao_acme/respostas", "ia", {"fonte": "ia", "itens": lidas})
    api("POST", "/v1/trabalhos/revisao_acme/entregas", "ia")
    api("POST", "/v1/trabalhos", "ia", {**trabalho, "nome": "revisao_2", "processos": numeros[:2]})
    api(
        "POST",
        "/v1/consultas:sql",
        "curador",
        {"sql": "SELECT classe, count(*) FROM processos GROUP BY 1"},
    )


def ver_o_relatorio(pagina: Any, aba: Any, api: Api) -> None:
    """A carteira vista do lado de um banco de mentira: atenção, placar e a lista de um grupo."""
    hoje = date.today()
    itens = []
    for i in range(30 + 24):  # os 24 últimos são de outro banco: servem para comparar
        cnj = _cnj(f"07{i:05d}", "2023.8.20.0001")
        dito = ("improcedente", "improcedente", "procedente", "procedente em parte", "")[i % 5]
        andamentos = [(700, "Distribuído por sorteio", "G1")]
        if dito:
            quando = 12 if i < 4 else 420 if i < 30 else 640 - 12 * (i - 30)
            andamentos.append((quando, f"Julgado {dito} o pedido", "G1"))
        else:
            andamentos.append((230 + i, "Conclusos para julgamento", "G1"))
        if i in (5, 6):
            andamentos.append((9, "Conhecido o recurso de FULANA DE TAL e provido", "G2"))
        elif dito and i % 3 == 0 and i > 4:
            andamentos.append((200 + i, "Transitado em Julgado", "G1"))
        capa = {
            "numero": cnj,
            "tribunal": "TJRN",
            "classe": "Procedimento Comum Cível",
            "orgao_julgador": f"{i % 3 + 1}ª Vara Cível de Natal",
            "data_distribuicao": f"{hoje - timedelta(days=1100 if i == 4 else 700)}",
            "valor_causa": 8000.0 + 950 * i,
            "partes": [
                {"polo": "ativo", "nome": "FULANA DE TAL", "documento": "00000000191"},
                {
                    "polo": "passivo",
                    "nome": "BANCO EXEMPLO S.A." if i < 30 else "OUTRO BANCO S.A.",
                    "documento": "00000000000191" if i < 30 else "33000167000101",
                },
            ],
        }
        movimentos = [
            {
                "id": f"m{n}",
                "data_hora": f"{hoje - timedelta(days=dias)}T10:00:00",
                "descricao": texto,
                "grau": grau,
            }
            for n, (dias, texto, grau) in enumerate(andamentos)
        ]
        for tipo, dados in (("capa", capa), ("movimentacao", {"movimentos": movimentos})):
            itens.append({"fonte": "jusbr", "entidade": cnj, "tipo": tipo, "dados": dados})
    api("POST", "/v1/classificados:lote", "ia", {"itens": itens})
    api("POST", "/v1/manutencao", "curador")
    aba("relatorio")
    pagina.fill("#rlQuem", "00.000.000")
    pagina.select_option("#rlPor", "orgao_julgador")
    pagina.click("#rlForm button.primario")
    pagina.click('[data-lista="pagar"] summary')
    pagina.wait_for_selector('[data-lista="pagar"] [data-abrir]')
    dito = pagina.locator("#rlSaida").inner_text()
    for certo in (
        "35 processos",
        "prepare o pagamento",
        "Como está indo",
        "% ganhou",
        "Recursos",
        "O que esperar",
    ):
        assert certo in dito, (certo, dito)
    with pagina.expect_download() as planilha:
        pagina.click('[data-planilha="pagar"]')
    assert planilha.value.suggested_filename.startswith("carteira-pagar")
    pagina.click('[data-lista="demorando"] summary')
    pagina.click('[data-lista="demorando"] [data-abrir] >> nth=0')
    pagina.click('[data-vista="resumida"]')
    pagina.wait_for_selector("[data-grupo='O que esperar'] .regua")
    assert "demora mais que o comum" in pagina.locator("[data-grupo='O que esperar']").inner_text()
    pagina.click('[data-vista="completa"]')
    pagina.wait_for_selector("#detalhe >> text=Registros por fonte")
    pagina.click("#fechar")
    pagina.click('[data-lista="pagar"] [data-abrir] >> nth=0')
    pagina.wait_for_selector("#detalhe:not(:empty)")
    pagina.click("#fechar")


def enganar_e_desfazer(pagina: Any, aba: Any, ditas: list[str]) -> None:
    """O painel diz quem passa a ver, pede o nome para apagar, e a Auditoria desfaz (D-253)."""

    def desfazer() -> None:
        aba("auditoria")
        pagina.click("#aLista [data-a] >> nth=0")
        pagina.click("#aDesfazer")
        pagina.wait_for_selector("text=Desfeito.")

    pagina.evaluate("$('emLote').open = true")
    pagina.check("#todos")
    pagina.fill("#novaEtiqueta", "cliente_b")
    ditas.clear()
    pagina.click("#aplicar")
    pagina.wait_for_timeout(1500)
    assert "b passa a ver 6 processo(s) por cliente_b" in ditas[-1], ditas
    desfazer()
    aba("base")
    pagina.fill("#novaEtiqueta", "cliente_b")
    ditas.clear()
    pagina.click("#apagarEtiqueta")
    pagina.wait_for_timeout(1500)
    assert "sai de 1 processo(s)" in ditas[0] and "b deixa de ver" in ditas[0], ditas
    desfazer()


def sentar_o_fiscal(pagina: Any, aba: Any) -> None:
    """Cria o acesso do fiscal, escreve no caderno dele e volta, para e religa a esteira (D-324)."""
    aba("agentes")
    pagina.click('.tipos [data-tipo="fiscal"]')
    pagina.fill("#agNome", "fiscal")
    pagina.click("#agSalvar")
    pagina.wait_for_selector("#agTexto")
    assert "fiscal" in pagina.input_value("#agTexto")
    pagina.click("[data-caderno]")
    for texto in ("Olhei o TJRN.", "Olhei o TJRJ."):
        pagina.fill("#cadTexto", texto)
        pagina.click("#cadSalvar")
        pagina.wait_for_selector(f'#cadTexto:text-is("{texto}")')
    pagina.click("#detalhe summary")
    pagina.click("#detalhe [data-versao]")
    pagina.wait_for_selector('#cadTexto:text-is("Olhei o TJRN.")')
    pagina.click('[data-esteira="parar"]')
    pagina.click('[data-esteira="ligar"]')
    pagina.wait_for_selector('[data-esteira="parar"]')


def descartar_e_tirar(pagina: Any, aba: Any, ditas: list[str]) -> None:
    """A pendência que veio errada sai em Hoje e volta pela Auditoria; o arquivo errado sai da
    ficha depois de a tela dizer o que vai junto (D-275, D-276)."""
    aba("hoje")
    pagina.click("[data-abrir-grupo] >> nth=0")
    pagina.click("#detalhe [data-inteiro] >> nth=0")
    ditas.clear()
    pagina.click("#detalhe [data-descartar] >> nth=0")
    pagina.wait_for_selector("#detalhe >> text=Descartado")
    assert "Sai 1 arquivo" in ditas[0], ditas
    aba("auditoria")
    pagina.click("#aLista [data-a] >> nth=0")
    pagina.click("#aDesfazer")
    pagina.wait_for_selector("text=Desfeito.")
    aba("base")
    linhas = pagina.locator("#lista tr.linha").count()
    pagina.click("#lista tr.linha >> nth=-1")
    pagina.click("#detalhe [data-tirar] >> nth=0")
    pagina.wait_for_timeout(1500)
    aba("base")
    assert pagina.locator("#lista tr.linha").count() == linhas - 1, ditas


def ver_a_virgula_perdida(pagina: Any) -> None:
    """O valor 100 vezes maior fica no alto da tela de conflitos, e a ficha diz por quê (D-328)."""
    pagina.click("[data-conflitos]")
    pagina.click("[data-cem]")
    pagina.wait_for_selector("#detalhe >> text=parece vírgula perdida")
    pagina.click("#fechar")


def ver_em_que_ponto(pagina: Any) -> None:
    """O cartão conta os julgamentos, o resultado e o caminho, e os filtros o acham (D-330)."""
    cartao = pagina.locator("#detalhe .cartao", has_text="Em que ponto está")
    dito = cartao.inner_text()
    assert "Cumprimento de Sentença, suspenso" in dito, dito
    assert "Procedente, sentença mantida no recurso" in dito
    assert "A parte autora ganhou" in dito, dito
    assert "classe desatualizada" in dito
    cartao.locator("summary").click()
    assert "Transitado em Julgado" in cartao.inner_text()
    pagina.click("summary:has-text('Mais filtros')")
    for campo, valor, quantos in (
        ("situacao", "Suspenso", 1),
        ("desfecho", "procedente", 1),
        ("fase", "Recursal", 0),
        ("vencedor", "parte autora", 1),
    ):
        with pagina.expect_response(lambda r, c=campo: f"{c}=" in r.url):
            pagina.select_option(f"#{campo}", valor)
        pagina.wait_for_timeout(300)
        assert pagina.locator("#lista tr.linha").count() == quantos, (campo, valor)
        with pagina.expect_response(lambda r: "/v1/entidades" in r.url):
            pagina.select_option(f"#{campo}", "")
    pagina.click("summary:has-text('Mais filtros')")
    pagina.wait_for_timeout(300)


def opinar_na_resumida(pagina: Any) -> None:
    """A tela mostra o que o software recebe, e a opinião chega com o grupo e o processo (D-337)."""
    dito = pagina.locator("#detalhe .resumida").inner_text()
    assert "A parte autora ganhou" in dito, dito
    assert "Li 14 andamentos. Ficaram 9" in dito, dito
    assert "Expedição" not in dito
    pagina.click("[data-json]")
    assert '"ganhou"' in pagina.locator("#entregaJson").inner_text()
    pagina.click("[data-json]")
    pagina.click("[data-grupo='O que aconteceu'] [data-opinar]")
    pagina.click("[data-grupo='O que aconteceu'] >> text=Faltou algo")
    pagina.fill("[data-grupo='O que aconteceu'] textarea", "a data da perícia")
    pagina.click("[data-mandar-opiniao]")
    pagina.wait_for_selector("#detalhe >> text=Sua opinião ficou anotada")


def trocar_com_pressa(pagina: Any) -> None:
    """A aba que ainda buscava não desenha por cima da que foi aberta depois."""
    telas = pagina.evaluate(
        "Object.keys(OPERACAO).filter((n) => "
        "$('abas').querySelector(`[data-aba=${n}]:not([data-area=cliente])`))"
    )
    pagina.route("**/v1/**", lambda rota: (time.sleep(0.05), rota.continue_()))
    for nome in telas:
        pagina.evaluate("nome => { trocar(nome); trocar('como'); }", nome)
        pagina.wait_for_load_state("networkidle")
        pagina.wait_for_timeout(150)
        assert pagina.locator("details.tarefa").count(), f"{nome} desenhou por cima da aba aberta"
    pagina.unroute("**/v1/**")


def corrigir_a_leitura(pagina: Any, aba: Any, api: Api) -> None:
    """O software manda as publicações e aponta uma leitura errada; o curador aceita em Hoje, a
    ficha muda, e ele desfaz ali mesmo (D-306, D-308, D-311)."""
    acesso = {"cliente": "gestor", "acesso": "geral", "contribuir": True}
    TOKENS["software"] = api("POST", "/v1/compartilhamentos", "curador", acesso)["token"]
    numero = _cnj("0800003", "2024.8.20.0001")
    texto = "SENTENÇA. Ante o exposto, JULGO PROCEDENTE o pedido. Publique-se."
    outra = {"data": "2026-03-04", "texto": "DESPACHO. Republicado por erro.", "cancelada": True}
    lista = [{"numero": numero, "data": "2026-03-02", "texto": texto}, {"numero": numero, **outra}]
    r = api("POST", "/v1/publicacoes", "software", {"publicacoes": lista})
    lida = r["publicacoes"][0]
    assert lida["ato"]["tipo"] == "sentenca" and lida["nova"], r
    correcao = {"numero": numero, "publicacao": lida["id"], "campo": "ato", "certo": "decisao"}
    api("POST", "/v1/correcoes", "software", {"correcoes": [correcao]})
    aba("hoje")
    pagina.click("[data-correcoes]")
    pagina.check("#detalhe .coSel")
    pagina.click('#detalhe [data-corrigir="aceitar"]')
    pagina.wait_for_selector("#detalhe >> text=Nenhuma correção esperando")
    pagina.evaluate("numero => abrir(numero)", numero)
    pagina.wait_for_selector("#detalhe >> text=Publicações canceladas (1)")
    publicacao = pagina.locator("#detalhe details:has(> .texto)", has_text="JULGO").first
    publicacao.locator("summary").click()
    assert "corrigido: ato = decisão" in publicacao.inner_text(), publicacao.inner_text()[:900]
    publicacao.locator("[data-desfazer]").click()
    pagina.wait_for_timeout(1500)
    assert not pagina.locator('#detalhe [data-desfazer^="publicacao:"]').count()
    pagina.click("#fechar")


def tirar_do_mcp(pagina: Any, aba: Any) -> None:
    """Tira duas ferramentas do MCP pela tela e devolve uma (D-351)."""
    aba("ferramentas")
    for nome in ("casos_para_ia", "consultar_sql"):
        pagina.click(f'[data-ferramenta="{nome}"][data-acao="tirar"]')
        pagina.wait_for_selector(f'[data-ferramenta="{nome}"][data-acao="devolver"]')
    pagina.click('[data-ferramenta="casos_para_ia"]')
    pagina.wait_for_selector('[data-ferramenta="casos_para_ia"][data-acao="tirar"]')


def conviver_com_aviso(pagina: Any) -> None:
    """Aceita um aviso em Hoje, acha-o na lista do que se aceita e o traz de volta (D-356)."""
    pagina.click('[data-convivo="conflitos"]')
    pagina.click("summary:has-text('Com o que você convive')")
    volta = '[data-voltar="conflitos"]'
    pagina.wait_for_selector(volta)
    assert not pagina.locator('[data-convivo="conflitos"]').count()
    pagina.click(volta)
    pagina.wait_for_selector('[data-convivo="conflitos"]')
    assert not pagina.locator("[data-voltar]").count()


def vigiar_pela_tela(pagina: Any, aba: Any, api: Api) -> None:
    """O pedido inteiro pela tela: criar, contar a busca feita num site, ver o que chegou, pausar,
    mudar, limitar a fonte e retomar a que parou (D-347 a D-349)."""
    api(
        "PUT",
        "/v1/vigias",
        "curador",
        {"alvo": "RN1234", "etiqueta": "cliente_a", "entrega": "andamentos"},
    )
    vencido = {"resultado": "login_vencido", "motivo": "HTTP 401: token expirado"}
    api("POST", "/v1/coletores/djen/consultas", "robo", vencido)
    aba("vigias")
    pagina.fill("#vgAlvo", "11.222.333/0001-81")
    pagina.fill("#vgEtiqueta", "cliente_b")
    pagina.select_option("#vgEntrega", "inicial")
    pagina.fill("#vgOnde [data-outros]", "Certidão do TJRN")
    pagina.click("#vgForm button.primario")
    pagina.wait_for_selector("text=certidao_do_tjrn")
    pagina.click('[data-contar="2"]')
    novos = [_cnj(f"08001{i:02d}", "2025.8.20.0001") for i in range(3)]
    pagina.fill("#cbNumeros", "\n".join(novos))
    pagina.click("#cbForm button.primario")
    pagina.wait_for_selector("text=3 achado(s), 3 novo(s)")
    pagina.wait_for_timeout(1500)
    aba("vigias")
    pagina.wait_for_selector(f"#vgChegou >> text={novos[0]}")
    dito = pagina.locator("#vgChegou").inner_text()
    assert "captura pedida" in dito and "em certidao_do_tjrn" in dito, dito
    pagina.click('[data-pausar="1"]')
    pagina.wait_for_selector('[data-voltar="1"]')
    pagina.click('[data-voltar="1"]')
    pagina.click('[data-mudar="1"]')
    pagina.select_option("#mdEntrega", "chegada")
    pagina.click("#mdForm button.primario")
    pagina.wait_for_selector('#painelOp td:text-is("só o que chegou")')
    pagina.click('[data-limitar="djen"]')
    pagina.fill("#ctDia", "200")
    pagina.click("#ctForm button.primario")
    pagina.wait_for_selector("text=0 de 200 hoje")


def aprender(pagina: Any, aba: Any) -> None:
    """Como fazer: cada botão leva a uma tela que existe, e o pedido da IA se copia (D-277)."""
    aba("como")
    telas = pagina.eval_on_selector_all("[data-ir]", "bs => bs.map(b => b.dataset.ir)")
    assert len(telas) >= 10
    for tela in set(telas):
        assert pagina.locator(f'#abas [data-aba="{tela}"]').count() == 1, tela
    tarefa = pagina.locator("details.tarefa", has=pagina.locator("textarea"))
    tarefa.locator("summary").click()
    assert "olhar" in tarefa.locator("textarea").input_value()


def filtrar_pela_inicial(pagina: Any) -> None:
    """A lista diz onde está a petição inicial de cada processo, e dá para escolher por isso."""
    pagina.click("summary:has-text('Mais filtros')")
    for situacao, tem in (("nao_localizada", True), ("texto", False)):
        with pagina.expect_response(lambda r, s=situacao: f"inicial={s}" in r.url):
            pagina.select_option("#inicial", situacao)
        pagina.wait_for_timeout(300)
        assert bool(pagina.locator("#lista tr.linha").count()) is tem, situacao
    pagina.select_option("#inicial", "")
    # Abrir os filtros conta quantos há em cada escolha, e o zerado também aparece (D-319, D-320).
    pagina.wait_for_function("document.querySelector('#nSoNumero').textContent !== '–'")
    for campo in ("fonte", "tribunal", "uf", "ano", "nasceu_em"):
        escolha = pagina.locator(f"#{campo} option").last.get_attribute("value")
        with pagina.expect_response(lambda r, c=campo: f"{c}=" in r.url):
            pagina.select_option(f"#{campo}", escolha)
        pagina.wait_for_timeout(300)
        assert pagina.locator("#lista tr.linha").count(), (campo, escolha)
        pagina.select_option(f"#{campo}", "")
    quantos = int(pagina.inner_text("#nSoNumero"))
    pagina.check("#soNumero")
    pagina.wait_for_timeout(500)
    assert quantos and pagina.locator("#lista tr.linha").count() == quantos
    if not pagina.locator("#pedirFiltro").is_visible():
        pagina.click("#emLote summary")
    with pagina.expect_response(lambda r: r.url.endswith("/v1/pedidos:lote")):
        pagina.click("#pedirFiltro")
    pagina.wait_for_timeout(800)
    pagina.uncheck("#soNumero")
    pagina.wait_for_timeout(300)


def capturar(url: str, pasta: Path) -> list[str]:
    from playwright.sync_api import sync_playwright

    feitas: list[str] = []
    with sync_playwright() as p:
        # CHROMIUM_EXECUTAVEL: Chromium já instalado (ex.: /opt/pw-browsers/chromium); no CI,
        # o do ``playwright install``.
        executavel = os.environ.get("CHROMIUM_EXECUTAVEL") or None
        navegador = p.chromium.launch(executable_path=executavel)
        pagina = navegador.new_page(viewport={"width": 1440, "height": 900})
        erros: list[str] = []
        pagina.on("pageerror", lambda e: erros.append(str(e)))
        # Parâmetro ou valor que a API não aceita: a tela e a rota discordam (D-285).
        pagina.on("response", lambda r: erros.append(r.url) if r.status == 422 else None)
        ditas: list[str] = []

        def responder(d: Any) -> None:
            ditas.append(d.message)
            # O que não tem volta pede o nome escrito (D-252).
            d.accept(d.message.rsplit("escreva: ", 1)[-1] if d.type == "prompt" else "")

        pagina.on("dialog", responder)
        pagina.set_default_timeout(10_000)

        chamadas: list[str] = []
        pagina.on("request", lambda r: chamadas.append(r.url) if "/v1/" in r.url else None)

        def entrar(papel: str) -> None:
            # Com o código na aba, a página já entra sozinha, e guarda o código de novo ao terminar:
            # só depois disso dá para limpar.
            pagina.goto(url + "/ui", wait_until="networkidle")
            pagina.evaluate("sessionStorage.clear()")
            pagina.goto("about:blank")
            chamadas.clear()
            pagina.goto(url + "/ui")
            pagina.click("#entrar")
            assert not chamadas and not pagina.locator("main").is_visible()
            pagina.fill("#token", TOKENS[papel])
            pagina.click("#entrar")
            pagina.wait_for_timeout(1200)

        def foto(nome: str) -> None:
            pagina.wait_for_timeout(700)
            pagina.screenshot(path=str(pasta / f"{nome}.png"))
            feitas.append(nome)

        def aba(nome: str) -> None:
            pagina.evaluate("nome => trocar(nome)", nome)
            pagina.wait_for_load_state("networkidle")
            pagina.wait_for_timeout(300)

        entrar("curador")
        aba("hoje")
        foto("11-hoje")
        conviver_com_aviso(pagina)
        for botao in ('[data-pedido="ia"]', '[data-pedido="dev"]', "[data-conflitos]"):
            if pagina.locator(botao).count():  # o detalhe abre sem erro
                pagina.click(botao)
                pagina.wait_for_selector("#detalhe:not(:empty)")
                pagina.click("#fechar")
        ver_a_virgula_perdida(pagina)
        aba("base")
        pagina.click("#lista tr.linha >> nth=0")
        pagina.wait_for_selector(".resumida")
        pagina.click('[data-vista="completa"]')  # fica escolhida até trocar
        pagina.wait_for_selector("#detalhe >> text=Registros por fonte")
        foto("01-processos")
        ver_em_que_ponto(pagina)
        filtrar_pela_inicial(pagina)
        enganar_e_desfazer(pagina, aba, ditas)
        descartar_e_tirar(pagina, aba, ditas)
        trocar_com_pressa(pagina)
        sentar_o_fiscal(pagina, aba)
        aprender(pagina, aba)
        foto("16-como-fazer")
        cair_e_voltar(pagina)
        corrigir_a_leitura(pagina, aba, Api(url))
        aba("trabalhos")
        pagina.click("[data-trabalho] >> nth=0")
        pagina.wait_for_selector("#detalhe [data-planilha]")
        foto("15-trabalhos")
        aba("visoes")
        foto("02-clientes")
        aba("carteira")
        foto("03-carteira-ver-como")
        aba("propostas")
        pagina.click('[data-proposta="2"]')
        foto("04-propostas")
        aba("saude")
        foto("05-saude")
        aba("sql")
        pagina.fill(
            "#sqlTexto", "SELECT justica_tr, classe, count(*) n FROM processos GROUP BY 1, 2"
        )
        pagina.click("#sqlRodar")
        foto("06-consulta-sql")
        aba("eventos")
        pagina.click("#evLista tr.linha >> nth=0")
        foto("07-eventos")
        aba("faltas")
        foto("12-o-que-falta")
        todas = "[data-aba]:not([data-area=cliente])"  # cada tela só chama o que a API aceita
        for nome in pagina.eval_on_selector_all(todas, "x => x.map((b) => b.dataset.aba)"):
            aba(nome)
        aba("coletores")
        pagina.click('[data-coletor="datajud"]')
        foto("14-coletores")
        vigiar_pela_tela(pagina, aba, Api(url))
        foto("19-vigiar")
        pagina.click('[data-retomar="djen"]')
        pagina.wait_for_selector("[data-retomar]", state="detached")
        tirar_do_mcp(pagina, aba)
        foto("20-ferramentas")
        ver_o_relatorio(pagina, aba, Api(url))
        foto("18-relatorio")
        entrar("leitor@a")
        pagina.fill("#buscaTexto", _cnj("0800000", "2024.8.20.0001"))
        pagina.click("#busca button")
        pagina.click('[data-vista="resumida"]')
        pagina.wait_for_selector(".resumida")
        foto("17-ficha-resumida")
        opinar_na_resumida(pagina)
        pagina.fill("#buscaTexto", _cnj("0800001", "2024.8.20.0001"))
        pagina.click("#busca button")
        foto("08-cliente-carteira")
        aba("eventos")
        foto("09-cliente-novidades")
        aba("base")
        foto("10-cliente-processos")
        pagina.set_viewport_size({"width": 390, "height": 844})
        entrar("leitor@a")
        foto("13-celular")
        navegador.close()
        if erros:
            raise RuntimeError(f"erros no painel, de JavaScript ou de chamada recusada: {erros}")
    return feitas


def cair_e_voltar(pagina: Any) -> None:
    """O serviço some e volta: a tela avisa, continua sozinha e não pede o código de novo."""
    fora = lambda rota: rota.fulfill(status=502, body="bad gateway")  # noqa: E731
    pagina.route("**/v1/**", fora)
    pagina.evaluate("trocar('saude')")
    pagina.wait_for_selector("#rede:not([hidden])")
    pagina.unroute("**/v1/**", fora)
    pagina.wait_for_selector("#rede", state="hidden")
    pagina.wait_for_function("!document.getElementById('erro').textContent")
    pagina.route("**/v1/**", fora)
    pagina.reload()
    pagina.wait_for_selector("#rede:not([hidden])")
    pagina.unroute("**/v1/**", fora)
    pagina.wait_for_selector("main", state="visible")
    pagina.wait_for_load_state("networkidle")


def main() -> int:
    if len(sys.argv) != 2:
        print("Diga a pasta: python docs/telas/gerar.py PASTA", file=sys.stderr)
        return 2
    pasta = Path(sys.argv[1])
    pasta.mkdir(parents=True, exist_ok=True)
    porta = _porta_livre()
    with tempfile.TemporaryDirectory() as dados:
        env = {
            **os.environ,
            "DATALAKE_DATA_DIR": dados,
            "DATALAKE_DATABASE_URL": f"sqlite+aiosqlite:///{dados}/datalake.db",
            "DATALAKE_TOKENS": ",".join(f"{k}:{v}" for k, v in TOKENS.items()),
            "DATALAKE_PORT": str(porta),
            "DATALAKE_CONSULTA_SQL": "leitor@a",
            "DATALAKE_PACOTES": str(RAIZ / "pacotes" / "juridico"),
        }
        subprocess.run(["datalake", "migrate"], env=env, check=True, capture_output=True)
        servidor = subprocess.Popen(
            ["datalake", "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        url = f"http://127.0.0.1:{porta}"
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(url + "/ready", timeout=2)
                    break
                except (urllib.error.URLError, ConnectionError):
                    time.sleep(0.5)
            semear(Api(url))
            feitas = capturar(url, pasta)
        finally:
            servidor.terminate()
            servidor.wait(10)
    print("\n".join(str(pasta / f"{n}.png") for n in feitas))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
