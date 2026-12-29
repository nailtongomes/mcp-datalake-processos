"""Telemetria pública e melhorias sugeridas (D-41).

Um retrato do serviço que qualquer agente (seu ou de fora) pode ler para achar falhas e propor
melhorias, sem token. Só vai para cá o que é **agregado**: contagens, tempos, nomes de fonte,
tipo, motor e script, motivos de pendência. Nunca conteúdo, CNJ, nome de parte, mensagem de
erro de script (pode citar dado) ou texto de sinal. O detalhe fica nas rotas com token (``ia``).

``melhorias()`` transforma o retrato numa lista priorizada do que fazer, cada item com a
evidência e a rota onde agir. É uma função pura sobre o retrato: fácil de testar e de evoluir.
"""

from __future__ import annotations

import re
import shutil
import time
from collections import Counter, defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Integer, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import (
    __version__,
    backup,
    contatos,
    crescimento,
    eficiencia,
    estados,
    memoria,
    pedidos,
    pessoas,
    remoto,
)
from .biblioteca import DEFEITO, Biblioteca
from .config import Settings
from .leitura import ARQUIVADA_DIAS, VELHA_DIAS, captura_que_conta, fora_da_descoberta
from .schema import (
    ARQUIVADO,
    COM_CONFLITO,
    auditoria,
    brutos,
    compartilhamentos,
    entidades,
    grupos,
    guardados,
    indexado,
    limpos,
    sinais,
    so_os,
)

DIA = 86_400
HORA = 3_600
GRAVIDADES = ("alta", "media", "baixa")
_DIGITOS = re.compile(r"\d")
# Rotas que os robôs usam: recusa nelas é captura perdida.
ROTAS_ROBO = ("/v1/brutos", "/v1/brutos:lote", "/v1/pedidos:reservar")
_ROTAS_503 = ("/ready", "/v1/telemetria")
# Fora do tempo de resposta (D-113): espera longa, exportação e ensaio demoram por natureza, e o
# /mcp já aparece nas rotas que ele chama por dentro.
_SEM_TEMPO = (
    "/v1/pedidos:reservar",
    "/v1/analises/",
    "/v1/pendencias/exportar",
    "/v1/testes/",
    "/v1/propostas",
    "/v1/reanalises",
    "/v1/biblioteca/",
    "/v1/consultas",
    "/v1/telemetria",
    "/v1/indicadores/sem-regra",  # lê a base toda, por até 45 s
)
# Consulta lenta vira problema anotado (D-229). Pacote para baixar demora por natureza.
_PACOTES = (
    "/v1/operacao/grupos/",
    "/v1/operacao/kit",
    "/v1/operacao/lote",
    "/v1/operacao/reparo/",
)
LENTA_MS, LENTA_VEZES = 1_000, 5  # passou disto, tantas vezes em uma hora
VENCE_EM_DIAS = 14
MOTIVOS_SCRIPT = ("excecao", "timeout", "schema_invalido", "ambiguo", "entidade_divergente")
MOTIVOS_FORMATO = ("sem_script", "sem_schema")


def mascarar(texto: str, limite: int = 120) -> str:
    """Mensagem de erro segura para publicar: sem dígitos (CNJ, CPF, OAB) e curta."""
    return _DIGITOS.sub("9", texto)[:limite]


# Alertas de consumo (D-55): só observação; o limite é opcional.
MEMORIA_AVISO, MEMORIA_CRITICA = 80, 92  # % do limite do contêiner, sem o cache de arquivos
DISCO_CRITICO = 1024**3  # abaixo de 1 GB livre, a próxima falha é por espaço
PICO_ALERTA = 600  # requisições por minuto de um token
FALHAS_ALERTA = 50


@dataclass
class _Rota:
    n: int = 0
    soma_ms: float = 0.0
    max_ms: float = 0.0
    status: Counter[str] = field(default_factory=Counter)
    lentas: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=LENTA_VEZES))
    anotada_em: float = 0.0


@dataclass
class _Consumo:
    """Uso de um token (D-55): total, por minuto e de onde veio."""

    papel: str
    rotulo: str  # papel ou leitor@cliente: só na rota de quem opera, nunca na pública
    n: int = 0
    minuto: int = 0
    n_minuto: int = 0
    pico_minuto: int = 0
    barrados: int = 0
    ips: Counter[str] = field(default_factory=Counter)


