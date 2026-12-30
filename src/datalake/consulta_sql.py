"""Consulta SQL segura (D-75): SELECT livre sobre visões estáveis, no escopo do token.

Em vez de um filtro novo para cada pergunta, quem tem permissão escreve um ``SELECT``. A
segurança não depende de ler o SQL (reescrever SQL para impor escopo é frágil); vem do motor:

1. **Conexão própria, só leitura**: ``mode=ro`` no arquivo e ``PRAGMA query_only``. Não é a
   conexão da API; roda numa thread, com no máximo ``CONCORRENCIA`` consultas ao mesmo tempo.
2. **Visões temporárias da sessão** (``processos``, ``partes``, ``etiquetas``, ``eventos``,
   ``itens``): o contrato estável, independente das tabelas físicas. Para o leitor, elas já
   nascem filtradas pela carteira (tabela temporária com os CNJs que ele enxerga, D-64) e só
   com as etiquetas das visões dele. Contatos, brutos, auditoria e tokens não têm visão.
3. **Tabela interna sem nome** (D-270): o banco entra na conexão com um nome sorteado a cada
   consulta, e uma tabela vazia de mesmo nome fica na frente de cada interna. Quem escreve
   ``main.tokens`` ou ``tokens`` acha o vazio. É uma barreira que não depende da versão do
   SQLite, como o autorizador depende.
4. **Autorizador do SQLite** (``set_authorizer``): só ``SELECT``, leitura das visões (e das
   tabelas *por meio* delas), CTE, ``json_each``/``json_tree`` e uma lista fechada de funções.
   Tabela base, ``sqlite_master``, ``ATTACH``, ``PRAGMA``, ``load_extension`` e qualquer
   escrita são recusados pelo próprio SQLite ao preparar a consulta.
5. **Limites**: um comando por chamada, tempo (``set_progress_handler`` interrompe), linhas e
   bytes da resposta.
"""

# As visões são montadas com texto fixo deste módulo (nenhum valor do usuário entra no DDL;
# a carteira vai por parâmetro): S608 aqui é falso positivo.
# ruff: noqa: S608

from __future__ import annotations

import asyncio
import re
import secrets
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import compactado
from .auxiliar import Auxiliar, ao_lado
from .schema import ANO, NASCEU_EM, TRIBUNAL, UF, de_entidades

CONCORRENCIA = 2
MAX_BYTES = 20 * 1024 * 1024
# Nenhum texto montado pela consulta passa disto, e o SQLite do processo inteiro não passa do teto:
# ``printf('%.*c', 900000000, 'x')`` ocupava 1 GB antes de o tempo cortar (D-195).
MAX_TEXTO = 32 * 1024 * 1024
MEMORIA_SQLITE = 512 * 1024 * 1024

