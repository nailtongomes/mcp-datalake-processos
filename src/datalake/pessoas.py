"""Cadastro de pessoas e advogados a partir dos processos (D-57).

Cada processo consolidado vira linhas em ``vinculos``: uma por parte, por advogado e por busca
de descoberta que o achou. A pessoa é a agregação dos vínculos com a mesma chave forte:

- ``cpf:``/``cnpj:`` só quando o dígito verificador confere;
- ``oab:UF123`` para advogado (e para a busca por OAB, que acha o processo antes da capa).

Quem vem só com nome fica sem chave: não se junta a ninguém. Nome igual com documentos
diferentes, ou nome igual com e sem documento, aparece em ``homonimos`` para o curador olhar;
nada é unido por nome sozinho.

Advogado com inscrição em mais de uma UF é um só (D-109): a ficha já juntou as OABs dele, e o
índice guarda a suplementar como apelido da principal (``principal``). Qualquer uma acha a mesma
pessoa, e as listas mostram um registro.

O CPF do advogado serve para ligar, não para mostrar (D-315). Ele nunca vai para cá: vira um código
(``adv:`` e um resumo com o sal desta base), que é apelido da OAB no processo em que a publicação
a trouxe. Nos outros processos do mesmo CPF, a OAB acha o advogado pelo código.

Escopo (LGPD): o leitor só vê vínculos de processos da carteira dele. Buscar um CPF com token
de cliente nunca revela processo de outro cliente, nem que ele existe.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, delete, func, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .chaves import chave_pessoa, documento_forte, normalizar_oab
from .conhecimento import entidades_da_visao, ve_tudo
from .consolidacao import Registro, normalizar
from .db import inserir
from .schema import entidades, sais, vinculos

POLOS = ("ativo", "passivo", "outros")
PAPEIS = ("parte", "advogado", "busca")
LOTE_CHAVES = 500  # chaves por consulta: o SQLite limita as variáveis


def _curto(valor: Any, n: int = 300) -> str | None:
    texto = " ".join(str(valor or "").split())
    return texto[:n] or None


def cpf_por_advogado(registros: Iterable[Registro]) -> dict[str, str]:
    """Nome do advogado -> CPF, pelo que as capas do processo trazem. Dois CPFs com o mesmo nome no
    mesmo processo: ninguém sabe qual é qual, e o nome fica de fora."""
    achados: dict[str, set[str]] = {}
    for r in registros:
        for p in (r.dados.get("partes") if isinstance(r.dados, dict) else None) or []:
            for a in (p.get("advogados") if isinstance(p, dict) else None) or []:
                if isinstance(a, dict) and (cpf := documento_forte(a.get("cpf"))):
                    achados.setdefault(normalizar(str(a.get("nome") or "")), set()).add(cpf)
    return {nome: next(iter(cpfs)) for nome, cpfs in achados.items() if nome and len(cpfs) == 1}


async def codigos_de_advogado(
    conn: AsyncConnection, registros: Iterable[Registro]
) -> dict[str, str]:
    """Nome -> ``adv:`` mais o código do CPF. O sal nasce no primeiro uso e fica na base."""
    if not (cpfs := cpf_por_advogado(registros)):
        return {}
    ler = select(sais.c.valor).where(sais.c.nome == "advogado")
    if (sal := await conn.scalar(ler)) is None:
        novo = inserir(conn, sais).values(nome="advogado", valor=secrets.token_hex(32))
        await conn.execute(novo.on_conflict_do_nothing())
        sal = await conn.scalar(ler)
    chave = str(sal).encode()
    return {
        nome: "adv:" + hmac.new(chave, cpf.encode(), hashlib.sha256).hexdigest()[:20]
        for nome, cpf in cpfs.items()
    }


def vinculos_de(
    entidade: str, consolidado: dict[str, Any], codigos: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Linhas de ``vinculos`` de um processo, sem repetir (mesma pessoa no mesmo papel)."""
    linhas: dict[tuple[Any, ...], dict[str, Any]] = {}

    def acrescentar(**campos: Any) -> None:
        nome = _curto(campos.get("nome"))
        # Todas as linhas com as mesmas colunas: o insert vai em lote.
        v = dict.fromkeys(("chave", "polo", "documento", "representa", "principal")) | campos
        v.update(entidade=entidade, nome=nome, nome_norm=normalizar(nome) if nome else None)
        k = (v["papel"], v.get("chave") or v["nome_norm"], v.get("polo"), v.get("representa"))
        if k[1] and k not in linhas:
            linhas[k] = v

    listas = consolidado.get("listas", {})
    for p in listas.get("partes", []):
        polo = p.get("polo") if p.get("polo") in POLOS else "outros"
        documento = "".join(c for c in str(p.get("documento") or "") if c.isdigit())[:20] or None
        acrescentar(
            papel="parte",
            chave=documento_forte(documento),
            nome=p.get("nome"),
            polo=polo,
            documento=documento,
        )
        for a in p.get("advogados") or []:
            validas = map(normalizar_oab, [a.get("oab"), *a.get("oabs", [])])
            chaves: list[str | None] = [f"oab:{o}" for o in dict.fromkeys(validas) if o]
            if codigo := (codigos or {}).get(normalizar(str(a.get("nome") or ""))):
                chaves.append(codigo)
            chaves = chaves or [None]
            for inscricao in chaves:
                acrescentar(
                    papel="advogado",
                    chave=inscricao,
                    nome=a.get("nome"),
                    polo=polo,
                    representa=_curto(p.get("nome")),
                    principal=chaves[0] if inscricao != chaves[0] else None,
                )
    conhecidos = {v["chave"] for v in linhas.values()}
    for pub in listas.get("publicacoes", []):
        for a in pub.get("advogados") or []:
            if (inscricao := normalizar_oab(a.get("oab"))) and f"oab:{inscricao}" not in conhecidos:
                acrescentar(papel="advogado", chave=f"oab:{inscricao}", nome=a.get("nome"))
    for b in listas.get("buscas", []):
        # Busca por nome ou lista não é pessoa: fica só a chave forte (de onde veio o processo).
        if chave := chave_pessoa(f"{b.get('por')}:{b.get('valor')}"):
            acrescentar(papel="busca", chave=chave, nome=None)
    return list(linhas.values())


