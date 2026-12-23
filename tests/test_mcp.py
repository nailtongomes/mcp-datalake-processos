"""O MCP (D-49): as ferramentas são a API com o token de quem chama, mesmo escopo e regras.

Um processo, um registro (ponto 4): o leitor do cliente A acha o processo dele e não vê o do
cliente B nem as etiquetas internas; a IA vê tudo.
"""

from __future__ import annotations

import json
from typing import Any

from .conftest import Cliente, cabecalho, fixture_texto
from .test_esteira import CAPA, CNJ, HTML

ACEITA = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
OUTRO = "0807777-31.2024.8.20.0001"


def _rpc(cliente: Cliente, papel: str | None, metodo: str, params: dict[str, Any]) -> Any:
    cab = {**ACEITA, **(cabecalho(papel) if papel else {})}
    corpo = {"jsonrpc": "2.0", "id": 1, "method": metodo, "params": params}
    return cliente.http.post("/mcp", json=corpo, headers=cab)


def _ferramenta(cliente: Cliente, papel: str, ferramenta: str, /, **args: Any) -> str:
    r = _rpc(cliente, papel, "tools/call", {"name": ferramenta, "arguments": args})
    assert r.status_code == 200, r.text
    resultado = r.json()["result"]
    texto: str = resultado["content"][0]["text"]
    return texto


def _base(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML, etiquetas="cliente_a;interno_x")
    outro = HTML.replace(CNJ, OUTRO)
    cliente.enviar(f"tjrn-pje-1g:{OUTRO}:capa", outro, etiquetas="cliente_b")
    cliente.processar()
    for nome in ("a", "b"):
        r = cliente.http.put(
            "/v1/visoes",
            json={"cliente": nome, "etiqueta": f"cliente_{nome}", "ativa": True},
            headers=cabecalho("curador"),
        )
        assert r.status_code == 200, r.text


def test_sem_token_e_recusado(cliente: Cliente) -> None:
    assert _rpc(cliente, None, "tools/list", {}).status_code == 401
    r = cliente.http.post(
        "/mcp", json={}, headers={**ACEITA, "Authorization": "Bearer errado-0123456789"}
    )
    assert r.status_code == 401


def test_ferramentas_e_instrucoes(cliente: Cliente) -> None:
    r = _rpc(
        cliente,
        "ia",
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "teste", "version": "0"},
        },
    )
    assert r.status_code == 200, r.text
    assert "ficha_processo" in r.json()["result"]["instructions"]
    nomes = {t["name"] for t in _rpc(cliente, "ia", "tools/list", {}).json()["result"]["tools"]}
    # Curador e cliente têm outras; a lista mostra só o que o token pode chamar (D-107).
    so_de_outros = {
        "alterar_compartilhamento",
        "amostras_recentes",
        "consultar_auditoria",
        "consultar_sql",
        "criar_compartilhamento",
        "decidir_adaptador",
        "decidir_proposta",
        "decidir_regra_de_indicador",
        "decidir_versao",
        "descartar_pendencia",
        "listar_compartilhamentos",
        "reprocessar_grupo",
        "resolver_conflito",
        "reverter_parser",
        "revogar_compartilhamento",
        "salvar_referencia",
        "solicitar_captura",
    }
    assert not nomes & so_de_outros
    assert nomes | so_de_outros == {
        "arquivar_script_local",
        "capturas_pendentes",
        "fichas_em_espera",
        "coletores",
        "decidir_regra_de_indicador",
        "decidir_versao",
        "propor_regra_de_indicador",
        "regras_de_indicador",
        "roteiros",
        "salvar_coletor",
        "salvar_roteiro",
        "testar_captura",
        "manter_atualizado",
        "vigiar",
        "obter_processos",
        "o_que_falta",
        "criar_compartilhamento",
        "alterar_compartilhamento",
        "arquivos_processo",
        "anexar_arquivo",
        "meu_formato",
        "definir_formato",
        "remover_formato",
        "listar_compartilhamentos",
        "revogar_compartilhamento",
        "solicitar_captura",
        "listar_solicitacoes",
        "decidir_solicitacao",
        "acompanhar_lote",
        "minhas_capacidades",
        "falhas_similares",
        "ingerir_bruto",
        "descartar_pendencia",
        "resolver_conflito",
        "historico_script",
        "salvar_referencia",
        "listar_referencias",
        "consultar_referencia",
        "resumo_operacional",
        "listar_falhas",
        "monitorar_falhas",
        "abrir_plantao",
        "resumo_plantao",
        "diagnostico_operacional",
        "radar_parsers",
        "pacote_reparo",
        "relatorios_radar",
        "reverter_parser",
        "propor_adaptador",
        "consultar_adaptadores",
        "decidir_adaptador",
        "exportar_ficha",
        "exportar_ab2l",
        "amostras_recentes",
        "listar_sinais",
        "consultar_script",
        "consultar_auditoria",
        "buscar_processos",
        "ficha_processo",
        "documentos_processo",
        "ler_documento",
        "intimacoes_com_prazo",
        "casos_para_ia",
        "classificar_processos",
        "contar_processos",
        "colunas_disponiveis",
        "acompanhar_sinal",
        "registrar_diagnostico",
        "reportar_problema",
        "situacao_do_servico",
        "processos_da_pessoa",
        "buscar_pessoa",
        "perfil_pessoa",
        "andamentos_processo",
        "anotar_processos",
        "conferir_base",
        "enviar_relacao",
        "etiquetar_processos",
        "fichas_processos",
        "listar_conflitos",
        "o_que_fazer_hoje",
        "pedir_capturas",
        "resolver_conflitos_em_lote",
        "receitas",
        "o_que_mudou",
        "esquema_sql",
        "consultar_sql",
        "pendencias",
        "amostra_pendencia",
        "preparar_reparo",
        "inspecionar_captura",
        "reprocessar_grupo",
        "reanalisar_defasadas",
        "reanalisar_processo",
        "testar_script",
        "testar_adaptador",
        "propor_script",
        "propostas_de_script",
        "decidir_proposta",
    }