VISOES: dict[str, dict[str, Any]] = {
    "processos": {
        "descricao": "um por processo (CNJ), com a capa consolidada e o estado da ficha",
        "colunas": {
            "cnj": "número CNJ com máscara",
            "tribunal": "TJRN, TRF5... o da capa; sem ela, o do número",
            "justica_tr": "J.TR tirado do CNJ: 8.20 = TJRN, 4.05 = TRF5, 5.21 = TRT21",
            "ano": "ano do CNJ (AAAA), número",
            "uf": "estado, pelo CNJ; o TRT de dois estados diz os dois: AM ou RR",
            "nasceu_em": "instância de origem, pelo CNJ: 1, 2 ou 3 (tribunal superior)",
            "classe": "classe processual",
            "assunto": "primeiro assunto",
            "orgao_julgador": "vara ou órgão",
            "grau": "G1, G2...",
            "sistema": "onde tramita hoje: pje, eproc, esaj...",
            "instancia": "onde tramita hoje: 1º grau, 2º grau, 2º grau (turma recursal)...",
            "data_distribuicao": "AAAA-MM-DD",
            "valor_causa": "número",
            "segredo_justica": "0/1, quando a fonte informa",
            "fase": "Conhecimento, Sentenciado, Recursal, Transitado, Cumprimento de Sentença ou "
            "Execução",
            "situacao": "Em andamento, Suspenso ou Arquivado",
            "desfecho": "da última sentença: procedente, improcedente, acordo...",
            "sentenca_revista": "o que o recurso fez com ela: mantida, reformada...",
            "vencedor": "quem ganhou: parte autora, parte ré, em parte, acordo, sem vencedor ou "
            "a conferir",
            "classe_original": "a do começo, pela tabela do CNJ",
            "ultimo_marco": "citacao, sentenca, transito...",
            "ultimo_marco_data": "AAAA-MM-DD",
            "ultimo_andamento": "data do andamento ou publicação mais novo",
            "conflitos": "quantos campos com fontes divergentes",
            "fontes": "JSON: fontes que contribuíram",
            "minima": "1 se só há a ficha mínima (descoberta)",
            "atualizado_em": "quando a ficha foi consolidada (UTC)",
            "mudou_em": "quando o conteúdo da ficha mudou (UTC)",
            "resumo": "JSON: campos, indicadores, contagens, últimos (D-28)",
            "ficha": "JSON: o consolidado inteiro (pesado: use json_extract)",
        },
    },
    "partes": {
        "descricao": "pessoas e advogados de cada processo (D-57)",
        "colunas": {
            "cnj": "processo",
            "chave": "cpf:..., cnpj:..., oab:UF123 (nula se só há nome)",
            "papel": "parte, advogado ou busca",
            "polo": "ativo, passivo ou outros",
            "nome": "como aparece",
            "documento": "CPF/CNPJ só dígitos, quando há",
            "representa": "advogado: nome da parte que representa",
            "outras_oabs": "advogado: OABs de outras UFs do mesmo advogado, por vírgula (PB1,CE2)",
        },
    },
    "etiquetas": {
        "descricao": "etiquetas dos processos (leitor: só as das visões dele)",
        "colunas": {"cnj": "processo", "etiqueta": "rótulo"},
    },
    "eventos": {
        "descricao": "trilha do que mudou (D-66)",
        "colunas": {
            "id": "cursor crescente",
            "quando": "AAAA-MM-DD HH:MM:SS (UTC)",
            "tipo": "processo_novo, campo_mudou, itens_novos, pessoa_entrou, varredura...",
            "cnj": "processo, se o evento é de um",
            "pessoa": "chave da pessoa, se é de uma",
            "detalhes": "JSON",
        },
    },
    "itens": {
        "descricao": "cada item das listas da ficha: andamentos, publicações, documentos...",
        "colunas": {
            "cnj": "processo",
            "lista": "nome da lista (movimentos, publicacoes, documentos, partes...)",
            "item": "JSON do item (json_extract(item, '$.descricao'))",
        },
    },
}

EXEMPLOS = [
    "SELECT tribunal, classe, count(*) n FROM processos GROUP BY 1, 2 ORDER BY n DESC",
    "SELECT p.cnj, p.valor_causa FROM processos p JOIN partes a ON a.cnj = p.cnj "
    "WHERE a.chave = 'oab:RN12345' AND p.ultimo_marco = 'sentenca'",
    "SELECT cnj, json_extract(item, '$.descricao') FROM itens "
    "WHERE lista = 'movimentos' AND json_extract(item, '$.descricao') LIKE '%penhora%'",
    "SELECT tipo, count(*) FROM eventos WHERE quando >= date('now', '-7 day') GROUP BY tipo",
]

_FUNCOES = frozenset(
    [
        "abs",
        "avg",
        "count",
        "group_concat",
        "max",
        "min",
        "sum",
        "total",
        "coalesce",
        "ifnull",
        "iif",
        "nullif",
        "instr",
        "length",
        "lower",
        "upper",
        "ltrim",
        "rtrim",
        "trim",
        "replace",
        "substr",
        "substring",
        "round",
        "date",
        "time",
        "datetime",
        "julianday",
        "strftime",
        "unixepoch",
        "json",
        "json_extract",
        "json_array",
        "json_object",
        "json_array_length",
        "json_type",
        "json_valid",
        "json_group_array",
        "json_group_object",
        "json_quote",
        "->",
        "->>",
        "like",
        "glob",
        "printf",
        "format",
        "typeof",
        "sign",
        "char",
        "unicode",
        "concat",
        "concat_ws",
        "row_number",
        "rank",
        "dense_rank",
        "percent_rank",
        "cume_dist",
        "ntile",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "nth_value",
        "cast",
    ]
)
_TABELAS_FUNCAO = frozenset({"json_each", "json_tree"})
# O catálogo do SQLite tem nome reservado: não dá para pôr uma tabela vazia na frente dele.
_CATALOGO = re.compile(r"\b(sqlite|pragma)_", re.IGNORECASE)


