"""O relatório da carteira do lado de alguém: o que pede atenção e como está indo (D-338, D-339).

Quem é o cliente vem de fora, em cada consulta (``em_nome_de``): o software do escritório sabe, ou
quem contratou. O serviço não guarda nem deduz. Dado o CPF, o CNPJ ou a OAB, a base diz de que lado
a pessoa está em cada processo; daí, "a parte ré ganhou" vira "perdeu".

Aqui só se junta o que a ficha já diz. Vencimento de prazo e chance de ganhar não saem daqui.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import analises, entender, leitura, pessoas, trajeto
from .analises import Colunas, Filtro
from .biblioteca import Biblioteca, Vencedor
from .chaves import chave_pessoa
from .conhecimento import entidades_da_visao, ve_tudo
from .consolidacao import comparavel
from .db import Database
from .esperar import MINIMO, Esperar, dia_visto, tempo
from .schema import entidades, vinculos

AUTOR, REU = "parte autora", "parte ré"
_LADOS = {"ativo": AUTOR, "passivo": REU}
_ESCRITOS = {
    **dict.fromkeys(("parteautora", "autor", "autora", "ativo", "poloativo"), AUTOR),
    **dict.fromkeys(("partere", "reu", "re", "passivo", "polopassivo"), REU),
}
MAX_PESSOAS = 20
NOVO_DIAS = 30  # o que ainda é notícia
MUITO_TEMPO = 180
EXEMPLOS = 5
GRUPOS = 50
ONDE = 10  # varas e etapas em “o que esperar”
_PEDACO = 500  # números por consulta: o SQLite limita as variáveis

# Do mais urgente para o menos: cada processo aparece uma vez, no primeiro que servir.
ATENCAO = {
    "tribunal_mudou": f"O tribunal mudou a sentença nos últimos {NOVO_DIAS} dias",
    "sentenca_nova": f"Sentença dos últimos {NOVO_DIAS} dias, sem recurso à vista",
    "cobrar": "Ganhou de vez, mesmo que em parte, e a cobrança não começou",
    "pagar": "Perdeu de vez, mesmo que em parte, e a cobrança ainda não veio",
    "espera_sentenca": "Espera sentença há muito tempo",
    "suspenso": "Suspenso há muito tempo",
    "parado": "Sem andamento há muito tempo",
    "desatualizado": "Parece parado, mas falta consulta recente ao tribunal: atualize antes",
}
_NOVIDADES = ("tribunal_mudou", "sentenca_nova")  # nessas, o mais novo primeiro
PLACAR = {
    "ganhou": "Ganhou",
    "perdeu": "Perdeu",
    "em_parte": "Cada lado ganhou uma parte",
    "acordo": "Acordo",
    "sem_vencedor": "Acabou sem vencedor",
    "a_conferir": "A conferir na decisão",
    "sem_sentenca": "Ainda sem sentença",
}
RECURSOS = {
    "recurso_a_favor": "O recurso melhorou o resultado",
    "recurso_contra": "O recurso piorou o resultado",
    "recurso_a_conferir": "O recurso mudou a sentença, e falta ler a favor de quem",
}
SEM_LADO, TODOS, DEMORANDO = "sem_lado", "todos", "demorando"
LISTAS = {
    **ATENCAO,
    **PLACAR,
    **RECURSOS,
    DEMORANDO: "Na etapa há mais tempo que o comum",
    SEM_LADO: "Não dá para saber de que lado está",
    TODOS: "Todos",
}
_SEM_LADO_NENHUM = {"em parte": "em_parte", "acordo": "acordo", "sem vencedor": "sem_vencedor"}
_DECIDIDOS = ("ganhou", "em_parte", "perdeu")
_PESO = {"perdeu": 0, "em_parte": 1, "sem_vencedor": 1, "ganhou": 2}
_MUDARAM = trajeto.MUDARAM
_INDICADORES = (
    *("vencedor", "desfecho", "sentenca_revista", "fase", "situacao", "conclusos_julgamento"),
    *("transito_em_julgado", "arquivamento", "cumprimento_sentenca", "alvara", "execucao_extinta"),
)
_CAMPOS = ("valor_causa", "tribunal", "classe", "orgao_julgador")
_COBRANCA = ("cumprimento_sentenca", "alvara", "execucao_extinta")


@dataclass(frozen=True)
class EmNomeDe:
    """Quem é o cliente nesta consulta: pessoas pela chave forte ou, direto, um dos lados."""

    chaves: tuple[str, ...] = ()
    lado: str | None = None

    def publico(self) -> list[str]:
        return [self.lado] if self.lado else [c.partition(":")[2] for c in self.chaves]


def ler(texto: str) -> EmNomeDe:
    """``12.345.678/0001-90;RN12345``: qualquer um deles. 8 dígitos são a raiz do CNPJ, e valem a
    matriz e as filiais. ``parte autora`` ou ``parte ré``: esse lado em todos do recorte."""
    ditos = [t.strip() for t in re.split(r"[;,]", texto) if t.strip()]
    if not ditos:
        raise ValueError(_COMO)
    if len(ditos) > MAX_PESSOAS:
        raise ValueError(f"em_nome_de: até {MAX_PESSOAS} por consulta")
    if len(ditos) == 1 and (lado := _ESCRITOS.get(comparavel(ditos[0]))):
        return EmNomeDe(lado=lado)
    chaves = []
    for dito in ditos:
        raiz = re.sub(r"[.\s]", "", dito)
        chave = f"cnpj:{raiz}" if re.fullmatch(r"\d{8}", raiz) else chave_pessoa(dito)
        if chave is None or chave.startswith("adv:"):
            raise ValueError(f"em_nome_de: não entendi {dito[:40]!r}. {_COMO}")
        chaves.append(chave)
    return EmNomeDe(chaves=tuple(dict.fromkeys(chaves)))


_COMO = (
    "Use CPF, CNPJ (ou só os 8 primeiros dígitos, com as filiais) ou OAB (RN12345), separados por "
    "ponto e vírgula; ou então parte autora ou parte ré, para o recorte inteiro"
)


# --- De que lado ------------------------------------------------------------------------------


def _dos_polos(polos: Iterable[Any]) -> str | None:
    """Nos dois lados, ou só como interessado: não há lado."""
    achados = {_LADOS[p] for p in polos if p in _LADOS}
    return achados.pop() if len(achados) == 1 else None


def _tem(quem: EmNomeDe, cliente: str | None) -> Any:
    return or_(*(pessoas.tem_chave(c, cliente) for c in quem.chaves))


async def lados(
    conn: AsyncConnection, quem: EmNomeDe, cliente: str | None, nomes: list[str] | None = None
) -> dict[str, str | None]:
    """Os processos em que a pessoa aparece, e de que lado (``None``: não dá para dizer)."""
    if quem.lado:
        return dict.fromkeys(nomes or [], quem.lado)
    v = vinculos.c
    consulta = select(v.entidade, v.polo).where(v.papel != "busca", _tem(quem, cliente)).distinct()
    if nomes is not None:
        consulta = consulta.where(v.entidade.in_(nomes))
    elif cliente is not None and not ve_tudo(cliente):
        consulta = consulta.where(v.entidade.in_(entidades_da_visao(cliente)))
    polos: dict[str, list[Any]] = {}
    for r in await conn.execute(consulta):
        polos.setdefault(r.entidade, []).append(r.polo)
    return {nome: _dos_polos(p) for nome, p in polos.items()}


def lado_no_que_veio(quem: EmNomeDe, numero: str, consolidado: dict[str, Any]) -> str | None:
    """O mesmo, na ficha que não está na base (o ensaio de uma publicação)."""
    if quem.lado:
        return quem.lado
    return _dos_polos(
        v["polo"]
        for v in pessoas.vinculos_de(numero, consolidado)
        if v["papel"] != "busca" and str(v["chave"] or "").startswith(quem.chaves)
    )


def _capa_de_recurso(ficha: dict[str, Any], ganhou: dict[str, Any] | None) -> bool:
    """Na capa do recurso o primeiro polo é quem recorreu, e não o autor da ação. Quem ganhou só
    traz o nome quando a capa é a da ação (D-334); sem vencedor para olhar, vale a classe."""
    if ganhou and ganhou["quem"] in (AUTOR, REU):
        return not ganhou.get("nomes")
    return ((ficha.get("classes") or {}).get("atual") or {}).get("grupo") == "recurso"


def resultado(lado: str | None, ganhou: dict[str, Any] | None, julgado: bool = False) -> str:
    """O código em ``PLACAR``: o mesmo fato, visto do lado da pessoa. ``julgado``: há sentença,
    mesmo que a ficha, lida por uma versão anterior, ainda não diga quem ganhou."""
    if ganhou is None:
        return "a_conferir" if julgado else "sem_sentenca"
    if ganhou["quem"] in (AUTOR, REU):
        if lado is None:
            return "a_conferir"
        return "ganhou" if ganhou["quem"] == lado else "perdeu"
    return _SEM_LADO_NENHUM.get(ganhou["quem"], "a_conferir")


def na_ficha(lado: str | None, consolidado: dict[str, Any]) -> dict[str, Any]:
    """Para a ficha de um processo: ``{"lado": "parte ré", "resultado": "perdeu"}``."""
    ganhou = trajeto.quem_ganhou(consolidado)
    if _capa_de_recurso(consolidado, ganhou):
        lado = None
    codigo = resultado(lado, ganhou, "desfecho" in (consolidado.get("indicadores") or {}))
    return {"lado": lado, "resultado": codigo, "dito": PLACAR[codigo]}


def para_a_ficha(texto: str | None, formato: str) -> EmNomeDe | None:
    if texto and formato not in ("resumida", "objetiva"):
        raise ValueError("em_nome_de: só com formato=resumida")
    return ler(texto) if texto else None


async def da_nota(
    conn: AsyncConnection, quem: EmNomeDe | None, nota: dict[str, Any], cliente: str | None
) -> dict[str, Any] | None:
    if quem is None:
        return None
    nome = nota["entidade"]
    return na_ficha((await lados(conn, quem, cliente, [nome])).get(nome), nota["consolidado"])


PLANILHA = [
    *("numero", "motivo", "desde", "lado", "resultado", "definitivo", "fase", "valor_causa"),
    *_CAMPOS[1:],
]

# --- Uma linha por processo -------------------------------------------------------------------


@dataclass
class Linha:
    entidade: str
    lado: str | None
    resultado: str
    definitivo: bool
    valor: float | None
    onde: dict[str, Any]
    fase: str | None
    situacao: str | None
    revista: str | None
    atencao: str | None = None
    motivo: str = ""
    desde: str = ""
    listas: set[str] = field(default_factory=set)
    por: tuple[str, ...] = ()
    visto_em: str = ""  # o último andamento
    percurso: dict[str, Any] | None = None
    esperar: dict[str, Any] | None = None

    def publica(self) -> dict[str, Any]:
        return {
            "numero": self.entidade,
            "motivo": self.motivo or None,
            "desde": self.desde or None,
            "lado": self.lado,
            "resultado": self.resultado,
            "definitivo": self.definitivo,
            "fase": trajeto.fase_em_palavras(self.fase, self.situacao),
            "valor_causa": self.valor,
            **self.onde,
        }


def _dia(texto: Any) -> str:
    return str(texto or "")[:10]


def _br(dia: str) -> str:
    return "/".join(reversed(dia.split("-")))


def _avaliar(
    linha: Linha, i: dict[str, Any], evento: str, hoje: date, dias: int, tem_recurso: bool
) -> None:
    """Em que lista de atenção o processo entra, com o motivo e desde quando."""
    novo = (hoje - timedelta(days=NOVO_DIAS)).isoformat()
    velho = (hoje - timedelta(days=dias)).isoformat()

    def data(nome: str) -> str:
        return _dia((i.get(nome) or {}).get("data"))

    def marcar(lista: str, desde: str, motivo: str) -> None:
        linha.atencao, linha.desde, linha.motivo = lista, desde, motivo
        linha.listas.add(lista)

    agora = PLACAR[linha.resultado].lower()
    arquivado = linha.situacao == "Arquivado"
    if linha.revista in _MUDARAM and data("sentenca_revista") >= novo:
        quando = data("sentenca_revista")
        como = "anulou a sentença" if linha.revista == "anulada" else "mudou a sentença"
        return marcar(
            "tribunal_mudou", quando, f"O tribunal {como} em {_br(quando)}. Hoje: {agora}"
        )
    sentenca = data("desfecho")
    if sentenca >= novo and not tem_recurso and not linha.definitivo and not arquivado:
        dito = str((i.get("desfecho") or {}).get("valor"))
        return marcar(
            "sentenca_nova", sentenca, f"Sentença de {_br(sentenca)}: {dito}. Hoje: {agora}"
        )
    cobranca = any(i.get(n) for n in _COBRANCA) or linha.fase in ("Cumprimento de Sentença",)
    if linha.definitivo and linha.lado and not cobranca and linha.fase != "Execução":
        fim = data("transito_em_julgado") or data("arquivamento")
        trans = f"Definitivo desde {_br(fim)}" if fim else "Definitivo"
        if linha.lado == AUTOR and linha.resultado in ("ganhou", "em_parte"):
            resto = ", e o processo foi arquivado" if arquivado else ""
            return marcar("cobrar", fim, f"{trans}, sem sinal de cobrança nem de pagamento{resto}")
        if linha.lado == REU and linha.resultado in ("perdeu", "em_parte") and not arquivado:
            return marcar("pagar", fim, f"{trans}: prepare o pagamento")
    if arquivado:
        return None
    conclusos = data("conclusos_julgamento")
    if linha.situacao == "Suspenso":
        desde = data("situacao")
        if desde and desde <= velho:
            marcar("suspenso", desde, f"Suspenso desde {_br(desde)}: veja se a causa acabou")
    elif (
        linha.fase == "Conhecimento"
        and linha.resultado == "sem_sentenca"
        and conclusos
        and conclusos <= velho
    ):
        marcar("espera_sentenca", conclusos, f"Pronto para sentença desde {_br(conclusos)}")
    if linha.atencao is None and evento and evento <= velho:
        marcar("parado", evento, f"Último andamento em {_br(evento)}")
    return None


def _recurso(linha: Linha, desfecho: str | None, regra: Vencedor | None) -> None:
    """O recurso ajudou? Compara o que a sentença deu com o que vale hoje."""
    if regra is None or linha.revista not in _MUDARAM:
        return
    antes = regra.sentenca.get(str(desfecho))
    era = _PESO.get(resultado(linha.lado, {"quem": antes}) if antes else "")
    ficou = _PESO.get(linha.resultado)
    if era is None or ficou is None or era == ficou:
        linha.listas.add("recurso_a_conferir")
    else:
        linha.listas.add("recurso_a_favor" if ficou > era else "recurso_contra")


async def linhas(
    conn: AsyncConnection,
    filtro: Filtro,
    quem: EmNomeDe,
    bib: Biblioteca,
    *,
    cliente: str | None = None,
    por: list[str] | None = None,
    dias: int = MUITO_TEMPO,
    agora: float | None = None,
    esperar: Esperar | None = None,
) -> list[Linha]:
    """O recorte inteiro, uma linha por processo. Só o que o relatório usa sai do banco."""
    instante = time.time() if agora is None else agora
    hoje = datetime.fromtimestamp(instante, UTC).date()
    resumo = entidades.c.resumo
    caminhos = [
        *(f"$.indicadores.{n}" for n in _INDICADORES),
        *(f"$.campos.{n}" for n in _CAMPOS),
        "$.classes.atual.grupo",
        "$.percurso",
    ]
    colunas = Colunas(bib, por, None) if por else None
    extras: list[Any] = []
    for n, nome in enumerate(por or []):
        assert colunas is not None
        expr = None if nome in ("etiqueta", "fonte") else analises._expr_contagem(nome, colunas)
        if expr is None:
            raise ValueError("por: use tribunal, uf, ano, classe, orgao_julgador ou um indicador")
        extras.append(expr.label(f"g{n}"))
    consulta = filtro.aplicar(
        select(
            entidades.c.entidade,
            entidades.c.ultimo_evento,
            func.json_extract(resumo, *caminhos).label("dados"),
            *extras,
        ),
        cliente,
        inteiras=cliente is not None,
    )
    de_quem = await lados(conn, quem, cliente)
    if not quem.lado:
        v = vinculos.c
        com = select(v.entidade).where(v.papel != "busca", _tem(quem, cliente))
        consulta = consulta.where(entidades.c.entidade.in_(com))
    regra = bib.julgamentos.vencedor if bib.julgamentos else None
    booleanos = colunas.booleanos if colunas else frozenset()
    saida: list[Linha] = []
    for r in await conn.execute(consulta):
        valores: list[Any] = json.loads(r.dados)
        grupos: list[Any] = list(r[3:])
        i = {n: x for n, x in zip(_INDICADORES, valores, strict=False) if x is not None}
        valor, *onde = valores[len(_INDICADORES) : -2]
        ficha = {"indicadores": i, "classes": {"atual": {"grupo": valores[-2]}}}
        ganhou = trajeto.quem_ganhou(ficha)
        lado = quem.lado or de_quem.get(r.entidade)
        if _capa_de_recurso(ficha, ganhou):
            lado = None

        def dito(nome: str, i: dict[str, Any] = i) -> str | None:
            achado = (i.get(nome) or {}).get("valor")
            return None if achado is None else str(achado)

        linha = Linha(
            entidade=r.entidade,
            lado=lado,
            resultado=resultado(lado, ganhou, "desfecho" in i),
            definitivo=bool(ganhou and ganhou["definitivo"]),
            valor=float(valor) if isinstance(valor, int | float) else None,
            onde=dict(zip(_CAMPOS[1:], onde, strict=True)),
            fase=dito("fase"),
            situacao=dito("situacao"),
            revista=dito("sentenca_revista"),
            por=tuple(
                analises._celula(bool(achado) if nome in booleanos else achado, ",")
                for nome, achado in zip(por or [], grupos, strict=True)
            ),
            visto_em=_dia(r.ultimo_evento),
            percurso=valores[-1],
        )
        linha.listas |= {TODOS, linha.resultado}
        if lado is None:
            linha.listas.add(SEM_LADO)
        _recurso(linha, dito("desfecho"), regra)
        recorreu = linha.revista is not None or linha.fase == "Recursal"
        _avaliar(linha, i, linha.visto_em, hoje, dias, recorreu)
        saida.append(linha)
    await _conferir_silencio(conn, saida, dias)
    if esperar:
        await _comparar(conn, saida, esperar, hoje.isoformat())
    return saida


async def _conferir_silencio(conn: AsyncConnection, todas: list[Linha], dias: int) -> None:
    """Silêncio só conta até a última vez em que o tribunal foi visto: ficha capturada em janeiro
    não prova que o processo está parado desde então."""
    quietas = {
        x.entidade: x for x in todas if x.atencao in ("espera_sentenca", "suspenso", "parado")
    }
    nomes = list(quietas)
    for n in range(0, len(nomes), _PEDACO):
        parte = nomes[n : n + _PEDACO]
        vistas = await leitura.ultimas_capturas(conn, parte)
        for nome in parte:
            x, vista = quietas[nome], vistas.get(nome)
            visto = datetime.fromtimestamp(vista, UTC).date() if vista else None
            if visto and (visto - date.fromisoformat(x.desde)).days >= dias:
                continue
            x.listas -= {str(x.atencao)}
            x.atencao = "desatualizado"
            x.listas.add("desatualizado")
            ultima = f"visto no tribunal em {_br(visto.isoformat())}" if visto else "sem captura"
            x.motivo = f"{x.motivo}; {ultima}"


async def _comparar(conn: AsyncConnection, todas: list[Linha], esperar: Esperar, hoje: str) -> None:
    """Cada processo ao lado dos parecidos (D-340). O que parece demorar é conferido com o dia em
    que o tribunal foi visto pela última vez."""
    demoram = {}
    for x in todas:
        x.esperar = esperar.comparar(x.entidade, x.percurso, hoje)
        if x.esperar and x.esperar["demorando"]:
            demoram[x.entidade] = x
    nomes = list(demoram)
    for n in range(0, len(nomes), _PEDACO):
        parte = nomes[n : n + _PEDACO]
        vistas = await leitura.ultimas_capturas(conn, parte)
        for nome in parte:
            x = demoram[nome]
            visto = dia_visto(vistas.get(nome), x.visto_em)
            e = x.esperar = esperar.comparar(nome, x.percurso, visto)
            if e and e["demorando"]:
                x.listas.add(DEMORANDO)
                x.desde = x.desde or e["desde"]
                x.motivo = x.motivo or (
                    f"Há {tempo(e['ha_dias'])} em {e['etapa'].lower()}; o comum é até "
                    f"{tempo(e['tres_quartos_em_dias'])}"
                )


def _esperar(todas: list[Linha]) -> dict[str, Any]:
    """O que costuma acontecer onde a carteira está: as etapas com mais processos primeiro."""
    onde: dict[tuple[str, str], list[Linha]] = {}
    recursos: dict[str, tuple[dict[str, Any], int]] = {}
    for x in todas:
        if not (e := x.esperar):
            continue
        onde.setdefault((e["onde"], e["etapa"]), []).append(x)
        if r := e["recurso"]:
            recursos[r["onde"]] = (r, recursos.get(r["onde"], (r, 0))[1] + 1)
    do_grupo = ("metade_em_dias", "tres_quartos_em_dias", "depois", "casos")
    return {
        "demorando": _soma(x for x in todas if DEMORANDO in x.listas),
        "etapas": [
            {
                "onde": lugar,
                "etapa": etapa,
                "processos": len(itens),
                "demorando": sum(DEMORANDO in x.listas for x in itens),
                **{k: (itens[0].esperar or {})[k] for k in do_grupo},
            }
            for (lugar, etapa), itens in sorted(onde.items(), key=lambda g: (-len(g[1]), g[0]))
        ][:ONDE],
        "recursos": [
            {**r, "processos": n} for r, n in sorted(recursos.values(), key=lambda x: -x[1])
        ][:ONDE],
    }


# --- O relatório ------------------------------------------------------------------------------


def _soma(itens: Iterable[Linha]) -> dict[str, Any]:
    lista = list(itens)
    return {
        "processos": len(lista),
        "valor_causa": round(sum(x.valor or 0.0 for x in lista), 2),
    }


def _pct(parte: int, todo: int) -> int | None:
    return round(100 * parte / todo) if todo >= MINIMO else None


def _aproveitamento(itens: Iterable[Linha]) -> dict[str, Any]:
    contados = {c: 0 for c in _DECIDIDOS}
    for x in itens:
        if x.resultado in contados:
            contados[x.resultado] += 1
    decididos = sum(contados.values())
    return {
        "decididos": decididos,
        **contados,
        **{f"{c}_pct": _pct(n, decididos) for c, n in contados.items()},
    }


def _ordenadas(itens: Iterable[Linha], lista: str) -> list[Linha]:
    novas = lista in _NOVIDADES
    return sorted(itens, key=lambda x: (x.desde, x.entidade), reverse=novas)


def montar(
    todas: list[Linha], quem: EmNomeDe, por: list[str] | None, fora: int | None, dias: int
) -> dict[str, Any]:
    atencao = []
    for codigo, titulo in ATENCAO.items():
        achadas = _ordenadas((x for x in todas if x.atencao == codigo), codigo)
        atencao.append(
            {
                "lista": codigo,
                "titulo": titulo,
                **_soma(achadas),
                "itens": [x.publica() for x in achadas[:EXEMPLOS]],
            }
        )
    placar = []
    for codigo, titulo in PLACAR.items():
        achadas = [x for x in todas if x.resultado == codigo]
        definitivos = sum(x.definitivo for x in achadas)
        placar.append(
            {"lista": codigo, "titulo": titulo, **_soma(achadas), "definitivos": definitivos}
        )
    mudaram = {c: sum(c in x.listas for x in todas) for c in RECURSOS}
    julgados = sum(x.revista in (*_MUDARAM, "mantida") for x in todas)
    fases: dict[str, list[Linha]] = {}
    grupos: dict[tuple[str, ...], list[Linha]] = {}
    for x in todas:
        onde = trajeto.fase_em_palavras(x.fase, x.situacao) or "não informada"
        fases.setdefault(onde, []).append(x)
        grupos.setdefault(x.por, []).append(x)
    maiores = sorted(grupos.items(), key=lambda g: (-len(g[1]), g[0]))
    sem_lado = sum(x.lado is None for x in todas)
    avisos = []
    if fora:
        avisos.append(
            f"{fora} processo(s) do recorte ficaram de fora: essa pessoa não aparece neles, ou a "
            "parte veio sem documento"
        )
    if sem_lado:
        avisos.append(
            f"{sem_lado} processo(s) sem lado: a pessoa está nos dois polos, só como interessada, "
            "ou a capa é a do recurso"
        )
    if (n := sum(x.valor is None for x in todas)) and todas:
        avisos.append(f"{n} processo(s) sem valor da causa: a soma não os conta")
    return {
        "em_nome_de": quem.publico(),
        "dias": dias,
        **_soma(todas),
        "sem_lado": sem_lado,
        "fora": fora,
        "atencao": atencao,
        "placar": placar,
        "aproveitamento": _aproveitamento(todas),
        "recursos": {
            "julgados": julgados,
            "mudaram": sum(mudaram.values()),
            "mudaram_pct": _pct(sum(mudaram.values()), julgados),
            **{c.removeprefix("recurso_"): n for c, n in mudaram.items()},
        },
        "fases": sorted(
            ({"fase": f, **_soma(itens)} for f, itens in fases.items()),
            key=lambda x: (-x["processos"], x["fase"]),
        ),
        "por": [
            {**dict(zip(por, chave, strict=True)), **_soma(itens), **_aproveitamento(itens)}
            for chave, itens in maiores[:GRUPOS]
        ]
        if por
        else [],
        "esperar": _esperar(todas),
        "minimo_para_percentual": MINIMO,
        "avisos": avisos,
    }


def pagina(todas: list[Linha], lista: str, limite: int, depois_de: str | None) -> dict[str, Any]:
    """Os processos de uma lista, do que pede mais pressa para o que pede menos."""
    achadas = _ordenadas((x for x in todas if lista in x.listas), lista)
    comeco = 0
    if depois_de:
        novas = lista in _NOVIDADES
        ja = [
            (f"{x.desde}_{x.entidade}" >= depois_de)
            if novas
            else (f"{x.desde}_{x.entidade}" <= depois_de)
            for x in achadas
        ]
        comeco = sum(ja)
    parte = achadas[comeco : comeco + limite]
    ha_mais = comeco + limite < len(achadas)
    return {
        "lista": lista,
        "titulo": LISTAS[lista],
        "total": len(achadas),
        "itens": [x.publica() for x in parte],
        "proximo": f"{parte[-1].desde}_{parte[-1].entidade}" if ha_mais else None,
    }


async def ler_carteira(
    db: Database,
    filtro: Filtro,
    quem: EmNomeDe,
    bib: Biblioteca,
    *,
    cliente: str | None = None,
    por: list[str] | None = None,
    dias: int = MUITO_TEMPO,
    esperar: Esperar | None = None,
) -> tuple[list[Linha], int | None]:
    """As linhas e quantos do recorte ficaram de fora. Sem recorte nenhum, a conta não diz nada."""
    vazio = cliente is None and filtro == replace(Filtro())

    async def passo(conn: AsyncConnection) -> tuple[list[Linha], int | None]:
        todas = await linhas(
            conn, filtro, quem, bib, cliente=cliente, por=por, dias=dias, esperar=esperar
        )
        if quem.lado or vazio:
            return todas, None
        q = select(func.count()).select_from(entidades)
        total = await conn.scalar(filtro.aplicar(q, cliente, inteiras=cliente is not None))
        return todas, (total or 0) - len(todas)

    return await db.num_passo(passo)


# --- Em texto ---------------------------------------------------------------------------------


def _quantos(n: int) -> str:
    return "1 processo" if n == 1 else f"{n} processos"


def lista_em_texto(p: dict[str, Any]) -> str:
    linhas_ = [f"**{p['titulo']}: {p['total']}**"]
    for x in p["itens"]:
        dito = x["motivo"] or ", ".join(v for v in (PLACAR[x["resultado"]], x["fase"]) if v)
        onde = ", ".join(v for v in (x["tribunal"], x["orgao_julgador"]) if v)
        linhas_.append(f"- {x['numero']}: {dito}" + (f" ({onde})" if onde else ""))
    if (resto := p["total"] - len(p["itens"])) > 0:
        linhas_.append(f"(mostrei {len(p['itens'])}; faltam {resto}: separe com filtro)")
    return "\n".join(linhas_)


def _esperar_em_texto(e: dict[str, Any]) -> str:
    def ate(dias: int | None) -> str:
        return "—" if dias is None else tempo(dias)

    quadro = [
        "## O que esperar",
        "Pelo que já aconteceu com processos parecidos. Não é prazo nem promessa.",
        "| Onde | Etapa | Processos seus | Metade sai em até | 3 de cada 4 em até | "
        "Demoram mais | Depois costuma vir | Casos |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for g in e["etapas"]:
        depois = ", ".join(f"{d['etapa']} {d['pct']}%" for d in g["depois"]) or "—"
        quadro.append(
            f"| {g['onde']} | {g['etapa']} | {g['processos']} | {ate(g['metade_em_dias'])} | "
            f"{ate(g['tres_quartos_em_dias'])} | {g['demorando']} | {depois} | {g['casos']} |"
        )
    linhas_ = [
        f"- {r['onde']}: o recurso mudou a sentença em {r['muda_pct']}% de {r['casos']} casos"
        for r in e["recursos"]
    ]
    if n := e["demorando"]["processos"]:
        linhas_.insert(0, f"- {_quantos(n)} há mais tempo que o comum (`{DEMORANDO}`)")
    return "\n".join([*quadro[:2], "", *quadro[2:], "", *linhas_]).rstrip()


def em_markdown(r: dict[str, Any]) -> str:
    """O relatório para ler, colar num e-mail ou entregar a um agente."""
    soma = entender.reais(r["valor_causa"])
    texto = [
        f"# Carteira em nome de {'; '.join(r['em_nome_de'])}",
        f"{_quantos(r['processos'])}, {soma} em valor da causa.",
        "## O que pede atenção",
    ]
    com_algo = [g for g in r["atencao"] if g["processos"]]
    if not com_algo:
        texto.append("Nada agora.")
    for g in com_algo:
        linhas_ = [f"**{g['titulo']}: {g['processos']}** (`{g['lista']}`)"]
        linhas_ += [f"- {x['numero']}: {x['motivo']}" for x in g["itens"]]
        if (resto := g["processos"] - len(g["itens"])) > 0:
            linhas_.append(f"- e mais {resto}")
        texto.append("\n".join(linhas_))
    texto.append("## Como está indo")
    tabela = ["| Resultado | Processos | Definitivos | Valor da causa |", "|---|---|---|---|"]
    tabela += [
        f"| {p['titulo']} (`{p['lista']}`) | {p['processos']} | {p['definitivos']} | "
        f"{entender.reais(p['valor_causa'])} |"
        for p in r["placar"]
        if p["processos"]
    ]
    texto.append("\n".join(tabela))
    a = r["aproveitamento"]
    if a["ganhou_pct"] is not None:
        texto.append(
            f"De {a['decididos']} decididos: ganhou {a['ganhou_pct']}%, em parte "
            f"{a['em_parte_pct']}%, perdeu {a['perdeu_pct']}%."
        )
    elif a["decididos"]:
        texto.append(f"{_quantos(a['decididos'])} com resultado: pouco para falar em percentual.")
    rec = r["recursos"]
    if rec["julgados"]:
        pct = f" ({rec['mudaram_pct']}%)" if rec["mudaram_pct"] is not None else ""
        texto.append(
            f"Recursos julgados: {rec['julgados']}; mudaram a sentença: {rec['mudaram']}{pct}. A "
            f"favor {rec['a_favor']}, contra {rec['contra']}, a conferir {rec['a_conferir']}."
        )
    if r["esperar"]["etapas"] or r["esperar"]["recursos"]:
        texto.append(_esperar_em_texto(r["esperar"]))
    if r["por"]:
        numericas = ("processos", "ganhou", "em_parte", "perdeu", "ganhou_pct")
        nomes = [k for k in r["por"][0] if k not in (*numericas, "valor_causa", "decididos")]
        nomes = [k for k in nomes if not k.endswith("_pct")]
        cab = [*nomes, "processos", "ganhou", "em parte", "perdeu", "% ganhou"]
        quadro = ["| " + " | ".join(cab) + " |", "|" + "---|" * len(cab)]
        for g in r["por"]:
            pct = "—" if g["ganhou_pct"] is None else f"{g['ganhou_pct']}%"
            celulas = [str(g[k]) or "—" for k in nomes] + [str(g[k]) for k in numericas[:-1]]
            quadro.append("| " + " | ".join([*celulas, pct]) + " |")
        texto += ["## Por " + " e ".join(nomes), "\n".join(quadro)]
    if r["fases"]:
        texto += [
            "## Onde estão",
            "\n".join(
                f"- {f['fase']}: {f['processos']} ({entender.reais(f['valor_causa'])})"
                for f in r["fases"]
            ),
        ]
    if r["avisos"]:
        texto.append("\n".join(f"- {a}" for a in r["avisos"]))
    return "\n\n".join(texto) + "\n"