def test_leitor_ve_so_o_dele(cliente: Cliente) -> None:
    _base(cliente)
    a = _ferramenta(cliente, "leitor_a", "buscar_processos", q="0801234")
    assert CNJ in a and "interno_x" not in a
    assert "Nenhum" in _ferramenta(cliente, "leitor_a", "buscar_processos", q=OUTRO)
    assert "Não encontrado" in _ferramenta(cliente, "leitor_a", "ficha_processo", numero=OUTRO)
    ficha = _ferramenta(cliente, "leitor_a", "ficha_processo", numero=CNJ)
    assert ficha.startswith("#") and "MARIA DE TESTE" in ficha and "interno_x" not in ficha
    # Carteira e documentos do leitor: só os dele (D-53).
    carteira = _ferramenta(cliente, "leitor_a", "contar_processos", por="tribunal")
    assert carteira.startswith("Total: 1 processo(s)"), carteira
    assert "Total: 2" in _ferramenta(cliente, "ia", "contar_processos", por="tribunal")
    docs = _ferramenta(cliente, "leitor_a", "documentos_processo", numero=CNJ)
    assert "Sem permissão" not in docs and "Erro" not in docs, docs
    assert "Não encontrado" in _ferramenta(cliente, "leitor_a", "documentos_processo", numero=OUTRO)
    # Etiqueta é interna: nem como coluna de contagem.
    assert "Erro 422" in _ferramenta(cliente, "leitor_a", "contar_processos", por="etiquetas")

    # A IA vê os dois e as etiquetas.
    tudo = _ferramenta(cliente, "ia", "buscar_processos", q="maria")
    assert CNJ in tudo and OUTRO in tudo and "interno_x" in tudo


def test_carteira_documentos_problema_e_saude(cliente: Cliente) -> None:
    _base(cliente)
    cliente.enviar(
        f"tjrn-pje-1g:{CNJ}:documentos",
        json.loads(fixture_texto("robo_pje_capa_json/caso_documento_completo.json")),
    )
    cliente.processar()
    tabela = _ferramenta(cliente, "ia", "contar_processos", por="tribunal")
    assert tabela.startswith("Total: 2 processo(s)") and "| tribunal |" in tabela
    assert "indicadores" in _ferramenta(cliente, "ia", "colunas_disponiveis")
    docs = _ferramenta(cliente, "ia", "documentos_processo", numero=CNJ)
    assert CNJ in docs
    ok = _ferramenta(
        cliente,
        "leitor_a",
        "reportar_problema",
        categoria="dado_errado",
        texto="a vara está errada na capa",
        numero=CNJ,
    )
    assert ok.startswith("Registrado")
    sinais = cliente.get("/v1/sinais", "ia").json()["sinais"]
    assert sinais[0]["contexto"] == {"via": "mcp"}
    assert "#" in _ferramenta(cliente, "ia", "situacao_do_servico")