class Medidor:
    """Contadores HTTP em memória desde a subida do processo (zeram no restart)."""

    def __init__(self) -> None:
        self.iniciado_em = time.time()
        self.rotas: dict[str, _Rota] = defaultdict(_Rota)
        self.recusas: Counter[tuple[str, str]] = Counter()
        self.tokens: dict[str, _Consumo] = {}
        self.falhas: Counter[str] = Counter()  # token inválido, por IP
        self.enderecos: Counter[bool] = Counter()
        self.endereco_visto = ""
        self.ultimas: deque[tuple[float, bool]] = deque(maxlen=2_000)  # (ms, erro interno)

    def consumo(self, ident: Any, ip: str, agora: float | None = None) -> int:
        """Conta uma requisição autenticada; devolve quantas o token fez neste minuto."""
        c = self.tokens.get(ident.impressao)
        if c is None:
            c = self.tokens[ident.impressao] = _Consumo(ident.papel, ident.rotulo)
        minuto = int((agora or time.time()) // 60)
        if minuto != c.minuto:
            c.minuto, c.n_minuto = minuto, 0
        c.n += 1
        c.n_minuto += 1
        c.pico_minuto = max(c.pico_minuto, c.n_minuto)
        if ip in c.ips or len(c.ips) < 20:  # teto contra IP variado
            c.ips[ip] += 1
        return c.n_minuto

    def endereco(self, certo: bool, visto: str) -> None:
        """Se o endereço que o proxy entregou é o que a Cloudflare disse ser o do visitante."""
        self.enderecos[certo] += 1
        if not certo:
            self.endereco_visto = visto

    @property
    def endereco_errado(self) -> str:
        """O endereço que chega no lugar do certo: o limite junta todos, ou aceita o que quem
        chama escrever (D-246). Vazio, se está tudo bem."""
        errou = self.enderecos[False] >= 20 and self.enderecos[False] > self.enderecos[True]
        return self.endereco_visto if errou else ""

    def barrado(self, ident: Any) -> None:
        if c := self.tokens.get(ident.impressao):
            c.barrados += 1

    def falha_autenticacao(self, ip: str) -> None:
        if ip in self.falhas or len(self.falhas) < 500:
            self.falhas[ip] += 1

    def consumo_por_papel(self) -> list[dict[str, Any]]:
        """Agregado público: sem token, cliente nem IP."""
        papeis: dict[str, dict[str, Any]] = {}
        for c in self.tokens.values():
            p = papeis.setdefault(
                c.papel, {"papel": c.papel, "tokens": 0, "n": 0, "pico_minuto": 0, "barrados": 0}
            )
            p["tokens"] += 1
            p["n"] += c.n
            p["pico_minuto"] = max(p["pico_minuto"], c.pico_minuto)
            p["barrados"] += c.barrados
        return sorted(papeis.values(), key=lambda p: -p["n"])

    def consumo_detalhado(self) -> dict[str, Any]:
        """Por token (impressão, nunca o token) e IPs: só para quem opera (papel ia)."""
        return {
            "desde": _iso(self.iniciado_em),
            "tokens": [
                {
                    "token": impressao,
                    "quem": c.rotulo,
                    "n": c.n,
                    "pico_minuto": c.pico_minuto,
                    "barrados": c.barrados,
                    "ips": dict(c.ips.most_common(5)),
                }
                for impressao, c in sorted(self.tokens.items(), key=lambda kv: -kv[1].n)
            ],
            "falhas_autenticacao": dict(self.falhas.most_common(20)),
        }

    def registrar(self, metodo: str, rota: str, status: int, ms: float) -> None:
        r = self.rotas[f"{metodo} {rota}"]
        r.n += 1
        r.soma_ms += ms
        r.max_ms = max(r.max_ms, ms)
        r.status[f"{status // 100}xx"] += 1
        if rota.startswith("/v1/") and not rota.startswith(_SEM_TEMPO):
            self.ultimas.append((ms, status >= 500))

    def lenta(
        self, metodo: str, rota: str, status: int, ms: float, agora: float | None = None
    ) -> dict[str, Any] | None:
        """O que anotar em Problemas quando uma consulta passa de um segundo pela quinta vez em uma
        hora. Uma vez por dia e por rota, e só a rota declarada: o endereço pedido pode ter CNJ."""
        if metodo != "GET" or ms <= LENTA_MS or status >= 500 or not rota.startswith("/v1/"):
            return None
        if rota.startswith((*_SEM_TEMPO, *_PACOTES)):
            return None
        agora = time.time() if agora is None else agora
        r = self.rotas[f"{metodo} {rota}"]
        r.lentas.append((agora, ms))
        if len(r.lentas) < LENTA_VEZES or agora - r.lentas[0][0] > HORA:
            return None
        if agora - r.anotada_em < DIA:
            return None
        r.anotada_em = agora
        tempos = [t for _, t in r.lentas]
        return {
            "rota": f"{metodo} {rota}",
            "vezes": len(tempos),
            "em_minutos": round((agora - r.lentas[0][0]) / 60),
            "media_ms": round(sum(tempos) / len(tempos)),
            "pior_ms": round(max(tempos)),
        }

    def recusa(self, rota: str, motivo: str) -> None:
        chave = (rota, mascarar(motivo))
        if chave in self.recusas or len(self.recusas) < 500:  # teto contra lixo variado
            self.recusas[chave] += 1

    def recentes(self) -> dict[str, Any]:
        """Tempo de resposta das últimas requisições: a média desde a subida esconde a piora."""
        tempos = [ms for ms, _ in self.ultimas]
        n = len(tempos)
        return {
            "n": n,
            "p50_ms": _percentil(tempos, 0.5),
            "p95_ms": _percentil(tempos, 0.95),
            "erros_pct": round(100 * sum(e for _, e in self.ultimas) / n, 2) if n else None,
        }

    def retrato(self) -> dict[str, Any]:
        rotas = [
            {
                "rota": nome,
                "n": r.n,
                "media_ms": round(r.soma_ms / r.n, 1) if r.n else 0,
                "max_ms": round(r.max_ms, 1),
                **dict(r.status),
            }
            for nome, r in sorted(self.rotas.items(), key=lambda kv: -kv[1].n)
        ]
        recusas = [
            {"rota": rota, "motivo": motivo, "n": n}
            for (rota, motivo), n in self.recusas.most_common(30)
        ]
        return {
            "desde": _iso(self.iniciado_em),
            "rotas": rotas[:40],
            "recusas": recusas,
            "recentes": self.recentes(),
            "consumo": self.consumo_por_papel(),
            "falhas_autenticacao": sum(self.falhas.values()),
        }


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds")


def _percentil(valores: list[float], p: float) -> float | None:
    if not valores:
        return None
    ordenados = sorted(valores)
    i = min(len(ordenados) - 1, round(p * (len(ordenados) - 1)))
    return round(ordenados[i], 1)


async def que_muda_devagar(conn: AsyncConnection, agora: float) -> dict[str, Any]:
    """O que lê tabelas inteiras e quase não muda de uma hora para outra: quem chama guarda por
    alguns minutos e passa para ``coletar``."""
    return {
        "atualidade": await atualidade(conn, agora),
        "pessoas": {**await pessoas.contagem(conn), **await contatos.contagem(conn)},
        "leituras": await crescimento.em_uso(conn),
        "tamanhos": await crescimento.historico(conn),
        "guardados": await conn.scalar(select(func.count()).select_from(guardados)) or 0,
    }


async def atualidade(conn: AsyncConnection, agora: float) -> dict[str, int]:
    """Quantas fichas foram vistas no tribunal dentro do prazo: 30 dias, ou 180 se o processo está
    arquivado (D-113, D-291)."""
    e, b = entidades.c, brutos.c
    total = await conn.scalar(
        select(func.count()).select_from(entidades).where(*fora_da_descoberta())
    )
    # Uma leitura só de ``brutos``, e a ficha só quando o prazo depende dela: em 100 mil processos,
    # 420 ms, contra 690 com ``em_dia_desde``.
    vistas = (
        select(b.entidade, func.max(b.visto_em).label("em"))
        .where(b.visto_em >= agora - ARQUIVADA_DIAS * DIA, *captura_que_conta())
        .group_by(b.entidade)
        .subquery()
    )
    guardado = select(indexado(ARQUIVADO)).where(e.entidade == vistas.c.entidade).scalar_subquery()
    em_dia = await conn.scalar(
        select(func.count())
        .select_from(vistas)
        .where(or_(vistas.c.em >= agora - VELHA_DIAS * DIA, guardado))
    )
    return {"total": total or 0, "em_dia": min(em_dia or 0, total or 0)}


async def coletar(
    conn: AsyncConnection,
    settings: Settings,
    biblioteca: Biblioteca,
    medidor: Medidor | None = None,
    agora: float | None = None,
    devagar: dict[str, Any] | None = None,
) -> dict[str, Any]:
    agora = time.time() if agora is None else agora
    devagar = devagar or await que_muda_devagar(conn, agora)
    desde = agora - DIA
    semana = agora - 8 * DIA  # 7 dias completos antes das últimas 24 h

    # Volume das últimas 24 h por motor, fonte, tipo e estado.
    por_motor: dict[str, Counter[str]] = defaultdict(Counter)
    por_fonte_tipo: Counter[tuple[str, str]] = Counter()
    estados_24h: Counter[str] = Counter()
    linhas = await conn.execute(
        select(brutos.c.motor, brutos.c.fonte, brutos.c.tipo, brutos.c.estado, func.count())
        .where(brutos.c.recebido_em >= desde)
        .group_by(brutos.c.motor, brutos.c.fonte, brutos.c.tipo, brutos.c.estado)
    )
    for motor, fonte, tipo, estado, n in linhas.all():
        por_motor[motor or fonte][estado] += n
        por_fonte_tipo[(fonte, tipo)] += n
        estados_24h[estado] += n

    # Base: média diária por motor nos 7 dias anteriores.
    base = {
        (motor or fonte): n / 7
        for motor, fonte, n in (
            await conn.execute(
                select(brutos.c.motor, brutos.c.fonte, func.count())
                .where(brutos.c.recebido_em >= semana, brutos.c.recebido_em < desde)
                .group_by(brutos.c.motor, brutos.c.fonte)
            )
        ).all()
    }
    motores = []
    for nome in sorted(set(por_motor) | set(base)):
        c = por_motor.get(nome, Counter())
        processados = sum(
            n for e, n in c.items() if e not in (estados.RECEBIDO, estados.CLASSIFICANDO)
        )
        motores.append(
            {
                "motor": nome,
                "recebidos_24h": sum(c.values()),
                "media_diaria_7d": round(base.get(nome, 0.0), 1),
                "limpos": c[estados.LIMPO],
                "sem_mudanca": c[estados.SEM_MUDANCA],
                "pendentes": sum(c[e] for e in estados.PENDENTES),
                "descartados": c[estados.DESCARTADO],
                "processados": processados,
            }
        )

    por_hora = [0] * 24
    hora_col = cast((brutos.c.recebido_em - desde) / HORA, Integer).label("hora")
    for hora, n in (
        await conn.execute(
            select(hora_col, func.count()).where(brutos.c.recebido_em >= desde).group_by(hora_col)
        )
    ).all():
        if hora is not None and 0 <= int(hora) < 24:
            por_hora[int(hora)] += n

    # Esteira: fila e latência (do recebimento ao fim da classificação).
    # A idade só se houver fila: juntas, o SQLite lê a tabela toda para achar a mais antiga.
    na_fila = brutos.c.estado.in_((estados.RECEBIDO, estados.CLASSIFICANDO))
    fila = await conn.scalar(select(func.count()).select_from(brutos).where(na_fila)) or 0
    mais_antigo = None
    if fila:
        # Captura antiga que voltou para ser relida já teve o destino dela: não está esperando.
        mais_antigo = await conn.scalar(
            select(func.min(brutos.c.recebido_em)).where(na_fila, brutos.c.processado_em.is_(None))
        )
    tempos = [
        float(t)
        for t in (
            await conn.execute(
                select(brutos.c.processado_em - brutos.c.recebido_em)
                # Só a primeira leitura: na releitura, a conta daria a idade da captura (D-203).
                .where(brutos.c.processado_em >= desde, brutos.c.tentativas <= 1)
                .order_by(brutos.c.processado_em.desc())
                .limit(5000)
            )
        ).scalars()
        if t is not None
    ]
    processados_24h = sum(
        n for e, n in estados_24h.items() if e not in (estados.RECEBIDO, estados.CLASSIFICANDO)
    )
    automaticos = int(
        (
            await conn.execute(
                select(func.count()).where(
                    brutos.c.recebido_em >= desde, brutos.c.primeira_passagem == 1
                )
            )
        ).scalar_one()
    )

    # Pendências: grupos abertos com o número de itens parados. Sem mensagem de erro.
    itens_por_grupo = dict(
        (
            await conn.execute(
                select(brutos.c.grupo_id, func.count())
                .where(brutos.c.estado.in_(estados.PENDENTES), brutos.c.grupo_id.is_not(None))
                .group_by(brutos.c.grupo_id)
            )
        ).all()
    )
    abertos = []
    for g in (
        await conn.execute(select(grupos).where(grupos.c.estado == estados.GRUPO_ABERTO))
    ).all():
        abertos.append(
            {
                "grupo": g.id,
                "tipo": g.tipo,
                "fonte": g.fonte,
                "motor": g.motor,
                "formato": g.formato,
                "assinatura": g.assinatura[:12],
                "motivo": g.motivo,
                "itens": itens_por_grupo.get(g.id, 0),
                "reaberturas": g.reaberturas,
                "primeiro_visto": _iso(g.primeiro_visto),
                "ultimo_visto": _iso(g.ultimo_visto),
            }
        )
    abertos.sort(key=lambda g: (-g["itens"], g["grupo"]))
    por_motivo: Counter[str] = Counter()
    for item in abertos:
        por_motivo[item["motivo"]] += item["itens"]

    # Scripts: como cada versão se saiu nas últimas 24 h.
    scripts_24h = [
        {"script": f"{nome}@{versao}", "estado": estado, "n": n}
        for nome, versao, estado, n in (
            await conn.execute(
                select(brutos.c.script, brutos.c.script_versao, brutos.c.estado, func.count())
                .where(brutos.c.processado_em >= desde, brutos.c.script.is_not(None))
                .group_by(brutos.c.script, brutos.c.script_versao, brutos.c.estado)
            )
        ).all()
    ]

    acoes_24h = dict(
        (
            await conn.execute(
                select(auditoria.c.acao, func.count())
                .where(auditoria.c.quando >= desde)
                .group_by(auditoria.c.acao)
            )
        ).all()
    )
    # O ``|| ''`` manda o SQLite começar pela data: pelo índice do tipo, leria a tabela toda.
    do_dia = limpos.c.tipo.concat("").label("do_dia")
    publicados = {
        tipo: n
        for tipo, n in await conn.execute(
            select(do_dia, func.count()).where(limpos.c.publicado_em >= desde).group_by(do_dia)
        )
    }
    descoberta = {**await _descoberta(conn, agora), "pessoas": devagar["pessoas"]}
    # Uma conta por índice: juntas, passariam por todas as fichas.
    total = select(func.count()).select_from(entidades)
    total_entidades = await conn.scalar(total) or 0
    com_conflito = await conn.scalar(total.where(so_os(COM_CONFLITO))) or 0
    atualizadas = await conn.scalar(total.where(entidades.c.atualizado_em >= desde)) or 0
    sinais_abertos = {
        categoria: n
        for categoria, n in (
            await conn.execute(
                select(sinais.c.categoria, func.count())
                .where(sinais.c.estado == "aberto")
                .group_by(sinais.c.categoria)
            )
        ).all()
    }
    fila_pedidos = await pedidos.resumo(conn)
    vence = compartilhamentos.c.expira
    tokens_vencendo = await conn.scalar(
        select(func.count())
        .select_from(compartilhamentos)
        .where(
            compartilhamentos.c.revogado == 0, vence > agora, vence <= agora + VENCE_EM_DIAS * DIA
        )
    )

    retrato: dict[str, Any] = {
        "servico": {
            "versao": __version__,
            "agora": _iso(agora),
            "scripts": sorted(f"{s.nome}@{s.versao}" for s in biblioteca.scripts.values()),
            "schemas": len(biblioteca.schemas),
            "scripts_sobrepostos": biblioteca.sobreposicoes,
            "robos_dias_uteis": settings.robos_dias_uteis,
        },
        "volume_24h": {
            "recebidos": sum(estados_24h.values()),
            "por_estado": dict(estados_24h),
            "por_hora": por_hora,
            "por_fonte_tipo": [
                {"fonte": f, "tipo": t, "n": n} for (f, t), n in por_fonte_tipo.most_common(50)
            ],
            "publicados_por_tipo": publicados,
        },
        "motores": motores,
        "esteira": {
            "na_fila": fila,
            "mais_antigo_seconds": round(agora - mais_antigo) if mais_antigo else 0,
            "latencia_p50_seconds": _percentil(tempos, 0.5),
            "latencia_p95_seconds": _percentil(tempos, 0.95),
            "latencia_de": len(tempos),
            "sem_intervencao_pct": (
                round(100 * automaticos / processados_24h, 1) if processados_24h else None
            ),
        },
        "pendencias": {
            "grupos_abertos": len(abertos),
            "itens_por_motivo": dict(por_motivo),
            "grupos": abertos[:30],
        },
        "scripts_24h": scripts_24h,
        "acoes_24h": acoes_24h,
        "fichas": {
            "total": total_entidades,
            "com_conflito": com_conflito,
            "atualizadas_24h": atualizadas,
            "atualidade": devagar["atualidade"],
        },
        "descoberta": descoberta,
        "pedidos": {
            "por_estado": fila_pedidos.get("por_estado", {}),
            "filas": fila_pedidos.get("filas", [])[:20],
            "atendidos": {
                "janela_dias": fila_pedidos["janela_dias"],
                **{
                    k: fila_pedidos["atendidos"][k]
                    for k in ("total", "fechados", "taxa", "mediana_seconds", "p95_seconds")
                },
            },
        },
        "tokens_vencendo_14d": tokens_vencendo or 0,
        "sinais_abertos": sinais_abertos,
        "infra": {
            **_infra(settings, devagar["tamanhos"]),
            "leituras": devagar["leituras"],
            "auxiliar": {
                "processos": devagar["guardados"],
                **conn.info["auxiliar"].situacao(),
            },
        },
        "http": medidor.retrato() if medidor else None,
        "limite_por_minuto": settings.limite_por_minuto,
    }
    retrato["eficiencia"] = eficiencia.avaliar(retrato)
    return retrato


async def _descoberta(conn: AsyncConnection, agora: float) -> dict[str, Any]:
    """Fichas mínimas e enriquecimento (D-56) e cadastro de pessoas (D-57): só números."""
    semana = agora - 7 * DIA
    abertas, paradas, enriquecidas, maduras, no_prazo = (
        await conn.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (
                                entidades.c.minima_desde.is_not(None)
                                & entidades.c.enriquecida_em.is_(None),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                (entidades.c.minima_desde < semana)
                                & entidades.c.enriquecida_em.is_(None),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.count(entidades.c.enriquecida_em),
                func.coalesce(func.sum(case((entidades.c.minima_desde < semana, 1), else_=0)), 0),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                (entidades.c.minima_desde < semana)
                                & (
                                    entidades.c.enriquecida_em - entidades.c.minima_desde <= 7 * DIA
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ),
            ).where(entidades.c.minima_desde.is_not(None))
        )
    ).one()
    tempos = (
        (
            await conn.execute(
                select(entidades.c.enriquecida_em - entidades.c.minima_desde)
                .where(entidades.c.enriquecida_em.is_not(None))
                .order_by(entidades.c.enriquecida_em.desc())
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    mediana = _percentil([float(t) / HORA for t in tempos], 0.5)
    return {
        "minimas_abertas": int(abertas),
        "minimas_paradas_7d": int(paradas),
        "enriquecidas": int(enriquecidas),
        "enriquecidas_em_7d_pct": round(100 * int(no_prazo) / int(maduras), 1) if maduras else None,
        "horas_ate_enriquecer_mediana": mediana,
    }


def _linha_descoberta(d: dict[str, Any]) -> str:
    p = d.get("pessoas") or {}
    pct = d.get("enriquecidas_em_7d_pct")
    return (
        f"- Descoberta: {d.get('minimas_abertas', 0)} fichas mínimas abertas, "
        f"{d.get('enriquecidas', 0)} enriquecidas"
        + (f" ({pct}% em até 7 dias)" if pct is not None else "")
        + f" · pessoas: {p.get('pessoas_cpf', 0)} CPF, {p.get('pessoas_cnpj', 0)} CNPJ, "
        f"{p.get('advogados_oab', 0)} OAB, {p.get('pessoas_com_contato', 0)} com contato"
    )


def _infra(settings: Settings, medidas: Sequence[tuple[str, int, int]] = ()) -> dict[str, Any]:
    banco = settings.arquivo_banco
    tamanho = None
    if banco is not None and banco.exists():
        tamanho = sum(
            p.stat().st_size for p in (banco, banco.with_name(banco.name + "-wal")) if p.exists()
        )
    disco: dict[str, Any] = {}
    try:
        uso = shutil.disk_usage(settings.data_dir)
        disco = {"livre_pct": round(100 * uso.free / uso.total, 1), "livre_bytes": uso.free}
    except OSError:
        pass
    copia = backup.ultimo(settings)
    return {
        "banco_bytes": tamanho,
        "crescimento": crescimento.prever(
            medidas,
            disco.get("livre_bytes"),
            copia["bytes"] if copia else 0,
            settings.backup_manter,
        ),
        "disco": disco,
        "memoria": memoria.medir(),
        "backup": {
            "ativo": settings.backup_diario,
            "ultimo": copia,
            "remoto": remoto.situacao(settings),
        },
    }


# --- Melhorias ------------------------------------------------------------------------------


def _disco(infra: dict[str, Any]) -> dict[str, Any] | None:
    """Antes de faltar (D-194): a proporção engana nos dois sentidos, então também conta o espaço
    que o próximo backup ou atualização vai usar, perto do tamanho do banco."""
    livre, livres = infra["disco"].get("livre_pct"), infra["disco"].get("livre_bytes")
    if livre is None:
        return None
    acabando = livre < 5 or (livres is not None and livres < DISCO_CRITICO)
    folga = max(DISCO_CRITICO * 2, infra.get("banco_bytes") or 0)
    if not acabando and livre >= 15 and (livres is None or livres >= folga):
        return None
    resta = f"{livre}% livre" + (f" ({livres / 1024**3:.1f} GB)" if livres is not None else "")
    return _m(
        "disco",
        "alta" if acabando else "media",
        f"Disco com {resta}",
        "Sem espaço, o serviço para de receber capturas (507). Apague backups antigos "
        "(BACKUP_MANTER), reduza DATALAKE_RETENCAO_BRUTO_SECONDS ou aumente o disco.",
        {"livre_pct": livre, "livre_bytes": livres},
        None,
    )


def _disco_enche(infra: dict[str, Any]) -> dict[str, Any] | None:
    """No ritmo dos últimos meses, quando falta espaço (D-302)."""
    c = infra.get("crescimento") or {}
    dias = c.get("dias_ate_encher")
    if dias is None or dias > crescimento.AVISAR:
        return None
    por_mes = c["por_mes_bytes"] / 1024**2
    return _m(
        "disco_enche",
        "alta" if dias <= crescimento.URGENTE else "media",
        f"Neste ritmo, o disco enche em {dias} dia(s)",
        f"A base cresce {por_mes:.0f} MB por mês, fora as cópias de segurança. Aumente o disco, ou "
        "reduza DATALAKE_BACKUP_MANTER e DATALAKE_RETENCAO_BRUTO_SECONDS.",
        c,
        None,
    )


def _auxiliar(infra: dict[str, Any]) -> dict[str, Any] | None:
    """A parte antiga da base que não abre, ou que está sem cópia (D-303, D-305)."""
    a = infra.get("auxiliar") or {}
    if a.get("faltam") or a.get("com_defeito"):
        return _m(
            "base_auxiliar",
            "alta",
            "A base auxiliar não abre"
            if a["com_defeito"]
            else f"{a['faltam']} processos antigos não estão na base auxiliar",
            "A ficha antiga responde erro até ela voltar; o resto da base funciona. Rode "
            "`datalake auxiliar`, que diz o motivo e o que fazer.",
            {"faltam": a["faltam"]},
            None,
        )
    if a.get("copia_falhou"):
        return _m(
            "copia_da_auxiliar",
            "media",
            "A cópia da base auxiliar falhou",
            "O backup do banco saiu normalmente. O motivo está no log do serviço; o mais comum é "
            "falta de espaço em disco.",
            {},
            None,
        )
    return None


def _memoria(infra: dict[str, Any]) -> dict[str, Any] | None:
    """Perto do limite do contêiner, ou já passou dele (D-223)."""
    m = infra.get("memoria") or {}
    pct, mortos = m.get("usada_pct"), m.get("encerrados_por_falta") or 0
    if not mortos and (pct is None or pct < MEMORIA_AVISO):
        return None
    if pct is None:
        titulo = "O sistema encerrou um processo do serviço por falta de memória"
    else:
        titulo = f"Memória do contêiner em {pct}% de {m['limite_bytes'] / 1024**3:.1f} GB"
        if mortos:
            titulo += ", e um processo do serviço já foi encerrado por falta dela"
    return _m(
        "memoria",
        "alta" if mortos or (pct or 0) >= MEMORIA_CRITICA else "media",
        titulo,
        "Aumente DATALAKE_MEMORIA no .env e suba o contêiner de novo. Se a máquina não tiver mais, "
        "reduza DATALAKE_EXECUTOR_PROCESSOS.",
        m,
        None,
    )


def _m(
    codigo: str, gravidade: str, titulo: str, acao: str, evidencia: dict[str, Any], rota: str | None
) -> dict[str, Any]:
    return {
        "codigo": codigo,
        "gravidade": gravidade,
        "titulo": titulo,
        "acao": acao,
        "evidencia": evidencia,
        "onde": rota,
    }


_SOBREPOSTOS = {
    DEFEITO: (
        "alta",
        "arquivo(s) de parser com defeito, fora de uso",
        "Arquivar o que está com defeito em Scripts, ou aprovar uma versão nova. O motivo está na "
        "evidência; o serviço segue com os outros.",
    ),
    "concorre": (
        "media",
        "script(s) local(is) reconhecem o mesmo layout de um script da biblioteca",
        "Comparar os dois numa amostra (testar_script com bruto_id). Se o da biblioteca basta, "
        "retirar o local; se não, corrigir o da biblioteca. Vale o tentado_primeiro.",
    ),
    "substitui": (
        "baixa",
        "script(s) local(is) no lugar do da imagem",
        "É a correção aprovada pela API em uso. Levar para o repositório para a próxima imagem.",
    ),
    "ignorado": (
        "baixa",
        "script(s) local(is) parados: a imagem já tem versão igual ou maior",
        "Nada muda na esteira. Pode apagar o arquivo em pacote-local/scripts.",
    ),
}


def _sobrepostos(lista: list[dict[str, Any]]) -> list[dict[str, Any]]:
    saida = []
    for situacao, (gravidade, titulo, acao) in _SOBREPOSTOS.items():
        achados = [x for x in lista if x["situacao"] == situacao]
        if achados:
            evidencia = {
                "scripts": [{k: v for k, v in x.items() if k != "situacao"} for x in achados[:10]],
                "total": len(achados),
            }
            codigo = f"script_{situacao}"
            saida.append(_m(codigo, gravidade, f"{len(achados)} {titulo}", acao, evidencia, None))
    return saida


def melhorias(t: dict[str, Any], agora: float | None = None) -> list[dict[str, Any]]:
    """O que fazer, do mais grave para o menos, a partir do retrato de ``coletar``."""
    agora = time.time() if agora is None else agora
    saida: list[dict[str, Any]] = []
    esteira = t["esteira"]

    if esteira["na_fila"] and esteira["mais_antigo_seconds"] > 600:
        saida.append(
            _m(
                "worker_atrasado",
                "alta",
                "A fila de classificação está parada ou lenta",
                "Ver logs do contêiner; script lento demais ou executor travado. "
                "DATALAKE_EXECUTOR_PROCESSOS e DATALAKE_SCRIPT_TIMEOUT_SECONDS.",
                {
                    "na_fila": esteira["na_fila"],
                    "mais_antigo_seconds": esteira["mais_antigo_seconds"],
                },
                "/v1/resumo",
            )
        )

    for g in t["pendencias"]["grupos"]:
        ev = {k: g[k] for k in ("grupo", "tipo", "fonte", "motor", "formato", "motivo", "itens")}
        if g["motivo"] in MOTIVOS_FORMATO:
            saida.append(
                _m(
                    "formato_sem_script",
                    "alta" if g["itens"] >= 50 else "media",
                    f"Formato novo de {g['tipo']} vindo de {g['fonte']} sem script",
                    "Reservar amostras do grupo, escrever script + fixture, validar com "
                    "`datalake biblioteca` e `datalake backtest`; ou classificar por fora.",
                    ev,
                    f"/v1/grupos/{g['grupo']}/reservar",
                )
            )
        elif g["motivo"] in MOTIVOS_SCRIPT:
            saida.append(
                _m(
                    "script_falhando",
                    "alta" if g["itens"] >= 10 else "media",
                    f"Script de {g['tipo']} falha ({g['motivo']}) em capturas de {g['fonte']}",
                    "O tribunal provavelmente mudou a página: ver o erro do grupo, corrigir o "
                    "script, aumentar VERSAO e rodar `datalake backtest` antes de publicar.",
                    ev,
                    f"/v1/grupos/{g['grupo']}/reservar",
                )
            )
        elif g["motivo"] == "implausivel":
            saida.append(
                _m(
                    "quarentena",
                    "media",
                    f"Capturas de {g['fonte']} com dados implausíveis ({g['tipo']})",
                    "Robô pegando a tela errada (login, erro, outro processo) ou regra "
                    "x-plausivel apertada demais. Comparar amostras com o schema.",
                    ev,
                    f"/v1/grupos/{g['grupo']}/reservar",
                )
            )

    fim_de_semana = datetime.fromtimestamp(agora, UTC).weekday() >= 5
    for m in t["motores"]:
        media = m["media_diaria_7d"]
        if media >= 5 and m["recebidos_24h"] == 0:
            if t["servico"]["robos_dias_uteis"] and fim_de_semana:
                continue
            saida.append(
                _m(
                    "robo_parado",
                    "alta",
                    f"O robô {m['motor']} não enviou nada nas últimas 24 h",
                    "Conferir se o robô está rodando, se o login/certificado expirou ou se o "
                    "tribunal está fora do ar.",
                    {"motor": m["motor"], "media_diaria_7d": media},
                    None,
                )
            )
        elif media >= 20 and m["recebidos_24h"] < 0.3 * media:
            saida.append(
                _m(
                    "queda_de_volume",
                    "media",
                    f"O robô {m['motor']} enviou bem menos que o normal",
                    "Ver erros do robô; pode ser bloqueio do tribunal ou captcha.",
                    {
                        "motor": m["motor"],
                        "recebidos_24h": m["recebidos_24h"],
                        "media_diaria_7d": media,
                    },
                    None,
                )
            )
        if m["processados"] >= 50 and m["sem_mudanca"] / m["processados"] > 0.8:
            saida.append(
                _m(
                    "captura_sem_novidade",
                    "baixa",
                    f"{m['motor']}: mais de 80% das capturas não trouxeram nada novo",
                    "Capturar com menos frequência ou só sob pedido (/v1/pedidos) economiza "
                    "robô e tribunal.",
                    {
                        "motor": m["motor"],
                        "processados": m["processados"],
                        "sem_mudanca": m["sem_mudanca"],
                    },
                    "/v1/pedidos/resumo",
                )
            )

    http = t.get("http")
    if http:
        for r in http["recusas"]:
            if r["rota"] in ROTAS_ROBO and r["n"] >= 5:
                saida.append(
                    _m(
                        "robo_enviando_invalido",
                        "media" if r["motivo"].startswith("etiqueta") else "alta",
                        f"Envios recusados em {r['rota']}: {r['motivo']}",
                        "O robô está montando o envio errado; corrigir no robô (recusa: a "
                        "captura não entra; etiqueta ignorada: entra sem a etiqueta).",
                        r,
                        r["rota"],
                    )
                )
        for r in http["rotas"]:
            # 503 de propósito: /ready fora do ar e ?falhar=true do monitor.
            if r.get("5xx") and not r["rota"].endswith(_ROTAS_503):
                saida.append(
                    _m(
                        "erro_interno",
                        "alta",
                        f"Erros 5xx em {r['rota']}",
                        "Ver logs do contêiner (traceback).",
                        {"rota": r["rota"], "5xx": r["5xx"], "n": r["n"]},
                        None,
                    )
                )
            elif r["n"] >= 20 and r["media_ms"] > 1000:
                saida.append(
                    _m(
                        "rota_lenta",
                        "media",
                        f"{r['rota']} está lenta (média {r['media_ms']:.0f} ms)",
                        "Ver índice faltando ou consulta grande demais; limitar o recorte.",
                        {"rota": r["rota"], "n": r["n"], "media_ms": r["media_ms"]},
                        None,
                    )
                )

    processados = sum(m["processados"] for m in t["motores"])
    higiene = t["acoes_24h"].get("higiene", 0)
    if processados >= 50 and higiene / processados > 0.2:
        saida.append(
            _m(
                "texto_sujo",
                "baixa",
                "Muitas capturas chegam com HTML/JS ou instruções suspeitas no texto",
                "Ver auditoria 'higiene'; se o robô manda a página inteira, mandar só o trecho "
                "útil.",
                {"higiene_24h": higiene, "processados_24h": processados},
                "/v1/auditoria",
            )
        )

    http = t.get("http") or {}
    for p in http.get("consumo", []):
        limite = t.get("limite_por_minuto") or 0
        if p["barrados"] or p["pico_minuto"] >= (limite * 0.8 if limite else PICO_ALERTA):
            saida.append(
                _m(
                    f"consumo_{p['papel']}",
                    "media" if p["barrados"] else "baixa",
                    f"Uso alto com token {p['papel']} (pico de {p['pico_minuto']} por minuto)",
                    "Ver GET /v1/telemetria/consumo (token ia): qual token e de onde. Robô em "
                    "laço, agente sem cache ou token vazado."
                    + (f" Acima de {limite} por minuto, fica devagar." if limite else ""),
                    {k: p[k] for k in ("papel", "pico_minuto", "barrados", "n")},
                    "/v1/telemetria/consumo",
                )
            )
    if (falhas := http.get("falhas_autenticacao", 0)) >= FALHAS_ALERTA:
        saida.append(
            _m(
                "token_invalido",
                "media",
                f"{falhas} tentativa(s) com token inválido desde a subida",
                "Ver IPs em GET /v1/telemetria/consumo; robô com token antigo ou varredura.",
                {"falhas": falhas},
                "/v1/telemetria/consumo",
            )
        )

    if suspeitos := t["acoes_24h"].get("suspeito", 0):
        # Só a contagem: o trecho e o processo ficam na auditoria, que exige curador (D-41).
        saida.append(
            _m(
                "instrucao_injetada",
                "media",
                f"{suspeitos} captura(s) com texto que parece instrução a modelo de IA",
                "Ver auditoria 'suspeito' (GET /v1/auditoria?acao=suspeito). A ficha já marca o "
                "trecho; conferir se a origem é legítima.",
                {"suspeito_24h": suspeitos},
                "/v1/auditoria?acao=suspeito",
            )
        )

    saida.extend(_sobrepostos(t["servico"].get("scripts_sobrepostos") or []))

    if paradas := (t.get("descoberta") or {}).get("minimas_paradas_7d"):
        saida.append(
            _m(
                "fichas_minimas_paradas",
                "baixa",
                f"{paradas} ficha(s) mínima(s) da descoberta sem captura há mais de 7 dias",
                "Se for para enriquecer, pedir a capa: POST /v1/pedidos:lote com a etiqueta, ou "
                "listar com GET /v1/entidades?minima=true.",
                {"minimas_paradas_7d": paradas},
                "/v1/entidades?minima=true",
            )
        )

    if t["fichas"]["com_conflito"]:
        saida.append(
            _m(
                "conflitos",
                "baixa",
                "Fichas com fontes que discordam",
                "Resolver (POST /v1/entidades/{e}/resolucoes) ou criar regra de normalização.",
                {"com_conflito": t["fichas"]["com_conflito"]},
                "/v1/entidades?conflitos=true",
            )
        )

    if vencendo := t.get("tokens_vencendo_14d"):
        # Só a contagem: de quem são fica em /v1/compartilhamentos, para o curador (D-41).
        saida.append(
            _m(
                "tokens_vencendo",
                "baixa",
                f"{vencendo} token(s) de cliente vencem em até {VENCE_EM_DIAS} dias",
                "Renovar sem trocar o segredo: PATCH /v1/compartilhamentos/{id} com dias, ou "
                "compartilhar(codigo=...) no MCP.",
                {"vencendo": vencendo},
                "/v1/compartilhamentos",
            )
        )

    for categoria, n in sorted(t["sinais_abertos"].items()):
        saida.append(
            _m(
                f"sinal_{categoria}",
                "media" if categoria in ("dado_errado", "erro") else "baixa",
                f"{n} sinal(is) aberto(s) de {categoria.replace('_', ' ')}",
                "Ler os sinais, corrigir e resolver com POST /v1/sinais/{id}/resolver.",
                {"categoria": categoria, "abertos": n},
                "/v1/sinais",
            )
        )

    infra = t["infra"]
    ultimo = infra["backup"]["ultimo"]
    if infra["backup"]["ativo"] and (ultimo is None or ultimo["idade_seconds"] > 26 * HORA):
        saida.append(
            _m(
                "backup_atrasado",
                "alta",
                "Sem backup nas últimas 26 h",
                "Rodar `datalake backup` e ver o log da manutenção diária.",
                {"ultimo": ultimo},
                None,
            )
        )
    fora = infra["backup"].get("remoto") or {}
    enviado = fora.get("enviado_ha_seconds")
    if fora.get("ativo") and (fora["falhou"] or enviado is None or enviado > 50 * HORA):
        saida.append(
            _m(
                "backup_remoto",
                "media",
                "A cópia do backup fora do servidor falhou ou está atrasada",
                "Rodar `datalake backup-remoto enviar` no contêiner: ele diz o motivo.",
                fora,
                None,
            )
        )
    da_infra = (_disco, _disco_enche, _auxiliar, _memoria)
    saida += [aviso for ver in da_infra if (aviso := ver(infra))]

    ordem = {g: i for i, g in enumerate(GRAVIDADES)}
    saida.sort(key=lambda m: ordem[m["gravidade"]])
    return saida


def estado_geral(lista: list[dict[str, Any]]) -> str:
    gravidades = {m["gravidade"] for m in lista}
    if "alta" in gravidades:
        return "critico"
    if "media" in gravidades:
        return "atencao"
    return "ok"


def _linha_memoria(m: dict[str, Any]) -> str:
    def mb(n: int | None) -> str:
        return "?" if n is None else f"{n / 1024**2:.0f} MB"

    limite = f" de {mb(m['limite_bytes'])} ({m['usada_pct']}%)" if m.get("usada_pct") else ""
    return f"- Memória: {mb(m.get('usada_bytes') or m.get('processo_bytes'))}{limite}"


def markdown(t: dict[str, Any]) -> str:
    """O retrato em texto curto, para um agente ler de uma vez."""
    s, v, e = t["servico"], t["volume_24h"], t["esteira"]
    linhas = [
        f"# Telemetria do datalake ({s['agora']})",
        "",
        "> Agregados públicos: sem conteúdo de processo. Detalhes nas rotas com token ia.",
        "",
        f"**Estado: {t['estado']}** · versão {s['versao']} · {len(s['scripts'])} scripts",
        "",
        "## Eficiência",
        *eficiencia.linhas(t["eficiencia"]),
        "",
        "## Últimas 24 h",
        f"- Recebidos: {v['recebidos']} · por estado: {v['por_estado']}",
        f"- Fila: {e['na_fila']} (mais antigo {e['mais_antigo_seconds']} s) · latência p50 "
        f"{e['latencia_p50_seconds']} s, p95 {e['latencia_p95_seconds']} s · sem intervenção "
        f"{e['sem_intervencao_pct']}%",
        f"- Fichas: {t['fichas']['total']} ({t['fichas']['atualizadas_24h']} atualizadas, "
        f"{t['fichas']['com_conflito']} com conflito)",
        _linha_descoberta(t.get("descoberta") or {}),
        f"- Pendências: {t['pendencias']['grupos_abertos']} grupos · "
        f"{t['pendencias']['itens_por_motivo']}",
        _linha_memoria(t["infra"].get("memoria") or {}),
        "",
        "## Melhorias sugeridas",
    ]
    if not t["melhorias"]:
        linhas.append("Nada a fazer agora.")
    for m in t["melhorias"]:
        onde = f" — `{m['onde']}`" if m["onde"] else ""
        linhas.append(f"- **[{m['gravidade']}] {m['titulo']}**{onde}")
        linhas.append(f"  - Ação: {m['acao']}")
        linhas.append(f"  - Evidência: `{m['evidencia']}`")
    linhas += [
        "",
        "## Robôs (motor)",
        "| motor | 24 h | média 7 d | limpos | sem mudança | pendentes |",
        "|---|---|---|---|---|---|",
    ]
    for m in t["motores"]:
        linhas.append(
            f"| {m['motor']} | {m['recebidos_24h']} | {m['media_diaria_7d']} | {m['limpos']} | "
            f"{m['sem_mudanca']} | {m['pendentes']} |"
        )
    return "\n".join(linhas) + "\n"