# Toda visão tem WHERE que lê uma coluna. Sem ele, ``count(*)`` sobre a visão é achatado pelo
# SQLite numa leitura sem coluna e sem origem, igual a ``count(*)`` direto na tabela interna,
# que o autorizador recusa. ``typeof()`` não é otimizado para fora.
def _sempre(coluna: str) -> str:
    return f" WHERE typeof({coluna}) <> ''"


def _carteira(com_escopo: bool, coluna: str) -> str:
    if com_escopo:
        return f" WHERE {coluna} IN (SELECT entidade FROM temp._carteira)"
    return _sempre(coluna)


FICHA = compactado.sql_em_texto("e.consolidado")


def _ddl(base: str, com_escopo: bool) -> list[str]:
    def campo(nome: str) -> str:
        return f"json_extract(e.resumo, '$.campos.{nome}')"

    eventos_escopo = (
        # Evento com dono (pedido de um cliente, D-108) não entra na visão de leitor nenhum.
        " WHERE ev.cliente IS NULL AND (ev.entidade IN (SELECT entidade FROM temp._carteira)"
        f" OR (ev.entidade IS NULL AND ev.pessoa IN (SELECT v.chave FROM {base}.vinculos v"
        " WHERE v.entidade IN (SELECT entidade FROM temp._carteira))))"
        if com_escopo
        else _sempre("ev.tipo")
    )
    etiquetas_escopo = (
        " WHERE t.entidade IN (SELECT entidade FROM temp._carteira)"
        " AND t.etiqueta IN (SELECT etiqueta FROM temp._etiquetas)"
        if com_escopo
        else _sempre("t.etiqueta")
    )
    return [
        "CREATE TEMP TABLE _carteira (entidade TEXT PRIMARY KEY)",
        "CREATE TEMP TABLE _etiquetas (etiqueta TEXT PRIMARY KEY)",
        "CREATE TEMP VIEW processos AS SELECT e.entidade AS cnj, "
        f"{de_entidades(TRIBUNAL, 'e')} AS tribunal, {de_entidades(UF, 'e')} AS uf, "
        f"{de_entidades(NASCEU_EM, 'e')} AS nasceu_em, {de_entidades(ANO, 'e')} AS ano, "
        "CASE WHEN e.entidade GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9].*' "
        "THEN substr(e.entidade, 17, 4) END AS justica_tr, "
        f"{campo('classe')} AS classe, "
        f"json_extract({FICHA}, '$.campos.assuntos.valor[0]') AS assunto, "
        f"{campo('orgao_julgador')} AS orgao_julgador, {campo('grau')} AS grau, "
        f"substr({campo('data_distribuicao')}, 1, 10) AS data_distribuicao, "
        f"{campo('valor_causa')} AS valor_causa, {campo('segredo_justica')} AS segredo_justica, "
        "json_extract(e.resumo, '$.tramitacao.sistema') AS sistema, "
        "json_extract(e.resumo, '$.tramitacao.instancia') AS instancia, "
        + "".join(
            f"json_extract(e.resumo, '$.indicadores.{nome}.valor') AS {nome}, "
            for nome in ("fase", "situacao", "desfecho", "sentenca_revista", "vencedor")
        )
        + "json_extract(e.resumo, '$.classes.original.nome') AS classe_original, "
        "json_extract(e.resumo, '$.ultimo_marco.marco') AS ultimo_marco, "
        "json_extract(e.resumo, '$.ultimo_marco.data') AS ultimo_marco_data, "
        "e.ultimo_evento AS ultimo_andamento, e.conflitos AS conflitos, "
        "json(e.fontes) AS fontes, json(e.fontes) = '[\"descoberta\"]' AS minima, "
        "datetime(e.atualizado_em, 'unixepoch') AS atualizado_em, "
        "datetime(e.mudou_em, 'unixepoch') AS mudou_em, "
        f"e.resumo AS resumo, {FICHA} AS ficha FROM {base}.entidades e"
        + _carteira(com_escopo, "e.entidade"),
        "CREATE TEMP VIEW partes AS SELECT v.entidade AS cnj, v.chave, v.papel, v.polo, "
        "v.nome, v.documento, v.representa, (SELECT group_concat(DISTINCT substr(o.chave, 5)) "
        f"FROM {base}.vinculos o WHERE o.entidade = v.entidade AND o.principal = v.chave "
        "AND o.chave LIKE 'oab:%') "
        f"AS outras_oabs FROM {base}.vinculos v"
        + _carteira(com_escopo, "v.entidade")
        + " AND v.principal IS NULL",
        "CREATE TEMP VIEW etiquetas AS SELECT t.entidade AS cnj, t.etiqueta "
        f"FROM {base}.etiquetas t" + etiquetas_escopo,
        "CREATE TEMP VIEW eventos AS SELECT ev.id, datetime(ev.quando, 'unixepoch') AS quando, "
        f"ev.tipo, ev.entidade AS cnj, ev.pessoa, ev.detalhes FROM {base}.eventos ev"
        + eventos_escopo,
        "CREATE TEMP VIEW itens AS SELECT e.entidade AS cnj, l.key AS lista, i.value AS item "
        f"FROM {base}.entidades e, json_each({FICHA}, '$.listas') l, json_each(l.value) i"
        + _carteira(com_escopo, "e.entidade"),
    ]


