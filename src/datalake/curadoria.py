"""Curadoria em lote e a fila única do dia (D-111).

O que depende de uma pessoa está espalhado (conflitos, pedidos de clientes, propostas, tokens
vencendo). ``hoje`` junta tudo em ordem, cada item com a ferramenta que o resolve. Os conflitos
vêm com uma sugestão e o motivo dela, mas nada é decidido sem alguém escolher.
"""

from __future__ import annotations

import json
import math
import time
from collections import Counter
from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import (
    aceitos,
    atendimento,
    coletores,
    conhecimento,
    consultas,
    controles,
    correcoes,
    esteira,
    pausas,
    propostas,
    regras,
    releitura,
    tarefas,
    trocas,
    versionados,
    vigias,
)
from . import schema as tabelas
from .analises import Filtro, _pedacos
from .compactado import em_texto
from .consolidacao import cem_vezes, comparavel, normalizar
from .entender import reais
from .pedidos import EM_ABERTO
from .schema import (
    COM_CONFLITO,
    COM_SUGESTAO,
    auditoria,
    compartilhamentos,
    entidades,
    etiquetas,
    grupos,
    pedidos,
    sinais,
    so_os,
    solicitacoes,
    visoes,
)
from .telemetria import VENCE_EM_DIAS
from .verificacao import ERRO, Aviso

DIA = 86_400
PADROES = 2_000  # processos lidos para achar o que se repete
CEM_VEZES = 30  # quantos com vírgula perdida a tela lista
EXEMPLOS = 5
SITUACAO = {"visao": "situacao"}


# --- Conflitos ------------------------------------------------------------------------------


def sugestao(conflito: dict[str, Any]) -> dict[str, Any]:
    """Qual valor parece certo, por quê e com que certeza. Só olha o que as fontes disseram."""
    valores = [v for v in conflito["valores"] if not v.get("substituido_em")]
    valores = valores or conflito["valores"]

    def saida(v: dict[str, Any], certeza: str, motivo: str) -> dict[str, Any]:
        return {"valor": v["valor"], "certeza": certeza, "motivo": motivo}

    if cem := cem_vezes({**conflito, "valores": valores}):
        # Antes de contar fontes: as que copiam o tribunal repetem o erro dele.
        menor = next(v for v in valores if v["valor"] == cem[1])
        return saida(menor, "media", f"{reais(cem[0])} é exatamente 100 vezes: vírgula perdida")
    por_fontes = sorted(valores, key=lambda v: -len(v["fontes"]))
    if len(por_fontes) > 1 and len(por_fontes[0]["fontes"]) > len(por_fontes[1]["fontes"]):
        v = por_fontes[0]
        return saida(v, "alta", f"{len(v['fontes'])} fontes concordam ({', '.join(v['fontes'])})")
    if (ia := conflito.get("sugestao_ia")) and (
        lido := next(
            (v for v in valores if comparavel(v["valor"]) == comparavel(ia["valor"])), None
        )
    ):
        certeza = "media" if ia.get("confere") and ia.get("confianca") != "baixa" else "baixa"
        trecho = f": “{ia['trecho'][:200]}”" if ia.get("trecho") else ""
        return saida(lido, certeza, f"a IA {ia['fonte']} leu isto{trecho}")
    textos = [v for v in valores if isinstance(v["valor"], str)]
    if len(textos) == len(valores):
        maior = max(textos, key=lambda v: len(normalizar(v["valor"])))
        palavras = set(normalizar(maior["valor"]).split())
        if all(set(normalizar(v["valor"]).split()) <= palavras for v in textos):
            return saida(maior, "media", "o mesmo texto, mais completo que nas outras fontes")
    datados = [v for v in valores if v.get("data")]
    if conflito["criterio"] == "mais recente" and datados:
        ultima = max(str(v["data"]) for v in datados)
        recentes = [v for v in datados if str(v["data"]) == ultima]
        if len(recentes) == 1:
            return saida(recentes[0], "media", f"é o mais recente ({ultima[:10]})")
    escolhido = comparavel(conflito["escolhido"])
    atual = next((v for v in valores if comparavel(v["valor"]) == escolhido), valores[0])
    return saida(atual, "baixa", f"é o que a ficha mostra hoje ({conflito['criterio']}): confira")