async def gravar(
    conn: AsyncConnection,
    entidade: str,
    consolidado: dict[str, Any] | None,
    registros: Iterable[Registro] = (),
) -> None:
    await conn.execute(delete(vinculos).where(vinculos.c.entidade == entidade))
    if consolidado is None:
        return
    codigos = await codigos_de_advogado(conn, registros)
    if linhas := vinculos_de(entidade, consolidado, codigos):
        await conn.execute(insert(vinculos), linhas)


def _no_escopo[S: Select[*tuple[Any, ...]]](consulta: S, cliente: str | None) -> S:
    if cliente is not None and not ve_tudo(cliente):
        consulta = consulta.where(vinculos.c.entidade.in_(entidades_da_visao(cliente)))
    return consulta


def tem_chave(chave: str, cliente: str | None = None) -> ColumnElement[bool]:
    """O vínculo é desta pessoa. A OAB vale também pelo código do mesmo advogado (D-315), e a raiz
    do CNPJ (``cnpj:`` e 8 dígitos), pela matriz e por todas as filiais (D-338)."""
    if re.fullmatch(r"cnpj:\d{8}", chave):
        return and_(vinculos.c.chave >= chave, vinculos.c.chave < f"{chave}:")
    if not chave.startswith("oab:"):
        return vinculos.c.chave == chave
    v, o = vinculos.alias("v"), vinculos.alias("o")
    codigos = (
        select(v.c.chave)
        .join(o, and_(o.c.entidade == v.c.entidade, o.c.chave == chave))
        .where(
            v.c.principal == func.coalesce(o.c.principal, o.c.chave),
            v.c.chave.startswith("adv:"),
        )
    )
    if cliente is not None and not ve_tudo(cliente):
        codigos = codigos.where(o.c.entidade.in_(entidades_da_visao(cliente)))
    return or_(vinculos.c.chave == chave, vinculos.c.chave.in_(codigos))


def entidades_com(
    chave: str | None = None,
    nome: str | None = None,
    polo: str | None = None,
    cliente: str | None = None,
) -> Select[Any]:
    """Subconsulta para o filtro da base (``documento``, ``oab``, ``polo``): usa o índice. A OAB
    acha também os processos do mesmo advogado em que ela não veio (D-315)."""
    consulta = select(vinculos.c.entidade)
    if chave:
        consulta = consulta.where(tem_chave(chave, cliente))
    if nome:
        consulta = consulta.where(vinculos.c.nome_norm == normalizar(nome))
    if polo:
        consulta = consulta.where(vinculos.c.polo == polo)
    return consulta