def _autorizador(
    acao: int, a1: str | None, a2: str | None, banco: str | None, origem: str | None
) -> int:
    ok, nao = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY
    if acao == sqlite3.SQLITE_SELECT or acao == sqlite3.SQLITE_RECURSIVE:
        return ok
    if acao == sqlite3.SQLITE_READ:
        if origem in VISOES:  # a tabela é lida por dentro de uma visão nossa
            return ok
        if banco == "temp" and a1 in VISOES:
            return ok
        if banco is None or a1 in _TABELAS_FUNCAO:  # CTE e json_each/json_tree
            return ok
        return nao
    if acao == sqlite3.SQLITE_FUNCTION:
        if a2 == "abrir":  # só por dentro das nossas visões
            return ok if origem in VISOES else nao
        return ok if (a2 or "").lower() in _FUNCOES else nao
    return nao


class ConsultaInvalida(ValueError):
    pass


@dataclass
class Escopo:
    carteira: list[str] | None  # None: vê tudo (ia, curador)
    etiquetas: list[str]


def _abrir(arquivo: Path, escopo: Escopo, prazo: float) -> sqlite3.Connection:
    # Vazio de propósito: quem escreve ``main.`` não acha nada.
    conn = sqlite3.connect("file::memory:", uri=True, check_same_thread=False)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_TEXTO)
    conn.execute(f"PRAGMA hard_heap_limit = {MEMORIA_SQLITE}")
    conn.execute("PRAGMA temp_store = MEMORY")
    compactado.registrar(conn, Auxiliar(ao_lado(arquivo)).ficha)
    base = "b" + secrets.token_hex(16)
    conn.execute(f"ATTACH DATABASE ? AS {base}", (f"file:{arquivo}?mode=ro",))
    internas = conn.execute(
        f"SELECT name FROM {base}.sqlite_master WHERE type IN ('table', 'view')"
    )
    for (nome,) in internas.fetchall():
        if nome not in VISOES and not nome.startswith("sqlite_"):
            conn.execute(f'CREATE TEMP TABLE "{nome}" (vazia)')
    for comando in _ddl(base, escopo.carteira is not None):
        conn.execute(comando)
    if escopo.carteira is not None:
        conn.executemany("INSERT INTO temp._carteira VALUES (?)", ((e,) for e in escopo.carteira))
        conn.executemany("INSERT INTO temp._etiquetas VALUES (?)", ((e,) for e in escopo.etiquetas))
    conn.execute("PRAGMA query_only = ON")
    conn.set_authorizer(_autorizador)
    conn.set_progress_handler(lambda: 1 if time.monotonic() > prazo else 0, 1_000)
    return conn


