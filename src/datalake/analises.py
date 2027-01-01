"""Análises em massa sobre a base consolidada (D-28, D-29, D-30).

Tudo aqui lê o ``resumo`` materializado de cada entidade (poucos KB), nunca o consolidado
inteiro: exportar ou contar 30 mil processos é ler 30 mil linhas pequenas.

- ``Filtro``: o mesmo recorte serve para listar, etiquetar em bloco, exportar e contar;
- ``Colunas``: o vocabulário da tabela (campos, partes, últimos eventos, indicadores) e as
  colunas que dependem de "quem é o meu cliente" (``parte``), calculadas na hora da consulta;
- listas de casos: etiquetar uma relação de CNJs e saber o que falta consultar.
"""

from __future__ import annotations

import csv
import difflib
import io
import itertools
import json
import re
import time
import zlib
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Select, and_, case, func, insert, literal, or_, select, text
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.elements import ColumnElement

from . import entender, faltas, inicial, numero, trajeto, volta
from .acentos import sem_acento
from .biblioteca import Biblioteca
from .chaves import (
    CNJ_FORMATADO,
    FONTE_DESCOBERTA,
    documento_forte,
    normalizar_entidade,
    normalizar_oab,
)
from .compactado import em_texto
from .conhecimento import (
    entidades_da_visao,
    escopo_limpos,
    etiquetas_de,
    etiquetas_do_cliente,
    normalizar_etiqueta,
    separar_etiquetas,
    ve_tudo,
)
from .consolidacao import comparavel, normalizar
from .db import Database
from .leitura import sem_ver_desde, ultimas_capturas
from .magistrados import SENTENCA
from .pessoas import POLOS, advogados_do_polo, entidades_com
from .schema import (
    ANO,
    CAPTURA_PARCIAL,
    COM_CONFLITO,
    NASCEU_EM,
    SO_NUMERO,
    TRIBUNAL,
    UF,
    entidades,
    etiquetas,
    indexado,
    limpos,
    so_os,
    visoes,
)

_INDICADOR = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
_CNJ_SOLTO = re.compile(r"\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}")
LOTE = 1000  # linhas por leitura ao exportar: memória constante, conexão curta
_PARAMETROS = 900  # itens por IN (...): abaixo do limite de variáveis do SQLite


# --- Filtro ---------------------------------------------------------------------------------


def _epoch(valor: str) -> float:
    """``AAAA-MM-DD`` ou ISO completo -> segundos (fuso local do servidor)."""
    return datetime.fromisoformat(valor).timestamp()


# As listas fechadas do pacote jurídico, para o filtro conferir o nome; acento não importa (D-330).
FASES = (
    *("Conhecimento", "Sentenciado", "Recursal", "Transitado"),
    *("Cumprimento de Sentença", "Execução"),
)
SITUACOES = ("Em andamento", "Suspenso", "Arquivado")
DESFECHOS = ("procedente", "procedente em parte", "improcedente", "extinto sem mérito", "acordo")
VENCEDORES = ("parte autora", "parte ré", "em parte", "acordo", "sem vencedor", "a conferir")
_LISTAS = {
    "fase": FASES,
    "situacao": SITUACOES,
    "desfecho": DESFECHOS,
    "vencedor": VENCEDORES,
}


_DATAS = ("novidades_desde", "alterado_desde", "distribuido_desde", "distribuido_ate")