def test_curadoria_e_sql_pelo_mcp(cliente: Cliente) -> None:
    """Agente acha pendências, vê amostra e propõe script; só curador decide (D-74).
    SQL só com permissão (D-75): o ``ia`` desta base de teste não está na lista."""
    from .test_esteira import HTML_NOVO, SCRIPT_NOVO

    cliente.enviar(CAPA, HTML_NOVO)
    cliente.processar()
    lista = _ferramenta(cliente, "ia", "pendencias")
    assert "capa" in lista, lista
    grupo = int(lista.split("grupo ")[1].split()[0].strip(":,)"))
    amostra = _ferramenta(cliente, "ia", "amostra_pendencia", grupo_id=grupo, n=1)
    assert 'class="capa"' in amostra
    argumentos = {"nome": "capa_mcp", "codigo": SCRIPT_NOVO, "exemplos": [{"entrada": HTML_NOVO}]}
    r = _rpc(cliente, "ia", "tools/call", {"name": "propor_script", "arguments": argumentos})
    proposta = r.json()["result"]["content"][0]["text"]
    assert "aprov" in proposta.lower(), proposta
    pid = cliente.get("/v1/propostas", "ia").json()["propostas"][0]["id"]
    assert str(pid) in _ferramenta(cliente, "ia", "propostas_de_script")
    negado = _ferramenta(cliente, "ia", "decidir_proposta", proposta_id=pid, aprovar=True)
    assert negado.startswith("Sem permissão"), negado
    ok = _ferramenta(
        cliente, "curador", "decidir_proposta", proposta_id=pid, aprovar=True, motivo="ok"
    )
    assert "aprovada" in ok, ok
    cliente.processar()  # a pendência voltou à fila e o script aprovado resolve

    assert "Sem permissão" in _ferramenta(cliente, "ia", "consultar_sql", sql="SELECT 1")
    assert "processos" in _ferramenta(cliente, "ia", "esquema_sql")
    tabela = _ferramenta(cliente, "curador", "consultar_sql", sql="SELECT cnj FROM processos")
    assert CNJ in tabela, tabela


def test_contrato_operacional(cliente: Cliente) -> None:
    from datalake import __version__

    inicio = _rpc(
        cliente,
        "ia",
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "teste", "version": "1"},
        },
    ).json()["result"]
    assert inicio["serverInfo"]["version"] == __version__ != ""
    for recurso in ("resources", "prompts"):
        assert _rpc(cliente, "ia", recurso + "/list", {}).json()["result"][recurso]
    for t in _rpc(cliente, "ia", "tools/list", {}).json()["result"]["tools"]:
        escrita = t["name"] in {
            "arquivar_script_local",
            "decidir_regra_de_indicador",
            "decidir_versao",
            "propor_regra_de_indicador",
            "salvar_coletor",
            "salvar_roteiro",
            "anotar_processos",
            "enviar_relacao",
            "etiquetar_processos",
            "manter_atualizado",
            "vigiar",
            "decidir_vigia",
            "pedir_capturas",
            "resolver_conflitos_em_lote",
            "criar_compartilhamento",
            "alterar_compartilhamento",
            "anexar_arquivo",
            "definir_formato",
            "remover_formato",
            "revogar_compartilhamento",
            "solicitar_captura",
            "decidir_solicitacao",
            "ingerir_bruto",
            "salvar_referencia",
            "resolver_conflito",
            "descartar_pendencia",
            "propor_script",
            "decidir_proposta",
            "registrar_diagnostico",
            "classificar_processos",
            "abrir_plantao",
            "reportar_problema",
            "propor_adaptador",
            "decidir_adaptador",
            "reverter_parser",
            "reprocessar_grupo",
            "reanalisar_defasadas",
            "reanalisar_processo",
            "fichas_em_espera",
        }
        assert t["annotations"]["readOnlyHint"] == (not escrita)
        assert t["annotations"]["destructiveHint"] == (
            t["name"]
            in {
                "arquivar_script_local",
                "decidir_regra_de_indicador",
                "decidir_versao",
                "decidir_vigia",
                "manter_atualizado",
                "resolver_conflitos_em_lote",
                "criar_compartilhamento",
                "alterar_compartilhamento",
                "remover_formato",
                "revogar_compartilhamento",
                "decidir_solicitacao",
                "resolver_conflito",
                "descartar_pendencia",
                "decidir_proposta",
                "decidir_adaptador",
                "fichas_em_espera",
                "reverter_parser",
                "reprocessar_grupo",
                "reanalisar_defasadas",
                "reanalisar_processo",
            }
        )
    for ferramenta, args in [
        ("contar_processos", {}),
        ("ficha_processo", {"numero": CNJ}),
        ("consultar_script", {"nome": "ausente"}),
        ("consultar_auditoria", {}),
        ("contar_processos", {"por": "a,b,c,d"}),
    ]:
        r = _rpc(cliente, "ia", "tools/call", {"name": ferramenta, "arguments": args}).json()[
            "result"
        ]
        assert r["isError"] and "next_action" in r["content"][0]["text"], (ferramenta, r)
        if not args and ferramenta == "contar_processos":
            assert "tribunal" in r["content"][0]["text"]


