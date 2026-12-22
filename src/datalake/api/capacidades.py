"""Descoberta das ferramentas MCP pelas dependências de autorização das rotas."""

from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from .. import consulta_sql
from ..config import Settings
from .auth import (
    ESCRITAS_COMPARTILHADAS,
    LEITURAS_COMPARTILHADAS,
    SOLICITAR_COMPARTILHADO,
    Identidade,
)

# Uma ferramenta pode ter variantes com permissões diferentes (lista e detalhe).
ROTAS = {
    "coletores": ("listar_coletores", "ver_coletor"),
    "salvar_coletor": ("salvar_coletor",),
    "decidir_versao": ("usar_coletor", "recusar_coletor", "usar_roteiro", "recusar_roteiro"),
    "roteiros": ("listar_roteiros", "ver_roteiro"),
    "salvar_roteiro": ("salvar_roteiro",),
    "testar_captura": ("testar_captura",),
    "capturas_pendentes": ("o_que_capturar",),
    "regras_de_indicador": ("listar_regras", "ver_regras"),
    "propor_regra_de_indicador": ("testar_regras", "propor_regras"),
    "decidir_regra_de_indicador": ("decidir_regras", "voltar_ao_pacote"),
    "arquivar_script_local": ("scripts_locais", "arquivar_script_local"),
    "criar_compartilhamento": ("criar_compartilhamento",),
    "listar_compartilhamentos": ("listar_compartilhamentos",),
    "revogar_compartilhamento": ("revogar_compartilhamento",),
    "alterar_compartilhamento": ("alterar_compartilhamento",),
    "andamentos_processo": ("andamentos",),
    "anotar_processos": ("anotar",),
    "conferir_base": ("frescor",),
    "enviar_relacao": ("enviar_relacao",),
    "etiquetar_processos": ("etiquetar",),
    "fichas_processos": ("varias_fichas",),
    "listar_conflitos": ("listar_conflitos",),
    "o_que_fazer_hoje": ("fazer_hoje",),
    "obter_processos": ("obter_processos",),
    "o_que_falta": ("o_que_falta",),
    "manter_atualizado": ("manter_atualizado",),
    "vigiar": ("vigiar",),
    "pedir_capturas": ("pedir",),
    "resolver_conflitos_em_lote": ("resolver_conflitos",),
    "solicitar_captura": ("solicitar_captura", "solicitar_lote"),
    "arquivos_processo": ("listar_arquivos",),
    "anexar_arquivo": ("anexar_arquivo",),
    "meu_formato": ("ver_modelo",),
    "definir_formato": ("definir_modelo",),
    "remover_formato": ("remover_modelo",),
    "listar_solicitacoes": ("listar_solicitacoes",),
    "decidir_solicitacao": ("decidir_solicitacao", "decidir_lote"),
    "abrir_plantao": ("iniciar_plantao",),
    "acompanhar_lote": ("acompanhar_lote",),
    "acompanhar_sinal": ("historico_sinal",),
    "amostra_pendencia": ("exportar_pendencias",),
    "amostras_recentes": ("amostras_recentes",),
    "buscar_pessoa": ("buscar_pessoas",),
    "buscar_processos": ("listar_entidades",),
    "colunas_disponiveis": ("colunas",),
    "consultar_adaptadores": ("listar_saidas", "detalhe_saida"),
    "consultar_auditoria": ("ver_auditoria",),
    "consultar_referencia": ("consultar_referencia",),
    "consultar_script": ("biblioteca", "script_atual"),
    "consultar_sql": ("consultar_sql",),
    "contar_processos": ("contagem",),
    "decidir_adaptador": ("decidir_saida",),
    "decidir_proposta": ("aprovar_proposta", "recusar_proposta", "reverter_proposta"),
    "descartar_pendencia": ("descartar", "descartar_grupo"),
    "diagnostico_operacional": ("diagnostico_operacional",),
    "documentos_processo": ("documentos",),
    "esquema_sql": ("consulta_esquema",),
    "exportar_ab2l": ("ficha_ab2l",),
    "exportar_ficha": ("exportar_saida",),
    "falhas_similares": ("falhas_similares",),
    "ficha_processo": ("entidade",),
    "historico_script": ("historico_script",),
    "ingerir_bruto": ("enviar",),
    "inspecionar_captura": ("inspecionar_captura",),
    "listar_falhas": ("falhas",),
    "listar_referencias": ("listar_referencias",),
    "listar_sinais": ("listar_sinais",),
    "minhas_capacidades": ("minhas_capacidades",),
    "monitorar_falhas": ("monitoramento",),
    "o_que_mudou": ("ver_eventos",),
    "pacote_reparo": ("pacote_reparo",),
    "pendencias": ("grupos",),
    "perfil_pessoa": ("perfil_da_pessoa",),
    "preparar_reparo": ("preparar_reparo",),
    "processos_da_pessoa": ("ver_pessoa", "processos_da_pessoa"),
    "propor_adaptador": ("propor_saida",),
    "propor_script": ("propor",),
    "propostas_de_script": ("listar_propostas", "ver_proposta"),
    "radar_parsers": ("ver_radar",),
    "reanalisar_defasadas": ("reanalisar_lote",),
    "reanalisar_processo": ("reanalisar",),
    "receitas": ("ver_receita", "ver_receitas"),
    "registrar_diagnostico": ("andamento_sinal",),
    "relatorios_radar": ("relatorios_radar",),
    "reportar_problema": ("registrar_sinal",),
    "reprocessar_grupo": ("reprocessar",),
    "resolver_conflito": ("resolver",),
    "resumo_operacional": ("resumo_operacional",),
    "resumo_plantao": ("resumo_plantao",),
    "reverter_parser": ("reverter_proposta",),
    "salvar_referencia": ("salvar_referencia",),
    "situacao_do_servico": ("ver_telemetria_md",),
    "testar_adaptador": ("testar_adaptador",),
    "testar_script": ("testar_script",),
}