@dataclass
class Filtro:
    """Recorte da base. Vazio: tudo."""

    q: str | None = None
    etiqueta: str | None = None
    sem_etiqueta: bool = False
    conflitos: bool = False
    fonte: str | None = None  # nome ou pedaço dele: pje; "a;b" as duas, "!c" sem esta (D-321)
    novidades_desde: str | None = None  # andamento/publicação com data >= (AAAA-MM-DD)
    alterado_desde: str | None = None  # consolidado mudou de conteúdo a partir de
    tem: list[str] = field(default_factory=list)  # indicadores presentes
    # D-56/D-57: ficha mínima (só descoberta) e pessoa por chave forte
    minima: bool = False
    so_numero: bool = False  # nada além do número do processo (D-320)
    apenas_parciais: bool = False  # a última captura avisou que faltam páginas (D-109)
    documento: str | None = None  # CPF ou CNPJ (com ou sem máscara)
    oab: str | None = None  # RN12345, 12.345/RN
    polo: str | None = None  # ativo | passivo | outros, junto com documento ou oab
    # D-70: recortes que robô e agente pediam (sobre o resumo materializado)
    tribunal: str | None = None  # TJRN, TRF5: o da capa; sem ela, o do número (D-319)
    uf: str | None = None  # do número
    ano: int | None = None  # do número
    nasceu_em: int | None = None  # 1, 2 ou 3 (tribunal superior), do número
    classe: str | None = None  # trecho da classe, sem diferença de maiúsculas
    fase: str | None = None  # Conhecimento, Recursal... (D-330)
    situacao: str | None = None  # Em andamento, Suspenso ou Arquivado (D-330)
    desfecho: str | None = None  # procedente, acordo... (D-331)
    vencedor: str | None = None  # parte autora, parte ré... (D-334)
    distribuido_desde: str | None = None  # AAAA-MM-DD
    distribuido_ate: str | None = None
    valor_min: float | None = None  # valor da causa
    valor_max: float | None = None
    parado_ha_dias: int | None = None  # último andamento/publicação há pelo menos N dias
    sem_atualizacao_dias: int | None = None  # o tribunal não é visto há N dias
    falta: str | None = None  # processos sem este dado (códigos em faltas.FALTAS, D-116)
    inicial: str | None = None  # onde está a petição inicial (inicial.SITUACOES, D-285)

    def __post_init__(self) -> None:
        """O que veio como a pessoa escreve vira o que a base guarda (D-250)."""
        if self.q and not (self.documento or self.oab) and (achada := entender.pessoa(self.q)):
            setattr(self, *achada)
            self.q = None
        if self.tribunal:
            self.tribunal = entender.tribunal(self.tribunal)
        if self.uf:
            self.uf = entender.estado(self.uf)
        for nome in _DATAS:
            setattr(self, nome, entender.dia(getattr(self, nome)))
        # Até a 0.61, “Arquivado” e “Acordo” eram fases: o filtro antigo segue valendo.
        for nome in ("situacao", "desfecho") if self.fase else ():
            if comparavel(self.fase or "") in {comparavel(v) for v in _LISTAS[nome]}:
                setattr(self, nome, getattr(self, nome) or self.fase)
                self.fase = None
        for nome, valores in _LISTAS.items():
            if dito := getattr(self, nome):
                certo = {comparavel(v): v for v in valores}.get(comparavel(dito))
                setattr(self, nome, certo or dito)

    def chaves_pessoa(self) -> list[str]:
        chaves = []
        if self.documento:
            chave = documento_forte(self.documento)
            if chave is None:
                raise ValueError("documento: CPF ou CNPJ com dígito verificador válido")
            chaves.append(chave)
        if self.oab:
            oab = normalizar_oab(self.oab)
            if oab is None:
                raise ValueError("oab: use UF e número (RN12345 ou 12345/RN)")
            chaves.append(f"oab:{oab}")
        return chaves

    def validar(self) -> None:
        if self.polo and self.polo not in POLOS:
            raise ValueError(f"polo: {' | '.join(POLOS)}")
        if self.polo and not (self.documento or self.oab):
            raise ValueError(
                "polo vai junto com documento ou oab; com nome, tire o polo: a resposta diz o polo "
                "de cada parte"
            )
        self.chaves_pessoa()
        if self.falta:
            faltas.condicao(self.falta)
        for nome, valores in _LISTAS.items():
            if (dito := getattr(self, nome)) and dito not in valores:
                raise ValueError(f"{nome}: {' | '.join(valores)}")
        if self.inicial and self.inicial not in inicial.SITUACOES:
            raise ValueError(f"inicial: {' | '.join(inicial.SITUACOES)}")
        for nome in self.tem:
            if not _INDICADOR.match(nome):
                raise ValueError(f"indicador inválido: {nome!r}")
        for rotulo in _DATAS:
            if valor := getattr(self, rotulo):
                try:
                    datetime.fromisoformat(valor)
                except ValueError as exc:
                    raise ValueError(f"{rotulo}: use AAAA-MM-DD ou DD/MM/AAAA") from exc
                if rotulo != "distribuido_ate":
                    entender.ja_chegou(rotulo, valor)
        for de, ate in (("distribuido_desde", "distribuido_ate"), ("valor_min", "valor_max")):
            entender.em_ordem(de, getattr(self, de), ate, getattr(self, ate))

    def aplicar(
        self, consulta: Select[Any], cliente: str | None = None, inteiras: bool = False
    ) -> Select[Any]:
        self.validar()
        if self.q:
            consulta = consulta.where(_busca(self.q))
        # "cliente_kje;servico_arquivamento": todas; "!arquivado": sem esta (D-45).
        for termo in separar_etiquetas(self.etiqueta):
            rotulo = termo.lstrip("!").strip().lower()
            com = select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == rotulo)
            if termo.startswith("!"):
                consulta = consulta.where(entidades.c.entidade.not_in(com))
            else:
                consulta = consulta.where(entidades.c.entidade.in_(com))
        if self.sem_etiqueta:
            consulta = consulta.where(entidades.c.entidade.not_in(select(etiquetas.c.entidade)))
        # Filtros seletivos vão por subconsulta: assim o SQLite usa o índice do filtro e
        # não varre a base inteira na ordem do CNJ (300 mil processos: 600 ms -> 0 ms).
        if self.conflitos:
            consulta = consulta.where(so_os(COM_CONFLITO))
        for termo in separar_etiquetas(self.fonte):
            # Pedaço inteiro do nome: "pje" acha tjrn-pje-1g, e não um "pjecor".
            trocadas = func.replace(func.json(entidades.c.fontes), '"', "-")
            achada = func.instr(trocadas, f"-{termo.lstrip('!').strip().lower()}-")
            consulta = consulta.where(achada == 0 if termo.startswith("!") else achada > 0)
        if self.novidades_desde:
            consulta = consulta.where(
                entidades.c.entidade.in_(
                    select(entidades.c.entidade).where(
                        entidades.c.ultimo_evento >= self.novidades_desde[:19]
                    )
                )
            )
        if self.alterado_desde:
            consulta = consulta.where(
                entidades.c.entidade.in_(
                    select(entidades.c.entidade).where(
                        entidades.c.mudou_em >= _epoch(self.alterado_desde)
                    )
                )
            )
        for nome in self.tem:
            # tem=anot_<campo>: há anotação externa para o campo (D-32)
            caminho = (
                f"$.anotacoes.{nome.removeprefix('anot_')}"
                if nome.startswith("anot_")
                else f"$.indicadores.{nome}"
            )
            consulta = consulta.where(func.json_extract(entidades.c.resumo, caminho).is_not(None))
        if self.minima:
            consulta = consulta.where(
                func.json(entidades.c.fontes) == json.dumps([FONTE_DESCOBERTA])
            )
        if self.so_numero:
            consulta = consulta.where(so_os(SO_NUMERO))
        if self.apenas_parciais:
            consulta = consulta.where(so_os(CAPTURA_PARCIAL))
        for chave in self.chaves_pessoa():
            consulta = consulta.where(
                entidades.c.entidade.in_(
                    entidades_com(chave=chave, polo=self.polo, cliente=cliente)
                )
            )
        consulta = self._recortes(consulta)
        if cliente is not None and not ve_tudo(cliente):
            visiveis = (
                entidades_da_visao(cliente)
                if inteiras
                else select(limpos.c.entidade).where(escopo_limpos(cliente))  # type: ignore[arg-type]
            )
            consulta = consulta.where(entidades.c.entidade.in_(visiveis))
        return consulta

    def _recortes(self, consulta: Select[Any]) -> Select[Any]:
        def campo(nome: str) -> Any:
            return func.json_extract(entidades.c.resumo, f"$.campos.{nome}")

        if self.tribunal:
            consulta = consulta.where(indexado(TRIBUNAL) == self.tribunal)
        if self.uf:
            # O TRT que atende dois estados aparece nos dois.
            valores = [v for v in numero.VALORES_DE_UF if self.uf in v.split(" ou ")]
            estado = indexado(UF)
            consulta = consulta.where(
                estado == valores[0] if len(valores) == 1 else estado.in_(valores)
            )
        if self.ano is not None:
            consulta = consulta.where(indexado(ANO) == self.ano)
        if self.nasceu_em is not None:
            consulta = consulta.where(indexado(NASCEU_EM) == self.nasceu_em)
        if self.classe:
            consulta = consulta.where(
                func.instr(func.lower(campo("classe")), self.classe.lower()) > 0
            )
        for nome in _LISTAS:
            if dito := getattr(self, nome):
                caminho = f"$.indicadores.{nome}.valor"
                consulta = consulta.where(func.json_extract(entidades.c.resumo, caminho) == dito)
        distribuicao = func.substr(campo("data_distribuicao"), 1, 10)
        if self.distribuido_desde:
            consulta = consulta.where(distribuicao >= self.distribuido_desde[:10])
        if self.distribuido_ate:
            consulta = consulta.where(distribuicao <= self.distribuido_ate[:10])
        if self.valor_min is not None:
            consulta = consulta.where(campo("valor_causa") >= self.valor_min)
        if self.valor_max is not None:
            consulta = consulta.where(campo("valor_causa") <= self.valor_max)
        agora = time.time()
        if self.parado_ha_dias is not None:
            # Sem andamento nenhum (ficha mínima) não é "parado": é "não capturado" (minima).
            limite = datetime.fromtimestamp(agora - self.parado_ha_dias * 86_400, UTC)
            consulta = consulta.where(
                entidades.c.ultimo_evento.is_not(None),
                entidades.c.ultimo_evento < limite.strftime("%Y-%m-%d"),
            )
        if self.sem_atualizacao_dias is not None:
            consulta = consulta.where(sem_ver_desde(agora - self.sem_atualizacao_dias * 86_400))
        if self.falta:
            consulta = consulta.where(faltas.condicao(self.falta))
        if self.inicial:
            consulta = consulta.where(
                func.json_extract(entidades.c.resumo, "$.inicial.situacao") == self.inicial
            )
        return consulta


