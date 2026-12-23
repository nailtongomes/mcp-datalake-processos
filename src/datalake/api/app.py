"""API HTTP (FastAPI, rotas assíncronas)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import func, insert, select
from starlette.middleware.base import RequestResponseEndpoint

from .. import (
    __version__,
    ab2l,
    adaptadores,
    analises,
    arquivo_frio,
    backup,
    conhecimento,
    consulta_sql,
    consultas,
    contatos,
    curadoria,
    entrega,
    estados,
    eventos,
    faltas,
    leitura,
    modelos,
    pedidos,
    pessoas,
    plantao,
    profundidade,
    propostas,
    radar,
    reanalise,
    receitas,
    referencias,
    releitura,
    remoto,
    reparo,
    sinais,
    sobreposicao,
    telemetria,
)
from ..analises import Colunas, Filtro
from ..biblioteca import BibliotecaInvalida
from ..chaves import (
    CNJ_FORMATADO,
    FONTE_DESCOBERTA,
    chave_pessoa,
    normalizar_entidade,
    numero_errado,
    problema_cnj,
)
from ..config import Settings
from ..db import current_revision, head_revision
from ..ficha import ficha_markdown
from ..ingestao import Entrada, ingerir
from ..isolamento import AvaliacaoInterrompida, Isolado
from ..manutencao import descartar_corpos
from ..pipeline import Conflito, NaoEncontrado, carregar_corpo
from ..schema import adaptadores as tabela_saida
from ..schema import auditoria, brutos, conteudos, entidades, etiquetas, relatorios, scripts, visoes
from ..schema import propostas as tabela_propostas
from ..schema import referencias as tabela_referencias
from ..schema import sinais as tabela_sinais
from ..servicos import Servicos
from ..simples import ficha_simples
from ..sintese import sintese
from . import (
    ajustes,
    capacidades,
    classificador,
    conectar,
    contrato,
    oauth,
    obter,
    oficina,
    vigiar,
)
from . import textos as rotas_de_texto
from .auth import Autenticador, Identidade, bearer, exigir
from .entradas import TEXTO_CURTO, BrutoIn
from .portal import router as portal_router
from .servidor_mcp import RotaMcp, criar_servidor_mcp

log = logging.getLogger(__name__)

_UI = Path(__file__).with_name("ui.html")


def _versao() -> dict[str, str]:
    """Versão do pacote e, na imagem do GHCR, a tag e o commit do build (Dockerfile)."""
    commit = os.environ.get("DATALAKE_IMAGEM_COMMIT", "") or "local"
    return {
        "versao": __version__,
        "imagem": os.environ.get("DATALAKE_IMAGEM_VERSAO", "") or "local",
        "commit": commit[:12],
    }


def _versao_texto() -> str:
    v = _versao()
    return f"v{v['versao']} · {v['imagem']} · {v['commit']}"


_CABECALHOS_SEGURANCA = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class LoteIn(BaseModel):
    itens: list[BrutoIn] = Field(min_length=1)


class ClassificadoIn(BaseModel):
    """Dado já no formato do schema do tipo, classificado por um serviço externo (D-65)."""

    chave: str | None = Field(default=None, max_length=300, description="fonte:entidade:tipo")
    fonte: str | None = Field(default=None, max_length=80, description="quem trouxe o dado")
    entidade: str | None = Field(default=None, max_length=200, description="o CNJ")
    tipo: str | None = Field(default=None, max_length=80, description="capa, movimentacao...")
    dados: dict[str, Any] = Field(description="no formato de GET /v1/tipos/{tipo}/schema")
    origem: str | None = Field(default=None, max_length=2000)
    clientes: list[Annotated[str, Field(pattern=TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    etiquetas: str | list[Annotated[str, Field(max_length=2000)]] = Field(
        default_factory=list, max_length=2000
    )
    capturado_em: datetime | None = None
    autor: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._-]{0,39}$")

    @model_validator(mode="after")
    def _montar_chave(self) -> ClassificadoIn:
        partes = (self.fonte, self.entidade, self.tipo)
        if self.chave is None:
            if not all(partes):
                raise ValueError("envie chave (fonte:entidade:tipo) ou fonte, entidade e tipo")
            self.chave = ":".join(p.strip() for p in partes if p)
        elif any(partes):
            raise ValueError("envie chave ou fonte/entidade/tipo, não os dois")
        return self

    def entrada(self) -> Entrada:
        assert self.chave is not None
        return Entrada(
            chave=self.chave,
            conteudo=self.dados,
            origem=self.origem,
            motor=self.autor,
            formato="json",
            clientes=self.clientes,
            etiquetas=self.etiquetas,
            capturado_em=self.capturado_em,
        )


class ClassificadosIn(BaseModel):
    itens: list[ClassificadoIn] = Field(min_length=1, max_length=500)


class VarreduraIn(BaseModel):
    """Uma consulta por CPF, CNPJ ou OAB num tribunal ou sistema (D-66): quantos processos a
    fonte disse ter. A base calcula quantos são novos para ela e a variação desde a última."""

    tribunal: str | None = Field(default=None, max_length=20, description="TJRN, TRF5...")
    sistema: str | None = Field(default=None, pattern=r"^[a-z0-9._-]{1,60}$")
    total: int | None = Field(default=None, ge=0, description="o total que a fonte informou")
    consultado_em: str | None = Field(default=None, max_length=25)


class DescobertasIn(BaseModel):
    """Resultado de um serviço de descoberta (D-56): cada item vira a ficha mínima do processo.

    Item: ``{"numero": "<CNJ>"}`` e, quando a busca achar, ``classe``, ``data_distribuicao``,
    ``tribunal``, ``segredo_justica``, ``polo_ativo``/``polo_passivo`` (nomes ou objetos com
    ``nome``, ``documento``, ``advogados``) e ``busca``. Uma planilha de 5 mil CNJs para
    conferir arquivamento cabe num lote só: mande só os números e a etiqueta do serviço."""

    itens: list[dict[str, Any]] = Field(default_factory=list, max_length=5000)
    etiquetas: str | list[Annotated[str, Field(max_length=80)]] = Field(
        default_factory=list, description='etiquetas de todos os itens: "servico_x;cliente_y"'
    )
    clientes: list[Annotated[str, Field(pattern=TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    busca: str | None = Field(
        default=None,
        max_length=140,
        description="de onde vieram, para os itens sem busca: oab:RN12345",
    )
    motor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    varredura: VarreduraIn | None = Field(
        default=None, description="registra a varredura (com ``busca``): data, total e novos"
    )

    @model_validator(mode="after")
    def _algo(self) -> DescobertasIn:
        if not self.itens and self.varredura is None:
            raise ValueError("mande itens, ou a varredura (que pode não ter achado nada)")
        if self.varredura is not None and not self.busca:
            raise ValueError("varredura precisa de busca: cpf:..., cnpj:... ou oab:UF123")
        return self


class ClassificacaoIn(BaseModel):
    dados: dict[str, Any]
    autor: str | None = Field(default=None, pattern=TEXTO_CURTO)


class DevolvidoIn(BaseModel):
    bruto_id: int
    dados: dict[str, Any]


class ScriptIn(BaseModel):
    nome: str = Field(pattern=r"^[a-z][a-z0-9_]{0,119}$")
    codigo: str = Field(min_length=20, max_length=500_000)


class DevolucaoIn(BaseModel):
    """Lote processado por fora (D-48): os dados e, se houver, o script que os gerou."""

    itens: list[DevolvidoIn] = Field(default_factory=list, max_length=500)
    autor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    script: ScriptIn | None = None
    amostra: int = Field(default=100, ge=1, le=1000)


class ExemploIn(BaseModel):
    entrada: str = Field(min_length=1, max_length=2_000_000, description="a captura como chega")
    esperado: Any = Field(default=None, description="a saída que o script deve dar (dados)")
    entidade: str | None = Field(default=None, max_length=200)


class PropostaIn(ScriptIn):
    sinal_id: int | None = Field(None, gt=0)
    grupo_id: int | None = None
    autor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    amostra: int = Field(default=100, ge=1, le=1000)
    exemplos: list[ExemploIn] = Field(
        default_factory=list,
        max_length=20,
        description="casos (entrada e saída esperada) rodados no processo isolado (D-73)",
    )


class DecisaoIn(BaseModel):
    reprocessar_pendentes: bool = True
    motivo: str | None = Field(default=None, max_length=500)
    forcar: bool = False  # compatibilidade: não remove bloqueios
    aceitar_perdas: bool = Field(
        default=False,
        description="curador: aprova o script que tira campos ou itens (veja backtest.perde), "
        "quando é só isso que impede; exige motivo",
    )


class ReleituraIn(BaseModel):
    acao: Literal["aceitar", "manter"]
    motivo: str = Field(min_length=3, max_length=500)
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=500, description="vazio: todas as que esperam"
    )


class DescarteIn(BaseModel):
    motivo: str = Field(min_length=3, max_length=300)


class EtiquetagemIn(BaseModel):
    etiquetas: list[Annotated[str, Field(max_length=80)]] = Field(min_length=1, max_length=20)
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(min_length=1, max_length=5000)
    remover: bool = False
    avisar_clientes: bool = Field(
        default=False,
        description="true: se a etiqueta abre os processos a algum cliente, responde 409 com os "
        "nomes em vez de aplicar; repita com false para confirmar",
    )


class FiltroIn(BaseModel):
    """Recorte da base (o mesmo de ``GET /v1/entidades``)."""

    q: str | None = Field(default=None, max_length=200)
    etiqueta: str | None = Field(
        default=None, max_length=800, description="uma ou várias: a;b (todas), !c (sem)"
    )
    sem_etiqueta: bool = False
    conflitos: bool = False
    fonte: str | None = Field(default=None, pattern=TEXTO_CURTO)
    novidades_desde: str | None = Field(default=None, max_length=25)
    alterado_desde: str | None = Field(default=None, max_length=25)
    tem: list[Annotated[str, Field(max_length=60)]] = Field(default_factory=list, max_length=10)
    minima: bool = False
    apenas_parciais: bool = False
    documento: str | None = Field(default=None, max_length=20)
    oab: str | None = Field(default=None, max_length=20)
    polo: Literal["ativo", "passivo", "outros"] | None = None
    tribunal: str | None = Field(default=None, max_length=20)
    classe: str | None = Field(default=None, max_length=120)
    fase: str | None = Field(default=None, max_length=40)
    distribuido_desde: str | None = Field(default=None, max_length=10)
    distribuido_ate: str | None = Field(default=None, max_length=10)
    valor_min: float | None = None
    valor_max: float | None = None
    parado_ha_dias: int | None = Field(default=None, ge=0, le=36500)
    sem_atualizacao_dias: int | None = Field(default=None, ge=0, le=36500)
    falta: str | None = Field(default=None, max_length=40)

    def filtro(self) -> Filtro:
        return Filtro(**self.model_dump())


class EtiquetagemFiltroIn(BaseModel):
    filtro: FiltroIn
    etiquetas: list[Annotated[str, Field(max_length=80)]] = Field(min_length=1, max_length=20)
    remover: bool = False


class ListaIn(BaseModel):
    etiqueta: str = Field(max_length=80, description="nome da relação (ex.: cliente-x-2026-12)")
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=100_000
    )
    texto: str | None = Field(
        default=None,
        max_length=5_000_000,
        description="CNJs colados de planilha, qualquer separador",
    )
    dias: int = Field(default=30, ge=0, le=3650, description="captura mais velha que isso: refazer")


def _filtro_query(
    q: str | None = Query(None, max_length=200, description="CNJ, parte, documento, classe"),
    etiqueta: str | None = Query(None, max_length=800),
    sem_etiqueta: bool = False,
    conflitos: bool = Query(False, description="só entidades com conflito aberto"),
    fonte: str | None = Query(None, max_length=80),
    novidades_desde: str | None = Query(
        None, max_length=25, description="andamento ou publicação a partir de (AAAA-MM-DD)"
    ),
    alterado_desde: str | None = Query(
        None, max_length=25, description="consolidado mudou a partir de (AAAA-MM-DD)"
    ),
    tem: list[str] = Query([], max_length=10, description="indicadores presentes (todos)"),
    minima: bool = Query(False, description="só ficha mínima: nada capturado além da descoberta"),
    apenas_parciais: bool = Query(
        False, description="só captura incompleta: a fonte avisou que faltam páginas"
    ),
    documento: str | None = Query(None, max_length=20, description="CPF ou CNPJ de uma parte"),
    oab: str | None = Query(None, max_length=20, description="OAB de um advogado: RN12345"),
    polo: Literal["ativo", "passivo", "outros"] | None = Query(
        None, description="com documento ou oab: só nesse polo"
    ),
    tribunal: str | None = Query(None, max_length=20, description="TJRN, TRF5..."),
    classe: str | None = Query(None, max_length=120, description="trecho da classe"),
    fase: str | None = Query(None, max_length=40, description=" | ".join(analises.FASES)),
    distribuido_desde: str | None = Query(None, max_length=10, description="AAAA-MM-DD"),
    distribuido_ate: str | None = Query(None, max_length=10, description="AAAA-MM-DD"),
    valor_min: float | None = Query(None, description="valor da causa a partir de"),
    valor_max: float | None = Query(None, description="valor da causa até"),
    parado_ha_dias: int | None = Query(
        None, ge=0, le=36500, description="último andamento ou publicação há N dias ou mais"
    ),
    sem_atualizacao_dias: int | None = Query(
        None, ge=0, le=36500, description="ficha não atualizada há N dias ou mais"
    ),
    falta: str | None = Query(
        None, max_length=40, description=f"processos sem este dado: {', '.join(faltas.FALTAS)}"
    ),
) -> Filtro:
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
        apenas_parciais=apenas_parciais,
        documento=documento,
        oab=oab,
        polo=polo,
        tribunal=tribunal,
        classe=classe,
        fase=fase,
        distribuido_desde=distribuido_desde,
        distribuido_ate=distribuido_ate,
        valor_min=valor_min,
        valor_max=valor_max,
        parado_ha_dias=parado_ha_dias,
        sem_atualizacao_dias=sem_atualizacao_dias,
        falta=falta,
    )


FiltroQuery = Annotated[Filtro, Depends(_filtro_query)]


def _lista_param(valor: str | None) -> list[str] | None:
    itens = [x.strip() for x in (valor or "").split(",") if x.strip()]
    return itens or None


def _sem_vazios(filtro: Filtro) -> dict[str, Any]:
    return {k: v for k, v in vars(filtro).items() if v not in (None, False, [], "")}


def _numero(valor: Any) -> bool:
    return isinstance(valor, int | float) and not isinstance(valor, bool)


def _serializar(itens: list[dict[str, Any]], nomes: list[str], formato: str, sep: str) -> bytes:
    if formato == "csv":
        return analises.csv_linhas(itens, nomes, sep).encode()
    return "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in itens).encode()


class AnotacaoIn(BaseModel):
    autor_nome: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"\S")
    entidade: str = Field(max_length=200)
    campo: str = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$", description="ex.: valor_condenacao")
    valor: Any = Field(description="texto, número, booleano, lista ou objeto (até 10 KB)")
    fonte: str = Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,79}$", description="ex.: ia-local")
    documento: str | None = Field(default=None, max_length=100, description="id do documento")
    categoria: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    evidencia: str | None = Field(default=None, max_length=4000)
    confianca: str | None = Field(default=None, max_length=20)
    gerado_em: str | None = Field(default=None, max_length=25)
    versao_base: float | None = Field(
        default=None,
        description="a `versao` da ficha exportada em /v1/analises/fichas sobre a qual a "
        "análise foi feita: a resposta avisa se a ficha mudou desde então",
    )

    def registro(self) -> dict[str, Any]:
        if self.valor is None or len(json.dumps(self.valor, ensure_ascii=False)) > 10_000:
            raise ValueError(f"{self.entidade}#{self.campo}: valor vazio ou maior que 10 KB")
        dados = self.model_dump(exclude={"versao_base"})
        return {**dados, "entidade": normalizar_entidade(self.entidade)}


class AnotacoesIn(BaseModel):
    itens: list[AnotacaoIn] = Field(min_length=1, max_length=5000)


class ContatoIn(BaseModel):
    pessoa: str = Field(max_length=40, description="CPF, CNPJ ou OAB (RN12345), com ou sem prefixo")
    tipo: Literal["telefone", "email", "endereco", "outro"]
    valor: str = Field(min_length=3, max_length=500)
    fonte: str = Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,79}$", description="ex.: peticao-inicial")
    entidade: str | None = Field(default=None, max_length=200, description="processo de origem")
    evidencia: str | None = Field(default=None, max_length=2000)
    confianca: str | None = Field(default=None, max_length=20)
    coletado_em: str | None = Field(default=None, max_length=25)


class ContatosIn(BaseModel):
    itens: list[ContatoIn] = Field(min_length=1, max_length=5000)


_SISTEMA = r"^[a-z0-9._-]{1,60}$"
_PECA = r"^[a-z][a-z0-9_]{0,39}$"


LEITOR_MAX_PEDIDOS = 500
LEITOR_PRIORIDADE_MAX = 5


class ConsultaSqlIn(BaseModel):
    model_config = {"extra": "forbid"}
    sql: str = Field(min_length=6, max_length=20_000, description="um SELECT sobre as visões")
    limite: int | None = Field(default=None, ge=1, le=100_000)
    formato: Literal["json", "csv"] = "json"


class FrescorIn(BaseModel):
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(min_length=1, max_length=5000)
    dias: float = Field(default=30, ge=0, le=3650, description="mais velha que isso: velha")


class PedidoIn(BaseModel):
    entidade: str = Field(max_length=200, description="número CNJ (com ou sem máscara)")
    peca: str = Field(pattern=_PECA, description="capa, peticao_inicial, copia_integral...")
    alvo: str | None = Field(default=None, max_length=160, description="id do documento")
    sistema: str | None = Field(default=None, pattern=_SISTEMA, description="força o sistema")
    prioridade: int | None = Field(default=None, ge=0, le=9)


class PedidosIn(BaseModel):
    itens: list[PedidoIn] = Field(default_factory=list, max_length=5000)
    etiqueta: str | None = Field(
        default=None, max_length=80, description="pede a peça para todos desta etiqueta"
    )
    peca: str | None = Field(default=None, pattern=_PECA, description="peça, com etiqueta")
    alvo: str | None = Field(default=None, max_length=160)
    sistema: str | None = Field(default=None, pattern=_SISTEMA)
    prioridade: int = Field(default=0, ge=0, le=9)
    lote: str | None = Field(default=None, pattern=pedidos.LOTE.pattern)
    validade_dias: float | None = Field(default=None, gt=0, le=365)
    se_mais_velho_que_dias: float | None = Field(
        default=None, ge=0, le=3650, description="não pede o que a base já tem desde então"
    )
    carteira: str | None = Field(
        default=None,
        max_length=80,
        description="leitor: etiqueta de uma visão sua; os processos pedidos entram nela",
    )
    numeros: list[Annotated[str, Field(max_length=40)]] = Field(
        default_factory=list, max_length=5000, description="CNJs: pede ``pecas`` para todos"
    )
    parciais: bool = Field(
        default=False, description="pede ``pecas`` para as fichas com captura parcial"
    )
    falta: str | None = Field(
        default=None,
        max_length=40,
        description="pede só o que pode trazer este dado, onde falta (GET /v1/faltas); "
        "soma com etiqueta e escolhe a peça sozinho",
    )
    pecas: list[Annotated[str, Field(pattern=_PECA)]] = Field(
        default_factory=list,
        max_length=6,
        description="com numeros, etiqueta ou parciais; dados = capa e movimentos",
    )
    simular: bool = Field(default=False, description="conta o que seria pedido e não grava")


class ReservaIn(BaseModel):
    model_config = {"extra": "forbid"}  # campo com nome errado é erro, não silêncio (pré-prod 3)

    sistema: str = Field(pattern=_SISTEMA, description="sistema em que o worker está logado")
    worker: str = Field(default="robo", pattern=TEXTO_CURTO)
    n: int = Field(default=10, ge=1, le=100)
    pecas: list[Annotated[str, Field(pattern=_PECA)]] = Field(default_factory=list)
    tribunais: list[Annotated[str, Field(pattern=r"^\d\.\d{2}$")]] = Field(
        default_factory=list, description="J.TR que o sistema atende, além do catálogo"
    )
    espera: float = Field(default=0, ge=0, le=60, description="segundos de espera longa")


class RespostaIn(BaseModel):
    resultado: Literal["nao_encontrado", "sem_acesso", "inexistente", "erro"]
    sistema: str | None = Field(default=None, pattern=_SISTEMA)
    motivo: str | None = Field(default=None, max_length=2000)


class CancelamentoIn(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)
    lote: str | None = Field(default=None, pattern=pedidos.LOTE.pattern)


class VisaoIn(BaseModel):
    cliente: str = Field(pattern=TEXTO_CURTO)
    etiqueta: str = Field(max_length=80)
    ativa: bool = True


class ReanaliseIn(BaseModel):
    aplicar: bool = False  # sem aplicar: só simula e devolve a diferença (D-39)


class ReanaliseLoteIn(BaseModel):
    entidades: list[str] = Field(default_factory=list, max_length=200)
    script: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,120}$")
    defasadas: bool = False  # as entidades com chave vinda de versão velha de script
    fonte: str | None = Field(default=None, pattern=TEXTO_CURTO)  # defasadas desta fonte
    depois_de: str | None = Field(default=None, max_length=200)  # o ``proximo`` da anterior
    aplicar: bool = False
    limite: int = Field(default=50, ge=1, le=200)


class ResolucaoIn(BaseModel):
    campo: str = Field(max_length=80)
    valor: Any
    motivo: str | None = Field(default=None, max_length=500)


# Aviso de cliente (D-107): caixa de entrada da equipe, não depósito.
SINAIS_CLIENTE_POR_DIA = 50
SINAL_CONTEXTO_MAX = 4_000


class SinalIn(BaseModel):
    categoria: Literal["dado_errado", "dado_faltando", "desatualizado", "erro", "lento", "sugestao"]
    texto: str = Field(min_length=3, max_length=4000, description="o que está errado ou falta")
    entidade: str | None = Field(default=None, max_length=200)
    chave: str | None = Field(default=None, max_length=300)
    contexto: dict[str, Any] | None = Field(
        default=None, description="livre e pequeno: ferramenta MCP, campo, valor esperado..."
    )


class AndamentoSinalIn(BaseModel):
    responsavel: str | None = Field(None, min_length=1, max_length=80, pattern=r"\S")
    fase: Literal["investigando", "diagnosticado", "correcao_proposta", "validacao", "reaberto"]
    nota: str = Field(min_length=3, max_length=2000, pattern=r"\S")
    grupo_id: int | None = Field(None, gt=0)
    proposta_id: int | None = Field(None, gt=0)


class ResolucaoSinalIn(BaseModel):
    resposta_cliente: str | None = Field(None, min_length=3, max_length=2000)
    resolucao: str = Field(min_length=3, max_length=2000)


async def _auditar(
    servicos: Servicos, quem: Identidade, acao: str, alvo: str | None, detalhes: Any = None
) -> None:
    async with servicos.db.escrita() as conn:
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(), quem=quem.impressao, acao=acao, alvo=alvo, detalhes=detalhes
            )
        )


async def _auditar_sistema(servicos: Servicos, acao: str, detalhes: Any) -> None:
    async with servicos.db.escrita() as conn:
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(), quem="sistema", acao=acao, detalhes=detalhes
            )
        )


async def _laco_manutencao(servicos: Servicos, parar: asyncio.Event) -> None:
    intervalo = servicos.settings.manutencao_intervalo_seconds
    while not parar.is_set():
        try:
            resultado = await descartar_corpos(servicos.db)
            log.info("retenção: %s", resultado)
        except Exception:
            log.exception("falha na manutenção")
        recente = backup.ultimo(servicos.settings)
        if (
            servicos.settings.backup_diario
            and servicos.settings.arquivo_banco is not None
            # Reinício não refaz o backup do dia (cópia de GBs a cada restart).
            and (recente is None or recente["idade_seconds"] > 20 * 3600)
        ):
            try:
                feito = await asyncio.to_thread(backup.fazer, servicos.settings)
                log.info("backup: %s", feito)
                await _auditar_sistema(servicos, "backup", {"arquivo": feito["arquivo"]})
            except Exception:
                log.exception("falha no backup")
        espera = intervalo
        try:
            if fora := await asyncio.to_thread(remoto.rotina, servicos.settings):
                log.info("backup remoto: %s", fora)
                await _auditar_sistema(servicos, "backup_remoto", fora)
        except Exception as exc:
            espera = min(intervalo, 3600)  # rede ou chave: tenta de novo em uma hora
            log.error("falha no backup remoto: %s", exc)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), espera)


def _decodificar(corpo: bytes, charset: str | None) -> str:
    """Bytes de página de tribunal para texto: charset declarado, senão UTF-8, senão cp1252."""
    if charset:
        try:
            return corpo.decode(charset, "replace")
        except LookupError:
            pass
    try:
        return corpo.decode("utf-8")
    except UnicodeDecodeError:
        return corpo.decode("cp1252", "replace")


def _rota(request: Request) -> str:
    rota = request.scope.get("route")
    return getattr(rota, "path", None) or "(sem rota)"


def create_app(
    settings: Settings, servicos: Servicos | None = None, tarefas: bool = True
) -> FastAPI:
    """``tarefas=False`` não sobe worker nem manutenção (testes chamam o pipeline direto)."""
    servicos = servicos or Servicos(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        info = await servicos.iniciar()
        log.info("biblioteca: %s", info)
        pilha = contextlib.AsyncExitStack()
        await pilha.enter_async_context(mcp.session_manager.run())
        parar = asyncio.Event()
        rodando: list[asyncio.Task[None]] = []
        if tarefas and (settings.radar_diario or settings.plantao_diario):
            rodando.append(asyncio.create_task(radar.agendar(servicos.db, parar)))
        if tarefas and settings.worker_enabled:
            rodando.append(asyncio.create_task(servicos.pipeline.rodar(parar)))
            rodando.append(asyncio.create_task(_laco_manutencao(servicos, parar)))
            rodando.append(asyncio.create_task(obter.laco(servicos, parar)))
        try:
            yield
        finally:
            parar.set()
            for t in rodando:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(t, 10)
            await pilha.aclose()
            await servicos.fechar()

    app = FastAPI(
        title="datalake",
        version=__version__,
        description="Entra bruto, sai limpo e confiável; cada falha vira um script melhor.",
        lifespan=lifespan,
    )
    app.include_router(portal_router)
    app.include_router(conectar.router)
    app.state.servicos = servicos
    app.state.settings = settings
    app.state.autenticador = Autenticador(settings, servicos.db)
    medidor = telemetria.Medidor()
    app.state.medidor = medidor
    cache_telemetria: dict[str, Any] = {}
    cache_atualidade: dict[str, Any] = {}

    # MCP (D-49): /mcp, com o token de leitor ou ia; cada ferramenta chama a rota da API.
    mcp = criar_servidor_mcp(app)
    app.router.routes.append(
        RotaMcp(
            mcp.streamable_http_app(
                streamable_http_path="/mcp",
                json_response=True,
                stateless_http=True,
                # Proteção contra DNS rebinding é para servidor local sem senha; aqui toda
                # chamada exige Bearer (o navegador de um site hostil não tem o token).
                transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            ),
            app.state.autenticador,
            lambda ident: frozenset(
                capacidades.catalogo(ident, settings, indice_perfis)["ferramentas"]
            ),
        ),
    )

    @app.middleware("http")
    async def _medir(request: Request, call_next: RequestResponseEndpoint) -> Response:
        inicio = time.perf_counter()
        tamanho = request.headers.get("content-length", "")
        if tamanho.isdigit() and int(tamanho) > settings.max_requisicao_bytes:
            medidor.recusa(
                "(qualquer rota)", "requisição grande demais (413)"
            )  # sem o caminho: pode ter CNJ
            return JSONResponse(
                {"detail": f"requisição maior que {settings.max_requisicao_bytes} bytes"},
                status_code=413,
            )
        midia = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and (
            not midia or midia == "application/json" or midia.endswith("+json")
        ):
            corpo = await request.body()
            if len(corpo) > settings.max_requisicao_bytes:
                return JSONResponse({"detail": "requisição grande demais"}, status_code=413)
            profundo = (
                profundidade.excessiva(corpo)
                if len(corpo) <= 16384
                else await asyncio.to_thread(profundidade.excessiva, corpo)
            )
            if profundo:
                medidor.recusa("(json)", "profundidade excessiva")
                return JSONResponse({"detail": profundidade.MENSAGEM}, status_code=422)
        resposta = await call_next(request)
        # Cabeçalhos de segurança em tudo (D-77). O /ui usa CSP com nonce: o /docs
        # do FastAPI carrega o Swagger de CDN.
        for nome, valor in _CABECALHOS_SEGURANCA.items():
            resposta.headers.setdefault(nome, valor)
        if "authorization" in request.headers:
            resposta.headers.setdefault("Cache-Control", "private, no-store")
        if (dias := getattr(request.state, "token_dias", None)) is not None:
            resposta.headers["X-Datalake-Token-Dias"] = str(dias)  # vencendo (D-112)
        rota = request.scope.get("route")
        caminho = getattr(rota, "path", None) or "(sem rota)"
        medidor.registrar(
            request.method, caminho, resposta.status_code, (time.perf_counter() - inicio) * 1000
        )
        return resposta

    @app.exception_handler(RequestValidationError)
    async def _validacao(request: Request, exc: RequestValidationError) -> Response:
        # Só local e tipo do erro: a mensagem do pydantic repete o valor recebido.
        for erro in exc.errors()[:3]:
            local = ".".join(str(p) for p in erro.get("loc", ()) if p != "body")
            medidor.recusa(_rota(request), f"{erro.get('type')} em {local or 'corpo'}")
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(Conflito)
    async def _conflito(_: Request, exc: Conflito) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(NaoEncontrado)
    async def _nao_encontrado(_: Request, exc: NaoEncontrado) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(pedidos.EstadoInvalido)
    async def _estado(_: Request, exc: pedidos.EstadoInvalido) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(BibliotecaInvalida)
    async def _biblioteca(_: Request, exc: BibliotecaInvalida) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ValueError)
    async def _valor(request: Request, exc: ValueError) -> JSONResponse:
        medidor.recusa(_rota(request), str(exc))
        return JSONResponse({"detail": str(exc)}, status_code=422)

    def leitura_operacional(*papeis: str) -> Any:
        autenticar = exigir(*papeis, "supervisor")

        async def verificar(
            request: Request, ident: Identidade = Depends(autenticar)
        ) -> Identidade:
            if ident.papel == "supervisor":
                if request.method != "GET":
                    raise HTTPException(403, "somente leitura")
                await _auditar(
                    servicos,
                    ident,
                    "leitura_supervisor",
                    _rota(request),
                    {
                        "operador": ident.rotulo,
                        "grupo_id": request.query_params.get("grupo_id")
                        if request.query_params.get("grupo_id", "").isdecimal()
                        else None,
                        "script": request.path_params.get("nome", "")[:120],
                    },
                )
            return ident

        return Depends(verificar)

    operacao = leitura_operacional("ia")
    consulta = leitura_operacional("ia", "leitor")
    robo = Depends(exigir("robo"))
    navegador = Depends(exigir("robo", "ia"))  # o robô consulta onde ir (D-31)
    leitor = Depends(exigir("leitor", "ia"))
    ia = Depends(exigir("ia"))
    curador = Depends(exigir())

    from . import agentes, compartilhar, consumo

    async def _retrato() -> dict[str, Any]:
        agora = time.time()
        if cache_telemetria and agora - cache_telemetria["em"] < settings.telemetria_cache_seconds:
            return dict(cache_telemetria["retrato"])
        async with servicos.db.leitura() as conn:
            # Lê a tabela de brutos inteira e muda devagar: vale por 10 minutos.
            if not cache_atualidade or agora - cache_atualidade["em"] > 600:
                cache_atualidade.update(em=agora, dados=await telemetria.atualidade(conn, agora))
            retrato = await telemetria.coletar(
                conn, settings, servicos.biblioteca, medidor, agora, cache_atualidade["dados"]
            )
        retrato["melhorias"] = telemetria.melhorias(retrato, agora)
        retrato["estado"] = telemetria.estado_geral(retrato["melhorias"])
        cache_telemetria.update(em=agora, retrato=retrato)
        return dict(retrato)

    atender = compartilhar.registrar(app, servicos)
    obter.registrar(app, servicos, atender, _auditar)
    contrato.registrar(app)
    consumo.registrar(app, servicos)
    oficina.registrar(app, servicos, _auditar)
    vigiar.registrar(app, servicos, _auditar)
    oauth.registrar(app, servicos, _auditar)
    agentes.registrar(app, servicos, _retrato)
    classificador.registrar(app, servicos, _auditar)
    rotas_de_texto.registrar(app, servicos)

    # --- Saúde ----------------------------------------------------------------------------

    @app.get("/health", tags=["saúde"])
    async def health() -> dict[str, str]:
        """Vivo, com a versão e o commit da imagem (D-77): diz o que estava no ar."""
        aviso = sobreposicao.resumo(servicos.biblioteca)
        return {"status": "ok", **_versao(), **({"aviso": aviso} if aviso else {})}

    @app.get("/ready", tags=["saúde"])
    async def ready() -> JSONResponse:
        atual = await asyncio.to_thread(current_revision, settings)
        alvo = await asyncio.to_thread(head_revision, settings)
        pronto = atual == alvo and bool(servicos.biblioteca.scripts or servicos.biblioteca.schemas)
        corpo = {"status": "ready" if pronto else "not_ready", "migracao": atual, "alvo": alvo}
        return JSONResponse(corpo, status_code=200 if pronto else 503)

    @app.get("/v1/capacidades", tags=["saúde"])
    async def minhas_capacidades(
        response: Response,
        ident: Identidade = Depends(exigir("robo", "leitor", "ia", "supervisor", "amostras")),
    ) -> dict[str, Any]:
        """Ferramentas MCP do token atual, sujeitas ao escopo e às condições de cada recurso."""
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Authorization"
        return capacidades.catalogo(ident, settings, indice_perfis)

    @app.get("/v1/quem-sou", tags=["saúde"])
    async def quem_sou(
        ident: Identidade = Depends(exigir("robo", "leitor", "ia", "supervisor")),
    ) -> dict[str, Any]:
        if ident.papel == "supervisor":
            return {
                "papel": ident.papel,
                "nome": ident.cliente,
                "cliente": None,
                "token": ident.impressao,
            }
        if ident.compartilhado:
            return {
                "papel": "leitor",
                "cliente": ident.cliente,
                "geral": ident.geral,
                "token": ident.impressao,
                "solicitar": ident.solicitar,
                "pedidos": ident.pedidos,
                "expira_em": ident.expira_em,
                "dias_restantes": ident.dias_restantes,
                "aviso": ident.aviso_validade,
            }
        return {"papel": ident.papel, "cliente": ident.cliente, "token": ident.impressao}

    # --- Receitas (D-62) ------------------------------------------------------------------

    todos = Depends(exigir("robo", "leitor", "ia"))

    @app.get("/v1/receitas", tags=["saúde"], response_model=None)
    async def ver_receitas(
        formato: Literal["md", "json"] = "md", ident: Identidade = todos
    ) -> PlainTextResponse | dict[str, Any]:
        """Como fazer cada tarefa comum (enviar dados, cadastrar lote, descoberta, pessoa,
        advogado, IA, exportar e devolver, links...), com o pedido pronto para copiar."""
        if formato == "json":
            return {"receitas": receitas.indice(ident.compartilhado)}
        guia = receitas.do_cliente() if ident.compartilhado else receitas.texto()
        return PlainTextResponse(guia, media_type="text/markdown")

    @app.get("/v1/receitas/{caso}", tags=["saúde"], response_model=None)
    async def ver_receita(caso: str, ident: Identidade = todos) -> PlainTextResponse:
        """Uma receita só (o ``caso`` vem do índice de ``/v1/receitas?formato=json``)."""
        trecho = receitas.receita(caso, ident.compartilhado)
        if trecho is None:
            raise NaoEncontrado(f"receita {caso!r}: veja /v1/receitas?formato=json")
        return PlainTextResponse(trecho, media_type="text/markdown")

    # --- Telemetria e sinais (D-41, D-42) ---------------------------------------------------

    async def _publico_ou_ia(request: Request, _credencial: object = bearer) -> None:
        if not settings.telemetria_publica:
            await exigir("ia", "supervisor")(request)

    def _cabecalhos_telemetria() -> dict[str, str]:
        if settings.telemetria_publica:
            return {"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=30"}
        return {"Cache-Control": "private, no-store", "Vary": "Authorization"}

    @app.get("/v1/telemetria", tags=["telemetria"], dependencies=[Depends(_publico_ou_ia)])
    async def ver_telemetria(
        falhar: bool = Query(False, description="503 quando o estado for crítico (monitor)"),
    ) -> JSONResponse:
        """Retrato agregado e público do serviço com a lista de melhorias sugeridas.

        Sem conteúdo de processo: contagens, tempos, nomes de fonte/tipo/script e motivos.
        Para alertas, aponte um monitor (Uptime Kuma, n8n) para ``?falhar=true``.
        """
        retrato = await _retrato()
        status = 503 if falhar and retrato["estado"] == "critico" else 200
        return JSONResponse(retrato, status_code=status, headers=_cabecalhos_telemetria())

    @app.get("/v1/telemetria/consumo", tags=["telemetria"])
    async def ver_consumo(_: Identidade = ia) -> dict[str, Any]:
        """Uso por token (impressão, nunca o token), IPs e tokens inválidos (D-55).

        Fora da telemetria pública: identifica clientes e endereços.
        """
        autenticador: Autenticador = app.state.autenticador
        return {
            **medidor.consumo_detalhado(),
            "limite_por_minuto": settings.limite_por_minuto,
            "arquivo_tokens": {
                "configurado": settings.tokens_arquivo is not None,
                "erro": autenticador.erro_arquivo,
            },
        }

    @app.get("/v1/eficiencia", tags=["telemetria"], dependencies=[Depends(_publico_ou_ia)])
    async def ver_eficiencia() -> JSONResponse:
        """O serviço está sendo eficiente? Um semáforo (``situacao``), uma ``frase`` e seis sinais
        com a meta de cada um: resposta da API, autonomia, prontidão, aproveitamento das capturas,
        pedidos atendidos e fichas em dia (D-113)."""
        retrato = await _retrato()
        corpo = {"quando": retrato["servico"]["agora"], **retrato["eficiencia"]}
        return JSONResponse(corpo, headers=_cabecalhos_telemetria())

    @app.get("/v1/telemetria.md", tags=["telemetria"], dependencies=[Depends(_publico_ou_ia)])
    async def ver_telemetria_md(
        resumida: bool = Query(False, description="só a eficiência e o que é urgente"),
    ) -> PlainTextResponse:
        """O mesmo retrato em Markdown curto: o formato para um agente ler de uma vez."""
        retrato = await _retrato()
        texto = agentes.resumo_eficiencia(retrato) if resumida else telemetria.markdown(retrato)
        return PlainTextResponse(
            texto, media_type="text/markdown; charset=utf-8", headers=_cabecalhos_telemetria()
        )

    @app.post("/v1/sinais", status_code=201, tags=["telemetria"])
    async def registrar_sinal(
        corpo: SinalIn, ident: Identidade = Depends(exigir("robo", "leitor", "ia"))
    ) -> dict[str, Any]:
        """Algo errado ou faltando numa ficha, na API ou no MCP: vira item de melhoria."""
        entidade = normalizar_entidade(corpo.entidade) if corpo.entidade else None
        if ident.compartilhado and len(json.dumps(corpo.contexto)) > SINAL_CONTEXTO_MAX:
            raise HTTPException(413, "contexto grande demais: descreva em texto")
        async with servicos.db.escrita() as conn:
            if ident.compartilhado and (
                await sinais.recentes(conn, ident.impressao, time.time() - 86_400)
                >= SINAIS_CLIENTE_POR_DIA
            ):
                raise HTTPException(429, "limite diário de avisos atingido: tente amanhã")
            sinal_id = await sinais.registrar(
                conn,
                corpo.categoria,
                corpo.texto,
                ident.impressao,
                ident.papel,
                entidade=entidade,
                chave=corpo.chave,
                contexto=corpo.contexto,
            )
            await sinais.registrar_evento(
                conn, sinal_id, ident.impressao, sinais.ABERTO, dono=ident.dono_sinais
            )
        cache_telemetria.clear()
        return {"id": sinal_id, "estado": sinais.ABERTO}

    @app.get("/v1/sinais", tags=["telemetria"])
    async def listar_sinais(
        estado: Literal["aberto", "resolvido"] | None = "aberto",
        limite: int = Query(100, ge=1, le=1000),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {"sinais": await sinais.listar(conn, estado, limite)}

    @app.get("/v1/sinais/{sinal_id}")
    async def historico_sinal(
        sinal_id: int, ident: Identidade = leitura_operacional("ia", "leitor", "robo")
    ) -> dict[str, Any]:
        dono = ident.dono_sinais if ident.papel in ("leitor", "robo") else None
        async with servicos.db.leitura() as conn:
            return await sinais.acompanhar(conn, sinal_id, dono)

    @app.post("/v1/sinais/{sinal_id}/andamentos")
    async def andamento_sinal(
        sinal_id: int, corpo: AndamentoSinalIn, ident: Identidade = ia
    ) -> dict[str, str]:
        async with servicos.db.escrita() as conn:
            await sinais.atualizar(conn, sinal_id, ident.impressao, **corpo.model_dump())
        cache_telemetria.clear()
        return {"estado": sinais.ABERTO, "fase": corpo.fase}

    @app.post("/v1/sinais/{sinal_id}/resolver", tags=["telemetria"])
    async def resolver_sinal(
        sinal_id: int, corpo: ResolucaoSinalIn, ident: Identidade = ia
    ) -> dict[str, str]:
        async with servicos.db.escrita() as conn:
            await sinais.resolver(conn, sinal_id, corpo.resolucao)
            await sinais.registrar_evento(
                conn,
                sinal_id,
                ident.impressao,
                sinais.RESOLVIDO,
                corpo.resolucao,
                corpo.resposta_cliente,
            )
        await _auditar(servicos, ident, "resolver_sinal", f"sinal:{sinal_id}")
        cache_telemetria.clear()
        return {"estado": sinais.RESOLVIDO}

    # --- Robôs ----------------------------------------------------------------------------

    @app.get("/v1/amostras")
    async def amostras_recentes(
        dias: int = Query(1, ge=1),
        limite: int = Query(1, ge=1),
        sanitizar: bool = True,
        ident: Identidade = Depends(exigir("amostras")),
    ) -> dict[str, Any]:
        """Acesso temporário de diagnóstico, sem paginação ou pesquisa por pessoa."""
        if ident.papel != "amostras":
            raise HTTPException(403, "use um token dedicado de amostras")
        if dias > settings.amostras_dias or limite > settings.amostras_limite:
            raise HTTPException(422, "janela ou quantidade acima do limite configurado")
        agora = time.time()
        b = brutos.c
        acao = "amostra_recente"
        async with servicos.db.escrita() as conn:
            usados = set(
                (
                    await conn.execute(
                        select(auditoria.c.alvo)
                        .distinct()
                        .where(
                            auditoria.c.acao == acao,
                            auditoria.c.quando >= agora - settings.amostras_dias * 86400,
                        )
                    )
                ).scalars()
            )
            linhas = await conn.execute(
                select(b.id, b.fonte, b.tipo, b.formato, b.recebido_em, b.hash_bruto)
                .where(
                    b.historico == 0,
                    b.recebido_em.between(agora - dias * 86400, agora),
                    b.corpo_descartado_em.is_(None),
                    b.tamanho <= 500000,
                )
                .order_by(b.recebido_em.desc(), b.id.desc())
                .limit(limite)
            )
            itens = []
            for r in linhas:
                alvo = str(r.id)
                if alvo not in usados and len(usados) >= settings.amostras_limite:
                    continue
                itens.append(r)
                usados.add(alvo)
                await conn.execute(
                    insert(auditoria).values(
                        quando=agora,
                        quem=ident.impressao,
                        acao=acao,
                        alvo=alvo,
                        detalhes={"sanitizar": sanitizar},
                    )
                )
        resultado = []
        mascara = radar.Sanitizador()
        async with servicos.db.leitura() as conn:
            for r in itens:
                texto = await carregar_corpo(conn, r.hash_bruto)
                if texto is not None:
                    resultado.append(
                        dict(
                            id=r.id,
                            fonte=r.fonte,
                            tipo=r.tipo,
                            formato=r.formato,
                            recebido_em=r.recebido_em,
                            conteudo=mascara.entrada(texto) if sanitizar else texto,
                        )
                    )
        return dict(amostras=resultado, sanitizar=sanitizar)

    @app.get("/v1/entidades/{entidade:path}/ab2l")
    async def ficha_ab2l(entidade: str, ident: Identidade = leitor) -> dict[str, Any]:
        nome = normalizar_entidade(entidade)
        async with servicos.db.leitura() as conn:
            nota = await consultas.nota_entidade(
                conn, nome, cliente=ident.escopo, bib=servicos.biblioteca
            )
        if not nota.get("consolidado"):
            raise NaoEncontrado("ficha não encontrada")
        return {"dados": ab2l.exportar(nome, nota["consolidado"])}

    @app.post("/v1/brutos", status_code=202, tags=["robôs"])
    async def enviar(item: BrutoIn, ident: Identidade = navegador) -> dict[str, Any]:
        """Envia e esquece. ``status``: novo, repetido, nova_versao (ou invalido)."""
        return await _ingerir_um(item, ident)

    @app.post("/v1/brutos/{fonte}/{entidade}/{tipo}", status_code=202, tags=["robôs"])
    async def enviar_cru(
        fonte: str,
        entidade: str,
        tipo: str,
        request: Request,
        historico: bool = False,
        capturado_em: datetime | None = None,
        origem: str | None = Query(None, max_length=2000),
        motor: str | None = Query(None, pattern=TEXTO_CURTO),
        etiquetas: str | None = Query(None, max_length=2000, description='"a;b;c"'),
        clientes: str | None = Query(None, max_length=2000, description='"a,b"'),
        coletor: str | None = Query(None, max_length=95, description="nome#digital do script"),
        ident: Identidade = navegador,
    ) -> dict[str, Any]:
        """O corpo é a própria captura (HTML, texto, Markdown, JSON), sem envelope (D-46).

        Feito para o nó HTTP do n8n e para ``curl --data-binary @pagina.html``. O formato vem
        do ``Content-Type`` (``charset`` respeitado; sem ele, UTF-8 e depois Windows-1252)."""
        corpo = await request.body()
        tipo_midia, _, parametros = request.headers.get("content-type", "").partition(";")
        tipo_midia = tipo_midia.strip().lower()
        charset = parametros.partition("charset=")[2].strip().strip('"') or None
        texto = _decodificar(corpo, charset)
        conteudo: str | dict[str, Any] | list[Any] = texto
        formato: str | None = None
        if "json" in tipo_midia:
            if profundidade.excessiva(texto.encode("utf-8")):
                raise ValueError(profundidade.MENSAGEM)
            try:
                conteudo = json.loads(texto)
                formato = "json"
            except ValueError:
                formato = "texto"
        elif "html" in tipo_midia:
            formato = "html"
        elif tipo_midia.startswith("text/"):
            formato = "texto"
        try:
            item = BrutoIn(
                fonte=fonte,
                entidade=entidade,
                tipo=tipo,
                conteudo=conteudo,
                historico=historico,
                capturado_em=capturado_em,
                origem=origem,
                motor=motor,
                formato=formato,  # type: ignore[arg-type]
                etiquetas=etiquetas or [],
                clientes=_lista_param(clientes) or [],
                coletor=coletor,
            )
        except ValidationError as exc:
            erros = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ValueError(erros) from exc
        return await _ingerir_um(item, ident)

    async def _ingerir_um(item: BrutoIn, ident: Identidade) -> dict[str, Any]:
        [resultado] = await ingerir(
            servicos.db, [item.entrada()], ident.impressao, servicos.biblioteca
        )
        if resultado["status"] == "invalido":
            raise ValueError(resultado["erro"])
        servicos.pipeline.acordar.set()
        if resultado.get("etiquetas_ignoradas"):
            medidor.recusa("/v1/brutos", "etiqueta inválida ignorada (a captura entrou)")
        return resultado

    @app.post("/v1/brutos:lote", tags=["robôs"])
    async def enviar_lote(lote: LoteIn, ident: Identidade = navegador) -> dict[str, Any]:
        if len(lote.itens) > settings.max_lote_itens:
            raise ValueError(f"no máximo {settings.max_lote_itens} itens por lote")
        resultados = await ingerir(
            servicos.db, [i.entrada() for i in lote.itens], ident.impressao, servicos.biblioteca
        )
        servicos.pipeline.acordar.set()
        contagem: dict[str, int] = {}
        for r in resultados:
            contagem[r["status"]] = contagem.get(r["status"], 0) + 1
            if r["status"] == "invalido":
                medidor.recusa("/v1/brutos:lote", str(r.get("erro", "")))
            elif r.get("etiquetas_ignoradas"):
                medidor.recusa("/v1/brutos:lote", "etiqueta inválida ignorada (a captura entrou)")
        return {"resultados": resultados, "contagem": contagem}

    @app.post("/v1/classificados:lote", tags=["robôs"])
    async def publicar_classificados(
        corpo: ClassificadosIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Serviço de IA externo publica o que já classificou (D-65): até 500 itens
        ``{fonte, entidade, tipo, dados, origem?, clientes?, etiquetas?, capturado_em?, autor?}``
        com ``dados`` no formato do schema do tipo (``GET /v1/tipos/{tipo}/schema``).

        Passa pelo schema, pela higiene e pela validação do CNJ e entra na consolidação na hora,
        como a fonte informada, sem script (fica registrado ``externo:<autor>``). O que não
        passa volta em ``recusados`` e nada é gravado. Para dado cru, use ``/v1/brutos``."""
        padrao = ident.impressao.replace("token:", "token-")
        por_autor: dict[str, list[tuple[Entrada, dict[str, Any]]]] = {}
        for c in corpo.itens:
            por_autor.setdefault(c.autor or padrao, []).append((c.entrada(), c.dados))
        saida: list[dict[str, Any]] = []
        for quem, lote in por_autor.items():
            saida += await servicos.pipeline.publicar_classificados(lote, quem)
        contagem: dict[str, int] = {}
        for r in saida:
            rotulo = r.get("estado") or r["status"]
            contagem[rotulo] = contagem.get(rotulo, 0) + 1
        recusados = [r for r in saida if r["status"] == "recusado"]
        await _auditar(servicos, ident, "classificados", None, {"contagem": contagem})
        return {"contagem": contagem, "itens": saida[:500], "recusados": recusados[:100]}

    @app.post("/v1/descobertas:lote", tags=["robôs"])
    async def descobertas(
        lote: DescobertasIn, ident: Identidade = Depends(exigir("robo", "ia"))
    ) -> dict[str, Any]:
        """Ficha mínima em lote (D-56): fonte ``descoberta``, provisória. Processo que já tem
        captura só ganha a etiqueta e a busca; o que falta capturar sai por
        ``GET /v1/entidades?minima=true&etiqueta=...`` ou por ``POST /v1/pedidos:lote``."""
        entradas: list[Entrada] = []
        recusados: list[dict[str, Any]] = []
        for i, item in enumerate(lote.itens):
            bruto = next(
                (str(item[c]) for c in ("numero", "cnj", "numero_processo") if item.get(c)), ""
            )
            nome = normalizar_entidade(bruto)
            motivo = problema_cnj(nome) or (
                None if CNJ_FORMATADO.match(nome) else "não é um número CNJ"
            )
            if motivo:
                recusados.append({"item": i, "numero": bruto[:40], "motivo": motivo})
                continue
            conteudo = {**item, "numero": nome}
            if lote.busca and not (item.get("busca") or item.get("buscas")):
                conteudo["busca"] = lote.busca
            entradas.append(
                Entrada(
                    chave=f"{FONTE_DESCOBERTA}:{nome}:descoberta",
                    conteudo=conteudo,
                    origem="descoberta",
                    motor=lote.motor,
                    formato="json",
                    clientes=list(lote.clientes),
                    etiquetas=lote.etiquetas,
                )
            )
        if not entradas and lote.varredura is None:
            raise ValueError(f"nenhum item válido: {recusados[0]['motivo']}")
        varredura = None
        if lote.varredura is not None:
            alvo = chave_pessoa(lote.busca or "")
            if alvo is None:
                raise ValueError("busca da varredura: CPF/CNPJ com dígito certo ou OAB com UF")
            async with servicos.db.escrita() as conn:
                varredura = await pessoas.registrar_varredura(
                    conn,
                    alvo,
                    sorted({e.chave.split(":")[1] for e in entradas}),
                    lote.varredura.model_dump(),
                    ident.impressao,
                )
        contagem: dict[str, int] = {}
        if entradas:
            resultados = await ingerir(servicos.db, entradas, ident.impressao, servicos.biblioteca)
            servicos.pipeline.acordar.set()
            for r in resultados:
                contagem[r["status"]] = contagem.get(r["status"], 0) + 1
        if recusados:
            contagem["recusado"] = len(recusados)
            medidor.recusa("/v1/descobertas:lote", "item sem CNJ válido")
        saida: dict[str, Any] = {"contagem": contagem, "recusados": recusados[:100]}
        if varredura is not None:
            saida["varredura"] = varredura
        return saida

    # --- Consumo do limpo -----------------------------------------------------------------

    @app.get("/v1/limpos", tags=["consumo"])
    async def limpos(
        desde: int = 0,
        tipo: str | None = None,
        fonte: str | None = None,
        entidade: str | None = None,
        limite: int = Query(100, ge=1, le=1000),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Fila incremental: guarde ``proximo`` e chame de novo com ``desde=proximo``."""
        async with servicos.db.leitura() as conn:
            return await consultas.listar_limpos(
                conn,
                cliente=ident.escopo,
                desde=desde,
                tipo=tipo,
                fonte=fonte,
                entidade=entidade,
                limite=limite,
            )

    def tipos_de_evento(tipo: str | None, ident: Identidade) -> list[str]:
        tipos = [t.strip() for t in (tipo or "").split(",") if t.strip()]
        if ident.compartilhado:
            privados = {"contato_novo", "varredura"}
            if privados.intersection(tipos):
                raise HTTPException(403, "somente eventos de processo")
            tipos = tipos or [t for t in eventos.TIPOS if t not in privados]
        return tipos

    async def conferir_etiqueta(conn: Any, etiqueta: str | None, ident: Identidade) -> None:
        if etiqueta and ident.escopo is not None:  # D-78: só etiqueta da carteira
            proprias = await conhecimento.etiquetas_do_cliente(conn, ident.escopo)
            if conhecimento.normalizar_etiqueta(etiqueta) not in proprias:
                raise ValueError("leitor filtra só pelas etiquetas da carteira")

    @app.get("/v1/eventos/resumo", tags=["consumo"])
    async def resumo_do_dia(
        horas: int = Query(24, ge=1, le=24 * 31, description="período, a contar de agora"),
        desde_data: str | None = Query(
            None, max_length=25, description="AAAA-MM-DD; no lugar de horas"
        ),
        etiqueta: str | None = Query(None, max_length=80),
        limite: int = Query(20, ge=1, le=200, description="processos por grupo"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """O dia numa chamada (D-156): um processo por linha, com o que mudou nele em frases
        curtas, no grupo da novidade mais importante. A ordem dos grupos é a de leitura: decisões,
        pedidos que terminaram, publicações, conflitos, processos novos, andamentos, dados."""
        async with servicos.db.leitura() as conn:
            await conferir_etiqueta(conn, etiqueta, ident)
            return await eventos.resumir(
                conn,
                cliente=ident.escopo,
                horas=horas,
                desde_data=desde_data,
                etiqueta=conhecimento.normalizar_etiqueta(etiqueta) if etiqueta else None,
                tipos=tipos_de_evento(None, ident) or None,
                limite=limite,
            )

    @app.get("/v1/eventos", tags=["consumo"])
    async def ver_eventos(
        desde: int = Query(0, ge=0, description="cursor: o ``proximo`` da chamada anterior"),
        desde_data: str | None = Query(None, max_length=25, description="AAAA-MM-DD"),
        tipo: str | None = Query(
            None,
            max_length=200,
            description="um ou vários, com vírgula: " + ",".join(eventos.TIPOS),
        ),
        entidade: str | None = Query(None, max_length=200),
        pessoa: str | None = Query(None, max_length=140, description="cpf:, cnpj: ou oab:"),
        etiqueta: str | None = Query(None, max_length=80),
        limite: int = Query(200, ge=1, le=1000),
        recentes: bool = Query(
            False, description="mais novos primeiro (painel); feed: deixe false"
        ),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """O que mudou (D-66): processo novo, ficha que enriqueceu, campo que mudou, marco,
        andamentos e publicações novos, conflito, pessoa que entrou ou saiu, contato novo e
        varredura; para o cliente, também o pedido dele que terminou (``pedido_concluido``, D-108).
        Feed incremental: guarde ``proximo`` e chame de novo com ``desde``."""
        tipos = tipos_de_evento(tipo, ident)
        if desconhecidos := sorted(set(tipos) - set(eventos.TIPOS)):
            raise ValueError(f"tipo desconhecido: {', '.join(desconhecidos)}")
        async with servicos.db.leitura() as conn:
            await conferir_etiqueta(conn, etiqueta, ident)
            return await eventos.listar(
                conn,
                cliente=ident.escopo,
                desde=desde,
                desde_data=desde_data,
                tipos=tipos,
                entidade=normalizar_entidade(entidade) if entidade else None,
                pessoa=_chave(pessoa) if pessoa else None,
                etiqueta=conhecimento.normalizar_etiqueta(etiqueta) if etiqueta else None,
                limite=limite,
                recentes_primeiro=recentes,
            )

    @app.post("/v1/entidades:frescor", tags=["consumo"])
    async def frescor(corpo: FrescorIn, _: Identidade = todos) -> dict[str, Any]:
        """Antes de capturar ou pedir: para até 5 mil CNJs, quais a base não tem
        (``inexistente``), só tem a ficha mínima (``minima``), tem com captura velha
        (``velha``), só tem publicações ou a inicial (``incompleta``) ou tem em dia (``fresca``),
        e os que já têm pedido em aberto (D-70). Só existência e idade, nunca conteúdo. Número
        sem dígito certo vem como ``invalido``."""
        nomes, invalidos = [], []
        for bruto in corpo.entidades:
            nome = normalizar_entidade(bruto)
            if problema_cnj(nome) or not CNJ_FORMATADO.match(nome):
                invalidos.append({"entidade": bruto[:40], "estado": "invalido"})
            else:
                nomes.append(nome)
        async with servicos.db.leitura() as conn:
            itens = await consultas.frescor(
                conn, list(dict.fromkeys(nomes)), corpo.dias, time.time()
            )
        itens += invalidos
        contagem: dict[str, int] = {}
        for i in itens:
            contagem[i["estado"]] = contagem.get(i["estado"], 0) + 1
        return {"contagem": contagem, "itens": itens}

    @app.get("/v1/configuracao", tags=["saúde"])
    async def ver_configuracao(_: Identidade = curador) -> dict[str, Any]:
        """Versão no ar e a configuração arriscada (D-77), o mesmo de
        ``datalake verificar-config``. Nunca mostra token."""
        from ..verificacao import como_dict, verificar_config

        return {**_versao(), "avisos": como_dict(verificar_config(settings))}

    @app.get("/v1/consultas/lentas", tags=["consulta SQL"])
    async def consultas_lentas(
        dias: int = Query(7, ge=1, le=90),
        limite: int = Query(20, ge=1, le=100),
        _: Identidade = curador,
    ) -> dict[str, Any]:
        """As consultas SQL mais lentas (da auditoria): onde vale um índice ou uma coluna nova
        na visão (D-77). Também as recusadas por tempo."""
        desde = time.time() - dias * 86_400
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(
                    select(auditoria.c.quando, auditoria.c.quem, auditoria.c.detalhes)
                    .where(auditoria.c.acao == "consulta_sql", auditoria.c.quando >= desde)
                    .order_by(auditoria.c.id.desc())
                    .limit(5000)
                )
            ).all()
        itens = []
        for quando, quem, d in linhas:
            d = d or {}
            estourou = "passou de" in str(d.get("erro", ""))
            if "ms" not in d and not estourou:
                continue
            ms = d.get("ms") or int(settings.consulta_sql_segundos * 1000)
            itens.append(
                {
                    "quando": quando,
                    "quem": quem,
                    "ms": ms,
                    "linhas": d.get("linhas"),
                    "estourou": estourou,
                    "sql": d.get("sql", ""),
                }
            )
        itens.sort(key=lambda i: i["ms"], reverse=True)
        ms = sorted(i["ms"] for i in itens)
        return {
            "total": len(itens),
            "p95_ms": ms[int(len(ms) * 0.95)] if ms else None,
            "estouradas": sum(i["estourou"] for i in itens),
            "itens": itens[:limite],
        }

    @app.get("/v1/consultas/esquema", tags=["consulta SQL"])
    async def consulta_esquema(ident: Identidade = todos) -> dict[str, Any]:
        """As visões que o SELECT enxerga (colunas e descrição), exemplos e funções aceitas."""
        return {
            **consulta_sql.esquema(),
            "permitido": consulta_sql.permitido(ident.rotulo, ident.papel, settings.consulta_sql),
            "limites": {
                "segundos": settings.consulta_sql_segundos,
                "linhas": settings.consulta_sql_linhas,
            },
        }

    @app.post("/v1/consultas:sql", tags=["consulta SQL"], response_model=None)
    async def consultar_sql(
        corpo: ConsultaSqlIn, ident: Identidade = todos
    ) -> dict[str, Any] | Response:
        """``SELECT`` livre sobre as visões ``processos``, ``partes``, ``etiquetas``,
        ``eventos`` e ``itens`` (D-75), só para tokens listados em ``DATALAKE_CONSULTA_SQL``
        (curador sempre). Leitor: as visões já vêm limitadas à carteira dele. Só leitura, um
        comando, tempo e linhas limitados; tabela interna, PRAGMA e ATTACH são recusados."""
        if not consulta_sql.permitido(ident.rotulo, ident.papel, settings.consulta_sql):
            raise HTTPException(403, "este token não tem permissão de consulta SQL")
        if ident.escopo is None:
            escopo = consulta_sql.Escopo(None, [])
        else:
            async with servicos.db.leitura() as conn:
                carteira = sorted(
                    set(
                        (
                            await conn.execute(conhecimento.entidades_do_cliente(ident.escopo))
                        ).scalars()
                    )
                    | set(
                        (
                            await conn.execute(conhecimento.entidades_da_visao(ident.escopo))
                        ).scalars()
                    )
                )
                rotulos = sorted(await conhecimento.etiquetas_do_cliente(conn, ident.escopo))
            escopo = consulta_sql.Escopo(carteira, rotulos)
        try:
            r = await servicos.consulta_sql.executar(
                corpo.sql,
                escopo,
                corpo.limite,
                None if ident.papel == "curador" else ident.impressao,
            )
        except consulta_sql.CotaEsgotada as exc:
            raise HTTPException(429, str(exc), headers={"Retry-After": "5"}) from exc
        except consulta_sql.ConsultaInvalida as exc:
            await _auditar(
                servicos,
                ident,
                "consulta_sql",
                None,
                {"sql": corpo.sql[:2000], "erro": str(exc)[:300]},
            )
            raise HTTPException(422, str(exc)) from exc
        await _auditar(
            servicos,
            ident,
            "consulta_sql",
            None,
            {"sql": corpo.sql[:2000], "linhas": r["total"], "ms": r["ms"]},
        )
        if corpo.formato == "csv":
            texto = (
                ";".join(r["colunas"])
                + "\r\n"
                + analises.csv_linhas(
                    [dict(zip(r["colunas"], linha, strict=True)) for linha in r["linhas"]],
                    r["colunas"],
                    ";",
                )
            )
            return Response(texto, media_type="text/csv; charset=utf-8")
        resultado: dict[str, Any] = r
        return resultado

    @app.get("/v1/entidades", tags=["consumo"])
    async def listar_entidades(
        filtro: FiltroQuery,
        depois_de: str | None = None,
        limite: int = Query(50, ge=1, le=500),
        ident: Identidade = consulta,
    ) -> dict[str, Any]:
        """Entidades consolidadas, para navegar, filtrar e etiquetar em bloco."""
        async with servicos.db.leitura() as conn:
            if ident.escopo is not None and (filtro.etiqueta or filtro.sem_etiqueta):
                # Leitor filtra só pelas etiquetas das visões dele (D-78): filtrar por outra
                # revelaria rótulo interno nos processos da carteira.
                proprias = await conhecimento.etiquetas_do_cliente(conn, ident.escopo)
                pedidas = {
                    t.lstrip("!").strip().lower()
                    for t in conhecimento.separar_etiquetas(filtro.etiqueta)
                }
                if filtro.sem_etiqueta or not pedidas <= proprias:
                    raise ValueError(
                        "leitor filtra só pelas etiquetas da carteira (GET /v1/carteira)"
                    )
            return await consultas.listar_entidades(
                conn, cliente=ident.escopo, filtro=filtro, depois_de=depois_de, limite=limite
            )

    # --- Pessoas e advogados (D-57) ---------------------------------------------------------

    def _chave(texto: str) -> str:
        chave = chave_pessoa(texto)
        if chave is None:
            raise ValueError(
                "use CPF ou CNPJ com dígito verificador válido, ou OAB com UF (RN12345); "
                "pode vir com prefixo: cpf:, cnpj:, oab:"
            )
        return chave

    @app.get("/v1/pessoas", tags=["pessoas"])
    async def buscar_pessoas(
        nome: str = Query(..., min_length=3, max_length=200, description="nome completo"),
        limite: int = Query(50, ge=1, le=200),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Quem tem este nome: uma linha por chave forte e, à parte, quem só tem nome.

        Nome não junta pessoas (D-57): duas linhas com o mesmo nome podem ser homônimos.
        Advogado com mais de uma OAB é uma linha, com todas em ``oabs`` (D-109)."""
        async with servicos.db.leitura() as conn:
            itens = await pessoas.buscar(conn, nome, ident.escopo, limite)
        return {"itens": itens}

    @app.get("/v1/pessoas/homonimos", tags=["pessoas"])
    async def ver_homonimos(
        depois_de: str | None = Query(None, max_length=300),
        limite: int = Query(100, ge=1, le=500),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Nomes com mais de um documento, ou com e sem documento: a fila do curador."""
        async with servicos.db.leitura() as conn:
            return await pessoas.homonimos(conn, limite, depois_de)

    @app.get("/v1/pessoas/{chave}", tags=["pessoas"])
    async def ver_pessoa(chave: str, ident: Identidade = leitor) -> dict[str, Any]:
        """CPF, CNPJ ou OAB: nomes como aparecem, papéis e quantos processos (leitor: só na
        carteira dele; fora dela, 404 como se não existisse)."""
        async with servicos.db.leitura() as conn:
            achada = await pessoas.pessoa(conn, _chave(chave), ident.escopo)
        if achada is None:
            raise NaoEncontrado("nenhum processo com esta pessoa")
        return achada

    @app.get("/v1/pessoas/{chave}/processos", tags=["pessoas"])
    async def processos_da_pessoa(
        chave: str,
        polo: Literal["ativo", "passivo", "outros"] | None = None,
        papel: Literal["parte", "advogado", "busca"] | None = Query(
            None, description="busca: achado pela descoberta por esta chave"
        ),
        depois_de: str | None = Query(None, max_length=200),
        limite: int = Query(100, ge=1, le=1000),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Processos da pessoa, com o papel em cada um. Migração de carteira: com a OAB do
        advogado anterior, saem os processos onde habilitar — os da capa (``advogado``) e os
        que a descoberta achou antes de a capa chegar (``busca``)."""
        alvo = _chave(chave)
        async with servicos.db.leitura() as conn:
            r = await pessoas.processos_da_pessoa(
                conn, alvo, ident.escopo, polo, papel, depois_de, limite
            )
            # Mesmo contrato de /pessoas/{chave} (D-67): pessoa fora da base (ou da carteira)
            # é 404; lista vazia só quando a pessoa existe e o filtro ou a página não trouxe.
            if not r["itens"] and await pessoas.pessoa(conn, alvo, ident.escopo) is None:
                raise NaoEncontrado("nenhum processo com esta pessoa")
        return r

    @app.get("/v1/pessoas/{chave}/varreduras", tags=["pessoas"])
    async def varreduras_da_pessoa(
        chave: str, limite: int = Query(20, ge=1, le=200), ident: Identidade = leitor
    ) -> dict[str, Any]:
        """Histórico das varreduras por este CPF, CNPJ ou OAB (D-66), da mais nova para a mais
        velha: total informado pela fonte, achados, novos e variação desde a anterior."""
        alvo = _chave(chave)
        async with servicos.db.leitura() as conn:
            if ident.escopo is not None and await pessoas.pessoa(conn, alvo, ident.escopo) is None:
                raise NaoEncontrado("nenhum processo com esta pessoa")
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, ident.escopo)
            return {"chave": alvo, "varreduras": await pessoas.varreduras(conn, chaves, limite)}

    @app.get("/v1/pessoas/{chave}/perfil", tags=["pessoas"])
    async def perfil_da_pessoa(
        chave: str,
        contatos_: bool = Query(
            True, alias="contatos", description="ia: inclui telefone, e-mail e endereço"
        ),
        finalidade: str | None = Query(
            None, max_length=120, description="para a auditoria: acordo, cobrança, litigância"
        ),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Tudo o que a base sabe de uma pessoa ou advogado, em números (D-59): polos,
        tribunais, classes, desfechos, distribuição por ano e nos últimos 12 meses,
        contrapartes e advogados (ou clientes, para OAB), sinais para análise de litigância e,
        os contatos com a origem (D-58). Leitor: só a carteira dele, e contatos de quem está
        nela (D-64)."""
        alvo = _chave(chave)
        async with servicos.db.leitura() as conn:
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, ident.escopo)
            achado = await pessoas.perfil(conn, alvo, ident.escopo, time.time())
            if achado is None:
                lista = await contatos.da_pessoa(conn, chaves) if ident.escopo is None else []
                if not lista:
                    raise NaoEncontrado("nenhum processo nem contato com esta pessoa")
                achado = {"chave": alvo, "processos": 0, "sinais": []}
            elif contatos_:
                lista = await contatos.da_pessoa(conn, chaves)
            else:
                lista = []
            achado["varreduras"] = await pessoas.varreduras(conn, chaves, 5)
        if contatos_:
            achado["contatos"] = lista
            await _auditar(
                servicos,
                ident,
                "ler_contatos",
                alvo,
                {"contatos": len(lista), "finalidade": finalidade},
            )
        return achado

    @app.get("/v1/pessoas/{chave}/contatos", tags=["pessoas"])
    async def contatos_da_pessoa(
        chave: str,
        finalidade: str | None = Query(None, max_length=120),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Telefone, e-mail e endereço da pessoa, cada um com as fontes que o confirmam (D-58).
        Cada leitura fica na auditoria, com a finalidade informada. Leitor: só de quem aparece
        num processo da carteira dele (fora dela, 404, D-64)."""
        alvo = _chave(chave)
        async with servicos.db.leitura() as conn:
            if ident.escopo is not None and await pessoas.pessoa(conn, alvo, ident.escopo) is None:
                raise NaoEncontrado("nenhum processo com esta pessoa")
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, ident.escopo)
            lista = await contatos.da_pessoa(conn, chaves)
        await _auditar(
            servicos,
            ident,
            "ler_contatos",
            alvo,
            {"contatos": len(lista), "finalidade": finalidade},
        )
        return {"chave": alvo, "contatos": lista}

    @app.post("/v1/contatos:lote", tags=["pessoas"])
    async def gravar_contatos(corpo: ContatosIn, ident: Identidade = navegador) -> dict[str, Any]:
        """Até 5 mil contatos ``{pessoa, tipo, valor, fonte, entidade?, evidencia?,
        confianca?, coletado_em?}``. Presos ao CPF, CNPJ ou OAB, nunca a um nome. O mesmo
        contato da mesma fonte atualiza; inválido volta em ``recusados`` (D-58)."""
        async with servicos.db.escrita() as conn:
            r = await contatos.gravar(conn, [c.model_dump() for c in corpo.itens], ident.impressao)
        await _auditar(
            servicos,
            ident,
            "gravar_contatos",
            None,
            {k: r[k] for k in ("recebidos", "novos", "atualizados", "total_recusados")},
        )
        return r

    @app.delete("/v1/contatos/{contato_id}", tags=["pessoas"])
    async def apagar_contato(contato_id: int, ident: Identidade = ia) -> dict[str, Any]:
        """Apaga um contato errado (de verdade, não só esconde)."""
        async with servicos.db.escrita() as conn:
            n = await contatos.apagar(conn, contato_id)
        if not n:
            raise NaoEncontrado("contato não existe")
        await _auditar(servicos, ident, "apagar_contato", str(contato_id))
        return {"apagados": n}

    @app.delete("/v1/pessoas/{chave}/contatos", tags=["pessoas"])
    async def eliminar_contatos(chave: str, ident: Identidade = curador) -> dict[str, Any]:
        """Pedido de eliminação do titular (LGPD, art. 18): apaga todos os contatos dele,
        em qualquer das OABs que a base sabe serem da mesma pessoa."""
        alvo = _chave(chave)
        async with servicos.db.escrita() as conn:
            chaves = await pessoas.chaves_da_pessoa(conn, alvo, None)
            n = await contatos.apagar(conn, None, chaves)
        await _auditar(
            servicos, ident, "eliminar_contatos", alvo, {"apagados": n, "chaves": chaves}
        )
        return {"chave": alvo, "apagados": n}

    @app.get("/v1/entidades/{entidade:path}/documentos", tags=["navegação"])
    async def documentos(
        entidade: str,
        tipo: str | None = Query(None, max_length=100, description="parte do tipo: sentença"),
        q: str | None = Query(None, max_length=200, description="parte do nome ou do tipo"),
        id: str | None = Query(None, max_length=200, description="id em qualquer sistema"),
        desde: str | None = Query(None, max_length=25, description="juntada a partir de"),
        ate: str | None = Query(None, max_length=25, description="juntada até (inclusive)"),
        limite: int = Query(200, ge=1, le=5000),
        ident: Identidade = Depends(exigir("robo", "ia", "leitor")),
    ) -> dict[str, Any]:
        """Índice de documentos enxuto para o robô: ids em cada sistema, links estáveis e onde o
        processo está em cada sistema. Mais recente primeiro."""
        nome = normalizar_entidade(entidade)
        async with servicos.db.leitura() as conn:
            # Leitor: o processo inteiro, se ele o enxerga (D-64).
            if ident.escopo is None or await conhecimento.visivel(conn, nome, ident.escopo):
                c = await consultas.consolidado(conn, nome)
            else:
                c = None
        if c is None:
            raise NaoEncontrado("nada consolidado para esta entidade")
        return consultas.filtrar_documentos(
            nome, c, tipo=tipo, q=q, ident=id, desde=desde, ate=ate, limite=limite
        )

    @app.get("/v1/localizar", tags=["navegação"])
    async def localizar(
        sistema: str = Query(..., max_length=60),
        id_interno: str = Query(..., max_length=200),
        _: Identidade = navegador,
    ) -> dict[str, Any]:
        """Do id interno de um sistema (a tela não mostra o CNJ) para a entidade."""
        async with servicos.db.leitura() as conn:
            nome = await conhecimento.localizar(conn, sistema, id_interno)
            c = await consultas.consolidado(conn, nome) if nome else None
        if nome is None:
            raise NaoEncontrado("nenhum processo com este id neste sistema")
        return {"entidade": nome, "acessos": (c or {}).get("listas", {}).get("acessos", [])}

    @app.get("/v1/entidades/{entidade:path}/anotacoes", tags=["anotações"])
    async def anotacoes_da_entidade(
        entidade: str,
        historico: bool = Query(False, description="inclui as substituídas"),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        nome = normalizar_entidade(entidade)
        async with servicos.db.leitura() as conn:
            itens = await conhecimento.historico_anotacoes(conn, nome, historico)
        return {"entidade": nome, "anotacoes": itens}

    @app.get("/v1/entidades/{entidade:path}", tags=["consumo"], response_model=None)
    async def entidade(
        entidade: str,
        formato: Literal["json", "simples", "md", "sintese", "modelo"] = Query(
            "json",
            description="sintese: meia página em texto, situação, últimos fatos e o que falta, com "
            "a fonte de cada linha (D-137); simples: o valor direto em cada campo, com as fontes à "
            "parte; md: ficha objetiva em Markdown, para pessoas e agentes de IA; modelo: no JSON "
            "Schema que o cliente cadastrou em /v1/modelo (D-105)",
        ),
        cliente: str | None = Query(
            None, pattern=TEXTO_CURTO, description="ia e curador, com formato=modelo"
        ),
        se_mudou: str | None = Header(None, alias="If-None-Match"),
        ident: Identidade = consulta,
    ) -> Response:
        """A "nota" da entidade: visão consolidada, conflitos, a última versão de cada fonte e se
        dá para confiar (``confianca``). Sem ficha publicada, 404 (com ``pendentes``, se houver
        captura esperando script).

        Acompanhar sem baixar de novo: guarde o ``ETag`` e mande em ``If-None-Match``; sem
        mudança, volta 304 sem corpo. ``X-Datalake-Ultima-Captura`` vem nos dois casos."""
        async with servicos.db.leitura() as conn:
            pronto = (
                await consumo.modelo_de(conn, servicos.biblioteca, ident, cliente)
                if formato == "modelo"
                else None
            )
            nota = await consultas.nota_entidade(
                conn,
                normalizar_entidade(entidade),
                cliente=ident.escopo,
                bib=servicos.biblioteca,
            )
            if nota.get("consolidado"):
                nota["confianca"] = await leitura.confianca_da_nota(conn, nota, ident.escopo)
                nota["falta"] = faltas.da_ficha(nota)
            else:
                nome = nota["entidade"]
                pedido = (await entrega.andamento(conn, [nome], ident.escopo)).get(nome)
        if not nota.get("consolidado"):
            # Com captura esperando, a pendência já conta à equipe o que há de errado.
            if numero_errado(nota["entidade"]) and not nota.get("pendentes"):
                raise HTTPException(422, compartilhar.cnj_invalido(nota["entidade"]))
            # 200 só com ficha publicada (D-67): robô e software testam o status. O que espera
            # script (pendente) vai no corpo do 404, para a IA saber que há algo a tratar.
            corpo_404: dict[str, Any] = {"detail": "nada publicado para esta entidade"}
            if nota.get("pendentes"):
                corpo_404["pendentes"] = nota["pendentes"]
            # Mesmo texto exista ou não na base: não revela o que é de outro (D-107). O pedido
            # é o do próprio cliente (D-115).
            if pedido is not None:
                corpo_404 |= pedido
            if pedido is not None and pedido["situacao"] in obter.ESPERANDO:
                corpo_404["proximo_passo"] = "já foi pedido: aguarde, sem pedir de novo"
            elif ident.solicitar and (ident.escopo is not None or ident.papel in ("ia", "curador")):
                corpo_404["proximo_passo"] = "peça a captura em POST /v1/processos"
            return JSONResponse(corpo_404, status_code=404)
        cabecalhos = {}
        if (vista := nota["confianca"]["ultima_captura"]) is not None:
            instante = datetime.fromtimestamp(vista, UTC).isoformat(timespec="seconds")
            cabecalhos["X-Datalake-Ultima-Captura"] = instante
        dados: Any = ficha_simples(nota) if formato == "simples" else nota
        if pronto is not None:
            dados, avisos = modelos.aplicar(pronto, nota["entidade"], nota["consolidado"])
            cabecalhos["X-Datalake-Avisos"] = str(len(avisos))
        cabecalhos["ETag"] = leitura.etag(dados, formato)
        if leitura.etag_confere(se_mudou, cabecalhos["ETag"]):
            return Response(status_code=304, headers=cabecalhos)
        if formato in ("md", "sintese"):
            texto = ficha_markdown(nota) if formato == "md" else sintese(nota)
            return PlainTextResponse(texto, media_type="text/markdown", headers=cabecalhos)
        return JSONResponse(dados, headers=cabecalhos)

    # --- Organização: etiquetas, visões e conflitos (D-20, D-21) ---------------------------

    @app.post("/v1/etiquetas", tags=["organização"])
    async def etiquetar(corpo: EtiquetagemIn, ident: Identidade = ia) -> dict[str, int]:
        """Aplica (ou remove) etiquetas em bloco. Entidade ainda sem dados pode ser etiquetada."""
        alvo = [normalizar_entidade(e) for e in corpo.entidades]
        async with servicos.db.escrita() as conn:
            if corpo.avisar_clientes and not corpo.remover:
                abre = await curadoria.clientes_que_veem(conn, corpo.etiquetas)
                if abre:
                    quem = "; ".join(f"{e}: {', '.join(c)}" for e, c in sorted(abre.items()))
                    raise HTTPException(
                        409, f"estes clientes passariam a ver os processos ({quem}): confirme"
                    )
            n = await conhecimento.etiquetar(
                conn, alvo, corpo.etiquetas, ident.impressao, corpo.remover
            )
        await _auditar(
            servicos,
            ident,
            "desetiquetar" if corpo.remover else "etiquetar",
            ",".join(corpo.etiquetas),
            {"entidades": len(alvo), "alteradas": n},
        )
        return {"alteradas": n}

    @app.post("/v1/etiquetas:filtro", tags=["organização"])
    async def etiquetar_filtro(
        corpo: EtiquetagemFiltroIn, ident: Identidade = ia
    ) -> dict[str, int]:
        """Etiqueta (ou remove) tudo o que o filtro alcança, sem listar uma a uma (D-29)."""
        async with servicos.db.escrita() as conn:
            n = await analises.etiquetar_filtro(
                conn, corpo.filtro.filtro(), corpo.etiquetas, ident.impressao, corpo.remover
            )
        await _auditar(
            servicos,
            ident,
            "desetiquetar_filtro" if corpo.remover else "etiquetar_filtro",
            ",".join(corpo.etiquetas),
            {"filtro": corpo.filtro.model_dump(exclude_defaults=True), "alteradas": n},
        )
        return {"alteradas": n}

    @app.delete("/v1/etiquetas/{etiqueta}", tags=["organização"])
    async def apagar_etiqueta(
        etiqueta: str, forcar: bool = False, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Tira a etiqueta de toda a base (fim da campanha). Se ela abre visão de cliente,
        só com ``forcar=true``."""
        async with servicos.db.escrita() as conn:
            r = await analises.apagar_etiqueta(conn, etiqueta, forcar)
        await _auditar(servicos, ident, "apagar_etiqueta", r["etiqueta"], r)
        return r

    # --- Anotações: o que se descobriu por fora volta para a ficha (D-32) -----------------

    @app.post("/v1/anotacoes:lote", tags=["anotações"])
    async def anotar(corpo: AnotacoesIn, ident: Identidade = ia) -> dict[str, Any]:
        """Até 5 mil anotações por chamada (resultado de IA local, planilha do cliente, leitura
        humana). Ficam separadas dos fatos: não sobrescrevem campo de script; a mesma
        (entidade, campo, fonte, documento) com valor novo aposenta a anterior.

        Com ``versao_base`` (a ``versao`` da ficha exportada), a resposta lista em
        ``desatualizadas`` os processos cuja ficha mudou depois da exportação: a anotação é
        gravada assim mesmo, mas vale refazer a análise deles (D-60)."""
        registros = [a.registro() for a in corpo.itens]
        for reg in registros:
            reg["autor_papel"] = ident.papel
        bases: dict[str, float] = {}
        for a, reg in zip(corpo.itens, registros, strict=True):
            if a.versao_base is not None:
                bases[reg["entidade"]] = min(a.versao_base, bases.get(reg["entidade"], 1e18))
        async with servicos.db.escrita() as conn:
            desatualizadas: list[str] = []
            for pedaco in [list(bases)[i : i + 500] for i in range(0, len(bases), 500)]:
                linhas = await conn.execute(
                    select(
                        entidades.c.entidade, entidades.c.mudou_em, entidades.c.atualizado_em
                    ).where(entidades.c.entidade.in_(pedaco))
                )
                desatualizadas += [
                    x.entidade
                    for x in linhas
                    if (x.mudou_em or x.atualizado_em) > bases[x.entidade] + 1e-3
                ]
            r: dict[str, Any] = dict(
                await conhecimento.anotar(conn, servicos.biblioteca, registros, ident.impressao)
            )
        await _auditar(servicos, ident, "anotar", None, r)
        if bases:
            r["desatualizadas"] = sorted(desatualizadas)[:500]
        return r

    @app.delete("/v1/anotacoes/{anotacao_id}", tags=["anotações"])
    async def retirar(anotacao_id: int, ident: Identidade = ia) -> dict[str, Any]:
        async with servicos.db.escrita() as conn:
            try:
                nome = await conhecimento.retirar_anotacao(conn, servicos.biblioteca, anotacao_id)
            except LookupError as exc:
                raise NaoEncontrado(str(exc)) from exc
        await _auditar(servicos, ident, "retirar_anotacao", str(anotacao_id))
        return {"retirada": anotacao_id, "entidade": nome}

    # --- Pedidos aos robôs (D-35) ---------------------------------------------------------

    @app.get("/v1/pedidos/catalogo", tags=["pedidos"])
    async def catalogo_pedidos(_: Identidade = navegador) -> dict[str, Any]:
        """Peças que se podem pedir e os sistemas de cada tribunal (do pacote)."""
        bib = servicos.biblioteca
        return {
            "pecas": {
                n: {
                    "tipos": list(p.tipos),
                    "item": dict(p.item),
                    "alvo": p.alvo,
                    **({"por_tipo": {t: dict(i) for t, i in p.por_tipo}} if p.por_tipo else {}),
                    **({"exceto_fontes": list(p.exceto_fontes)} if p.exceto_fontes else {}),
                }
                for n, p in sorted(bib.pecas.items())
            },
            "tribunais": {
                t: [{k: v for k, v in vars(r).items() if v not in (None, ())} for r in rotas]
                for t, rotas in sorted(bib.tribunais.items())
            },
            "sistemas": dict(sorted(bib.sistemas.items())),
        }

    async def _carteira_do_leitor(corpo: PedidosIn, ident: Identidade) -> str | None:
        """Leitor pede para a própria carteira (D-71): os processos ganham a etiqueta de uma
        visão dele e, quando capturados, aparecem para ele. Outro software que pedir o mesmo
        processo não gera captura nova: o pedido em aberto não duplica."""
        assert ident.escopo is not None
        if corpo.numeros or corpo.parciais:
            # As parciais são da base toda: pedir por elas poria processo alheio na carteira.
            raise HTTPException(403, "leitor: use itens ou etiqueta")
        if len(corpo.itens) > LEITOR_MAX_PEDIDOS:
            raise ValueError(f"leitor: até {LEITOR_MAX_PEDIDOS} pedidos por chamada")
        async with servicos.db.leitura() as conn:
            minhas = sorted(await conhecimento.etiquetas_do_cliente(conn, ident.escopo))
        if ident.geral and not (corpo.carteira or corpo.etiqueta):
            minhas = [conhecimento.GERAL]  # vê a base inteira: não precisa etiquetar (D-104)
        if not minhas:
            raise ValueError("este leitor não tem visão: peça ao curador uma etiqueta de carteira")
        rotulo = conhecimento.normalizar_etiqueta(corpo.carteira) if corpo.carteira else None
        if rotulo is None:
            if len(minhas) > 1:
                raise ValueError(f"diga a carteira: uma de {', '.join(minhas)}")
            rotulo = minhas[0]
        if rotulo not in minhas or (
            corpo.etiqueta and conhecimento.normalizar_etiqueta(corpo.etiqueta) not in minhas
        ):
            raise ValueError(f"carteira e etiqueta: só as suas ({', '.join(minhas)})")
        corpo.prioridade = min(corpo.prioridade, LEITOR_PRIORIDADE_MAX)
        for i in corpo.itens:
            if i.prioridade is not None:
                i.prioridade = min(i.prioridade, LEITOR_PRIORIDADE_MAX)
        return None if rotulo == conhecimento.GERAL else rotulo

    @app.post("/v1/pedidos:lote", tags=["pedidos"])
    async def pedir(
        corpo: PedidosIn, ident: Identidade = Depends(exigir("ia", "leitor"))
    ) -> dict[str, Any]:
        """Até 5 mil pedidos por chamada, ou a mesma peça para todos de uma etiqueta (a relação
        do cliente, D-29). Pedido igual em aberto não duplica; ``se_mais_velho_que_dias`` não
        pede o que a base já tem desde então (a maior economia na atualização mensal).
        Leitor (D-71): até 500, prioridade até 5, para uma carteira (etiqueta de visão) sua.

        Atalhos (D-111): ``numeros`` ou ``parciais`` com ``pecas``; ``falta`` (D-116); ``simular``
        só conta."""
        carteira = await _carteira_do_leitor(corpo, ident) if ident.escopo is not None else None
        pecas = list(
            dict.fromkeys(
                p
                for nome in (corpo.pecas or ([corpo.peca] if corpo.peca else []))
                for p in compartilhar.ATALHOS.get(nome, (nome,))
            )
        )
        if corpo.parciais and not pecas:
            pecas = list(compartilhar.ATALHOS["dados"])
        if corpo.numeros and not pecas:
            raise ValueError("com numeros, diga as peças")
        por_numero = [PedidoIn(entidade=n, peca=p) for n in corpo.numeros for p in pecas]
        itens = []
        recusados = []
        for i in [*corpo.itens, *por_numero]:
            nome = normalizar_entidade(i.entidade)
            # Pedido de captura é de processo: CNJ com dígito certo (D-52). CPF, CNPJ e OAB
            # terão pedido de descoberta próprio, não se misturam com este.
            motivo = problema_cnj(nome) or (
                None if CNJ_FORMATADO.match(nome) else "não é um número CNJ"
            )
            if motivo:
                recusados.append({"entidade": i.entidade, "motivo": motivo})
                continue
            itens.append(
                pedidos.Novo(
                    nome,
                    i.peca,
                    i.alvo or "",
                    i.sistema,
                    corpo.prioridade if i.prioridade is None else i.prioridade,
                )
            )
        if corpo.falta:
            if pecas or corpo.parciais or itens or recusados or carteira is not None:
                raise ValueError("falta escolhe as peças sozinho: use só com etiqueta")
            async with servicos.db.leitura() as conn:
                achados = await faltas.pedidos_de(
                    conn, corpo.falta, Filtro(etiqueta=corpo.etiqueta)
                )
            itens = [
                pedidos.Novo(e, p, prioridade=corpo.prioridade)
                for e, p in achados
                if not problema_cnj(e)
            ]
        elif corpo.etiqueta or corpo.parciais:
            if not pecas:
                raise ValueError("com etiqueta, diga a peça")
            if corpo.parciais:
                recorte = Filtro(apenas_parciais=True, etiqueta=corpo.etiqueta)
                alvos = recorte.aplicar(select(entidades.c.entidade))
            else:
                rotulo = conhecimento.normalizar_etiqueta(corpo.etiqueta or "")
                alvos = select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == rotulo)
            async with servicos.db.leitura() as conn:
                nomes = (await conn.execute(alvos)).scalars().all()
                itens += [
                    pedidos.Novo(e, peca, corpo.alvo or "", corpo.sistema, corpo.prioridade)
                    for e in nomes
                    if CNJ_FORMATADO.fullmatch(e) and not problema_cnj(e)
                    for peca in pecas
                ]
        if not itens:
            if recusados:
                raise ValueError(f"nenhum pedido válido: {recusados[0]['motivo']}")
            if corpo.parciais or corpo.falta:
                return {"criados": 0, "ja_abertos": 0, "recentes": 0, "ids": [], "recusados": []}
            raise ValueError("nenhum pedido: informe itens ou uma etiqueta com processos")
        dia = 86_400
        async with servicos.db.escrita() as conn:
            if carteira is not None:
                await conhecimento.etiquetar(
                    conn, sorted({i.entidade for i in itens}), [carteira], ident.impressao
                )
            r = await pedidos.criar(
                conn,
                servicos.biblioteca,
                itens,
                ident.impressao,
                corpo.lote,
                corpo.validade_dias * dia if corpo.validade_dias else None,
                None
                if corpo.se_mais_velho_que_dias is None
                else corpo.se_mais_velho_que_dias * dia,
            )
            if corpo.simular:
                # Conta com a regra de verdade (repetidos, recentes, rota) e desfaz.
                await conn.rollback()
        r["recusados"] = recusados[:100]
        if corpo.simular:
            return {**{k: v for k, v in r.items() if k != "ids"}, "simulado": True}
        if r["criados"]:
            servicos.sinal_pedidos.avisar()
        await _auditar(
            servicos, ident, "pedir", corpo.lote, {k: v for k, v in r.items() if k != "ids"}
        )
        return r

    @app.post("/v1/pedidos:reservar", tags=["pedidos"])
    async def reservar_pedidos(corpo: ReservaIn, _: Identidade = robo) -> dict[str, Any]:
        """O worker logado num sistema pega um bloco. Atender = enviar a captura pelo
        ``POST /v1/brutos`` (o pedido fecha sozinho); não deu = ``/responder``. Com ``espera``,
        a chamada aguarda até esse tempo por pedido novo em vez de o robô consultar em laço."""
        prazo = time.monotonic() + min(corpo.espera, settings.pedidos_espera_max_seconds)
        while True:
            evento = servicos.sinal_pedidos.atual()
            async with servicos.db.escrita() as conn:
                itens = await pedidos.reservar(
                    conn,
                    servicos.biblioteca,
                    corpo.sistema,
                    corpo.worker,
                    corpo.n,
                    settings.pedidos_reserva_seconds,
                    settings.pedidos_max_tentativas,
                    corpo.pecas,
                    corpo.tribunais,
                )
            restante = prazo - time.monotonic()
            if itens or restante <= 0:
                return {"pedidos": itens, "reserva_seconds": settings.pedidos_reserva_seconds}
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(evento.wait(), restante)

    @app.post("/v1/pedidos/{pedido_id}/responder", tags=["pedidos"])
    async def responder_pedido(
        pedido_id: int, corpo: RespostaIn, _: Identidade = robo
    ) -> dict[str, Any]:
        """Não deu para atender: ``nao_encontrado`` (passa ao próximo sistema), ``sem_acesso``
        (segredo, sigilo), ``inexistente`` (a peça não existe) ou ``erro`` (tenta de novo)."""
        async with servicos.db.escrita() as conn:
            try:
                r = await pedidos.responder(
                    conn,
                    servicos.biblioteca,
                    pedido_id,
                    corpo.resultado,
                    corpo.sistema,
                    corpo.motivo,
                    settings.pedidos_max_tentativas,
                )
            except LookupError as exc:
                raise NaoEncontrado(str(exc)) from exc
        if r["estado"] == pedidos.ABERTO:
            servicos.sinal_pedidos.avisar()
        return r

    @app.post("/v1/pedidos:cancelar", tags=["pedidos"])
    async def cancelar_pedidos(corpo: CancelamentoIn, ident: Identidade = ia) -> dict[str, int]:
        async with servicos.db.escrita() as conn:
            n = await pedidos.cancelar(conn, corpo.ids, corpo.lote)
        await _auditar(servicos, ident, "cancelar_pedidos", corpo.lote, {"cancelados": n})
        return {"cancelados": n}

    @app.get("/v1/pedidos/resumo", tags=["pedidos"])
    async def resumo_pedidos(
        dias: float = Query(7, gt=0, le=90), _: Identidade = navegador
    ) -> dict[str, Any]:
        """Saúde da fila: por estado, filas por sistema e tempo até atender."""
        async with servicos.db.escrita() as conn:  # varre reservas vencidas antes de contar
            await pedidos.varrer(conn, time.time(), settings.pedidos_max_tentativas)
        async with servicos.db.leitura() as conn:
            return await pedidos.resumo(conn, dias * 86_400)

    @app.get("/v1/pedidos", tags=["pedidos"])
    async def listar_pedidos(
        estado: str | None = Query(None, description="um ou mais, separados por vírgula"),
        sistema: str | None = Query(None, description="'-' para os sem sistema (fila aberta)"),
        entidade: str | None = None,
        peca: str | None = None,
        lote: str | None = None,
        depois_de: int = Query(0, ge=0),
        limite: int = Query(100, ge=1, le=1000),
        _: Identidade = navegador,
    ) -> dict[str, Any]:
        if estado and (ruins := set(estado.split(",")) - set(pedidos.ESTADOS)):
            raise ValueError(f"estado desconhecido: {', '.join(sorted(ruins))}")
        async with servicos.db.leitura() as conn:
            return await pedidos.listar(
                conn,
                estado,
                sistema,
                normalizar_entidade(entidade) if entidade else None,
                peca,
                lote,
                depois_de,
                limite,
            )

    @app.get("/v1/analises/itens", tags=["análises"], response_model=None)
    async def exportar_itens(
        filtro: FiltroQuery,
        lista: str = Query(..., description=", ".join(analises.LISTAS_ITENS)),
        depois_de: str | None = Query(None, description="retomar após esta entidade"),
        limite_entidades: int | None = Query(None, ge=1, le=1_000_000),
        gzip: bool = Query(True, description="jsonl.gz (padrão) ou jsonl"),
        ident: Identidade = leitor,
    ) -> StreamingResponse:
        """Formato longo: uma linha JSON por item (andamento, documento, publicação, anotação,
        valor financeiro...), com a entidade. Para baixar, analisar fora (DuckDB, Polars, IA
        local) e devolver o que se descobriu em ``/v1/anotacoes:lote``. Em streaming, em lotes
        de 100 entidades; retome com ``depois_de`` = última entidade recebida."""
        filtro.validar()
        if lista not in analises.LISTAS_ITENS:
            raise ValueError(f"lista: use {', '.join(analises.LISTAS_ITENS)}")
        fluxo = analises.itens(
            servicos.db, filtro, lista, depois_de, limite_entidades, ident.escopo
        )
        await _auditar(servicos, ident, "itens", lista, {"filtro": _sem_vazios(filtro)})

        async def corpo() -> AsyncIterator[bytes]:
            z = analises.Gzip() if gzip else None
            bloco: list[str] = []
            async for item in fluxo:
                bloco.append(json.dumps(item, ensure_ascii=False))
                if len(bloco) >= 2000:
                    dados = ("\n".join(bloco) + "\n").encode()
                    yield z.parte(dados) if z else dados
                    bloco = []
            dados = ("\n".join(bloco) + "\n").encode() if bloco else b""
            yield (z.parte(dados) + z.fim()) if z else dados

        nome = f"{lista}-{filtro.etiqueta or 'base'}-{time.strftime('%Y%m%d')}.jsonl"
        return StreamingResponse(
            corpo(),
            media_type="application/gzip" if gzip else "application/x-ndjson",
            headers={
                "Content-Disposition": f'attachment; filename="{nome}{".gz" if gzip else ""}"'
            },
        )

    @app.get("/v1/analises/fichas", tags=["análises"], response_model=None)
    async def exportar_fichas(
        filtro: FiltroQuery,
        formato: Literal["jsonl", "md", "modelo"] = Query(
            "jsonl",
            description="jsonl: consolidado inteiro por linha; md: fichas para IA; modelo: uma "
            "linha por processo no JSON Schema do cliente (D-105)",
        ),
        depois_de: str | None = Query(None, description="retomar após esta entidade"),
        limite_entidades: int | None = Query(
            None, ge=1, le=1_000_000, description="md: padrão 50, até 500"
        ),
        gzip: bool = Query(False, description="comprimir (vale a pena acima de mil processos)"),
        ident: Identidade = leitor,
    ) -> StreamingResponse:
        """O processo inteiro, um por vez, do que o filtro alcança (D-60).

        - ``jsonl``: uma linha por processo com ``versao``, fontes, etiquetas e o consolidado
          (campos, listas, conflitos, marcos, indicadores, anotações). Para trabalhar fora; o
          que se descobrir volta em ``/v1/anotacoes:lote`` com ``versao_base``.
        - ``md``: as fichas objetivas em sequência, prontas para colar num modelo (cada uma
          até 30 mil caracteres, D-54). Use filtro estreito: 50 fichas já são muitos tokens."""
        filtro.validar()
        pronto = None
        if formato == "modelo":
            async with servicos.db.leitura() as conn:
                pronto = await consumo.modelo_de(conn, servicos.biblioteca, ident, None)
        if formato == "md":
            if limite_entidades is not None and limite_entidades > 500:
                raise ValueError("md: até 500 fichas por chamada (retome com depois_de)")
            limite_entidades = limite_entidades or 50
        fluxo = analises.fichas(servicos.db, filtro, depois_de, limite_entidades, ident.escopo)
        await _auditar(servicos, ident, "fichas", formato, {"filtro": _sem_vazios(filtro)})

        def linha(item: dict[str, Any]) -> str:
            if pronto is not None:
                dados, _ = modelos.aplicar(pronto, item["entidade"], item["consolidado"] or {})
                return json.dumps(dados, ensure_ascii=False) + "\n"
            if formato == "jsonl":
                return json.dumps(item, ensure_ascii=False) + "\n"
            nota = {k: item[k] for k in ("entidade", "fontes", "etiquetas", "consolidado")}
            return ficha_markdown(nota) + f"\n<!-- versao {item['versao']} -->\n\n---\n\n"

        async def corpo() -> AsyncIterator[bytes]:
            z = analises.Gzip() if gzip else None
            ultimo = None
            async for item in fluxo:
                ultimo = item["entidade"]
                dados = linha(item).encode()
                yield z.parte(dados) if z else dados
            if formato == "md":
                fim = f"<!-- fim; para continuar: depois_de={ultimo or ''} -->\n".encode()
                yield z.parte(fim) if z else fim
            if z:
                yield z.fim()

        extensao = "md" if formato == "md" else "jsonl"
        nome = f"fichas-{filtro.etiqueta or 'base'}-{time.strftime('%Y%m%d')}.{extensao}"
        tipo_midia = "text/markdown" if formato == "md" else "application/x-ndjson"
        return StreamingResponse(
            corpo(),
            media_type="application/gzip" if gzip else tipo_midia,
            headers={
                "Content-Disposition": f'attachment; filename="{nome}{".gz" if gzip else ""}"'
            },
        )

    # --- Listas de casos e análises em massa (D-29, D-30) --------------------------------

    @app.post("/v1/listas", tags=["análises"])
    async def lista(corpo: ListaIn, ident: Identidade = ia) -> dict[str, Any]:
        """Recebe uma relação de casos (20, 30 mil CNJs), etiqueta todos e diz o que já está
        na base, o que está velho e o que nunca chegou. Os sem dados também ficam etiquetados:
        quando o robô trouxer, já caem na relação."""
        nomes, invalidos = analises.ler_lista(corpo.entidades, corpo.texto)
        if not nomes:
            raise ValueError("nenhum CNJ ou entidade válida na relação")
        rotulo = conhecimento.normalizar_etiqueta(corpo.etiqueta)
        async with servicos.db.escrita() as conn:
            novas = 0
            for parte in analises._pedacos(nomes, 5000):
                novas += await conhecimento.etiquetar(conn, parte, [rotulo], ident.impressao)
            estado = await analises.situacao(conn, nomes, corpo.dias)
        contagem = {s: 0 for s in ("atual", "desatualizado", "sem_dados")}
        amostras: dict[str, list[str]] = {s: [] for s in contagem}
        for nome, s in estado.items():
            contagem[s] += 1
            if len(amostras[s]) < 10:
                amostras[s].append(nome)
        resposta = {
            "etiqueta": rotulo,
            "recebidos": len(nomes) + len(invalidos),
            "unicos": len(nomes),
            "invalidos": len(invalidos),
            "invalidos_amostra": invalidos[:10],
            "etiquetas_novas": novas,
            "dias": corpo.dias,
            **contagem,
            "a_consultar": contagem["desatualizado"] + contagem["sem_dados"],
            "amostras": amostras,
        }
        await _auditar(
            servicos,
            ident,
            "lista",
            rotulo,
            {k: resposta[k] for k in ("unicos", "invalidos", "a_consultar")},
        )
        return resposta

    @app.get("/v1/listas/{etiqueta}/consultar", tags=["análises"], response_model=None)
    async def a_consultar(
        etiqueta: str,
        dias: int = Query(30, ge=0, le=3650),
        formato: Literal["txt", "json"] = "txt",
        _: Identidade = ia,
    ) -> PlainTextResponse | dict[str, Any]:
        """O que o robô precisa buscar: entidades da etiqueta sem dados ou com captura mais
        velha que ``dias``. Em txt, um CNJ por linha (para o n8n iterar)."""
        async with servicos.db.leitura() as conn:
            nomes = await analises.entidades_da_etiqueta(conn, etiqueta)
            estado = await analises.situacao(conn, nomes, dias)
        faltam = [n for n in nomes if estado[n] != "atual"]
        if formato == "json":
            return {
                "etiqueta": etiqueta,
                "total": len(nomes),
                "a_consultar": len(faltam),
                "entidades": [{"entidade": n, "situacao": estado[n]} for n in faltam],
            }
        return PlainTextResponse("".join(f"{n}\n" for n in faltam))

    @app.get("/v1/analises/colunas", tags=["análises"])
    async def colunas(_: Identidade = leitor) -> dict[str, Any]:
        """O vocabulário da tabela: colunas fixas, indicadores do pacote e sufixos."""
        c = Colunas(servicos.biblioteca, None, "x")
        return {
            "padrao": c.nomes,
            "fixas": [*analises._FIXAS, "parte_polo", "qtd_<lista>"],
            "campos": sorted(c.campos),
            "quantidades": sorted(f"qtd_{x}" for x in c.listas),
            "indicadores": c.indicadores,
            "fases": list(analises.FASES),
            "indicadores_sim_nao": sorted(c.booleanos),
            "indicadores_com_parte": sorted(c.com_alvo),
            "sufixos": list(analises._SUFIXOS),
            "anotacoes": "anot_<campo>: o valor anotado por fora mais recente (D-32)",
            "financeiro": "fin_<item>: valor_causa, valor_condenacao... ou campo anotado (D-33)",
        }

    @app.get("/v1/analises/tabela", tags=["análises"], response_model=None)
    async def tabela(
        filtro: FiltroQuery,
        campos: str | None = Query(
            None, max_length=2000, description="colunas separadas por vírgula (vazio: padrão)"
        ),
        parte: str | None = Query(
            None, max_length=200, description="regex do nome do cliente: banco x|empresa y"
        ),
        evidencias: bool = Query(False, description="inclui o trecho de cada indicador"),
        formato: Literal["csv", "jsonl", "json"] = "csv",
        separador: Literal[";", ",", "tab"] = ";",
        limite: int | None = Query(None, ge=1, le=1_000_000),
        ident: Identidade = leitor,
    ) -> StreamingResponse | dict[str, Any]:
        """Uma linha por entidade, para planilha ou n8n. CSV com ``;`` e vírgula decimal abre
        direto no Excel em português. Em streaming: 30 mil linhas sem segurar memória."""
        filtro.validar()
        cols = Colunas(servicos.biblioteca, _lista_param(campos), parte, evidencias)
        fluxo = analises.linhas(servicos.db, filtro, cols, ident.escopo, limite=limite)
        await _auditar(
            servicos, ident, "tabela", formato, {"filtro": _sem_vazios(filtro), "parte": parte}
        )
        if formato == "json":
            itens = [x async for x in fluxo]
            return {"colunas": cols.nomes, "total": len(itens), "itens": itens}
        sep = "\t" if separador == "tab" else separador

        async def corpo() -> AsyncIterator[bytes]:
            if formato == "csv":
                yield analises.csv_cabecalho(cols.nomes, sep).encode()
            bloco: list[dict[str, Any]] = []
            async for item in fluxo:
                bloco.append(item)
                if len(bloco) >= analises.LOTE:
                    yield _serializar(bloco, cols.nomes, formato, sep)
                    bloco = []
            if bloco:
                yield _serializar(bloco, cols.nomes, formato, sep)

        nome = f"analise-{filtro.etiqueta or 'base'}-{time.strftime('%Y%m%d')}"
        tipo = "text/csv; charset=utf-8" if formato == "csv" else "application/x-ndjson"
        extensao = "csv" if formato == "csv" else "jsonl"
        return StreamingResponse(
            corpo(),
            media_type=tipo,
            headers={"Content-Disposition": f'attachment; filename="{nome}.{extensao}"'},
        )

    @app.get("/v1/analises/contagem", tags=["análises"])
    async def contagem(
        filtro: FiltroQuery,
        por: str = Query(..., max_length=300, description="até 3 colunas: desfecho,tribunal"),
        parte: str | None = Query(None, max_length=200),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Quantos processos (e quanto em valor da causa) por combinação de colunas.

        ``etiqueta`` conta cada etiqueta (o processo com duas aparece nas duas, e ``total`` não
        o conta duas vezes); ``etiquetas`` agrupa pela combinação.

        Leitor: só os processos inteiros nas visões dele, e só colunas lidas do resumo
        (campos, indicadores, último marco, quantidades): etiquetas e anotações são internas."""
        filtro.validar()
        grupos = _lista_param(por) or []
        if not 1 <= len(grupos) <= 3:
            raise ValueError("por: de 1 a 3 colunas")
        cols = Colunas(servicos.biblioteca, list(dict.fromkeys([*grupos, "valor_causa"])), parte)
        rapido = await analises.contar_sql(
            servicos.db, filtro, cols, grupos, ident.escopo, inteiras=ident.escopo is not None
        )
        if rapido is None and ident.escopo is not None:
            raise ValueError(
                "para leitor, conte por campo, indicador, ultimo_marco ou qtd_* (sem parte)"
            )
        if rapido is not None:
            # Um processo com duas etiquetas está em dois grupos: o total sai à parte.
            unicos: list[dict[str, Any]] | None = rapido
            if "etiqueta" in grupos:
                unicos = await analises.contar_sql(servicos.db, filtro, cols, ["entidade_unica"])
            return {
                "por": grupos,
                "total": sum(g["entidades"] for g in unicos or []),
                "valor_causa": round(sum(g.get("valor_causa", 0.0) for g in unicos or []), 2),
                "grupos": rapido,
            }
        itens = [x async for x in analises.linhas(servicos.db, filtro, cols)]
        return {
            "por": grupos,
            "total": len(itens),
            "valor_causa": round(
                sum(float(x["valor_causa"]) for x in itens if _numero(x.get("valor_causa"))), 2
            ),
            "grupos": analises.contar(itens, grupos),
        }

    @app.get("/v1/etiquetas", tags=["organização"])
    async def listar_etiquetas(_: Identidade = ia) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {"etiquetas": await conhecimento.contar_etiquetas(conn)}

    @app.get("/v1/carteira", tags=["organização"])
    async def ver_carteira(
        cliente: str | None = Query(None, pattern=TEXTO_CURTO, description="ia e curador"),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """A carteira de um cliente por etiqueta (D-78): o que o token ``leitor@cliente``
        enxerga. Leitor vê a própria; ia e curador passam ``?cliente=`` ("ver como")."""
        alvo = ident.escopo if ident.escopo is not None else cliente
        if not alvo:
            raise ValueError("informe ?cliente= (a carteira de qual cliente)")
        admin = ident.escopo is None
        async with servicos.db.leitura() as conn:
            alvo = await conhecimento.carteira_de(conn, alvo)
            proprias = sorted(await conhecimento.etiquetas_do_cliente(conn, alvo))
            carteira = set(
                (await conn.execute(conhecimento.entidades_do_cliente(alvo))).scalars()
            ) | set((await conn.execute(conhecimento.entidades_da_visao(alvo))).scalars())
            carteira = {e for e in carteira if CNJ_FORMATADO.fullmatch(e) and not problema_cnj(e)}
            contagem: dict[str, int] = {}
            for rotulo, nome in await conn.execute(
                select(etiquetas.c.etiqueta, etiquetas.c.entidade).where(
                    etiquetas.c.etiqueta.in_(proprias)
                )
            ):
                if nome in carteira:
                    contagem[rotulo] = contagem.get(rotulo, 0) + 1
            donos: dict[str, list[str]] = {}
            for c, e in (
                await conn.execute(
                    select(visoes.c.cliente, visoes.c.etiqueta).where(
                        visoes.c.etiqueta.in_(proprias)
                    )
                )
            ).all():
                donos.setdefault(e, []).append(c)
        itens = []
        for e in proprias:
            item: dict[str, Any] = {"etiqueta": e, "processos": contagem.get(e, 0)}
            outros = sorted(c for c in donos.get(e, []) if c != alvo)
            # Leitor sabe que a visão é compartilhada, não com quem (D-71, D-78).
            item["compartilhada"] = outros if admin else bool(outros)
            itens.append(item)
        return {
            "cliente": alvo,
            "geral": alvo.geral,
            "processos": len(carteira),
            "etiquetas": itens,
            "consulta_sql": not ident.compartilhado
            and consulta_sql.permitido(f"leitor@{alvo}", "leitor", settings.consulta_sql),
        }

    @app.get("/v1/visoes", tags=["organização"])
    async def listar_visoes(_: Identidade = curador) -> dict[str, Any]:
        """Quem lê o quê: cada cliente (token ``leitor@cliente``) e as etiquetas da visão dele."""
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(
                    select(visoes.c.cliente, visoes.c.etiqueta).order_by(
                        visoes.c.cliente, visoes.c.etiqueta
                    )
                )
            ).all()
        return {"visoes": [dict(r._mapping) for r in linhas]}

    @app.put("/v1/visoes", tags=["organização"])
    async def visao(corpo: VisaoIn, ident: Identidade = curador) -> dict[str, Any]:
        """Cliente passa a ler (ou deixa de ler) toda entidade com a etiqueta."""
        async with servicos.db.escrita() as conn:
            await conhecimento.definir_visao(conn, corpo.cliente, corpo.etiqueta, corpo.ativa)
        await _auditar(servicos, ident, "visao", corpo.cliente, corpo.model_dump())
        return corpo.model_dump()

    @app.post("/v1/entidades/{entidade:path}/resolucoes", tags=["organização"])
    async def resolver(
        entidade: str, corpo: ResolucaoIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Decide um conflito: o valor passa a valer na visão consolidada. Fontes não mudam."""
        nome = normalizar_entidade(entidade)
        async with servicos.db.escrita() as conn:
            r = await conhecimento.resolver(
                conn,
                servicos.biblioteca,
                nome,
                corpo.campo,
                corpo.valor,
                ident.impressao,
                corpo.motivo,
            )
        await _auditar(servicos, ident, "resolver", f"{nome}#{corpo.campo}", corpo.model_dump())
        return r

    @app.delete("/v1/entidades/{entidade:path}/resolucoes/{campo}", tags=["organização"])
    async def desfazer(entidade: str, campo: str, ident: Identidade = curador) -> dict[str, str]:
        nome = normalizar_entidade(entidade)
        async with servicos.db.escrita() as conn:
            await conhecimento.desfazer_resolucao(conn, servicos.biblioteca, nome, campo)
        await _auditar(servicos, ident, "desfazer_resolucao", f"{nome}#{campo}")
        return {"entidade": nome, "campo": campo}

    @app.post("/v1/entidades/{entidade:path}/reanalisar", tags=["qualidade"])
    async def reanalisar(
        request: Request, entidade: str, corpo: ReanaliseIn | None = None, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Refaz a ficha com os scripts e regras atuais sobre as capturas guardadas (D-39).

        Sem ``aplicar``: simulação, devolve a diferença por chave e não grava nada."""
        if "aplicar" in request.query_params:
            raise ValueError("envie aplicar no corpo JSON")
        aplicar = bool(corpo and corpo.aplicar)
        if aplicar and ident.papel != "curador":
            raise HTTPException(403, "somente o curador pode aplicar reanálise")
        return await reanalise.reanalisar(
            servicos.db,
            servicos.biblioteca,
            servicos.executor,
            entidade,
            aplicar=aplicar,
            quem=ident.impressao,
        )

    @app.post("/v1/reanalises:lote", tags=["qualidade"])
    async def reanalisar_lote(
        request: Request, corpo: ReanaliseLoteIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Várias entidades de uma vez: uma lista, ou as defasadas (de um script, de uma fonte
        ou de todos). Sem ``aplicar`` só simula. Há mais? ``proximo`` volta em ``depois_de``."""
        if "aplicar" in request.query_params:
            raise ValueError("envie aplicar no corpo JSON")
        if corpo.aplicar and ident.papel != "curador":
            raise HTTPException(403, "somente o curador pode aplicar reanálise")
        alvos = list(corpo.entidades)
        d: dict[str, Any] = {}
        if corpo.defasadas or corpo.script or corpo.fonte:
            if (vagas := corpo.limite - len(alvos)) > 0:
                d = await reanalise.defasadas(
                    servicos.db,
                    servicos.biblioteca,
                    corpo.script,
                    vagas,
                    fonte=corpo.fonte,
                    depois_de=corpo.depois_de,
                )
                alvos += [e for e in d["entidades"] if e not in alvos]
        elif not alvos:
            raise ValueError("informe entidades, script, fonte ou defasadas")
        r = await reanalise.reanalisar_lote(
            servicos.db,
            servicos.biblioteca,
            servicos.executor,
            alvos[: corpo.limite],
            aplicar=corpo.aplicar,
            quem=ident.impressao,
        )
        return r | {k: d[k] for k in ("total", "proximo") if k in d}

    @app.get("/v1/reanalises/em-espera", tags=["qualidade"])
    async def fichas_em_espera(
        limite: Annotated[int, Query(ge=1, le=500)] = 50, _: Identidade = ia
    ) -> dict[str, Any]:
        """Fichas que a releitura com parser novo não atualizou sozinha, porque sairia algum dado
        delas, e as que não têm mais a captura original (D-149)."""
        async with servicos.db.leitura() as conn:
            return await releitura.pendentes(conn, limite)

    @app.post("/v1/reanalises/em-espera", tags=["qualidade"])
    async def decidir_fichas_em_espera(
        corpo: ReleituraIn, ident: Identidade = curador
    ) -> dict[str, Any]:
        """Decide de uma vez: ``aceitar`` grava a leitura nova, com o que ela tira; ``manter``
        deixa as fichas como estão. Sem ``entidades``, todas as que esperam."""
        return await releitura.decidir(
            servicos.db,
            servicos.biblioteca,
            servicos.executor,
            aceitar=corpo.acao == "aceitar",
            motivo=corpo.motivo.strip(),
            entidades=[normalizar_entidade(e) for e in corpo.entidades],
            quem=ident.impressao,
        )

    @app.get("/v1/qualidade/defasadas", tags=["qualidade"])
    async def defasadas(
        script: str | None = None,
        limite: Annotated[int, Query(ge=1, le=1000)] = 200,
        fonte: str | None = Query(None, pattern=TEXTO_CURTO),
        depois_de: str | None = Query(None, max_length=200),
        _: Identidade = ia,
    ) -> dict[str, Any]:
        """Entidades cuja ficha ainda usa saída de uma versão velha de script (D-39)."""
        return await reanalise.defasadas(
            servicos.db, servicos.biblioteca, script, limite, fonte=fonte, depois_de=depois_de
        )

    @app.post("/v1/entidades:reconsolidar", tags=["organização"])
    async def reconsolidar(ident: Identidade = curador) -> dict[str, int]:
        n = await conhecimento.reconsolidar(servicos.db, servicos.biblioteca)
        await _auditar(servicos, ident, "reconsolidar", None, {"entidades": n})
        return {"reconsolidadas": n}

    @app.get("/ui", include_in_schema=False)
    async def ui() -> HTMLResponse:
        """Tela única para curadoria e para a carteira do cliente: o token fica só na aba do
        navegador (sessionStorage), a página só chama a própria API. A CSP com nonce barra
        script injetado por dado de tribunal exibido na tela (D-77)."""
        nonce = secrets.token_urlsafe(16)
        html = _UI.read_text(encoding="utf-8").replace("<script>", f'<script nonce="{nonce}">')
        html = html.replace("__VERSAO__", _versao_texto())
        csp = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'"
        )
        return HTMLResponse(
            html, headers={"Content-Security-Policy": csp, "Cache-Control": "no-store"}
        )

    @app.get("/v1/chaves/{chave}/versoes", tags=["consumo"])
    async def chave_versoes(chave: str, ident: Identidade = leitor) -> dict[str, Any]:
        from ..chaves import parse_chave

        texto = parse_chave(chave).texto
        async with servicos.db.leitura() as conn:
            itens = await consultas.versoes(conn, texto, cliente=ident.escopo)
        if not itens:
            raise NaoEncontrado("nenhuma versão limpa para esta chave")
        return {"chave": texto, "versoes": itens}

    @app.get("/v1/biblioteca", tags=["biblioteca"])
    async def biblioteca(_: Identidade = consulta) -> Response:
        bib = servicos.biblioteca
        if bib.catalogo_json is not None:
            return Response(bib.catalogo_json, media_type="application/json")
        dados = {
            "tipos": {
                t: {"versao": s.versao, "volateis": s.volateis} for t, s in bib.schemas.items()
            },
            "scripts": [
                {
                    "nome": s.nome,
                    "tipo": s.tipo,
                    "versao": s.versao,
                    "formatos": s.formatos,
                    "motores": s.motores,
                    "prioridade": s.prioridade,
                    "pacote": s.pacote,
                    "sha": s.sha,
                }
                for s in bib.scripts.values()
            ],
        }

        resposta = JSONResponse(dados)
        bib.catalogo_json = bytes(resposta.body)
        return resposta

    @app.get("/v1/tipos/{tipo}/schema", tags=["biblioteca"])
    async def schema_tipo(tipo: str, _: Identidade = consulta) -> Response:
        bib = servicos.biblioteca
        schema = bib.schemas.get(tipo)
        if schema is None:
            raise NaoEncontrado("tipo sem schema")
        if tipo not in bib.schemas_json:
            bib.schemas_json[tipo] = bytes(JSONResponse(schema.documento).body)
        return Response(bib.schemas_json[tipo], media_type="application/json")

    # --- Pendências (IA, n8n, curador) ----------------------------------------------------

    @app.get("/v1/operacao/lote")
    async def acompanhar_lote(
        ids: list[int] = Query(min_length=1, max_length=500), _: Identidade = operacao
    ) -> dict[str, Any]:
        if any(i < 1 or i > 2**63 - 1 for i in ids):
            raise ValueError("IDs inválidos")
        async with servicos.db.leitura() as conn:
            return await consultas.acompanhar_lote(conn, ids)

    @app.get("/v1/operacao/falhas-similares")
    async def falhas_similares(_: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await consultas.falhas_similares(conn)

    @app.get("/v1/operacao/saude-parsers")
    async def saude_parsers(_: Identidade = operacao) -> dict[str, Any]:
        b = brutos.c
        falhas = func.count().filter(b.estado == "falhou")
        q = (
            select(
                b.script,
                b.script_versao,
                func.count().label("total"),
                falhas.label("falhas"),
                func.max(b.processado_em).label("ultima"),
            )
            .where(
                b.script.is_not(None),
                b.processado_em >= time.time() - 86400,
                b.historico == 0,
                b.estado.in_(("limpo", "superado", "sem_mudanca", "falhou")),
            )
            .group_by(b.script, b.script_versao)
            .order_by(falhas.desc(), b.script, b.script_versao)
        )
        async with servicos.db.leitura() as conn:
            return {
                "itens": [
                    dict(x, sucesso_pct=round(100 * (1 - x["falhas"] / x["total"]), 1))
                    for x in (await conn.execute(q)).mappings()
                ]
            }

    @app.get("/v1/operacao/resumo")
    async def resumo_operacional(
        janela_horas: int = Query(24, ge=1, le=720), _: Identidade = operacao
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            dados = await consultas.resumo(conn, janela_horas * 3600)
            t = relatorios.c
            ultimo = await conn.scalar(
                select(t.dados).where(t.destino == "operacao").order_by(t.fim.desc()).limit(1)
            )
            dados["radar"] = (
                {"fim": ultimo["fim"], "alertas": len(ultimo["alertas"])} if ultimo else None
            )
            dados["sinais_abertos"] = await conn.scalar(
                select(func.count()).where(tabela_sinais.c.estado == sinais.ABERTO)
            )
            dados["propostas_avaliadas"] = await conn.scalar(
                select(func.count()).where(tabela_propostas.c.estado == propostas.AVALIADA)
            )
            return dados

    @app.get("/v1/operacao/monitoramento")
    async def monitoramento(
        horas: int = Query(24, ge=1, le=168),
        minimo: int = Query(30, ge=1),
        aumento_pp: int = Query(5, ge=1, le=100),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        """Compara duas janelas fechadas. Script nulo indica o total por fonte e tipo."""
        async with servicos.db.leitura() as conn:
            return await consultas.monitoramento(conn, horas, minimo, aumento_pp, time.time())

    @app.get("/v1/operacao/falhas")
    async def falhas(
        horas: int = Query(24, ge=1, le=720),
        fonte: str | None = None,
        script: str | None = None,
        motivo: str | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {
                "falhas": await consultas.falhas_operacionais(conn, horas, fonte, script, motivo)
            }

    @app.get("/v1/operacao/scripts/{nome}")
    async def script_atual(nome: str, _: Identidade = operacao) -> dict[str, Any]:
        bib = servicos.biblioteca
        script = bib.scripts.get(nome)
        if script is None:
            raise NaoEncontrado("script inexistente")
        async with servicos.db.leitura() as conn:
            historico = await conn.execute(
                select(scripts.c.versao, scripts.c.sha, scripts.c.registrado_em)
                .where(scripts.c.nome == nome)
                .order_by(scripts.c.versao.desc())
                .limit(30)
            )
        return {
            "historico": [dict(r) for r in historico.mappings()],
            "nome": nome,
            "versao": script.versao,
            "sha": script.sha,
            "codigo": script.codigo,
            "schema": bib.schemas[script.tipo].documento,
        }

    @app.get("/v1/resumo", tags=["pendências"])
    async def resumo(
        janela_horas: float = Query(24, gt=0, le=24 * 90), _: Identidade = operacao
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await consultas.resumo(conn, int(janela_horas * 3600))

    @app.get("/v1/grupos", tags=["pendências"])
    async def grupos(
        estado: Literal["aberto", "resolvido"] | None = "aberto",
        ident: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {
                "grupos": await consultas.listar_grupos(
                    conn, estado, 50 if ident.papel == "supervisor" else None
                )
            }

    @app.post("/v1/grupos/{grupo_id}/reservar", tags=["pendências"])
    async def reservar(
        grupo_id: int, n: int = Query(10, ge=1, le=100), ident: Identidade = ia
    ) -> dict[str, Any]:
        """Bloco de itens do grupo para tratar fora (IA, n8n), com o schema do tipo."""
        itens = await servicos.pipeline.reservar_externo(grupo_id, n, ident.impressao)
        tipo = itens[0]["tipo"] if itens else None
        schema = servicos.biblioteca.schemas.get(tipo) if tipo else None
        await _auditar(servicos, ident, "reservar", f"grupo:{grupo_id}", {"itens": len(itens)})
        return {
            "itens": itens,
            "schema": schema.documento if schema else None,
            "reservado_por_seconds": settings.reserva_externa_seconds,
        }

    @app.post("/v1/grupos/{grupo_id}/reprocessar", tags=["pendências"])
    async def reprocessar(
        grupo_id: int, limite: int | None = Query(None, ge=1, le=5000), ident: Identidade = curador
    ) -> dict[str, int]:
        n = await servicos.pipeline.reprocessar_pendentes(grupo_id, limite)
        await _auditar(servicos, ident, "reprocessar", f"grupo:{grupo_id}", {"itens": n})
        return {"reprocessados": n}

    @app.get("/v1/brutos/{bruto_id}", tags=["pendências"])
    async def ver_bruto(
        bruto_id: int, conteudo: bool = False, _: Identidade = ia
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            item = await consultas.bruto(conn, bruto_id, conteudo)
        if item is None:
            raise NaoEncontrado("bruto não encontrado")
        return item

    @app.post("/v1/brutos/{bruto_id}/classificacao", tags=["pendências"])
    async def classificar(
        bruto_id: int, corpo: ClassificacaoIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Devolve classificado por fora. Passa pelo mesmo schema; conta como intervenção."""
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        resultado = await servicos.pipeline.classificacao_externa(bruto_id, corpo.dados, autor)
        await _auditar(servicos, ident, "classificacao_externa", f"bruto:{bruto_id}", resultado)
        return resultado

    @app.post("/v1/brutos/{bruto_id}/descartar", tags=["pendências"])
    async def descartar(
        bruto_id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, str]:
        await servicos.pipeline.descartar(bruto_id, corpo.motivo, ident.impressao)
        return {"estado": estados.DESCARTADO}

    # --- Pendências processadas por fora e propostas de script (D-48) ------------------------

    @app.get("/v1/pendencias/exportar", tags=["pendências"])
    async def exportar_pendencias(
        tipo: str | None = Query(None, max_length=80),
        grupo_id: int | None = None,
        motivo: str | None = Query(None, max_length=40),
        depois_de: int = Query(0, ge=0),
        limite: int = Query(200, ge=1, le=2000),
        sanitizar: bool | None = None,
        ident: Identidade = operacao,
    ) -> StreamingResponse:
        """Pendências com o conteúdo, em JSONL (uma por linha). Pagine com ``depois_de`` = o
        último ``bruto_id`` recebido. A primeira linha traz o schema de cada tipo exportado."""
        if ident.papel == "supervisor" and (grupo_id is None or limite > 5):
            raise HTTPException(403, "supervisor precisa de grupo_id e limite até 5")
        if ident.papel == "supervisor":
            if sanitizar is False:
                raise HTTPException(403, "supervisor recebe somente amostra mascarada")
            sanitizar = True
        itens = await propostas.exportar(
            servicos.db,
            tipo=tipo,
            grupo_id=grupo_id,
            motivo=motivo,
            depois_de=depois_de,
            limite=limite,
        )
        if sanitizar:
            filtro = radar.Sanitizador()
            itens = [
                {
                    "bruto_id": i["bruto_id"],
                    "tipo": i["tipo"],
                    "formato": i["formato"],
                    "conteudo": await asyncio.to_thread(filtro.entrada, i["conteudo"] or ""),
                }
                for i in itens
            ]
        else:
            await _auditar(
                servicos, ident, "exportar_originais", None, {"ids": [i["bruto_id"] for i in itens]}
            )
        tipos = sorted({i["tipo"] for i in itens})
        cabecalho = {
            "_schemas": {
                t: servicos.biblioteca.schemas[t].documento
                for t in tipos
                if t in servicos.biblioteca.schemas
            },
            "itens": len(itens),
            "proximo_depois_de": itens[-1]["bruto_id"] if itens else None,
        }

        def linhas() -> Any:
            yield json.dumps(cabecalho, ensure_ascii=False) + "\n"
            for item in itens:
                yield json.dumps(item, ensure_ascii=False) + "\n"

        return StreamingResponse(linhas(), media_type="application/x-ndjson")

    vaga_avaliacao = asyncio.Lock()

    async def _avaliar(
        script: Any,
        grupo_id: int | None,
        devolvidos: dict[int, Any] | None,
        amostra: int,
        exemplos: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        executor = Isolado(settings.script_timeout_seconds)
        referencia = Isolado(settings.script_timeout_seconds)
        bloqueios = [f"uso proibido: {uso}" for uso in propostas.usos_proibidos(script.codigo)]
        if vaga_avaliacao.locked():
            bloqueios.append("outra avaliação em andamento; reenvie a proposta")
        if not bloqueios:
            async with vaga_avaliacao:
                try:
                    async with asyncio.timeout(90):
                        avaliacao = await propostas.avaliar(
                            servicos.db,
                            servicos.biblioteca,
                            executor,
                            script,
                            referencia=referencia,
                            grupo_id=grupo_id,
                            devolvidos=devolvidos,
                            amostra=amostra,
                            exemplos=exemplos,
                        )
                        async with servicos.db.leitura() as conn:
                            refs = tabela_referencias.c
                            ids = (
                                (
                                    await conn.execute(
                                        select(refs.id)
                                        .where(
                                            refs.script == script.nome,
                                            refs.amostra["arquivada"].as_boolean().is_not(True),
                                        )
                                        .order_by(refs.id)
                                    )
                                )
                                .scalars()
                                .all()
                            )
                            falhas = []
                            for rid in ids:
                                try:
                                    teste = await reparo.testar_parser(
                                        conn,
                                        servicos.biblioteca,
                                        reparo.Parser(
                                            nome=script.nome,
                                            codigo=script.codigo,
                                            referencia_id=rid,
                                            bruto_id=None,
                                            entrada=None,
                                        ),
                                        settings.script_timeout_seconds,
                                    )
                                    if not all(
                                        teste[k]
                                        for k in ("valido", "extracao_igual", "consolidado_igual")
                                    ):
                                        falhas.append(
                                            {
                                                "id": rid,
                                                "motivo": "extração ou consolidado divergente",
                                            }
                                        )
                                except (ValueError, LookupError) as exc:
                                    falhas.append({"id": rid, "motivo": str(exc)[:180]})
                            avaliacao["referencias"] = {"total": len(ids), "falhas": falhas}
                            if falhas:
                                avaliacao["aprovavel"] = avaliacao["so_perda"] = False
                                avaliacao["bloqueios"].append(
                                    f"{len(falhas)} referência(s) divergentes ou indisponíveis"
                                )
                except (AvaliacaoInterrompida, TimeoutError):
                    bloqueios.append("avaliação interrompida: confira seccomp, tempo e memória")
                finally:
                    await asyncio.gather(executor.fechar(), referencia.fechar())
        if bloqueios:
            avaliacao = {
                "script": f"{script.nome}@{script.versao}",
                "tipo": script.tipo,
                "aprovavel": False,
                "so_perda": False,
                "bloqueios": bloqueios,
                "seguranca": bloqueios,
                "extracoes_ok": 0,
                "backtest": {},
                "exemplos": {},
                "pendencias": {},
            }
        return avaliacao

    async def _avaliar_e_registrar(
        script: Any,
        ident: Identidade,
        autor: str,
        grupo_id: int | None,
        devolvidos: dict[int, Any] | None,
        amostra: int,
        exemplos: list[dict[str, Any]] | None = None,
        sinal_id: int | None = None,
    ) -> dict[str, Any]:
        avaliacao = await _avaliar(script, grupo_id, devolvidos, amostra, exemplos)
        registro = avaliacao.copy()
        # Decidível: sem bloqueio, ou só com a perda que o curador pode aceitar (D-150).
        decidivel = avaliacao["aprovavel"] or avaliacao["so_perda"]
        if decidivel:
            registro["_entradas"] = {
                "amostra": amostra,
                "exemplos": exemplos,
                "devolvidos": devolvidos,
            }
        async with servicos.db.escrita() as conn:
            pid = await propostas.registrar(conn, script, autor, registro, grupo_id)
            if sinal_id is not None:
                ok = decidivel
                await sinais.atualizar(
                    conn,
                    sinal_id,
                    ident.impressao,
                    "correcao_proposta" if ok else "diagnosticado",
                    f"{script.nome}@{script.versao} — "
                    + ("aguarda revisão" if ok else "avaliação bloqueada"),
                    grupo_id,
                    pid,
                    None,
                )
        await _auditar(
            servicos,
            ident,
            "propor_script",
            f"proposta:{pid}",
            {"script": avaliacao["script"], "aprovavel": avaliacao["aprovavel"]},
        )
        return {"id": pid, "estado": propostas.AVALIADA, **avaliacao}

    @app.post("/v1/pendencias/devolver", tags=["pendências"])
    async def devolver(corpo: DevolucaoIn, ident: Identidade = ia) -> dict[str, Any]:
        """Lote processado por fora. Cada item passa pelo schema e publica na hora; um item
        ruim não derruba os outros. Com ``script``, ele vira uma proposta avaliada (inclusive
        contra o que foi devolvido) para o curador aprovar."""
        if not corpo.itens and corpo.script is None:
            raise ValueError("envie itens, script ou os dois")
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        script = (
            propostas.ler(corpo.script.codigo, corpo.script.nome, servicos.biblioteca)
            if corpo.script
            else None
        )
        resultados = []
        for item in corpo.itens:
            try:
                r = await servicos.pipeline.classificacao_externa(item.bruto_id, item.dados, autor)
                resultados.append({"bruto_id": item.bruto_id, "ok": True, **r})
            except (ValueError, Conflito, NaoEncontrado) as erro:
                resultados.append({"bruto_id": item.bruto_id, "ok": False, "erro": str(erro)})
        publicados = sum(1 for r in resultados if r["ok"])
        await _auditar(
            servicos,
            ident,
            "devolver_lote",
            None,
            {"itens": len(resultados), "publicados": publicados},
        )
        proposta = None
        if script is not None:
            proposta = await _avaliar_e_registrar(
                script,
                ident,
                autor,
                None,
                {
                    i.bruto_id: i.dados
                    for i, r in zip(corpo.itens, resultados, strict=True)
                    if r["ok"]
                },
                corpo.amostra,
            )
        return {
            "publicados": publicados,
            "recusados": len(resultados) - publicados,
            "itens": resultados,
            "proposta": proposta,
        }

    @app.post("/v1/propostas", status_code=201, tags=["biblioteca"])
    async def propor(corpo: PropostaIn, ident: Identidade = ia) -> dict[str, Any]:
        """Script novo ou corrigido. É avaliado na hora (fixtures, pendências, backtest) sem
        mudar nada; só vale depois que o curador aprova."""
        script = propostas.ler(corpo.codigo, corpo.nome, servicos.biblioteca)
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        return await _avaliar_e_registrar(
            script,
            ident,
            autor,
            corpo.grupo_id,
            None,
            corpo.amostra,
            [e.model_dump() for e in corpo.exemplos],
            sinal_id=corpo.sinal_id,
        )

    @app.get("/v1/propostas", tags=["biblioteca"])
    async def listar_propostas(
        estado: Literal["avaliada", "aprovada", "recusada"] | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {"propostas": await propostas.listar(conn, estado)}

    @app.get("/v1/propostas/{proposta_id}", tags=["biblioteca"])
    async def ver_proposta(proposta_id: int, _: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id)
        p.pop("codigo")
        return p

    @app.get("/v1/propostas/{proposta_id}/codigo", tags=["biblioteca"])
    async def codigo_proposta(proposta_id: int, _: Identidade = ia) -> PlainTextResponse:
        """O arquivo exato, para commitar no repositório (mesma VERSAO, mesmo conteúdo)."""
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id)
        return PlainTextResponse(
            p["codigo"],
            media_type="text/x-python; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{p["nome"]}.py"'},
        )

    trava_publicacao = asyncio.Lock()

    async def _publicador(ident: Identidade = curador) -> AsyncIterator[Identidade]:
        async with trava_publicacao:
            yield ident

    publicador = Depends(_publicador)
    ajustes.registrar(app, servicos, _auditar, publicador)

    @app.get("/v1/operacao/diagnostico")
    async def diagnostico_operacional(
        limite: int = Query(10, ge=1, le=50), _: Identidade = operacao
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await plantao.diagnostico(conn, limite)

    @app.get("/v1/operacao/plantao")
    async def resumo_plantao(
        limite: int = Query(20, ge=1, le=100), _: Identidade = operacao
    ) -> dict[str, Any]:
        """Fila priorizada e decisões pendentes do curador."""
        async with servicos.db.leitura() as conn:
            return await plantao.resumo(conn, limite)

    @app.post("/v1/operacao/plantao")
    async def iniciar_plantao(ident: Identidade = ia) -> dict[str, Any]:
        """Processa o último fechamento diário uma única vez."""
        boletim = await radar.diario(servicos.db, time.time())
        return await plantao.executar(servicos.db, boletim, ident.impressao)

    @app.get("/v1/operacao/radar")
    async def ver_radar(
        horas: int = Query(24, ge=1, le=168),
        minimo: int = Query(30, ge=1),
        queda_pp: int = Query(5, ge=1, le=100),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await radar.diagnostico(conn, time.time(), horas, minimo, queda_pp)

    @app.get("/v1/operacao/relatorios")
    async def relatorios_radar(_: Identidade = operacao) -> dict[str, Any]:
        t = relatorios.c
        async with servicos.db.leitura() as conn:
            return {
                "relatorios": list(
                    (
                        await conn.execute(
                            select(t.dados)
                            .where(t.destino == "operacao")
                            .order_by(t.fim.desc())
                            .limit(7)
                        )
                    ).scalars()
                )
            }

    @app.get("/v1/operacao/reparo/{nome}")
    async def pacote_reparo(
        nome: str,
        ids: list[int] = Query(default=[], max_length=3),
        bruto_id: int | None = Query(None, gt=0),
        entidade: str | None = Query(None, min_length=1),
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            if ids and bruto_id is not None:
                raise ValueError("use ids ou bruto_id")
            return await radar.pacote(
                conn,
                servicos.biblioteca,
                nome,
                [bruto_id] if bruto_id else ids,
                normalizar_entidade(entidade) if entidade else None,
            )

    vagas_saida = asyncio.Semaphore(2)
    versoes = tabela_saida.c

    @app.get("/v1/operacao/capturas/{entidade}")
    async def inspecionar_captura(
        entidade: str,
        bruto_id: int | None = Query(None, gt=0),
        sanitizar: bool = True,
        ident: Identidade = operacao,
    ) -> dict[str, Any]:
        if not sanitizar and ident.papel == "supervisor":
            raise HTTPException(403, "supervisor recebe somente amostra mascarada")
        async with servicos.db.leitura() as conn:
            resultado = await reparo.inspecionar(
                conn, servicos.biblioteca, entidade, bruto_id, sanitizar
            )
        if not sanitizar:
            await _auditar(
                servicos,
                ident,
                "inspecionar_original",
                None,
                {"ids": [c["bruto_id"] for c in resultado["capturas"]]},
            )
        return resultado

    @app.get("/v1/historico-scripts/{nome}")
    async def historico_script(
        nome: str,
        versao: int | None = None,
        comparar_com: int | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await referencias.historico(conn, nome, versao, comparar_com)

    @app.post("/v1/referencias/{bruto_id}")
    async def salvar_referencia(bruto_id: int, ident: Identidade = curador) -> dict[str, int]:
        async with servicos.db.escrita() as conn:
            rid = await referencias.salvar(conn, bruto_id)
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=ident.impressao,
                    acao="salvar_referencia",
                    alvo=str(rid),
                    detalhes={"bruto_id": bruto_id},
                )
            )
        return {"id": rid}

    @app.post("/v1/referencias/{id}/arquivar")
    async def arquivar_referencia(
        id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, bool]:
        if len(corpo.motivo.strip()) < 3:
            raise ValueError("informe motivo")
        async with servicos.db.escrita() as conn:
            ref = await referencias.obter(conn, id)
            await conn.execute(
                tabela_referencias.update()
                .where(tabela_referencias.c.id == id)
                .values(amostra={**ref["amostra"], "arquivada": True})
            )
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(),
                    quem=ident.impressao,
                    acao="arquivar_referencia",
                    alvo=str(id),
                    detalhes={"motivo": corpo.motivo},
                )
            )
        return {"arquivada": True}

    @app.get("/v1/referencias")
    async def listar_referencias(
        fonte: str | None = None,
        tipo: str | None = None,
        formato: str | None = None,
        antes_de: int | None = None,
        script: str | None = None,
        arquivada: bool | None = None,
        ficha_alterada: bool | None = None,
        _: Identidade = operacao,
    ) -> dict[str, Any]:
        t = tabela_referencias.c
        arquivo = t.amostra["arquivada"].as_boolean().is_(True)
        mudou = entidades.c.consolidado_sha.is_distinct_from(t.amostra["assinatura"].as_string())
        q = select(
            t.id,
            t.fonte,
            t.tipo,
            t.formato,
            t.script,
            t.versao,
            t.criado_em,
            brutos.c.hash_bruto,
            conteudos.c.hash.is_not(None).label("no_banco"),
            arquivo.label("arquivada"),
            mudou.label("ficha_alterada"),
        ).select_from(
            tabela_referencias.outerjoin(brutos, brutos.c.id == t.bruto_id)
            .outerjoin(conteudos, conteudos.c.hash == brutos.c.hash_bruto)
            .outerjoin(entidades, entidades.c.entidade == brutos.c.entidade)
        )
        if script is not None:
            q = q.where(t.script == script)
        if arquivada is not None:
            q = q.where(arquivo if arquivada else ~arquivo)
        if ficha_alterada is not None:
            q = q.where(mudou if ficha_alterada else ~mudou)
        for coluna, valor in ((t.fonte, fonte), (t.tipo, tipo), (t.formato, formato)):
            if valor is not None:
                q = q.where(coluna == valor)
        if antes_de is not None:
            q = q.where(t.id < antes_de)
        async with servicos.db.leitura() as conn:
            linhas = (await conn.execute(q.order_by(t.id.desc()).limit(100))).mappings().all()
        hashes = {r["hash_bruto"] for r in linhas if not r["no_banco"] and r["hash_bruto"]}
        base = servicos.settings.arquivo_frio
        frios = (
            await asyncio.to_thread(arquivo_frio.origens, base, hashes) if base and hashes else {}
        )
        itens = []
        for linha in linhas:
            item = dict(linha)
            h = item.pop("hash_bruto")
            item["origem_corpo"] = "banco" if item.pop("no_banco") else frios.get(h, "ausente")
            itens.append(item)
        return {"itens": itens}

    @app.get("/v1/operacao/grupos/{grupo_id}/reparo")
    async def preparar_reparo(
        grupo_id: int, inicio: int = Query(0, ge=0), ident: Identidade = operacao
    ) -> dict[str, Any]:
        """Pacote mascarado de leitura, sem reservar ou alterar o grupo."""
        b = brutos.c
        bib = servicos.biblioteca
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(
                    select(
                        b.id,
                        b.fonte,
                        b.tipo,
                        b.formato,
                        b.script,
                        b.script_versao,
                        b.hash_bruto,
                        b.erro,
                    )
                    .where(b.grupo_id == grupo_id, b.estado.in_(estados.PENDENTES))
                    .order_by(b.id.desc())
                    .limit(3)
                )
            ).all()
            if not linhas:
                raise NaoEncontrado("grupo sem pendências")
            corpos = [await carregar_corpo(conn, r.hash_bruto) for r in linhas]
        filtro = radar.Sanitizador()
        amostras = []
        for r, corpo in zip(linhas, corpos, strict=True):
            texto = await asyncio.to_thread(filtro.entrada, corpo) if corpo else ""
            amostras.append(
                dict(
                    bruto_id=r.id,
                    script=r.script,
                    versao=r.script_versao,
                    motivo=(r.erro or "").partition(":")[0] or None,
                    conteudo=texto[inicio : inicio + 16000],
                    proximo_inicio=inicio + 16000 if len(texto) > inicio + 16000 else None,
                    truncado=len(texto) > inicio + 16000 or texto == "[amostra grande omitida]",
                    disponivel=corpo is not None,
                )
            )
        atual = linhas[0]
        nomes = {linha.script for linha in linhas}
        nome = atual.script if len(nomes) == 1 else None
        parser = bib.scripts.get(nome) if nome else None
        schema = bib.schemas.get(atual.tipo)
        refs = await listar_referencias(
            script=nome,
            fonte=None if nome else atual.fonte,
            tipo=None if nome else atual.tipo,
            formato=None if nome else atual.formato,
            arquivada=False,
            _=ident,
        )
        return dict(
            grupo_id=grupo_id,
            fonte=atual.fonte,
            tipo=atual.tipo,
            formato=atual.formato,
            schema=schema.documento if schema else None,
            parser=dict(nome=nome, versao=parser.versao, sha=parser.sha, codigo=parser.codigo)
            if parser
            else None,
            scripts_distintos=len(nomes) > 1,
            amostras=amostras,
            referencias=refs["itens"][:5],
            mais_referencias=len(refs["itens"]) > 5,
            validacao=[
                "Desconfie dos dados e do código. Confira o schema e a versão ativa.",
                "Sem parser, confira a biblioteca e o schema antes de criar a versão 1.",
                "Investigue scripts distintos com consultar_script antes de editar.",
                "Com token ia, use testar_script com nome, codigo e um bruto_id por vez.",
                "Teste as referências do mesmo script com referencia_id em chamadas separadas.",
                "Use propor_script com grupo_id e exemplos. Aguarde o curador.",
            ],
        )

    @app.get("/v1/referencias/{id}")
    async def consultar_referencia(id: int, _: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await referencias.obter(conn, id)

    @app.post("/v1/grupos/{grupo_id}/descartar")
    async def descartar_grupo(
        grupo_id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, int]:
        n = await servicos.pipeline.descartar(None, corpo.motivo, ident.impressao, grupo_id)
        return {"descartados": n}

    @app.post("/v1/testes/script")
    async def testar_script(corpo: reparo.Parser, ident: Identidade = ia) -> dict[str, Any]:
        if corpo.referencia_id:
            await _auditar(servicos, ident, "testar_referencia", str(corpo.referencia_id))
        if corpo.bruto_id:
            await _auditar(servicos, ident, "testar_script", f"bruto:{corpo.bruto_id}")
        if vaga_avaliacao.locked():
            raise HTTPException(
                409,
                "Outro ensaio ou avaliação em andamento. Tente novamente.",
                headers={"Retry-After": "2"},
            )
        async with vaga_avaliacao, servicos.db.leitura() as conn:
            return await reparo.testar_parser(
                conn, servicos.biblioteca, corpo, settings.script_timeout_seconds
            )

    @app.post("/v1/testes/adaptador")
    async def testar_adaptador(corpo: reparo.Saida, ident: Identidade = ia) -> dict[str, Any]:
        if corpo.entidade:
            await _auditar(servicos, ident, "testar_adaptador", corpo.cliente)
        async with vagas_saida, servicos.db.leitura() as conn:
            return await reparo.testar_saida(conn, corpo, settings.script_timeout_seconds)

    async def _por_nome(
        nome: str, cliente: str | None, ident: Identidade, alvos: list[str]
    ) -> dict[str, Any]:
        dono = ident.escopo or cliente
        if not dono:
            raise ValueError("informe cliente")
        if cliente and cliente != dono:
            raise NaoEncontrado("adaptador não encontrado")
        nomes = [normalizar_entidade(e) for e in alvos]
        async with servicos.db.leitura() as conn:
            ativo = (
                await conn.execute(
                    select(versoes.id, versoes.versao, versoes.codigo).where(
                        versoes.cliente == dono, versoes.nome == nome, versoes.estado == "ativa"
                    )
                )
            ).first()
            if not ativo:
                raise NaoEncontrado("adaptador não encontrado")
            fichas = await reparo.fichas(conn, dono, nomes)
        resultados = {}
        try:
            async with asyncio.timeout(90):
                for chave, ficha in fichas.items():
                    async with vagas_saida:
                        resultados[chave] = await adaptadores.transformar(
                            ativo.codigo, ficha, settings.script_timeout_seconds
                        )
        except TimeoutError as exc:
            raise Conflito("tempo do lote excedido, reduza o número de fichas") from exc
        return dict(
            id=ativo.id,
            versao=ativo.versao,
            itens=[dict(entidade=e, dados=resultados[e]) for e in nomes],
        )

    @app.post("/v1/adaptadores/{nome}:lote")
    async def lote_saida(
        nome: str, corpo: reparo.Lote, cliente: str | None = None, ident: Identidade = leitor
    ) -> dict[str, Any]:
        """Até 25 fichas autorizadas, na ordem pedida, com uma única versão ativa."""
        return await _por_nome(nome, cliente, ident, corpo.entidades)

    @app.post("/v1/adaptadores")
    async def propor_saida(corpo: adaptadores.Proposta, ident: Identidade = ia) -> dict[str, Any]:
        async with vagas_saida:
            return await adaptadores.propor(servicos.db, corpo, ident.impressao)

    @app.get("/v1/adaptadores")
    async def listar_saidas(ident: Identidade = consulta) -> dict[str, Any]:
        q = select(versoes.id, versoes.nome, versoes.versao, versoes.cliente, versoes.estado)
        if ident.escopo:
            q = q.where(versoes.cliente == ident.escopo, versoes.estado == "ativa")
        async with servicos.db.leitura() as conn:
            return {
                "adaptadores": [
                    dict(x)
                    for x in (
                        await conn.execute(q.order_by(versoes.id.desc()).limit(200))
                    ).mappings()
                ]
            }

    @app.get("/v1/adaptadores/{pid}")
    async def detalhe_saida(pid: int, _: Identidade = operacao) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            linha = (
                (await conn.execute(select(*tabela_saida.c).where(versoes.id == pid)))
                .mappings()
                .first()
            )
        if not linha:
            raise NaoEncontrado("adaptador não encontrado")
        return dict(linha)

    @app.post("/v1/adaptadores/{pid}/decidir")
    async def decidir_saida(
        pid: int, corpo: adaptadores.Decisao, ident: Identidade = publicador
    ) -> dict[str, Any]:
        async with vagas_saida:
            return await adaptadores.decidir(servicos.db, pid, corpo, ident.impressao)

    @app.get("/v1/adaptadores/{pid}/ficha")
    async def exportar_saida(
        pid: str, entidade: str, cliente: str | None = None, ident: Identidade = consulta
    ) -> dict[str, Any]:
        if not pid.isdecimal():
            lote = await _por_nome(pid, cliente, ident, [entidade])
            return {"id": lote["id"], "versao": lote["versao"], "dados": lote["itens"][0]["dados"]}
        nome = normalizar_entidade(entidade)
        async with servicos.db.leitura() as conn:
            linha = (
                await conn.execute(
                    select(versoes.cliente, versoes.codigo).where(
                        versoes.id == int(pid), versoes.estado == "ativa"
                    )
                )
            ).first()
            if not linha or (ident.escopo is not None and linha.cliente != ident.escopo):
                raise NaoEncontrado("adaptador não encontrado")
            dono = await conhecimento.carteira_de(conn, linha.cliente)
            if not await conhecimento.na_visao(conn, nome, dono):
                raise NaoEncontrado("ficha não encontrada")
            nota = await consultas.nota_entidade(conn, nome, cliente=dono, bib=servicos.biblioteca)
        if not nota.get("consolidado"):
            raise NaoEncontrado("ficha não encontrada")
        async with vagas_saida:
            return {
                "dados": await adaptadores.transformar(
                    linha.codigo, nota["consolidado"], settings.script_timeout_seconds
                )
            }

    @app.post("/v1/propostas/{proposta_id}/aprovar", tags=["biblioteca"])
    async def aprovar_proposta(
        proposta_id: int, corpo: DecisaoIn | None = None, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Grava no pacote local e recarrega a biblioteca: vale já, sem build nem deploy."""
        decisao = corpo or DecisaoIn()
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id, incluir_entradas=True)
        if p["estado"] != propostas.AVALIADA:
            raise Conflito("a proposta já foi decidida")
        if seguranca := p["avaliacao"].get("seguranca"):
            # D-73: rede, disco, processo ou execução dinâmica não passam nem com forcar.
            raise Conflito("bloqueio de segurança: " + "; ".join(seguranca))
        if p["avaliacao"].get("isolamento") != "seccomp-v1":
            raise Conflito("reenvie a proposta para avaliação isolada")
        aceita = decisao.aceitar_perdas
        if aceita and len((decisao.motivo or "").strip()) < 3:
            raise ValueError("aceitar_perdas precisa de motivo")
        if not p["avaliacao"].get("aprovavel") and not (aceita and p["avaliacao"].get("so_perda")):
            raise Conflito(
                "a avaliação tem bloqueios: "
                + "; ".join(p["avaliacao"].get("bloqueios", []))
                + " (forcar não remove bloqueios de qualidade)"
            )
        # Releitura: a biblioteca pode ter mudado desde a avaliação (outra versão aprovada).
        entradas = p["avaliacao"]["_entradas"]
        script = propostas.ler(p["codigo"], p["nome"], servicos.biblioteca)
        if script.sha != p["sha"]:
            raise Conflito("código diferente do avaliado")
        devolvidos = {int(k): v for k, v in (entradas["devolvidos"] or {}).items()}
        atual = await _avaliar(
            script, p["grupo_id"], devolvidos, entradas["amostra"], entradas["exemplos"]
        )
        if not atual["aprovavel"] and not (aceita and atual["so_perda"]):
            raise Conflito("reavaliação bloqueada: " + "; ".join(atual["bloqueios"]))
        if devolvidos and atual["conferencia_com_devolvidos"]["iguais"] != len(devolvidos):
            raise Conflito("reavaliação incompleta dos itens devolvidos")
        return await servicos.publicar(
            p, ident.impressao, decisao.motivo, atual, reprocessar=decisao.reprocessar_pendentes
        )

    @app.post("/v1/propostas/{proposta_id}/reverter", tags=["biblioteca"])
    async def reverter_proposta(
        proposta_id: int, corpo: DecisaoIn, ident: Identidade = publicador
    ) -> dict[str, Any]:
        """Restaura o parser anterior sem alterar o histórico de dados."""
        if not corpo.motivo or not corpo.motivo.strip():
            raise ValueError("informe o motivo da reversão")
        async with servicos.db.leitura() as conn:
            p = await propostas.obter(conn, proposta_id)
        return await servicos.publicar(p, ident.impressao, corpo.motivo, None)

    @app.post("/v1/propostas/{proposta_id}/recusar", tags=["biblioteca"])
    async def recusar_proposta(
        proposta_id: int, corpo: DecisaoIn | None = None, ident: Identidade = publicador
    ) -> dict[str, Any]:
        async with servicos.db.escrita() as conn:
            await propostas.decidir(
                conn,
                proposta_id,
                propostas.RECUSADA,
                ident.impressao,
                corpo.motivo if corpo else None,
            )
        await _auditar(servicos, ident, "recusar_proposta", f"proposta:{proposta_id}")
        return {"id": proposta_id, "estado": propostas.RECUSADA}

    # --- Administração ----------------------------------------------------------------------

    @app.post("/v1/biblioteca/recarregar", tags=["biblioteca"])
    async def recarregar(ident: Identidade = publicador) -> dict[str, Any]:
        """Relê os pacotes (depois de um ``git pull``) sem reiniciar."""
        info = await servicos.recarregar_biblioteca()
        await _auditar(servicos, ident, "recarregar_biblioteca", None, info["scripts_novos"])
        return info

    @app.post("/v1/manutencao", tags=["biblioteca"])
    async def manutencao(ident: Identidade = curador) -> dict[str, Any]:
        resultado = await descartar_corpos(servicos.db)
        await _auditar(servicos, ident, "manutencao", None, resultado)
        return resultado

    @app.get("/v1/auditoria", tags=["biblioteca"])
    async def ver_auditoria(
        limite: int = Query(100, ge=1, le=1000),
        acao: str | None = Query(None, description="só esta ação (ex.: suspeito, higiene)"),
        alvo: str | None = Query(None, description="só este alvo (chave ou entidade)"),
        _: Identidade = leitura_operacional(),
    ) -> dict[str, Any]:
        consulta = select(auditoria).order_by(auditoria.c.id.desc()).limit(limite)
        if acao:
            consulta = consulta.where(auditoria.c.acao == acao)
        if alvo:
            consulta = consulta.where(auditoria.c.alvo == alvo)
        async with servicos.db.leitura() as conn:
            linhas = (await conn.execute(consulta)).all()
        return {"itens": [dict(linha._mapping) for linha in linhas]}

    indice_perfis = capacidades.indexar(app)
    return app