# ``/mcp?perfil=`` (D-107): o mesmo token, só as ferramentas do trabalho da vez. Vale para o que
# é anunciado; a permissão continua sendo a do token.
_CONSULTA = frozenset(
    {
        "andamentos_processo",
        "fichas_processos",
        "arquivos_processo",
        "buscar_pessoa",
        "buscar_processos",
        "colunas_disponiveis",
        "consultar_sql",
        "contar_processos",
        "documentos_processo",
        "esquema_sql",
        "exportar_ab2l",
        "ficha_processo",
        "listar_solicitacoes",
        "minhas_capacidades",
        "o_que_falta",
        "o_que_mudou",
        "obter_processos",
        "perfil_pessoa",
        "processos_da_pessoa",
        "receitas",
        "reportar_problema",
        "solicitar_captura",
    }
)
PERFIS = {
    "consulta": _CONSULTA,
    "curadoria": _CONSULTA
    | {
        "acompanhar_sinal",
        "alterar_compartilhamento",
        "anexar_arquivo",
        "anotar_processos",
        "conferir_base",
        "consultar_auditoria",
        "criar_compartilhamento",
        "decidir_solicitacao",
        "definir_formato",
        "enviar_relacao",
        "etiquetar_processos",
        "ingerir_bruto",
        "listar_compartilhamentos",
        "listar_conflitos",
        "listar_sinais",
        "manter_atualizado",
        "vigiar",
        "meu_formato",
        "o_que_fazer_hoje",
        "pedir_capturas",
        "registrar_diagnostico",
        "remover_formato",
        "resolver_conflito",
        "resolver_conflitos_em_lote",
        "situacao_do_servico",
        "resumo_operacional",
        "revogar_compartilhamento",
    },
    "parsers": frozenset(
        {
            "abrir_plantao",
            "acompanhar_sinal",
            "amostra_pendencia",
            "arquivar_script_local",
            "buscar_processos",
            "capturas_pendentes",
            "coletores",
            "consultar_referencia",
            "consultar_script",
            "decidir_proposta",
            "decidir_regra_de_indicador",
            "decidir_versao",
            "descartar_pendencia",
            "diagnostico_operacional",
            "exportar_ab2l",
            "falhas_similares",
            "ficha_processo",
            "historico_script",
            "ingerir_bruto",
            "inspecionar_captura",
            "listar_falhas",
            "listar_referencias",
            "listar_sinais",
            "minhas_capacidades",
            "monitorar_falhas",
            "o_que_fazer_hoje",
            "pacote_reparo",
            "pendencias",
            "preparar_reparo",
            "propor_regra_de_indicador",
            "propor_script",
            "propostas_de_script",
            "radar_parsers",
            "reanalisar_defasadas",
            "reanalisar_processo",
            "receitas",
            "registrar_diagnostico",
            "regras_de_indicador",
            "relatorios_radar",
            "reprocessar_grupo",
            "resumo_operacional",
            "resumo_plantao",
            "reverter_parser",
            "roteiros",
            "salvar_coletor",
            "salvar_referencia",
            "salvar_roteiro",
            "testar_captura",
            "testar_script",
        }
    ),
}