def conferir_tem(nomes: list[str], bib: Biblioteca) -> None:
    """Indicador que não existe é erro, e não zero processos (D-285)."""
    aceitos = Colunas(bib, None, None).indicadores
    for nome in nomes:
        if nome not in aceitos and not nome.startswith("anot_"):
            raise ValueError(f"tem: {nome[:60]!r} não é indicador. Aceitos: {', '.join(aceitos)}")


_MASCARA_CNJ = "NNNNNNN-NN.NNNN.N.NN.NNNN"
_SO_NUMERO = re.compile(r"[\d.\-/\s]+")


def _prefixo_cnj(texto: str) -> str | None:
    """``0801234-56.2024`` ou ``0801234562024`` -> prefixo com a máscara do CNJ."""
    digitos = re.sub(r"\D", "", texto)
    if not _SO_NUMERO.fullmatch(texto) or not 7 <= len(digitos) <= 20:
        return None
    saida, i = [], 0
    for c in _MASCARA_CNJ:
        if i >= len(digitos):
            break
        if c == "N":
            saida.append(digitos[i])
            i += 1
        else:
            saida.append(c)
    return "".join(saida)


def _busca(q: str) -> ColumnElement[bool]:
    """CNJ (inteiro ou começo) vai pelo índice da chave; texto, pelo índice FTS5 (D-47).

    Cada palavra é prefixo e todas precisam estar: ``maria sil`` acha "Maria da Silva".
    Sem palavra aproveitável (só pontuação), cai no LIKE de antes."""
    texto = entender.numero(q)
    prefixo = _prefixo_cnj(texto)
    if prefixo is not None:
        if len(prefixo) == len(_MASCARA_CNJ):
            return entidades.c.entidade == prefixo
        return and_(entidades.c.entidade >= prefixo, entidades.c.entidade < prefixo + "~")
    palavras = entender.palavras(texto)
    if not palavras:
        return or_(
            entidades.c.entidade.like(f"%{texto}%"),
            entidades.c.busca.like(f"%{normalizar(texto)}%"),
        )
    expressao = " AND ".join(f'"{p}"*' for p in palavras[:12])
    achados = (
        text(
            "SELECT e.entidade FROM entidades_fts f JOIN entidades e ON e.rowid = f.rowid "
            "WHERE entidades_fts MATCH :fts"
        )
        .bindparams(fts=expressao)
        .columns(entidades.c.entidade)
    )
    return or_(entidades.c.entidade.like(f"{texto}%"), entidades.c.entidade.in_(achados))


