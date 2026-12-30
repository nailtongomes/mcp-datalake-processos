"""Os filtros da base, iguais em toda rota que lista, conta, exporta ou etiqueta."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import Depends, Query, Request

from ... import analises, faltas
from ...analises import Filtro
from ...entender import Valor
from ...inicial import SITUACOES


def _filtro_query(
    request: Request,
    q: str | None = Query(None, max_length=200, description="CNJ, parte, documento, classe"),
    etiqueta: str | None = Query(None, max_length=800),
    sem_etiqueta: bool = False,
    conflitos: bool = Query(False, description="só entidades com conflito aberto"),
    fonte: str | None = Query(
        None, max_length=200, description="nome ou pedaço: pje, tjrn-pje-1g; a;b as duas; !c sem"
    ),
    novidades_desde: str | None = Query(
        None, max_length=25, description="andamento ou publicação a partir de (AAAA-MM-DD)"
    ),
    alterado_desde: str | None = Query(
        None, max_length=25, description="consolidado mudou a partir de (AAAA-MM-DD)"
    ),
    tem: list[str] = Query([], max_length=10, description="indicadores presentes (todos)"),
    minima: bool = Query(False, description="só ficha mínima: nada capturado além da descoberta"),
    so_numero: bool = Query(False, description="só os que não têm nada além do número"),
    apenas_parciais: bool = Query(
        False, description="só captura incompleta: a fonte avisou que faltam páginas"
    ),
    documento: str | None = Query(None, max_length=20, description="CPF ou CNPJ de uma parte"),
    oab: str | None = Query(None, max_length=20, description="OAB de um advogado: RN12345"),
    polo: Literal["ativo", "passivo", "outros"] | None = Query(
        None, description="com documento ou oab: só nesse polo"
    ),
    tribunal: str | None = Query(None, max_length=80, description="TJRN, TRF5..."),
    uf: str | None = Query(None, max_length=40, description="estado, pelo número: RN"),
    ano: int | None = Query(None, ge=1900, le=2100, description="ano do número"),
    nasceu_em: Literal["1", "2", "3"] | None = Query(
        None, description="instância de origem, pelo número; 3 = tribunal superior"
    ),
    classe: str | None = Query(None, max_length=120, description="trecho da classe"),
    fase: str | None = Query(None, max_length=40, description=" | ".join(analises.FASES)),
    situacao: str | None = Query(None, max_length=40, description=" | ".join(analises.SITUACOES)),
    desfecho: str | None = Query(None, max_length=40, description=" | ".join(analises.DESFECHOS)),
    vencedor: str | None = Query(
        None, max_length=40, description="quem ganhou: " + " | ".join(analises.VENCEDORES)
    ),
    distribuido_desde: str | None = Query(None, max_length=25, description="AAAA-MM-DD"),
    distribuido_ate: str | None = Query(None, max_length=25, description="AAAA-MM-DD"),
    valor_min: Valor | None = Query(None, description="valor da causa a partir de"),
    valor_max: Valor | None = Query(None, description="valor da causa até"),
    parado_ha_dias: int | None = Query(
        None, ge=0, le=36500, description="último andamento ou publicação há N dias ou mais"
    ),
    sem_atualizacao_dias: int | None = Query(
        None, ge=0, le=36500, description="última captura do tribunal há N dias ou mais"
    ),
    falta: str | None = Query(
        None, max_length=40, description=f"processos sem este dado: {', '.join(faltas.FALTAS)}"
    ),
    inicial: str | None = Query(
        None, max_length=20, description=f"petição inicial: {' | '.join(SITUACOES)}"
    ),
) -> Filtro:
    if tem:
        analises.conferir_tem(tem, request.app.state.servicos.biblioteca)
    return Filtro(
        q=q,
        etiqueta=etiqueta,
        sem_etiqueta=sem_etiqueta,
        conflitos=conflitos,
        fonte=fonte,
        novidades_desde=novidades_desde,
        alterado_desde=alterado_desde,
        tem=tem,
        minima=minima,
        so_numero=so_numero,
        apenas_parciais=apenas_parciais,
        documento=documento,
        oab=oab,
        polo=polo,
        tribunal=tribunal,
        uf=uf,
        ano=ano,
        nasceu_em=int(nasceu_em) if nasceu_em else None,
        classe=classe,
        fase=fase,
        situacao=situacao,
        desfecho=desfecho,
        vencedor=vencedor,
        distribuido_desde=distribuido_desde,
        distribuido_ate=distribuido_ate,
        valor_min=valor_min,
        valor_max=valor_max,
        parado_ha_dias=parado_ha_dias,
        sem_atualizacao_dias=sem_atualizacao_dias,
        falta=falta,
        inicial=inicial,
    )


FiltroQuery = Annotated[Filtro, Depends(_filtro_query)]
EM_NOME_DE = (
    "quem é o cliente nesta consulta: CPF, CNPJ (8 dígitos: com as filiais) ou OAB, separados por "
    "ponto e vírgula; ou parte autora / parte ré"
)


def lista_param(valor: str | None) -> list[str] | None:
    itens = [x.strip() for x in (valor or "").split(",") if x.strip()]
    return itens or None


def sem_vazios(filtro: Filtro) -> dict[str, Any]:
    return {k: v for k, v in vars(filtro).items() if v not in (None, False, [], "")}


def e_numero(valor: Any) -> bool:
    return isinstance(valor, int | float) and not isinstance(valor, bool)


def serializar(itens: list[dict[str, Any]], nomes: list[str], formato: str, sep: str) -> bytes:
    if formato == "csv":
        return analises.csv_linhas(itens, nomes, sep).encode()
    return "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in itens).encode()