def test_swagger_bearer(cliente: Cliente) -> None:
    spec = cliente.http.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    for rota, metodo in [
        ("/v1/grupos", "get"),
        ("/v1/anotacoes:lote", "post"),
        ("/v1/propostas/{proposta_id}/aprovar", "post"),
    ]:
        assert {"HTTPBearer": []} in spec["paths"][rota][metodo]["security"]
    assert cliente.http.get("/v1/grupos").status_code == 401
    assert cliente.get("/v1/grupos", "ia").status_code == 200


def test_anotacoes_em_conflito(cliente: Cliente) -> None:
    _base(cliente)

    def anotar(papel, nome, valor):
        item = {
            "entidade": CNJ,
            "campo": "risco",
            "valor": valor,
            "fonte": papel,
            "autor_nome": nome,
        }
        assert cliente.post("/v1/anotacoes:lote", papel, json={"itens": [item]}).status_code == 200

    anotar("ia", "Agente", "baixo")
    anotar("curador", "Ana", "alto")
    url = f"/v1/entidades/{CNJ}/anotacoes"
    notas = cliente.get(url).json()["anotacoes"]
    assert {n["autor_nome"] for n in notas} == {"Ana", "Agente"}
    assert {n["autor_papel"] for n in notas} == {"ia", "curador"}
    assert all(n["autor"].startswith("token:") and n["divergente"] for n in notas)
    anotar("ia", "Agente", "alto")
    assert not any(n["divergente"] for n in cliente.get(url).json()["anotacoes"])


def test_etiqueta_aguarda_validacao(cliente: Cliente) -> None:
    cliente.enviar("tjrn-pje-1g:lote:capa", HTML, etiquetas="teste")
    cliente.processar()
    cliente.enviar("tjrn-pje-1g:0807777-00.2024.8.20.0001:capa", HTML + " ", etiquetas="teste")
    cliente.processar()
    grupos = cliente.get("/v1/grupos").json()["grupos"]
    assert grupos
    for g in grupos:
        assert g["exemplo"]["erro"] == g["motivo"] + ": " + g["ultimo_erro"]
    assert cliente.get("/v1/etiquetas").json()["etiquetas"] == []
    # Simula uma etiqueta criada antes da migração.
    assert (
        cliente.post(
            "/v1/etiquetas", json={"entidades": ["lote"], "etiquetas": ["teste"]}
        ).status_code
        == 200
    )
    cliente.http.put(
        "/v1/visoes",
        json={"cliente": "a", "etiqueta": "teste", "ativa": True},
        headers=cabecalho("curador"),
    )
    assert cliente.get("/v1/carteira", "leitor_a").json()["processos"] == 0
    assert (
        cliente.post(
            "/v1/pedidos:lote", "ia", json={"etiqueta": "teste", "peca": "capa"}
        ).status_code
        == 422
    )