# --- Etiquetas em bloco pelo filtro ------------------------------------------------------------


async def etiquetar_filtro(
    conn: AsyncConnection,
    filtro: Filtro,
    rotulos: list[str],
    autor: str,
    acao: int,
    em: float,
    remover: bool = False,
) -> int:
    """Etiqueta (ou desetiqueta) tudo o que o filtro alcança, numa instrução só por etiqueta.
    ``acao`` e ``em``: a linha da auditoria, por onde se desfaz (D-253)."""
    alvo = filtro.aplicar(select(entidades.c.entidade))
    total = 0
    for rotulo in rotulos:
        if remover:
            onde = and_(etiquetas.c.etiqueta == rotulo, etiquetas.c.entidade.in_(alvo))
            total += await volta.tirar(conn, acao, onde)
        else:
            origem = filtro.aplicar(
                select(  # type: ignore[arg-type]
                    entidades.c.entidade,
                    literal(rotulo),
                    literal(autor),
                    literal(em),
                )
            )
            res = await conn.execute(
                insert(etiquetas)
                .prefix_with("OR IGNORE")
                .from_select(["entidade", "etiqueta", "autor", "criado_em"], origem)
            )
            total += res.rowcount or 0
    return total


async def apagar_etiqueta(
    conn: AsyncConnection, rotulo_bruto: str, forcar: bool, acao: int
) -> dict[str, Any]:
    """Tira a etiqueta de toda a base. Etiqueta que abre visão de cliente só sai com ``forcar``:
    sem ela, o cliente deixa de ver aquelas entidades (D-21)."""
    rotulo = normalizar_etiqueta(rotulo_bruto)
    clientes = sorted(
        (await conn.execute(select(visoes.c.cliente).where(visoes.c.etiqueta == rotulo)))
        .scalars()
        .all()
    )
    if clientes and not forcar:
        raise ValueError(
            f"a etiqueta {rotulo} abre a visão de {', '.join(clientes)}; "
            "só o curador a tira, com forcar=true"
        )
    removidas = await volta.tirar(conn, acao, etiquetas.c.etiqueta == rotulo)
    return {"etiqueta": rotulo, "removidas": removidas, "visoes_afetadas": clientes}


# --- Listas de casos -------------------------------------------------------------------------


def ler_lista(entidades_in: Iterable[str], texto: str | None) -> tuple[list[str], list[str]]:
    """CNJs de uma relação (lista ou texto colado de planilha) -> (únicos válidos, inválidos).

    No texto vale qualquer separador; cada CNJ, com ou sem máscara, é achado pelo formato.
    Na lista, item que não for CNJ entra como veio (entidade livre, D-01) se tiver forma de
    entidade; senão, é inválido."""
    vistos: dict[str, None] = {}
    invalidos: list[str] = []
    for bruto in entidades_in:
        nome = normalizar_entidade(bruto)
        if CNJ_FORMATADO.match(nome) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/@-]{0,199}", nome):
            vistos.setdefault(nome, None)
        else:
            invalidos.append(bruto)
    if texto:
        for achado in _CNJ_SOLTO.findall(texto):
            vistos.setdefault(normalizar_entidade(achado), None)
    return list(vistos), invalidos


def _pedacos(itens: list[str], n: int = _PARAMETROS) -> Iterable[list[str]]:
    for i in range(0, len(itens), n):
        yield itens[i : i + n]


async def situacao(
    conn: AsyncConnection, nomes: list[str], dias: int, agora: float | None = None
) -> dict[str, str]:
    """Para cada entidade: ``atual``, ``desatualizado`` (não vista no tribunal há ``dias``)
    ou ``sem_dados`` (nada ainda, ou só o número)."""
    limite = (agora or time.time()) - dias * 86400
    saida = dict.fromkeys(nomes, "sem_dados")
    for parte in _pedacos(nomes):
        achadas = await conn.execute(
            select(entidades.c.entidade, entidades.c.fontes).where(entidades.c.entidade.in_(parte))
        )
        # Só o número, vindo de uma lista ou de uma busca, não é captura: não há o que ler.
        com_dados = {e for e, fontes in achadas if list(fontes or []) != [FONTE_DESCOBERTA]}
        capturas = await ultimas_capturas(conn, parte)
        for nome in parte:
            if nome in com_dados:
                ultima = capturas.get(nome)
                recente = ultima is not None and ultima >= limite
                saida[nome] = "atual" if recente else "desatualizado"
    return saida


async def entidades_da_etiqueta(conn: AsyncConnection, rotulo: str) -> list[str]:
    return list(
        (
            await conn.execute(
                select(etiquetas.c.entidade)
                .where(etiquetas.c.etiqueta == normalizar_etiqueta(rotulo))
                .order_by(etiquetas.c.entidade)
            )
        ).scalars()
    )


# --- Colunas da tabela -----------------------------------------------------------------------

_FIXAS = (
    "entidade",
    "polo_ativo",
    "polo_passivo",
    "qtd_reus",
    "ultimo_evento",
    "dias_parado",
    "ultimo_andamento",
    "ultimo_andamento_data",
    "ultima_publicacao_data",
    "ultimo_marco",
    "ultimo_marco_data",
    "sistema",  # onde tramita hoje (D-274)
    "instancia",
    "resultado",  # o de hoje, em palavras (D-331)
    "classe_original",  # as três pela tabela do CNJ (D-332)
    "classe_grupo",
    "classe_desatualizada",
    "tribunal",  # da capa; sem ela, do número (D-319)
    "uf",  # daqui a "nasceu_em", só do número
    "ano",
    "nasceu_em",
    "so_numero",  # sim ou não (D-320)
    "inicial",  # onde está a petição inicial (D-285)
    "inicial_truncada",
    "conflitos",
    "fontes",
    "fonte",  # ao contar, cada fonte do processo (D-321)
    "etiquetas",
    "etiqueta",  # ao contar, cada etiqueta do processo (D-126)
    "advogado_ativo",  # ao contar, cada advogado do autor (D-315)
)
_SUFIXOS = ("_data", "_evidencia", "_ocorrencias", "_alvos", "_parte", "_montante")
_CAMPOS_PADRAO = (
    "classe",
    "tribunal",
    "orgao_julgador",
    "valor_causa",
    "data_distribuicao",
)