def _perfis(dep: Dependant) -> list[frozenset[str]]:
    regras = []
    if perfis := getattr(dep.call, "perfis_autorizados", None):
        regras.append(perfis)
    for sub in dep.dependencies:
        regras.extend(_perfis(sub))
    return regras


def indexar(app: FastAPI) -> dict[str, frozenset[str]]:
    """Calcula as regras fixas uma vez. Sem regra identificada, não anuncia."""
    indice = {}
    for rota in app.routes:
        if isinstance(rota, APIRoute):
            regras = _perfis(rota.dependant)
            if regras:
                indice[rota.name] = frozenset.intersection(*regras)
    return indice


def catalogo(
    ident: Identidade, settings: Settings, indice: dict[str, frozenset[str]]
) -> dict[str, Any]:
    papel = ident.papel
    permitidas = {nome for nome, perfis in indice.items() if papel in perfis}
    if settings.telemetria_publica or papel in ("curador", "supervisor", "ia"):
        permitidas.add("ver_telemetria_md")
    if papel != "amostras":
        permitidas.discard("amostras_recentes")
    if not consulta_sql.permitido(ident.rotulo, papel, settings.consulta_sql):
        permitidas.discard("consultar_sql")
    limites: dict[str, dict[str, Any]] = {}
    if papel == "amostras":
        limites["amostras_recentes"] = {
            "dias_max": settings.amostras_dias,
            "limite_max": settings.amostras_limite,
            "expira_em": ident.expira_em,
        }
    if papel == "supervisor":
        limites["amostra_pendencia"] = {"sanitizar": True}
        limites["inspecionar_captura"] = {"sanitizar": True}
    if papel == "ia":
        limites["reanalisar_defasadas"] = {"aplicar": False}
        limites["reanalisar_processo"] = {"aplicar": False}
        limites["resolver_conflitos_em_lote"] = {"aplicar": False}
        limites["arquivar_script_local"] = {"nome": None}
    if ident.escopo is not None:
        # O cliente pede com solicitar_captura; duas ferramentas para o mesmo fim confundem.
        permitidas -= {"frescor", "pedir"}
    if papel == "leitor":
        limites["consultar_script"] = {"nome": None}
        limites["consultar_adaptadores"] = {"pid": None}
    if papel in ("leitor", "robo"):
        limites["acompanhar_sinal"] = {"somente_proprios": True}
    if ident.compartilhado:
        permitidas.intersection_update(LEITURAS_COMPARTILHADAS | ESCRITAS_COMPARTILHADAS)
        if ident.solicitar:
            permitidas |= SOLICITAR_COMPARTILHADO
        limites = {
            "o_que_mudou": {"somente_processos": True},
            "acompanhar_sinal": {"somente_proprios": True},
        }
    elif ident.escopo is None:
        permitidas -= SOLICITAR_COMPARTILHADO  # só cliente pede; quem cura usa a fila
    nomes = sorted(nome for nome, rotas in ROTAS.items() if permitidas.intersection(rotas))
    return {
        "papel": papel,
        "ferramentas": nomes,
        "restricoes": limites,
        "escopo_cliente": ident.escopo is not None,
        **(
            {
                "validade": {
                    "expira_em": ident.expira_em,
                    "dias_restantes": ident.dias_restantes,
                    "aviso": ident.aviso_validade,
                }
            }
            if ident.compartilhado
            else {}
        ),
    }