async def _mesmas(
    conn: AsyncConnection, chaves: Iterable[str], cliente: str | None
) -> dict[str, list[str]]:
    """Para cada OAB, todas as do mesmo advogado, a principal primeiro (D-109), e no fim o código
    do CPF dele, que acha os processos sem OAB (D-315).

    Só vale o que a própria ficha juntou, e só nos processos que ``cliente`` enxerga: a
    ligação feita num processo de outra carteira não aparece aqui. Chave sem par fica de fora."""
    vistas: set[str] = set()
    vizinhas: dict[str, set[str]] = {}
    novas = {c for c in chaves if c.startswith(("oab:", "adv:"))}
    while novas:
        lista = sorted(novas)
        vistas |= novas
        novas = set()
        for i in range(0, len(lista), LOTE_CHAVES):
            parte = lista[i : i + LOTE_CHAVES]
            pares = await conn.execute(
                _no_escopo(
                    select(vinculos.c.chave, vinculos.c.principal)
                    .where(
                        vinculos.c.principal.is_not(None),
                        or_(vinculos.c.chave.in_(parte), vinculos.c.principal.in_(parte)),
                    )
                    .distinct(),
                    cliente,
                )
            )
            for r in pares:
                vizinhas.setdefault(r.chave, set()).add(r.principal)
                vizinhas.setdefault(r.principal, set()).add(r.chave)
                novas |= {r.chave, r.principal} - vistas
    if not vizinhas:
        return {}
    usos: dict[str, int] = {}
    todas = sorted(vizinhas)
    for i in range(0, len(todas), LOTE_CHAVES):
        contadas = await conn.execute(
            _no_escopo(
                select(vinculos.c.chave, func.count(func.distinct(vinculos.c.entidade)).label("n"))
                .where(vinculos.c.chave.in_(todas[i : i + LOTE_CHAVES]))
                .where(vinculos.c.principal.is_(None), vinculos.c.papel == "advogado")
                .group_by(vinculos.c.chave),
                cliente,
            )
        )
        usos.update({r.chave: r.n for r in contadas})
    saida: dict[str, list[str]] = {}
    for inicio in todas:
        if inicio in saida:
            continue
        grupo, fila = {inicio}, [inicio]
        while fila:
            for outra in vizinhas[fila.pop()] - grupo:
                grupo.add(outra)
                fila.append(outra)
        ordem = sorted(grupo, key=lambda c: (c.startswith("adv:"), -usos.get(c, 0), c))
        saida.update(dict.fromkeys(ordem, ordem))
    return saida


async def chaves_da_pessoa(conn: AsyncConnection, chave: str, cliente: str | None) -> list[str]:
    """A chave pedida e as outras OABs do mesmo advogado; a principal vem primeiro."""
    return (await _mesmas(conn, [chave], cliente)).get(chave, [chave])


def _oabs(chaves: list[str]) -> dict[str, list[str]]:
    oabs = [c.removeprefix("oab:") for c in chaves if c.startswith("oab:")]
    return {"oabs": oabs} if len(oabs) > 1 else {}


def _nome_do_advogado(nomes: dict[str, int], chaves: list[str]) -> str | None:
    """O mais usado; entre grafias do mesmo CPF, a mais completa."""
    if any(c.startswith("adv:") for c in chaves):
        return max(nomes, key=lambda n: (len(n.split()), nomes[n], n)) if nomes else None
    return max(nomes, key=lambda n: (nomes[n], n)) if nomes else None