async def _ler(
    conn: AsyncConnection, campo: str | None, etiqueta: str | None, depois_de: str, limite: int
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Só o pedaço ``conflitos`` do consolidado: a ficha inteira pode ter megabytes."""
    q = (
        select(
            entidades.c.entidade,
            func.json_extract(em_texto(entidades.c.consolidado), "$.conflitos"),
        )
        .where(entidades.c.entidade > depois_de)
        .order_by(entidades.c.entidade)
        .limit(limite)
    )
    if campo:
        achado = func.instr(func.json_extract(entidades.c.resumo, "$.conflitos"), f'"{campo}"')
        q = q.where(achado > 0)
    q = Filtro(conflitos=True, etiqueta=etiqueta).aplicar(q)
    return [(r[0], json.loads(r[1] or "[]")) for r in await conn.execute(q)]


async def listar_conflitos(
    conn: AsyncConnection,
    *,
    campo: str | None = None,
    fonte: str | None = None,
    etiqueta: str | None = None,
    depois_de: str | None = None,
    limite: int = 50,
) -> dict[str, Any]:
    """Conflitos em aberto com os valores, quem disse cada um e a sugestão."""
    itens: list[dict[str, Any]] = []
    cursor = depois_de or ""
    mais = True
    while mais and len(itens) < limite:
        linhas = await _ler(conn, campo, etiqueta, cursor, limite)
        mais = len(linhas) == limite
        for nome, conflitos in linhas:
            if len(itens) >= limite:
                mais = True
                break
            cursor = nome
            for c in conflitos:
                if campo and c["campo"] != campo:
                    continue
                if fonte and not any(fonte in v["fontes"] for v in c["valores"]):
                    continue
                itens.append({"entidade": nome, **c, "sugestao": sugestao(c)})
    saida: dict[str, Any] = {"itens": itens, "proximo": cursor if mais else None}
    if depois_de is None:
        saida["processos_com_conflito"] = await conn.scalar(
            select(func.count()).select_from(entidades).where(so_os(COM_CONFLITO))
        )
    return saida


async def padroes_de_conflito(
    conn: AsyncConnection, *, campo: str | None = None, etiqueta: str | None = None
) -> dict[str, Any]:
    """O mesmo par de fontes brigando pelo mesmo campo em muitos processos é caso de regra, não de
    decidir um por um. ``cem_vezes``: os que têm vírgula perdida num valor, para decidir antes.
    À parte da lista, porque abre até ``PADROES`` fichas (D-222)."""
    suspeitos: list[str] = []
    contagem: Counter[tuple[str, tuple[str, ...]]] = Counter()
    for nome, conflitos in await _ler(conn, campo, etiqueta, "", PADROES):
        if any(cem_vezes(c) for c in conflitos):
            suspeitos.append(nome)
        for c in conflitos:
            fontes = tuple(sorted({f for v in c["valores"] for f in v["fontes"]}))
            contagem[(c["campo"], fontes)] += 1
    padroes = [
        {"campo": k[0], "fontes": list(k[1]), "processos": n} for k, n in contagem.most_common(15)
    ]
    return {"padroes": padroes, "cem_vezes": suspeitos[:CEM_VEZES]}


async def conferir_decisao(
    conn: AsyncConnection, entidade: str, campo: str, valor: Any, fonte: str | None
) -> dict[str, Any]:
    """O que esta decisão mudaria. Recusa o que não é mais conflito e valor que nenhuma fonte
    informou: em lote, um valor digitado errado passaria despercebido."""
    texto = await conn.scalar(
        select(func.json_extract(em_texto(entidades.c.consolidado), "$.conflitos")).where(
            entidades.c.entidade == entidade
        )
    )
    conflito = next((c for c in json.loads(texto or "[]") if c["campo"] == campo), None)
    if conflito is None:
        raise ValueError("não há conflito em aberto neste campo")
    if fonte is not None:
        achados = [v for v in conflito["valores"] if fonte in v["fontes"]]
        if len(achados) != 1:
            quem = sorted({f for v in conflito["valores"] for f in v["fontes"]})
            raise ValueError(f"a fonte {fonte!r} não informa um valor único: use {', '.join(quem)}")
    else:
        achados = [v for v in conflito["valores"] if comparavel(v["valor"]) == comparavel(valor)]
        if not achados:
            raise ValueError(
                "nenhuma fonte informou este valor; para um valor novo, decida um por um em "
                "POST /v1/entidades/{e}/resolucoes (resolver_conflitos com valor_novo=true)"
            )
    escolha = achados[0]
    return {
        "entidade": entidade,
        "campo": campo,
        "antes": conflito["escolhido"],
        "depois": escolha["valor"],
        "fontes": escolha["fontes"],
        "descartados": [v["valor"] for v in conflito["valores"] if v is not escolha],
    }


# --- O que fazer hoje -----------------------------------------------------------------------


async def clientes_que_veem(conn: AsyncConnection, rotulos: list[str]) -> dict[str, list[str]]:
    """Etiqueta -> clientes que passam a enxergar o processo que a receber."""
    alvo = {conhecimento.normalizar_etiqueta(r) for r in rotulos}
    v = visoes.c
    saida: dict[str, list[str]] = {}
    for r in await conn.execute(
        select(v.etiqueta, v.cliente).where(v.etiqueta.in_(alvo)).order_by(v.cliente)
    ):
        saida.setdefault(r.etiqueta, []).append(r.cliente)
    return saida


async def o_que_muda(
    conn: AsyncConnection, rotulos: list[str], alvo: Any, remover: bool = False
) -> str:
    """O que cada cliente passa (ou deixa) de ver se ``alvo`` ganhar (ou perder) estas etiquetas, em
    frase. Vazio: nada muda para ninguém. ``alvo``: lista de entidades ou consulta."""
    frases = []
    for rotulo, clientes in (await clientes_que_veem(conn, rotulos)).items():
        e = etiquetas.c
        com = select(e.entidade).where(e.etiqueta == rotulo)
        if isinstance(alvo, list):
            tem = 0
            for parte in _pedacos(alvo, 5000):
                achados = com.where(e.entidade.in_(parte)).subquery()
                tem += int(await conn.scalar(select(func.count()).select_from(achados)) or 0)
            n = tem if remover else len(set(alvo)) - tem
        else:
            nome = alvo.selected_columns[0]
            recorte = alvo.where(nome.in_(com) if remover else nome.not_in(com))
            n = int(await conn.scalar(select(func.count()).select_from(recorte.subquery())) or 0)
        if n:
            verbo = "deixa de ver" if remover else "passa a ver"
            verbo = verbo if len(clientes) == 1 else verbo.replace("a ", "am ", 1)
            frases.append(f"{', '.join(clientes)} {verbo} {n} processo(s) por {rotulo}")
    return "; ".join(frases)


async def tokens_vencendo(
    conn: AsyncConnection, agora: float, dias: int = VENCE_EM_DIAS
) -> list[dict[str, Any]]:
    t = compartilhamentos.c
    linhas = await conn.execute(
        select(t.id, t.cliente, t.nome, t.expira)
        .where(t.revogado == 0, t.expira > agora, t.expira <= agora + dias * DIA)
        .order_by(t.expira)
    )
    return [
        {
            "id": r.id,
            "cliente": r.cliente,
            "nome": r.nome,
            "dias_restantes": int((r.expira - agora) // DIA),
        }
        for r in linhas
    ]


# Para quem vai cada item da fila (D-245). O que não está aqui espera o curador.
IA_DO_DIA = {
    "solicitacoes",
    "fonte_fora_do_ar",
    "sem_captura",
    "vigias_atrasadas",
    "regra_da_ia",
    "parciais",
    "fontes_incompletas",
}
# Só melhora mudando código: parser, coletor ou o próprio serviço.
IA_DE_DESENVOLVIMENTO = {
    "formatos",
    "fontes_piorando",
    "controles",
    "coletor_falhando",
    "avisos",
    "scripts_fora_do_repositorio",
    "erro_interno",
}
# Abaixo disto, formato sem parser e problema anotado esperam juntar: uma sessão resolve vários.
PARADAS_PARA_CHAMAR = 10
AVISOS_PARA_CHAMAR = 5


def _para_quem(tipo: str, decide: str) -> str:
    if decide == "ia" and tipo in IA_DO_DIA:
        return "ia"
    return "desenvolvimento" if decide == "ia" and tipo in IA_DE_DESENVOLVIMENTO else "curador"


def chamar_desenvolvimento(itens: list[dict[str, Any]], paradas: int) -> dict[str, Any]:
    """Vale abrir uma sessão com a IA de desenvolvimento? ``agora``, ``pode_esperar`` ou ``nao``,
    com o motivo. ``paradas``: capturas que nenhum parser leu."""
    meus = [i for i in itens if i["para"] == "desenvolvimento"]
    if not meus:
        return {"chamar": "nao", "motivo": "Nada que peça mudança de código."}
    for i in meus:
        muitos = {"formatos": paradas >= PARADAS_PARA_CHAMAR}
        muitos["avisos"] = i["total"] >= AVISOS_PARA_CHAMAR
        muitos["scripts_fora_do_repositorio"] = False
        if muitos.get(i["tipo"], True):
            quanto = f"{paradas} capturas paradas" if i["tipo"] == "formatos" else i["total"]
            return {"chamar": "agora", "motivo": f"{i['titulo']} ({quanto})."}
    return {"chamar": "pode_esperar", "motivo": "É pouco: deixe juntar e resolva de uma vez."}


def _item(
    tipo: str,
    prioridade: int,
    titulo: str,
    total: int,
    exemplos: list[Any],
    ferramenta: str | None,
    argumentos: dict[str, Any],
    decide: str = "ia",
) -> dict[str, Any]:
    return {
        "tipo": tipo,
        "prioridade": prioridade,
        "titulo": titulo,
        "total": total,
        "exemplos": exemplos[:EXEMPLOS],
        "ferramenta": ferramenta,
        "argumentos": argumentos,
        "quem_decide": decide,
        "para": _para_quem(tipo, decide),
        "aceitavel": tipo in aceitos.ACEITAVEIS,
    }


def _sem_data(grupo: Any) -> dict[str, Any]:
    return {k: v for k, v in grupo._mapping.items() if k != "primeiro_visto"}


def _das_trocas(feitas: list[dict[str, Any]], agora: float) -> list[dict[str, Any]]:
    """O que o vigia achou nas trocas de parser (D-183) e o que entrou sem esperar ninguém."""
    itens = []
    for t in feitas:
        if t["situacao"] == trocas.PIOROU and t["em_uso"]:
            itens.append(
                _item(
                    "troca_piorou",
                    1,
                    f"{t['script']}@{t['versao']} lê pior que o anterior: {t['piora']}",
                    1,
                    [t],
                    "decidir_proposta",
                    {"proposta_id": t["id"], "acao": "reverter", "motivo": "lê pior"},
                    decide="curador",
                )
            )
    novas = [t for t in feitas if t["em"] > agora - 3 * DIA and t["automatica"]]
    if voltaram := [t for t in novas if t["situacao"] == trocas.DESFEITA]:
        nomes = ", ".join(f"{t['script']}@{t['versao']}" for t in voltaram)
        itens.append(
            _item(
                "trocas_desfeitas",
                2,
                f"Entrou sozinho, piorou e foi desfeito: {nomes}. A aprovação automática parou",
                len(voltaram),
                voltaram,
                "propostas_de_script",
                {"proposta_id": voltaram[0]["id"]},
            )
        )
    if ficaram := [t for t in novas if t["em_uso"]]:
        nomes = ", ".join(f"{t['script']}@{t['versao']}" for t in ficaram[:3])
        itens.append(
            _item(
                "trocas_automaticas",
                3,
                f"Correções que entraram sem esperar você, nos últimos 3 dias: {nomes}",
                len(ficaram),
                ficaram,
                "propostas_de_script",
                {"proposta_id": ficaram[0]["id"]},
            )
        )
    return itens


def _da_esteira(
    fila: list[dict[str, Any]],
    parada: dict[str, Any] | None,
    regras_novas: list[dict[str, Any]],
    agora: float,
) -> list[dict[str, Any]]:
    """As correções do fiscal: as que têm prazo correndo e as regras que já entraram (D-326)."""
    itens = []
    if fila:
        x = fila[0]
        onde = "propostas_de_script" if x["tipo"] == esteira.PARSER else "regras_de_indicador"
        ver = {"proposta_id": x["id"]} if x["tipo"] == esteira.PARSER else {"indicador": x["nome"]}
        dias = math.ceil((x["entra_em"] - agora) / DIA)
        quando = "em menos de um dia" if dias <= 1 else f"em {dias} dias"
        titulo = f"Correções do fiscal que só acrescentam: a primeira entra {quando}, se você não"
        titulo += " recusar"
        if parada:
            titulo = f"Correções do fiscal esperando, com a esteira parada: {parada['por']}"
        itens.append(_item("esteira", 2, titulo, len(fila), fila, onde, ver, decide="curador"))
    elif parada and parada["quem"] in trocas.SOZINHAS:
        titulo = f"A esteira do fiscal parou sozinha: {parada['por']}"
        itens.append(_item("esteira", 2, titulo, 1, [], None, {}, decide="curador"))
    if regras_novas:
        nomes = ", ".join(f"{r['indicador']} v{r['versao']}" for r in regras_novas[:3])
        itens.append(
            _item(
                "regras_do_fiscal",
                3,
                f"Regras do fiscal que entraram sem esperar você, nos últimos 3 dias: {nomes}",
                len(regras_novas),
                [f"{r['indicador']}: {r['ganham']} processo(s)" for r in regras_novas],
                "regras_de_indicador",
                {"indicador": regras_novas[0]["indicador"]},
                decide="curador",
            )
        )
    return itens


async def hoje(
    conn: AsyncConnection,
    retrato: dict[str, Any],
    curador: bool,
    agora: float | None = None,
    scripts_locais: Sequence[str] = (),
    parados: Sequence[str] = (),
    piorando: Sequence[dict[str, Any]] = (),
    repetidas: Sequence[dict[str, Any]] = (),
    configuracao: Sequence[Aviso] = (),
    webhooks: Sequence[dict[str, Any]] = (),
    travados: Sequence[dict[str, Any]] = (),
    fora_do_ritmo: Sequence[dict[str, Any]] = (),
    parada: dict[str, Any] | None = None,
    fixos: Collection[str] = (),
) -> dict[str, Any]:
    """Uma fila só, do que mais atrasa o cliente ao que pode esperar. ``quem_decide`` diz se a IA
    resolve ou se é preciso o curador, e ``para``, quem deve pegar: ``curador``, ``ia`` ou
    ``desenvolvimento``. Nomes de cliente dos tokens só aparecem para ele."""
    agora = time.time() if agora is None else agora
    itens: list[dict[str, Any]] = []
    convive = await aceitos.ler(conn)
    configuracao = [
        a
        for a in configuracao
        if a.nivel == ERRO or f"{aceitos.CONFIGURACAO}{a.codigo}" not in convive
    ]

    for m in retrato["melhorias"]:
        # Formato e script com problema têm o item deles, com a ferramenta de reparo.
        if m["codigo"] in ("formato_sem_script", "script_falhando"):
            continue
        # A memória e o disco avisam antes (D-223, D-302): quando acabam, o serviço já parou.
        if (alta := m["gravidade"] == "alta") or m["codigo"] in ("memoria", "disco_enche"):
            vez = 1 if alta else 3
            itens.append(_item(m["codigo"], vez, m["titulo"], 1, [], "ver_operacao", SITUACAO))

    if travados:
        itens.append(
            _item(
                "clientes_travados",
                1,
                "Clientes travados: libere se for alarme falso",
                len(travados),
                [{"cliente": t["cliente"], "o_que": t["detalhes"]} for t in travados]
                if curador
                else [],
                None,  # só o curador, em Clientes › Acessos
                {},
                decide="curador",
            )
        )

    if fora_do_ritmo:
        itens.append(
            _item(
                "clientes_fora_do_ritmo",
                3,
                "Programas que passam do limite ou repetem a mesma chamada: avise quem cuida deles",
                len(fora_do_ritmo),
                [{"quem": x["quem"], "o_que": x["motivos"][0]} for x in fora_do_ritmo[:EXEMPLOS]]
                if curador
                else [],
                None,  # em Operação › Saúde
                {},
                decide="curador",
            )
        )

    s = solicitacoes.c
    linhas = (
        await conn.execute(
            select(s.id, s.numero, s.peca, s.cliente, s.excedente)
            .where(s.estado == "pendente")
            .order_by(s.id)
            .limit(EXEMPLOS)
        )
    ).all()
    if linhas:
        n = await conn.scalar(
            select(func.count()).select_from(solicitacoes).where(s.estado == "pendente")
        )
        itens.append(
            _item(
                "solicitacoes",
                1,
                "Clientes esperando resposta de um pedido",
                n or 0,
                [dict(r._mapping) for r in linhas],
                "decidir_solicitacao",
                {"codigos": [r.id for r in linhas], "acao": "encaminhar"},
            )
        )

    todas = await vigias.listar(conn, agora, fixos=fixos)
    if esperando := [v for v in todas if v["estado"] == vigias.EM_ANALISE]:
        itens.append(
            _item(
                "vigias_em_analise",
                1,
                "Vigias de clientes acima do limite, esperando a sua aprovação",
                len(esperando),
                [{k: v[k] for k in ("id", "cliente", "por", "motivo")} for v in esperando],
                "decidir_solicitacao",
                {"vigia": esperando[0]["id"], "acao": "aprovar"},
                decide="curador",
            )
        )

    f = pedidos.c
    velho = f.criado_em < agora - DIA
    na_fila = await conn.execute(
        select(
            f.sistema,
            f.tribunal,
            func.count().label("n"),
            func.count().filter(velho).label("velhos"),
        )
        .where(f.estado.in_(EM_ABERTO), f.criado_em < agora - atendimento.PRESENTE)
        .group_by(f.sistema, f.tribunal)
    )
    paradas = await pausas.atuais(conn, agora)
    com_motivo = {p["sistema"] for p in paradas}
    presenca = await atendimento.ler(conn, agora)
    filas: dict[str, dict[str, Any]] = {}
    for r in na_fila:
        # Com robô passando, um dia ainda é fila; sem ninguém, duas horas já é problema (D-181).
        sozinha = r.sistema not in com_motivo and not presenca.atende(r.sistema, r.tribunal)
        n = r.n if sozinha else r.velhos
        if not n:
            continue
        x = filas.setdefault(r.sistema or "(sem sistema)", {"pedidos": 0, "sem_robo": False})
        x["pedidos"] += n
        x["sem_robo"] |= sozinha
    if filas:
        maiores = sorted(filas.items(), key=lambda kv: -kv[1]["pedidos"])
        orfas = [nome for nome, x in maiores if x["sem_robo"]]
        titulo = "Pedidos de captura há mais de um dia na fila"
        if orfas:
            titulo = f"Pedidos parados: nenhum robô atende {', '.join(orfas[:3])}" + (
                f" e mais {len(orfas) - 3}" if len(orfas) > 3 else ""
            )
        itens.append(
            _item(
                "pedidos_parados",
                2,
                titulo,
                sum(x["pedidos"] for x in filas.values()),
                [{"sistema": nome, **x} for nome, x in maiores],
                "ver_operacao",
                SITUACAO,
            )
        )

    if sem_login := [p for p in paradas if p["motivo"] == pausas.LOGIN_VENCIDO]:
        nomes = ", ".join(p["sistema"].removeprefix(pausas.COLETOR) for p in sem_login)
        itens.append(
            _item(
                "login_vencido",
                1,
                f"Login vencido em {nomes}: nada é capturado ali até alguém renovar",
                len(sem_login),
                [{k: p[k] for k in ("sistema", "detalhe", "quem")} for p in sem_login],
                "devolver_tarefa",
                {"reabrir": [f"pausa:{p['sistema']}" for p in sem_login]},
                decide="curador",
            )
        )
    if caidas := [
        p for p in paradas if p["motivo"] == pausas.FORA_DO_AR and p["desde"] < agora - DIA
    ]:
        itens.append(
            _item(
                "fonte_fora_do_ar",
                2,
                "Fontes fora do ar há mais de um dia: os pedidos esperam e o cliente já sabe",
                len(caidas),
                [{k: p[k] for k in ("sistema", "detalhe", "falhas")} for p in caidas],
                "devolver_tarefa",
                {"reabrir": [f"pausa:{p['sistema']}" for p in caidas]},
            )
        )
    if voltaram := await tarefas.devolvidas(conn, agora):
        itens.append(
            _item(
                "tarefas_devolvidas",
                2,
                "Tarefas que um agente não conseguiu fazer, com o motivo",
                len(voltaram),
                voltaram,
                "devolver_tarefa",
                {"reabrir": [t["chave"] for t in voltaram]},
                decide="curador",
            )
        )

    g = grupos.c
    formatos = (
        await conn.execute(
            select(g.id, g.fonte, g.tipo, g.motivo, g.primeiro_visto)
            .where(g.estado == "aberto")
            .order_by(g.ultimo_visto.desc())
        )
    ).all()
    # Parada há um mês, quem decide é a pessoa: conserta ou descarta (D-275).
    if velhos := [x for x in formatos if x.primeiro_visto < agora - 30 * DIA]:
        a = auditoria.c
        ficam = set(
            await conn.scalars(
                select(a.alvo).where(a.acao == "manter_pendencia", a.quando > agora - 30 * DIA)
            )
        )
        velhos = [x for x in velhos if f"grupo:{x.id}" not in ficam]
    if velhos:
        formatos = [x for x in formatos if x not in velhos]
        itens.append(
            _item(
                "formatos_parados",
                2,
                "Capturas paradas há mais de 30 dias: consertar ou descartar?",
                len(velhos),
                [_sem_data(r) for r in velhos],
                "decidir_pendencia",
                {"grupo_id": velhos[0].id, "acao": "descartar"},
                decide="curador",
            )
        )
    if formatos:
        itens.append(
            _item(
                "formatos",
                2,
                "Formatos de captura que nenhum script entendeu",
                len(formatos),
                [_sem_data(r) for r in formatos],
                "preparar_reparo",
                {"grupo_id": formatos[0].id},
            )
        )

    if piorando:
        itens.append(
            _item(
                "fontes_piorando",
                2,
                "Fontes que passaram a preencher menos da ficha",
                len(piorando),
                [{k: i[k] for k in ("fonte", "nota", "antes", "por_que")} for i in piorando],
                "ver_operacao",
                {"visao": "notas"},
            )
        )

    avisos = (
        await conn.execute(
            select(sinais.c.id, sinais.c.categoria, sinais.c.entidade)
            .where(sinais.c.estado == "aberto")
            .order_by(sinais.c.categoria.not_in(("dado_errado", "dado_faltando")), sinais.c.id)
        )
    ).all()
    if avisos:
        itens.append(
            _item(
                "avisos",
                2 if avisos[0].categoria in ("dado_errado", "dado_faltando") else 3,
                "Avisos de problema sem resposta",
                len(avisos),
                [dict(r._mapping) for r in avisos],
                "listar_sinais",
                {"sinal_id": avisos[0].id},
            )
        )

    total, ids = await propostas.a_decidir(conn, EXEMPLOS)
    # Aponta a leitura, não a aprovação: decidir sem ver os testes é o que se quer evitar.
    if total:
        titulo = "Scripts testados esperando aprovação"
        lido = {"proposta_id": ids[0]}
        itens.append(
            _item("parsers", 2, titulo, total, ids, "propostas_de_script", lido, "curador")
        )

    itens += _das_trocas(await trocas.recentes(conn), agora)
    itens += _da_esteira(
        await esteira.esperando(conn),
        await esteira.parada(conn),
        await esteira.regras_que_entraram(conn, agora - 3 * DIA),
        agora,
    )

    if parada:
        oque = "monta" if parada["etapa"] == "regras" else "lê"
        sai = ", ".join(f"{c} ({n})" for c, n in list(parada["sai"].items())[:4])
        itens.append(
            _item(
                "fichas_pararam",
                1,
                f"A versão nova {oque} as fichas com menos dados, e parei antes de gravar. De "
                f"{parada['vistas']} testadas, {parada['piores']} perderiam: {sai}",
                parada["piores"],
                parada["exemplos"],
                None,
                {},
                decide="curador",
            )
        )
    espera = await releitura.pendentes(conn, EXEMPLOS)
    if espera["total"]:
        sai = ", ".join(f"{campo} ({n})" for campo, n in list(espera["sai"].items())[:4])
        itens.append(
            _item(
                "releituras",
                2,
                f"Fichas que o parser novo leria com menos dados. Sai: {sai}",
                espera["total"],
                [i["entidade"] for i in espera["itens"]],
                None,
                {},
                decide="curador",
            )
        )
    if espera["sem_captura"]["total"]:
        itens.append(
            _item(
                "sem_captura",
                3,
                "Fichas de parser antigo sem a captura original: só pedindo de novo",
                espera["sem_captura"]["total"],
                espera["sem_captura"]["entidades"],
                None,
                {},
            )
        )

    for quebrado in (await coletores.falhando(conn, agora))[:EXEMPLOS]:
        nome, versao = quebrado["nome"], quebrado["versao"]
        voltar = quebrado["voltar_para"]
        itens.append(
            _item(
                "coletor_falhando",
                1,
                f"O coletor {nome} v{versao} trouxe {quebrado['nao_entendidas']} de "
                f"{quebrado['capturas']} capturas que ninguém entendeu em "
                f"{coletores.JANELA_DIAS} dias"
                + (f": dá para voltar à v{voltar}" if voltar else ": a fonte pode ter mudado"),
                quebrado["nao_entendidas"],
                [quebrado],
                "decidir_versao" if voltar else "coletores",
                {"tipo": "coletor", "nome": nome, "versao": voltar} if voltar else {"nome": nome},
                decide="curador" if voltar else "ia",
            )
        )

    if com_erro := [
        (v, onde, b)
        for v in todas
        for onde, b in v["buscas"].items()
        if v["estado"] == vigias.ATIVA and b.get("erro_em", 0) > agora - DIA
    ]:
        itens.append(
            _item(
                "vigias_com_erro",
                2,
                f"{len(com_erro)} busca(s) de vigia não deram certo: continuam por fazer",
                len(com_erro),
                [{"vigia": v["id"], "onde": onde, "erro": b["erro"]} for v, onde, b in com_erro],
                "vigiar",
                {},
            )
        )

    if sem_acesso := [v for v in todas if v["estado"] == vigias.SEM_ACESSO]:
        itens.append(
            _item(
                "vigias_sem_acesso",
                3,
                f"{len(sem_acesso)} vigia(s) pararam: o cliente ficou sem acesso. Nada a fazer, se "
                "ele saiu",
                len(sem_acesso),
                [{k: v[k] for k in ("id", "cliente", "por")} for v in sem_acesso]
                if curador
                else [],
                "vigiar",
                {"voltar": sem_acesso[0]["id"]},
            )
        )

    hoje_, limite = vigias.hoje(agora), vigias.hoje(agora + vigias.AVISA_ANTES_DIAS * DIA)
    if terminam := [
        v for v in todas if v["estado"] == vigias.ATIVA and v["ate"] and hoje_ <= v["ate"] <= limite
    ]:
        itens.append(
            _item(
                "vigias_terminando",
                2,
                f"{len(terminam)} vigia(s) terminam em até {vigias.AVISA_ANTES_DIAS} dias: renove, "
                "se o cliente continua",
                len(terminam),
                [{k: v[k] for k in ("id", "por", "ate")} for v in terminam],
                "vigiar",
                {},
            )
        )

    if atrasadas := [v for v in todas if v["atrasada"]]:
        sem_coletor = sum(not v["coletores"] and not v["a_mao"] for v in atrasadas)
        itens.append(
            _item(
                "vigias_atrasadas",
                2,
                f"{len(atrasadas)} vigia(s) sem busca há mais de dois prazos"
                + (f"; {sem_coletor} sem coletor que saiba buscar" if sem_coletor else ""),
                len(atrasadas),
                [{k: v[k] for k in ("id", "por", "ultima_em", "coletores")} for v in atrasadas],
                "capturas_pendentes",
                {},
            )
        )

    for tipo, tabela, argumento, titulo in (
        ("coletores", tabelas.coletores, "nome", "Coletores salvos pela IA esperando aprovação"),
        ("roteiros", tabelas.roteiros, "roteiro", "Roteiros salvos pela IA esperando aprovação"),
    ):
        if novos := await versionados.rascunhos(conn, tabela):
            itens.append(
                _item(
                    tipo,
                    2,
                    titulo,
                    len(novos),
                    novos,
                    "coletores",
                    {argumento: novos[0]["nome"], "versao": novos[0]["versao"]},
                    decide="curador",
                )
            )

    if propostas_regra := await regras.pendentes(conn):
        itens.append(
            _item(
                "regras_de_indicador",
                2,
                "Regras de indicador propostas esperando decisão",
                len(propostas_regra),
                propostas_regra,
                "regras_de_indicador",
                {"indicador": propostas_regra[0]["indicador"]},
                decide="curador",
            )
        )

    if repetidas:
        itens.append(
            _item(
                "regra_da_ia",
                2,
                "Leituras que a IA repete do mesmo jeito: dá para virar regra e parar de gastar IA",
                len(repetidas),
                list(repetidas),
                "propor_regra_de_indicador",
                {"indicador": repetidas[0]["indicador"], "da_ia": True},
            )
        )

    abertas = select(entidades.c.entidade).where(so_os(COM_SUGESTAO))
    if n := await conn.scalar(select(func.count()).select_from(abertas.subquery())):
        itens.append(
            _item(
                "sugestoes_ia",
                2,
                "Processos em que uma IA leu outro valor e não pôde trocar sozinha",
                n,
                list((await conn.execute(abertas.limit(EXEMPLOS))).scalars()),
                "casos_para_ia",
                {"por": "sugestao"},
                decide="curador",
            )
        )

    corrigir, exemplos = await correcoes.abertas(conn)
    if corrigir:
        itens.append(
            _item(
                "correcoes",
                2,
                "Correções que um software mandou sobre a leitura de publicações",
                corrigir,
                [{"entidade": i["numero"], **i} for i in exemplos],
                "resolver_conflitos",
                {
                    "itens": [
                        {
                            "entidade": exemplos[0]["numero"],
                            "campo": "publicacao:{publicacao}:{campo}".format(**exemplos[0]),
                            "valor": exemplos[0]["certo"],
                        }
                    ],
                    "valor_novo": True,
                },
                decide="curador",
            )
        )

    if parados:
        itens.append(
            _item(
                "scripts_locais_superados",
                3,
                "Scripts locais que a imagem já superou: dá para arquivar",
                len(parados),
                list(parados),
                "decidir_proposta",
                {"script": parados[0], "acao": "arquivar"},
                decide="curador",
            )
        )

    if scripts_locais:
        itens.append(
            _item(
                "scripts_fora_do_repositorio",
                3,
                "Parsers que só existem na produção: nenhum teste do repositório os protege",
                len(scripts_locais),
                list(scripts_locais),
                "consultar_script",
                {"nome": scripts_locais[0]},
            )
        )

    vencendo = await tokens_vencendo(conn, agora)
    if vencendo:
        itens.append(
            _item(
                "tokens_vencendo",
                1 if vencendo[0]["dias_restantes"] <= 3 else 3,
                f"Acessos que vencem em até {VENCE_EM_DIAS} dias: renove no painel, em Acessos",
                len(vencendo),
                vencendo if curador else [],
                None,
                {},
                decide="curador",
            )
        )

    parciais = Filtro(apenas_parciais=True).aplicar(select(entidades.c.entidade))
    sem_pedido = parciais.where(
        entidades.c.entidade.not_in(select(f.entidade).where(f.estado.in_(EM_ABERTO)))
    )
    n = await conn.scalar(select(func.count()).select_from(sem_pedido.subquery()))
    if n:
        exemplos = list((await conn.execute(sem_pedido.limit(EXEMPLOS))).scalars())
        itens.append(
            _item(
                "parciais",
                3,
                "Fichas com captura parcial e sem pedido de nova captura",
                n,
                exemplos,
                "pedir_capturas",
                {"parciais": True},
            )
        )

    avaliados = await controles.avaliar(conn, agora)
    if mudaram := [c for c in avaliados if c["problemas"]]:
        itens.append(
            _item(
                "controles",
                1,
                "O processo de controle não saiu como sempre: a página da fonte pode ter mudado",
                len(mudaram),
                [f"{c['fonte']}: {'; '.join(c['problemas'])}" for c in mudaram],
                "ver_operacao",
                {"visao": "controles"},
            )
        )

    cortadas = await consultas.fontes_incompletas(conn, limite=EXEMPLOS, sem_pedido=True)
    if cortadas["fontes"]:
        pior = next(iter(cortadas["fontes"]))
        itens.append(
            _item(
                "fontes_incompletas",
                3,
                "Capturas cortadas: outra fonte mostra andamentos que faltam nesta. "
                + ", ".join(f"{f} ({n})" for f, n in list(cortadas["fontes"].items())[:4]),
                sum(cortadas["fontes"].values()),
                [f"{i['numero']}: {i['resumo']}" for i in cortadas["itens"]],
                "pedir_capturas",
                {"incompletas": pior},
            )
        )

    n = await conn.scalar(select(func.count()).select_from(entidades).where(so_os(COM_CONFLITO)))
    if n:
        com_conflito = select(entidades.c.entidade).where(so_os(COM_CONFLITO))
        exemplos = list((await conn.execute(com_conflito.limit(EXEMPLOS))).scalars())
        itens.append(
            _item(
                "conflitos",
                3,
                "Processos em que as fontes discordam",
                n,
                exemplos,
                "listar_conflitos",
                {},
                decide="curador",
            )
        )

    if webhooks:
        itens.append(
            _item(
                "webhooks",
                2,
                "Clientes sem receber o aviso de mudança",
                len(webhooks),
                [w if curador else {"motivo": w["motivo"]} for w in webhooks[:EXEMPLOS]],
                None,
                {},
                decide="curador",
            )
        )

    if configuracao:
        itens.append(
            _item(
                "configuracao",
                2 if any(a.nivel == ERRO for a in configuracao) else 3,
                "Configuração arriscada: ajuste no .env e suba de novo",
                len(configuracao),
                [
                    {
                        "codigo": a.codigo,
                        "aviso": a.mensagem,
                        "correcao": a.correcao,
                        "aceitavel": a.nivel != ERRO,
                    }
                    for a in configuracao
                ],
                None,  # quem corrige é o dono, no .env
                {},
                decide="curador",
            )
        )

    totais = {i["tipo"]: i["total"] for i in itens}
    itens = [
        i
        for i in itens
        if i["tipo"] not in convive
        or not i["aceitavel"]
        or aceitos.cresceu(i["total"], convive[i["tipo"]]["total"])
    ]
    de_volta = {i["tipo"] for i in itens}
    itens.sort(key=lambda i: i["prioridade"])
    return {
        "quando": agora,
        "tudo_em_dia": not itens,
        "eficiencia": retrato["eficiencia"],
        "movimento": retrato["volume_24h"]["por_hora"],
        "desenvolvimento": chamar_desenvolvimento(
            itens, sum(retrato["pendencias"]["itens_por_motivo"].values())
        ),
        "itens": itens,
        # O que saiu da fila por decisão do curador, com quantos há agora (D-356).
        "aceitos": [
            {
                "tipo": tipo,
                "titulo": aceitos.titulo(tipo),
                "aceito": a["total"],
                "agora": totais.get(tipo, 0),
                "desde": a["desde"],
            }
            for tipo, a in convive.items()
            if tipo not in de_volta
        ],
    }