_DO_NUMERO = {"tribunal": TRIBUNAL, "uf": UF, "ano": ANO, "nasceu_em": NASCEU_EM}


class Colunas:
    """Monta cada linha da tabela a partir do ``resumo``.

    ``parte`` diz quem é o cliente: regex sem acento contra o nome sem acento e sem pontuação
    (``banco x|empresa y``). Dela saem ``parte_polo`` e ``<indicador>_parte`` ("o prazo
    que correu foi o da minha parte?").
    """

    def __init__(
        self,
        bib: Biblioteca,
        campos: list[str] | None,
        parte: str | None,
        evidencias: bool = False,
        hoje: date | None = None,
    ) -> None:
        regras = bib.indicadores.regras if bib.indicadores else ()
        self.indicadores = [
            *(e.indicador for e in (bib.fase, bib.situacao) if e),
            *dict.fromkeys(r.indicador for r in regras),
            *((trajeto.REVISTA, trajeto.VENCEDOR) if bib.julgamentos else ()),
        ]
        self.booleanos = {
            nome
            for nome in dict.fromkeys(r.indicador for r in regras)
            if all(r.valor is None for r in regras if r.indicador == nome)
        }
        self.com_alvo = {r.indicador for r in regras if "alvo" in r.padrao.groupindex}
        self.campos = {c for s in bib.schemas.values() for c in s.campos} | {
            *(t.campo for t in bib.transicoes),
            SENTENCA,
        }
        self.listas = {"marcos"} | {n for s in bib.schemas.values() for n in s.listas}
        self.parte = None
        if parte:
            try:
                self.parte = re.compile(sem_acento(parte), re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"parte: regex inválida: {exc}") from exc
        self.hoje = hoje or date.today()
        self.nomes = campos or self._padrao(evidencias)
        for nome in self.nomes:
            if not self._conhecida(nome):
                raise ValueError(f"coluna desconhecida: {nome}{self._parecida(nome)}")
        if any(n == "parte_polo" or n.endswith("_parte") for n in self.nomes) and not self.parte:
            raise ValueError("colunas de parte exigem o parâmetro parte")

    def _padrao(self, evidencias: bool) -> list[str]:
        nomes = ["entidade", *_CAMPOS_PADRAO, "polo_ativo", "polo_passivo"]
        if self.parte:
            nomes.append("parte_polo")
        nomes += ["ultimo_evento", "dias_parado", "ultimo_marco"]
        for ind in self.indicadores:
            nomes += [ind, f"{ind}_data"]
            if self.parte and ind in self.com_alvo:
                nomes.append(f"{ind}_parte")
            if evidencias:
                nomes.append(f"{ind}_evidencia")
        return [*nomes, "conflitos", "etiquetas"]

    def _conhecida(self, nome: str) -> bool:
        if nome in _FIXAS or nome == "parte_polo" or nome in self.indicadores:
            return True
        if nome.startswith("qtd_"):
            return nome.removeprefix("qtd_") in self.listas
        for sufixo in _SUFIXOS:
            if nome.endswith(sufixo) and nome[: -len(sufixo)] in self.indicadores:
                return sufixo != "_parte" or nome[: -len(sufixo)] in self.com_alvo
        # Anotação e quantia têm nome livre: só dá para conferir a forma.
        return nome in self.campos or bool(re.fullmatch(r"(anot|fin)_[a-z][a-z0-9_]{0,59}", nome))

    def _parecida(self, nome: str) -> str:
        nomes = [*_FIXAS, *self.indicadores, *self.campos, *(f"qtd_{x}" for x in self.listas)]
        achadas = difflib.get_close_matches(nome, nomes, 3, 0.7)
        dica = f"; quis dizer {' ou '.join(achadas)}?" if achadas else ""
        return f"{dica} (o vocabulário: /v1/analises/colunas, ou contar_processos sem argumentos)"

    def _casa(self, nome: Any) -> bool:
        return bool(self.parte and nome and self.parte.search(normalizar(str(nome))))

    def linha(
        self,
        entidade: str,
        res: dict[str, Any],
        rotulos: list[str],
        advogados: Iterable[str] = (),
    ) -> dict[str, Any]:
        campos = res.get("campos", {})
        partes = res.get("partes", [])
        inds = res.get("indicadores", {})
        ultimos = res.get("ultimos", {})
        marco = res.get("ultimo_marco") or {}
        evento = max((u.get("data") or "" for u in ultimos.values()), default="") or None
        do_numero = numero.analisar(entidade)
        saida: dict[str, Any] = {}
        for nome in self.nomes:
            if nome == "entidade":
                v: Any = entidade
            elif nome in ("polo_ativo", "polo_passivo"):
                polo = nome.removeprefix("polo_")
                v = "; ".join(p["nome"] for p in partes if p.get("polo") == polo and p.get("nome"))
            elif nome == "qtd_reus":
                v = sum(1 for p in partes if p.get("polo") == "passivo")
            elif nome == "parte_polo":
                v = "; ".join(sorted({p["polo"] for p in partes if self._casa(p.get("nome"))}))
            elif nome == "ultimo_evento":
                v = evento[:10] if evento else None
            elif nome == "dias_parado":
                v = (self.hoje - date.fromisoformat(evento[:10])).days if evento else None
            elif nome == "ultimo_andamento":
                v = (ultimos.get("movimentos") or {}).get("texto")
            elif nome == "ultimo_andamento_data":
                v = ((ultimos.get("movimentos") or {}).get("data") or "")[:10] or None
            elif nome == "ultima_publicacao_data":
                v = ((ultimos.get("publicacoes") or {}).get("data") or "")[:10] or None
            elif nome == "ultimo_marco":
                v = marco.get("marco")
            elif nome == "ultimo_marco_data":
                v = (marco.get("data") or "")[:10] or None
            elif nome in ("sistema", "instancia"):
                v = (res.get("tramitacao") or {}).get("nome" if nome == "sistema" else nome)
            elif nome == "resultado":
                v = trajeto.em_palavras(res)
            elif nome == "classe_original":
                v = ((res.get("classes") or {}).get("original") or {}).get("nome")
            elif nome == "classe_grupo":
                v = ((res.get("classes") or {}).get("atual") or {}).get("grupo")
            elif nome == "classe_desatualizada":
                v = bool((res.get("classes") or {}).get("desatualizada"))
            elif nome == "inicial":
                v = (res.get("inicial") or {}).get("situacao")
            elif nome == "inicial_truncada":
                v = (res.get("inicial") or {}).get("truncado")
            elif nome == "conflitos":
                v = "; ".join(res.get("conflitos", []))
            elif nome == "so_numero":
                v = not ({*campos} - {"tribunal"} or partes or evento)
            elif nome in _DO_NUMERO:
                v = campos.get(nome) or do_numero[nome]
            elif nome in ("fontes", "fonte"):
                v = "; ".join(res.get("fontes", []))
            elif nome in ("etiquetas", "etiqueta"):
                v = "; ".join(rotulos)
            elif nome == "advogado_ativo":
                v = "; ".join(advogados)
            elif nome in self.indicadores:
                info = inds.get(nome)
                booleano = nome in self.booleanos
                v = (info is not None) if booleano else (info["valor"] if info else None)
            elif nome.startswith("qtd_"):
                v = res.get("contagens", {}).get(nome.removeprefix("qtd_"), 0)
            elif nome.startswith("anot_"):
                v = res.get("anotacoes", {}).get(nome.removeprefix("anot_"))
                if isinstance(v, list | dict):
                    v = json.dumps(v, ensure_ascii=False)
            elif nome.startswith("fin_"):
                item = nome.removeprefix("fin_")
                v = next((f["valor"] for f in res.get("financeiro", []) if f["item"] == item), None)
            else:
                v = self._sufixo(nome, inds)
                if v is _NADA:
                    v = campos.get(nome)
            saida[nome] = v
        return saida

    def _sufixo(self, nome: str, inds: dict[str, Any]) -> Any:
        for sufixo in _SUFIXOS:
            base = nome[: -len(sufixo)]
            if not nome.endswith(sufixo) or base not in self.indicadores:
                continue
            info = inds.get(base)
            if sufixo == "_parte":
                return info is not None and any(self._casa(a) for a in info.get("alvos", []))
            if info is None:
                return 0 if sufixo == "_ocorrencias" else None
            if sufixo == "_data":
                return (info.get("data") or "")[:10] or None
            if sufixo == "_alvos":
                return "; ".join(info.get("alvos", []))
            if sufixo == "_montante":
                return info.get("montante")
            return info.get(sufixo[1:])
        return _NADA