async def pessoa(conn: AsyncConnection, chave: str, cliente: str | None) -> dict[str, Any] | None:
    """A pessoa de uma chave: nomes como aparecem, papéis e quantos processos. ``chave`` volta
    como foi pedida; advogado com mais de uma inscrição traz todas em ``oabs``."""
    chaves = await chaves_da_pessoa(conn, chave, cliente)
    linhas = (
        await conn.execute(
            _no_escopo(
                select(
                    vinculos.c.nome,
                    vinculos.c.papel,
                    vinculos.c.polo,
                    func.count(func.distinct(vinculos.c.entidade)).label("processos"),
                )
                .where(vinculos.c.chave.in_(chaves))
                .group_by(vinculos.c.nome, vinculos.c.papel, vinculos.c.polo),
                cliente,
            )
        )
    ).all()
    if not linhas:
        return None
    total = (
        await conn.execute(
            _no_escopo(
                select(func.count(func.distinct(vinculos.c.entidade))).where(
                    vinculos.c.chave.in_(chaves)
                ),
                cliente,
            )
        )
    ).scalar_one()
    nomes: dict[str, int] = {}
    papeis: dict[str, int] = {}
    for r in linhas:
        if r.nome:
            nomes[r.nome] = nomes.get(r.nome, 0) + r.processos
        rotulo = r.papel if r.papel != "parte" else f"parte ({r.polo})"
        papeis[rotulo] = papeis.get(rotulo, 0) + r.processos
    tipo, _, valor = chave.partition(":")
    return {
        "chave": chave,
        "tipo": tipo,
        "valor": valor,
        **_oabs(chaves),
        "nome": _nome_do_advogado(nomes, chaves),
        "nomes": dict(sorted(nomes.items(), key=lambda kv: -kv[1])),
        "papeis": papeis,
        "processos": total,
    }


async def processos_da_pessoa(
    conn: AsyncConnection,
    chave: str,
    cliente: str | None,
    polo: str | None = None,
    papel: str | None = None,
    depois_de: str | None = None,
    limite: int = 100,
) -> dict[str, Any]:
    """Processos de uma chave, com o papel em cada um; de quem foi achado só pela busca
    (descoberta por OAB) aparece ``busca`` — onde ainda falta habilitar."""
    chaves = await chaves_da_pessoa(conn, chave, cliente)
    consulta = select(vinculos.c.entidade).where(vinculos.c.chave.in_(chaves))
    if polo:
        consulta = consulta.where(vinculos.c.polo == polo)
    if papel:
        consulta = consulta.where(vinculos.c.papel == papel)
    if depois_de:
        consulta = consulta.where(vinculos.c.entidade > depois_de)
    nomes = (
        (
            await conn.execute(
                _no_escopo(consulta, cliente)
                .distinct()
                .order_by(vinculos.c.entidade)
                .limit(limite + 1)
            )
        )
        .scalars()
        .all()
    )
    pagina, mais = nomes[:limite], len(nomes) > limite
    detalhes = (
        await conn.execute(
            select(
                vinculos.c.entidade,
                vinculos.c.papel,
                vinculos.c.polo,
                vinculos.c.nome,
                vinculos.c.representa,
            ).where(
                vinculos.c.chave.in_(chaves),
                vinculos.c.principal.is_(None),
                vinculos.c.entidade.in_(pagina),
            )
        )
    ).all()
    resumos = {
        r.entidade: r
        for r in (
            await conn.execute(
                select(entidades.c.entidade, entidades.c.fontes, entidades.c.resumo).where(
                    entidades.c.entidade.in_(pagina)
                )
            )
        ).all()
    }
    por_processo: dict[str, list[dict[str, Any]]] = {}
    for d in detalhes:
        por_processo.setdefault(d.entidade, []).append(
            {k: v for k, v in d._mapping.items() if k != "entidade" and v is not None}
        )
    itens = []
    for nome in pagina:
        r = resumos.get(nome)
        campos = (r.resumo or {}).get("campos", {}) if r else {}
        itens.append(
            {
                "entidade": nome,
                "classe": campos.get("classe"),
                "tribunal": campos.get("tribunal"),
                "fontes": r.fontes if r else [],
                "vinculos": por_processo.get(nome, []),
            }
        )
    return {"chave": chave, "itens": itens, "proximo": pagina[-1] if mais and pagina else None}


