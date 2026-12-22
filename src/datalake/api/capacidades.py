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
from .declaracao import FERRAMENTAS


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
        # Só cliente pede; quem cura usa a fila.
        permitidas -= {"solicitar_captura", "solicitar_lote"}
    if ident.escopo is not None and not ident.solicitar:
        permitidas -= {"listar_vigias"}  # quem não pede também não vigia
    nomes = sorted(f.nome for f in FERRAMENTAS.values() if permitidas.intersection(f.rotas))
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