_NADA = object()


async def _rotulos(
    conn: AsyncConnection, nomes: list[str], cliente: str | None
) -> dict[str, list[str]]:
    """Etiquetas das entidades; para o leitor, só as das visões dele (D-64)."""
    if not nomes:
        return {}
    rotulos = await etiquetas_de(conn, nomes)
    if cliente is not None:
        proprias = await etiquetas_do_cliente(conn, cliente)
        rotulos = {e: [x for x in v if x in proprias] for e, v in rotulos.items()}
    return rotulos


async def linhas(
    db: Database,
    filtro: Filtro,
    colunas: Colunas,
    cliente: str | None = None,
    limite: int | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Linhas da tabela em lotes, cada lote na sua conexão curta (paginação por entidade)."""
    depois = ""
    entregues = 0
    while True:
        tamanho = LOTE if limite is None else min(LOTE, limite - entregues)
        if tamanho <= 0:
            return
        consulta = filtro.aplicar(
            select(entidades.c.entidade, entidades.c.resumo)
            .where(entidades.c.entidade > depois)
            .order_by(entidades.c.entidade)
            .limit(tamanho),
            cliente,
        )

        async def ler(conn: AsyncConnection, consulta: Select[Any] = consulta) -> Any:
            lote = (await conn.execute(consulta)).all()
            nomes = [r.entidade for r in lote]
            advogados = (
                await advogados_do_polo(conn, nomes, "ativo", cliente)
                if "advogado_ativo" in colunas.nomes
                else {}
            )
            return lote, await _rotulos(conn, nomes, cliente), advogados

        lote, rotulos, advogados = await db.num_passo(ler)
        for r in lote:
            nome = r.entidade
            yield colunas.linha(
                nome, r.resumo or {}, rotulos.get(nome, []), advogados.get(nome, ())
            )
        entregues += len(lote)
        if len(lote) < tamanho:
            return
        depois = lote[-1].entidade


# --- Formatos de saída -----------------------------------------------------------------------


def _celula(valor: Any, decimal: str) -> str:
    if valor is None:
        return ""
    if valor is True:
        return "sim"
    if valor is False:
        return "nao"
    if isinstance(valor, float):
        texto = f"{valor:.2f}" if valor != int(valor) else str(int(valor))
        return texto.replace(".", decimal)
    # Texto que vem de página não pode virar fórmula quando a planilha abrir (D-246).
    texto = str(valor)
    return f"'{texto}" if texto[:1] in ("=", "+", "-", "@", "\t", "\r") else texto


def csv_cabecalho(nomes: list[str], separador: str) -> str:
    buf = io.StringIO()
    csv.writer(buf, delimiter=separador, lineterminator="\r\n").writerow(nomes)
    return "\ufeff" + buf.getvalue()  # BOM: o Excel abre em UTF-8 sem perguntar


def csv_linhas(itens: list[dict[str, Any]], nomes: list[str], separador: str) -> str:
    decimal = "," if separador == ";" else "."
    buf = io.StringIO()
    escritor = csv.writer(buf, delimiter=separador, lineterminator="\r\n")
    for item in itens:
        escritor.writerow([_celula(item.get(n), decimal) for n in nomes])
    return buf.getvalue()


_FONTES = func.json_each(func.json(entidades.c.fontes)).table_valued("value", name="cada_fonte")


def _expr_contagem(nome: str, colunas: Colunas) -> ColumnElement[Any] | None:
    """A coluna como expressão SQL sobre o ``resumo``, quando ela é um valor guardado direto.

    Colunas derivadas (polos, parte, dias parado, último evento...) devolvem ``None`` e a
    contagem cai no caminho em Python, linha a linha."""
    resumo = entidades.c.resumo
    if nome == "entidade_unica":  # um grupo só: o total sem repetir quem tem várias etiquetas
        return literal("")
    if nome == "etiqueta":
        return etiquetas.c.etiqueta
    if nome == "fonte":
        return _FONTES.c.value
    if nome == "so_numero":
        return case((so_os(SO_NUMERO), 1), else_=0)
    if nome in _DO_NUMERO:
        return indexado(_DO_NUMERO[nome])
    if nome in colunas.indicadores:
        if nome in colunas.booleanos:
            return case(
                (func.json_extract(resumo, f"$.indicadores.{nome}").is_not(None), 1), else_=0
            )
        return func.json_extract(resumo, f"$.indicadores.{nome}.valor")
    if nome == "ultimo_marco":
        return func.json_extract(resumo, "$.ultimo_marco.marco")
    if nome in ("sistema", "instancia"):
        return func.json_extract(resumo, f"$.tramitacao.{'nome' if nome == 'sistema' else nome}")
    if nome == "inicial":
        return func.json_extract(resumo, "$.inicial.situacao")
    if nome.startswith("qtd_"):
        return func.coalesce(
            func.json_extract(resumo, f"$.contagens.{nome.removeprefix('qtd_')}"), 0
        )
    if (
        nome in _FIXAS
        or nome.startswith(("anot_", "fin_"))
        or any(nome.endswith(s) for s in _SUFIXOS)
        or not re.fullmatch(r"[a-z][a-z0-9_]{0,59}", nome)
    ):
        return None
    return func.json_extract(resumo, f"$.campos.{nome}")


async def contar_sql(
    db: Database,
    filtro: Filtro,
    colunas: Colunas,
    por: list[str],
    cliente: str | None = None,
    inteiras: bool = False,
) -> list[dict[str, Any]] | None:
    """Mesma saída de ``contar``, agrupada pelo SQLite (sem decodificar 1 resumo por linha).

    ``None``: alguma coluna é derivada, ou há ``parte``; use ``linhas`` + ``contar``."""
    por_etiqueta = "etiqueta" in por
    # Etiqueta é organização interna: o leitor não a vê (D-64).
    if colunas.parte is not None or (por_etiqueta and cliente is not None):
        return None
    exprs = [_expr_contagem(nome, colunas) for nome in por]
    if any(e is None for e in exprs):
        return None
    caminho = "$.campos.valor_causa"
    numerico = func.json_type(entidades.c.resumo, caminho).in_(("integer", "real"))
    valor = case((numerico, func.json_extract(entidades.c.resumo, caminho)), else_=None)
    rotulos = [e.label(f"g{i}") for i, e in enumerate(exprs) if e is not None]
    de: Any = entidades
    if por_etiqueta:
        de = de.outerjoin(etiquetas, etiquetas.c.entidade == entidades.c.entidade)
    if "fonte" in por:
        de = de.outerjoin(_FONTES, literal(True))
    consulta = filtro.aplicar(
        select(*rotulos, func.count().label("n"), func.sum(valor).label("v"), func.count(valor))
        .select_from(de)
        .group_by(*rotulos),
        cliente,
        inteiras,
    )

    async def ler(conn: AsyncConnection) -> Any:
        linhas_sql = (await conn.execute(consulta)).all()
        return linhas_sql

    linhas_sql = await db.num_passo(ler)
    grupos: dict[tuple[str, ...], dict[str, Any]] = {}
    for linha in linhas_sql:
        valores = []
        for nome, v in zip(por, linha[: len(por)], strict=True):
            if nome in colunas.booleanos or nome == "so_numero":
                v = bool(v)
            valores.append(_celula(v, ","))
        chave = tuple(valores)
        g = grupos.setdefault(chave, {**dict(zip(por, chave, strict=True)), "entidades": 0})
        g["entidades"] += linha.n
        if linha[-1]:
            g["valor_causa"] = round(g.get("valor_causa", 0.0) + float(linha.v), 2)
    ordem = sorted(grupos, key=lambda k: (-grupos[k]["entidades"], k))
    return [grupos[k] for k in ordem]


_VARIOS = ("etiqueta", "advogado_ativo", "fonte")


def contar(itens: Iterable[dict[str, Any]], por: list[str]) -> list[dict[str, Any]]:
    """Contagem agrupada (e soma do valor da causa), maior grupo primeiro."""
    grupos: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in itens:
        # Etiqueta e advogado: um processo com dois conta nos dois grupos.
        varios = [[(p, x) for x in str(item.get(p) or "").split("; ")] for p in _VARIOS if p in por]
        for escolha in map(dict, itertools.product(*varios)):
            chave = tuple(escolha[p] if p in escolha else _celula(item.get(p), ",") for p in por)
            g = grupos.setdefault(chave, {**dict(zip(por, chave, strict=True)), "entidades": 0})
            g["entidades"] += 1
            valor = item.get("valor_causa")
            if isinstance(valor, int | float):
                g["valor_causa"] = round(g.get("valor_causa", 0.0) + float(valor), 2)
    ordem = sorted(grupos, key=lambda k: (-grupos[k]["entidades"], k))
    return [grupos[k] for k in ordem]


# --- Itens em formato longo (D-34) -----------------------------------------------------------

LISTAS_ITENS = (
    "movimentos",
    "documentos",
    "publicacoes",
    "partes",
    "acessos",
    "marcos",
    "indicadores",
    "anotacoes",
    "financeiro",
)
LOTE_ITENS = 100  # entidades por leitura: o consolidado inteiro é grande


def _itens_de(pedaco: Any, lista: str) -> list[dict[str, Any]]:
    if lista == "indicadores":
        return [{"indicador": k, **v} for k, v in (pedaco or {}).items()]
    if lista == "anotacoes":
        return [{"campo": campo, **a} for campo, itens in (pedaco or {}).items() for a in itens]
    return list(pedaco or [])


async def itens(
    db: Database,
    filtro: Filtro,
    lista: str,
    depois_de: str | None = None,
    limite_entidades: int | None = None,
    cliente: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Uma linha por item (andamento, documento, publicação...) com a entidade na frente: o
    formato que DuckDB/Polars leem direto. Retomável: ``depois_de`` = última entidade lida."""
    if lista not in LISTAS_ITENS:
        raise ValueError(f"lista: use {', '.join(LISTAS_ITENS)}")
    fora = ("marcos", "financeiro", "indicadores", "anotacoes")
    # Só o pedaço pedido sai do banco: abrir a ficha inteira em Python custava 5 vezes mais.
    pedaco = func.json_extract(
        em_texto(entidades.c.consolidado), f"$.{lista}" if lista in fora else f"$.listas.{lista}"
    )
    depois = depois_de or ""
    entregues = 0
    while True:
        tamanho = LOTE_ITENS
        if limite_entidades is not None:
            tamanho = min(tamanho, limite_entidades - entregues)
        if tamanho <= 0:
            return
        consulta = filtro.aplicar(
            select(entidades.c.entidade, pedaco.label("pedaco"))
            .where(entidades.c.entidade > depois)
            .order_by(entidades.c.entidade)
            .limit(tamanho),
            cliente,
        )

        async def ler(conn: AsyncConnection, consulta: Select[Any] = consulta) -> Any:
            lote = (await conn.execute(consulta)).all()
            return lote

        lote = await db.num_passo(ler)
        for r in lote:
            for item in _itens_de(json.loads(r.pedaco or "null"), lista):
                yield {"entidade": r.entidade, **item}
        entregues += len(lote)
        if len(lote) < tamanho:
            return
        depois = lote[-1].entidade


async def fichas(
    db: Database,
    filtro: Filtro,
    depois_de: str | None = None,
    limite_entidades: int | None = None,
    cliente: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Um processo por vez, com o consolidado inteiro e as etiquetas (D-60): o pacote para
    entregar a uma IA ou trabalhar fora. ``versao`` (quando o consolidado mudou) volta com o
    que for devolvido, para saber se a análise foi feita sobre o dado atual."""
    depois = depois_de or ""
    entregues = 0
    while True:
        tamanho = LOTE_ITENS
        if limite_entidades is not None:
            tamanho = min(tamanho, limite_entidades - entregues)
        if tamanho <= 0:
            return
        consulta = filtro.aplicar(
            select(
                entidades.c.entidade,
                entidades.c.consolidado,
                entidades.c.fontes,
                entidades.c.mudou_em,
                entidades.c.atualizado_em,
            )
            .where(entidades.c.entidade > depois)
            .order_by(entidades.c.entidade)
            .limit(tamanho),
            cliente,
        )

        async def ler(conn: AsyncConnection, consulta: Select[Any] = consulta) -> Any:
            lote = (await conn.execute(consulta)).all()
            rotulos = await _rotulos(conn, [r.entidade for r in lote], cliente)
            return lote, rotulos

        lote, rotulos = await db.num_passo(ler)
        for r in lote:
            yield {
                "entidade": r.entidade,
                "versao": r.mudou_em or r.atualizado_em,
                "fontes": r.fontes,
                "etiquetas": rotulos.get(r.entidade, []),
                "consolidado": r.consolidado,
            }
        entregues += len(lote)
        if len(lote) < tamanho:
            return
        depois = lote[-1].entidade


class Gzip:
    """Compressão incremental (gzip) para respostas em streaming."""

    def __init__(self) -> None:
        self._z = zlib.compressobj(6, zlib.DEFLATED, 31)

    def parte(self, dados: bytes) -> bytes:
        return self._z.compress(dados)

    def fim(self) -> bytes:
        return self._z.flush()