async def buscar(
    conn: AsyncConnection, nome: str, cliente: str | None, limite: int = 50, inicio: int = 0
) -> dict[str, Any]:
    """Pessoas pelo nome (exato depois de normalizado): cada chave forte é uma linha, e quem
    só tem nome vem agrupado em ``sem documento`` — o curador decide se é a mesma pessoa.
    Advogado com mais de uma OAB é uma linha só, com todas em ``oabs`` (D-109)."""
    alvo = normalizar(nome)
    if len(alvo) < 3:
        raise ValueError("nome curto demais para buscar pessoa (mínimo 3 letras)")
    com_o_nome = (
        vinculos.c.nome_norm.in_([alvo, alvo + " s a", alvo + " sa", alvo + " ltda"]),
        vinculos.c.papel != "busca",
        vinculos.c.principal.is_(None),
    )
    linhas = (
        await conn.execute(
            _no_escopo(
                select(
                    vinculos.c.chave,
                    vinculos.c.papel,
                    func.max(vinculos.c.nome).label("nome"),
                    func.count(func.distinct(vinculos.c.entidade)).label("processos"),
                )
                .where(*com_o_nome)
                .group_by(vinculos.c.chave, vinculos.c.papel)
                .order_by(
                    func.count(func.distinct(vinculos.c.entidade)).desc(),
                    vinculos.c.chave,
                    vinculos.c.papel,
                )
                # Desde o começo: quem já saiu numa página, com outra OAB, não sai de novo.
                .limit(inicio + limite + 1),
                cliente,
            )
        )
    ).all()
    fim = inicio + limite
    proximo, linhas = fim if len(linhas) > fim else None, linhas[:fim]
    mesmas = await _mesmas(conn, {r.chave for r in linhas if r.chave}, cliente)
    itens: list[dict[str, Any]] = []
    juntados: set[tuple[str, str]] = set()
    for n, r in enumerate(linhas):
        chaves = mesmas.get(r.chave or "", [r.chave])
        if len(chaves) == 1 and n < inicio:
            continue
        if len(chaves) == 1:
            itens.append(
                {
                    "chave": r.chave,
                    "papel": r.papel,
                    "nome": r.nome,
                    "processos": r.processos,
                    **({} if r.chave else {"sem_documento": True}),
                }
            )
            continue
        if (chaves[0], r.papel) in juntados:
            continue
        juntados.add((chaves[0], r.papel))
        if n < inicio:
            continue
        total = await conn.scalar(
            _no_escopo(
                select(func.count(func.distinct(vinculos.c.entidade))).where(
                    *com_o_nome, vinculos.c.chave.in_(chaves), vinculos.c.papel == r.papel
                ),
                cliente,
            )
        )
        itens.append(
            {
                "chave": chaves[0],
                "papel": r.papel,
                "nome": r.nome,
                "processos": int(total or 0),
                **_oabs(chaves),
            }
        )
    return {"itens": itens, "proximo": proximo}


async def advogados_do_polo(
    conn: AsyncConnection, nomes: list[str], polo: str, cliente: str | None
) -> dict[str, list[str]]:
    """Os advogados de um lado em cada processo, um texto por pessoa: ``NOME (OAB RN12345)``. Quem
    não tem OAB conhecida leva o código dele, para dois de mesmo nome não virarem um."""
    v = vinculos.c
    linhas: list[Any] = []
    for i in range(0, len(nomes), LOTE_CHAVES):
        q = select(v.entidade, v.chave, v.nome).where(
            v.entidade.in_(nomes[i : i + LOTE_CHAVES]),
            v.papel == "advogado",
            v.polo == polo,
            v.principal.is_(None),
        )
        linhas += (await conn.execute(q)).all()
    mesmas = await _mesmas(conn, {r.chave for r in linhas if r.chave}, cliente)
    todas = sorted({c for r in linhas if r.chave for c in mesmas.get(r.chave, [r.chave])})
    escritos: dict[str, dict[str, int]] = {}
    for i in range(0, len(todas), LOTE_CHAVES):
        q = (
            select(v.chave, v.nome, func.count().label("n"))
            .where(v.chave.in_(todas[i : i + LOTE_CHAVES]), v.nome.is_not(None))
            .group_by(v.chave, v.nome)
        )
        for r in await conn.execute(_no_escopo(q, cliente)):
            escritos.setdefault(r.chave, {})[r.nome] = r.n
    saida: dict[str, list[str]] = {}
    for r in linhas:
        texto = r.nome or ""
        if r.chave:
            chaves = mesmas.get(r.chave, [r.chave])
            nomes_: dict[str, int] = {}
            for c in chaves:
                for nome, n in escritos.get(c, {}).items():
                    nomes_[nome] = nomes_.get(nome, 0) + n
            # Sempre pela grafia mais completa: o mesmo advogado é um grupo só.
            nome = max(nomes_, key=lambda n: (len(n.split()), nomes_[n], n), default=texto)
            texto = f"{nome} ({chaves[0].replace('oab:', 'OAB ')})"
        if texto and texto not in saida.setdefault(r.entidade, []):
            saida[r.entidade].append(texto)
    return {e: sorted(a) for e, a in saida.items()}


