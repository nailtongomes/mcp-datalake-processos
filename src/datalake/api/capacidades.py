"""Descoberta das ferramentas MCP pelas dependências de autorização das rotas."""

from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from .. import consulta_sql
from ..config import Settings
from .auth import ESCRITAS_COMPARTILHADAS, LEITURAS_COMPARTILHADAS, Identidade

# Uma ferramenta pode ter variantes com permissões diferentes (lista e detalhe).
ROTAS = {
    "criar_compartilhamento": ("criar_compartilhamento",),
    "listar_compartilhamentos": ("listar_compartilhamentos",),
    "revogar_compartilhamento": ("revogar_compartilhamento",),
    "alterar_compartilhamento": ("alterar_compartilhamento",),
    "solicitar_captura": ("solicitar_captura",),
    "arquivos_processo": ("listar_arquivos",),
    "anexar_arquivo": ("anexar_arquivo",),
    "meu_formato": ("ver_modelo",),
    "definir_formato": ("definir_modelo",),
    "remover_formato": ("remover_modelo",),
    "listar_solicitacoes": ("listar_solicitacoes",),
    "decidir_solicitacao": ("decidir_solicitacao",),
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
        limites["reanalisar_processo"] = {"aplicar": False}
    if papel == "leitor":
        limites["consultar_script"] = {"nome": None}
        limites["consultar_adaptadores"] = {"pid": None}
    if papel in ("leitor", "robo"):
        limites["acompanhar_sinal"] = {"somente_proprios": True}
    if ident.compartilhado:
        permitidas.intersection_update(LEITURAS_COMPARTILHADAS | ESCRITAS_COMPARTILHADAS)
        if ident.solicitar:
            permitidas.add("solicitar_captura")
        limites = {"o_que_mudou": {"somente_processos": True}}
    nomes = sorted(nome for nome, rotas in ROTAS.items() if permitidas.intersection(rotas))
    return {
        "papel": papel,
        "ferramentas": nomes,
        "restricoes": limites,
        "escopo_cliente": ident.escopo is not None,
    }