def _executar(
    arquivo: Path, sql: str, escopo: Escopo, limite: int, segundos: float
) -> dict[str, Any]:
    inicio = time.monotonic()
    prazo = inicio + segundos
    conn = _abrir(arquivo, escopo, prazo)
    try:
        try:
            cursor = conn.execute(sql)
        except sqlite3.ProgrammingError as exc:
            raise ConsultaInvalida(f"um comando por vez: {exc}") from exc
        if cursor.description is None:
            raise ConsultaInvalida("só SELECT")
        colunas = [d[0] for d in cursor.description]
        linhas: list[list[Any]] = []
        tamanho = 0
        truncado = False
        for linha in cursor:  # uma por vez: 500 linhas largas de uma vez não cabem na memória
            tamanho += sum(len(v) if isinstance(v, str | bytes) else 8 for v in linha)
            if len(linhas) == limite or tamanho > MAX_BYTES:
                truncado = True
                break
            linhas.append([v.hex() if isinstance(v, bytes) else v for v in linha])
        return {
            "colunas": colunas,
            "linhas": linhas,
            "total": len(linhas),
            "truncado": truncado,
            "ms": round((time.monotonic() - inicio) * 1000),
        }
    except (MemoryError, sqlite3.DataError) as exc:  # "string or blob too big"
        raise ConsultaInvalida(
            "a consulta usa memória demais: monte textos menores, agregue ou restrinja"
        ) from exc
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise ConsultaInvalida(f"passou de {segundos:g} s: restrinja ou agregue") from exc
        raise ConsultaInvalida(str(exc)) from exc
    except sqlite3.DatabaseError as exc:  # inclui "not authorized" / "access ... prohibited"
        raise ConsultaInvalida(f"{exc}. Use só as visões de /v1/consultas/esquema") from exc
    finally:
        conn.close()


class CotaEsgotada(Exception):
    """Uma consulta por token de cada vez e um teto por dia (D-77): vira 429."""


class ConsultaSql:
    def __init__(
        self, arquivo: Path | None, limite_linhas: int, segundos: float, por_dia: int = 0
    ) -> None:
        self.arquivo = arquivo
        self.limite_linhas = limite_linhas
        self.segundos = segundos
        self.por_dia = por_dia  # 0 = sem teto diário
        self._vagas = asyncio.Semaphore(CONCORRENCIA)
        self._rodando: set[str] = set()
        self._dia = ""
        self._contagem: dict[str, int] = {}

    def _reservar(self, quem: str | None) -> None:
        if quem is None:  # curador: sem cota
            return
        if quem in self._rodando:
            raise CotaEsgotada("já há uma consulta deste token em andamento; espere ela terminar")
        hoje = time.strftime("%Y-%m-%d", time.gmtime())
        if hoje != self._dia:
            self._dia, self._contagem = hoje, {}
        if self.por_dia and self._contagem.get(quem, 0) >= self.por_dia:
            raise CotaEsgotada(f"teto de {self.por_dia} consultas por dia para este token")
        self._contagem[quem] = self._contagem.get(quem, 0) + 1
        self._rodando.add(quem)

    async def executar(
        self, sql: str, escopo: Escopo, limite: int | None, quem: str | None = None
    ) -> dict[str, Any]:
        """``quem``: impressão do token, para a cota; ``None`` (curador) não tem cota."""
        if self.arquivo is None:
            raise ConsultaInvalida("consulta SQL só existe com o banco SQLite em arquivo")
        texto = sql.strip().rstrip(";").strip()
        if not texto:
            raise ConsultaInvalida("SQL vazio")
        if _CATALOGO.search(texto):
            raise ConsultaInvalida(
                "o catálogo do SQLite não abre; veja as visões em /v1/consultas/esquema"
            )
        n = min(limite or self.limite_linhas, self.limite_linhas)
        self._reservar(quem)
        try:
            async with self._vagas:
                return await asyncio.to_thread(
                    _executar, self.arquivo, texto, escopo, n, self.segundos
                )
        finally:
            self._rodando.discard(quem or "")


def esquema() -> dict[str, Any]:
    return {"visoes": VISOES, "exemplos": EXEMPLOS, "funcoes": sorted(_FUNCOES)}


def permitido(rotulo: str, papel: str, autorizados: Iterable[str]) -> bool:
    """Curador sempre; os demais pelo rótulo do token (``ia``, ``leitor@cliente``,
    ``leitor@*``) listado em ``DATALAKE_CONSULTA_SQL``."""
    if papel == "curador":
        return True
    lista = {a.strip() for a in autorizados if a.strip()}
    return rotulo in lista or (papel == "leitor" and "leitor@*" in lista)