async def contagem(conn: AsyncConnection) -> dict[str, int]:
    """Agregado para a telemetria (D-41): só números, nenhum nome ou documento."""
    por_tipo = dict(
        (
            await conn.execute(
                select(
                    func.substr(vinculos.c.chave, 1, func.instr(vinculos.c.chave, ":") - 1),
                    func.count(func.distinct(vinculos.c.chave)),
                )
                .where(vinculos.c.chave.is_not(None), vinculos.c.principal.is_(None))
                .group_by(func.substr(vinculos.c.chave, 1, func.instr(vinculos.c.chave, ":") - 1))
            )
        ).all()
    )
    partes = (
        await conn.execute(
            select(
                func.count(),
                func.sum((vinculos.c.chave.is_not(None)).cast(type_=vinculos.c.id.type)),
            ).where(vinculos.c.papel == "parte")
        )
    ).one()
    return {
        "pessoas_cpf": int(por_tipo.get("cpf", 0)),
        "pessoas_cnpj": int(por_tipo.get("cnpj", 0)),
        "advogados_oab": int(por_tipo.get("oab", 0)),
        "advogados_sem_oab": int(por_tipo.get("adv", 0)),
        "vinculos_parte": int(partes[0] or 0),
        "vinculos_parte_com_chave": int(partes[1] or 0),
    }


# --- Perfil para análise (D-59) --------------------------------------------------------------

_DIMENSOES = {
    "tribunal": "$.campos.tribunal",
    "classe": "$.campos.classe",
    "fase": "$.indicadores.fase.valor",
    "situacao": "$.indicadores.situacao.valor",
    "desfecho": "$.indicadores.desfecho.valor",
    "ultimo_marco": "$.ultimo_marco.marco",
}
_TOPO = 10
_OPOSTO = {"ativo": "passivo", "passivo": "ativo"}


async def perfil(
    conn: AsyncConnection, chave: str, cliente: str | None, agora: float
) -> dict[str, Any] | None:
    """O que a base sabe de uma pessoa, em números: onde, contra quem, com quem, quando.

    Serve para acordo (quantos processos, em que polo, com que desfecho) e para análise de
    litigância (concentração por mês, por classe, por advogado). Os ``sinais`` são fatos
    medidos para uma pessoa olhar, nunca conclusão."""
    base = await pessoa(conn, chave, cliente)
    if base is None:
        return None
    chaves = await chaves_da_pessoa(conn, chave, cliente)
    suas = _no_escopo(
        select(vinculos.c.entidade).where(vinculos.c.chave.in_(chaves)).distinct(), cliente
    ).subquery()
    alvo = (
        select(entidades.c.entidade, entidades.c.resumo, entidades.c.fontes)
        .where(entidades.c.entidade.in_(select(suas.c.entidade)))
        .subquery()
    )

    async def grupos(expr: Any) -> list[dict[str, Any]]:
        linhas = (
            await conn.execute(
                select(expr.label("g"), func.count().label("n"))
                .select_from(alvo)
                .group_by("g")
                .order_by(func.count().desc(), expr)
                .limit(_TOPO)
            )
        ).all()
        return [{"valor": r.g, "processos": r.n} for r in linhas if r.g is not None]

    r_resumo = alvo.c.resumo
    dimensoes = {
        nome: await grupos(func.json_extract(r_resumo, caminho))
        for nome, caminho in _DIMENSOES.items()
    }
    data = func.json_extract(r_resumo, "$.campos.data_distribuicao")
    por_ano = (
        await conn.execute(
            select(func.substr(data, 1, 4).label("ano"), func.count().label("n"))
            .select_from(alvo)
            .where(data.is_not(None))
            .group_by("ano")
            .order_by("ano")
        )
    ).all()
    limite_12m = time.strftime("%Y-%m", time.gmtime(agora - 365 * 86_400))
    por_mes = (
        await conn.execute(
            select(func.substr(data, 1, 7).label("mes"), func.count().label("n"))
            .select_from(alvo)
            .where(func.substr(data, 1, 7) > limite_12m)
            .group_by("mes")
            .order_by("mes")
        )
    ).all()
    caminho_valor = "$.campos.valor_causa"
    numerico = func.json_type(r_resumo, caminho_valor).in_(("integer", "real"))
    soma = (
        await conn.execute(
            select(
                func.count(),
                func.sum(func.iif(numerico, func.json_extract(r_resumo, caminho_valor), None)),
                func.sum(func.iif(func.json(alvo.c.fontes) == '["descoberta"]', 1, 0)),
            ).select_from(alvo)
        )
    ).one()

    # Polos em que a pessoa aparece: contrapartes ficam no polo oposto do mesmo processo.
    meus = (
        await conn.execute(
            select(vinculos.c.entidade, vinculos.c.polo, vinculos.c.papel, vinculos.c.nome).where(
                vinculos.c.chave.in_(chaves),
                vinculos.c.entidade.in_(select(suas.c.entidade)),
            )
        )
    ).all()
    polo_em = {m.entidade: m.polo for m in meus if m.papel in ("parte", "advogado") and m.polo}

    async def ao_redor(papel: str, mesmo_polo: bool) -> list[dict[str, Any]]:
        if not polo_em:
            return []
        linhas = (
            await conn.execute(
                select(
                    vinculos.c.entidade,
                    vinculos.c.chave,
                    vinculos.c.nome,
                    vinculos.c.polo,
                    vinculos.c.representa,
                ).where(
                    vinculos.c.entidade.in_(list(polo_em)),
                    vinculos.c.papel == papel,
                    vinculos.c.principal.is_(None),
                    vinculos.c.chave.not_in(chaves) | vinculos.c.chave.is_(None),
                )
            )
        ).all()
        mesmas = await _mesmas(conn, {r.chave for r in linhas if r.chave}, cliente)
        contagem_: dict[tuple[Any, ...], set[str]] = {}
        nomes_: dict[tuple[Any, ...], str | None] = {}
        for r in linhas:
            meu = polo_em.get(r.entidade) or ""
            if r.polo != (meu if mesmo_polo else _OPOSTO.get(meu)):
                continue
            k = (mesmas.get(r.chave, [r.chave])[0] if r.chave else f"nome:{normalizar(r.nome)}",)
            contagem_.setdefault(k, set()).add(r.entidade)
            nomes_[k] = r.nome
        ordem = sorted(contagem_, key=lambda k: (-len(contagem_[k]), k))[:_TOPO]
        return [
            {
                "chave": k[0] if not k[0].startswith("nome:") else None,
                "nome": nomes_[k],
                "processos": len(contagem_[k]),
            }
            for k in ordem
        ]

    tipo = chave.partition(":")[0]
    total = int(soma[0] or 0)
    papel_principal = "advogado" if tipo in ("oab", "adv") else "parte"
    contexto: dict[str, Any] = {}
    if papel_principal == "parte":
        contexto["contrapartes"] = await ao_redor("parte", mesmo_polo=False)
        contexto["advogados_do_lado_dela"] = await ao_redor("advogado", mesmo_polo=True)
    else:
        clientes: dict[str, set[str]] = {}
        repres = (
            await conn.execute(
                select(vinculos.c.entidade, vinculos.c.representa).where(
                    vinculos.c.chave.in_(chaves),
                    vinculos.c.papel == "advogado",
                    vinculos.c.entidade.in_(select(suas.c.entidade)),
                )
            )
        ).all()
        for r in repres:
            if r.representa:
                clientes.setdefault(r.representa, set()).add(r.entidade)
        contexto["clientes"] = [
            {"nome": n, "processos": len(e)}
            for n, e in sorted(clientes.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:_TOPO]
        ]
        contexto["clientes_distintos"] = len(clientes)
        contexto["partes_contrarias"] = await ao_redor("parte", mesmo_polo=False)

    sinais: list[str] = []
    ultimos_12m = sum(r.n for r in por_mes)
    if ultimos_12m:
        pico = max(por_mes, key=lambda r: r.n)
        sinais.append(
            f"{ultimos_12m} processo(s) distribuído(s) nos últimos 12 meses; "
            f"pico de {pico.n} em {pico.mes}."
        )
    if total >= 5 and dimensoes["classe"]:
        c = dimensoes["classe"][0]
        sinais.append(f"{round(100 * c['processos'] / total)}% dos processos são {c['valor']}.")
    if total >= 5 and papel_principal == "parte" and contexto.get("advogados_do_lado_dela"):
        a = contexto["advogados_do_lado_dela"][0]
        sinais.append(f"{a['nome']} atua para ela em {a['processos']} de {total} processo(s).")
    if papel_principal == "advogado" and contexto.get("clientes_distintos"):
        sinais.append(
            f"{contexto['clientes_distintos']} cliente(s) distinto(s) em {total} processo(s)."
        )
    if soma[2]:
        sinais.append(f"{soma[2]} processo(s) só com ficha mínima (sem capa capturada).")
    return {
        **base,
        "na_base": {
            "processos": total,
            "fichas_minimas": int(soma[2] or 0),
            "valor_causa_soma": round(float(soma[1]), 2) if soma[1] is not None else None,
        },
        **dimensoes,
        "por_ano": [{"ano": r.ano, "processos": r.n} for r in por_ano],
        "ultimos_12_meses": [{"mes": r.mes, "processos": r.n} for r in por_mes],
        **contexto,
        "sinais": sinais,
        "aviso": (
            "Números da base, não do tribunal inteiro: contam só os processos capturados ou "
            "descobertos. Sinais são fatos para análise humana, não conclusão."
        ),
    }


async def registrar_varredura(
    conn: AsyncConnection,
    chave: str,
    cnjs: list[str],
    info: dict[str, Any],
    autor: str,
) -> dict[str, Any]:
    """Grava a varredura como evento da pessoa (D-66): quantos a fonte disse ter, quantos
    vieram, quantos a base ainda não ligava a esta pessoa e a variação desde a última
    varredura do mesmo tribunal/sistema. O robô consulta antes de varrer de novo."""
    from . import eventos

    ligados: set[str] = set()
    na_base: set[str] = set()
    for i in range(0, len(cnjs), 500):
        parte = cnjs[i : i + 500]
        ligados.update(
            (
                await conn.execute(
                    select(vinculos.c.entidade).where(
                        vinculos.c.chave == chave, vinculos.c.entidade.in_(parte)
                    )
                )
            ).scalars()
        )
        na_base.update(
            (
                await conn.execute(
                    select(entidades.c.entidade).where(entidades.c.entidade.in_(parte))
                )
            ).scalars()
        )
    novos = [c for c in cnjs if c not in ligados]
    tribunal = (info.get("tribunal") or "").upper() or None
    sistema = info.get("sistema")
    anteriores = await eventos.listar(
        conn, cliente=None, tipos=["varredura"], pessoa=chave, limite=50, recentes=True
    )
    anterior = next(
        (
            e["detalhes"]
            for e in anteriores["itens"]
            if e["detalhes"].get("tribunal") == tribunal and e["detalhes"].get("sistema") == sistema
        ),
        None,
    )
    total = info.get("total")
    contagem = total if total is not None else len(cnjs)
    detalhes = {
        "tribunal": tribunal,
        "sistema": sistema,
        "total": total,
        "achados": len(cnjs),
        "novos_para_pessoa": len(novos),
        "novos_na_base": len([c for c in cnjs if c not in na_base]),
        "exemplos_novos": novos[:20],
        "consultado_em": info.get("consultado_em"),
        "anterior": None if anterior is None else anterior.get("contagem"),
        "variacao": None if anterior is None else contagem - int(anterior.get("contagem") or 0),
        "contagem": contagem,
        "autor": autor,
    }
    await eventos.gravar(conn, [{"tipo": "varredura", "pessoa": chave, "detalhes": detalhes}])
    return {"chave": chave, **detalhes}


async def varreduras(
    conn: AsyncConnection, chaves: list[str], limite: int = 20
) -> list[dict[str, Any]]:
    """As varreduras de todas as inscrições; com mais de uma, cada linha diz a ``chave``."""
    from . import eventos

    r = await eventos.listar(
        conn,
        cliente=None,
        tipos=["varredura"],
        pessoa=chaves,
        limite=limite,
        recentes=True,
    )
    return [
        {
            "quando": e["quando"],
            **({"chave": e["pessoa"]} if len(chaves) > 1 else {}),
            **e["detalhes"],
        }
        for e in r["itens"]
    ]
