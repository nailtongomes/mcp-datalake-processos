"""Regras de indicador em produção: ver, testar, propor e aprovar (D-125).

As regras vêm no ``pacote.json`` da imagem. Aqui se troca as de um indicador por vez, sem imagem
nova: a IA propõe com a medição nas fichas guardadas, o curador aprova, e as fichas são refeitas.
Cada troca vira uma versão; aprovar de novo uma antiga é voltar atrás, e dá para voltar ao pacote.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import medicao
from .biblioteca import Biblioteca, BibliotecaInvalida, trocar_regras
from .coletores import segredos
from .compactado import em_texto
from .erros import Conflito, NaoEncontrado
from .executor import Executor
from .schema import entidades, regras_indicadores

log = logging.getLogger(__name__)
RASCUNHO, ATIVA, SUBSTITUIDA, RECUSADA = "rascunho", "ativa", "substituida", "recusada"
MAX_REGRAS = 40
MAX_PADRAO = 2_000
MAX_REPETICAO = 6_000
MAX_FICHAS = 100_000  # na prática a base toda: quem limita é o tempo
SEGUNDOS = 45.0  # a resposta sai antes de o proxy desistir, dizendo quantas leu
LOTE = 20
LOTE_ANDAMENTOS = 200  # sem_regra: montar as regras custa o mesmo para 20 ou 200 fichas
LENTA_SEGUNDOS = 1.0  # por ficha: acima disso a consolidação da base inteira sofreria
EXEMPLOS = 10
_NOME = re.compile(r"[a-z][a-z0-9_]{1,59}")


class RegraInvalida(ValueError):
    pass


# --- Conferência ----------------------------------------------------------------------------


def repeticao_perigosa(padrao: str) -> str | None:
    """O que faria a expressão levar tempo sem fim num texto longo.

    Só se repete um caractere, uma classe ou um trecho de tamanho fixo; grupo variável, no máximo
    opcional (``?``). Assim não há repetição ambígua dentro de repetição, a causa do tempo
    exponencial."""
    try:
        arvore = re._parser.parse(padrao)  # type: ignore[attr-defined]
    except (re.error, RecursionError, OverflowError) as exc:
        return f"expressão inválida: {exc}"
    ops = re._constants  # type: ignore[attr-defined]
    simples = {ops.LITERAL, ops.NOT_LITERAL, ops.ANY, ops.IN, ops.CATEGORY}

    repete = {ops.MAX_REPEAT, ops.MIN_REPEAT, ops.POSSESSIVE_REPEAT}

    def fixo(itens: Any) -> bool:
        """Sempre do mesmo tamanho e sem alternativa: repetir isto não é ambíguo."""
        return all(
            op in simples
            or (op in repete and arg[0] == arg[1] and fixo(arg[2]))
            or (op is ops.SUBPATTERN and fixo(arg[-1]))
            for op, arg in itens
        )

    def olhar(itens: Any) -> str | None:
        op: Any
        arg: Any
        for op, arg in itens:
            if op in repete:
                _, maximo, corpo = arg
                if maximo > 1 and not (corpo and fixo(corpo)):
                    return (
                        "repetição de grupo: repita só um caractere, uma classe ou um trecho fixo"
                    )
                op1: Any = corpo[0][0] if corpo else None
                arg1: Any = corpo[0][1] if corpo else None
                aberta = op1 in (ops.ANY, ops.NOT_LITERAL) or (
                    op1 is ops.IN and arg1[0][0] is ops.NEGATE
                )
                if maximo is ops.MAXREPEAT and aberta:
                    return "repetição sem limite de quase tudo: use um limite, como .{0,120}"
                if maximo is not ops.MAXREPEAT and maximo > MAX_REPETICAO:
                    return f"limite de repetição acima de {MAX_REPETICAO}"
                if erro := olhar(corpo):
                    return erro
            elif op is ops.SUBPATTERN:
                if erro := olhar(arg[-1]):
                    return erro
            elif op is ops.BRANCH:
                for ramo in arg[1]:
                    if erro := olhar(ramo):
                        return erro
            elif op in (ops.ASSERT, ops.ASSERT_NOT):
                if erro := olhar(arg[1]):
                    return erro
            elif op is ops.ATOMIC_GROUP:
                if erro := olhar(arg):
                    return erro
            elif op in (ops.GROUPREF, ops.GROUPREF_EXISTS):
                return "referência a grupo não é aceita"
        return None

    return olhar(arvore)


def conferir(bib: Biblioteca, indicador: str, definicao: dict[str, Any]) -> dict[str, Any]:
    """A definição limpa, ou ``RegraInvalida`` dizendo o que está errado e onde."""
    if not bib.indicadores_pacote:
        raise RegraInvalida("esta biblioteca não tem indicadores")
    if not _NOME.fullmatch(indicador):
        raise RegraInvalida("indicador: minúsculas, números e _, começando por letra")
    regras = definicao.get("regras") or []
    if not 1 <= len(regras) <= MAX_REGRAS:
        raise RegraInvalida(f"informe de 1 a {MAX_REGRAS} regras")
    limpas = []
    for i, regra in enumerate(regras, 1):
        if regra.get("indicador", indicador) != indicador:
            raise RegraInvalida(f"regra {i}: é de outro indicador ({regra['indicador']})")
        regra = {k: v for k, v in regra.items() if k != "indicador" and v is not None}
        for campo, texto in _expressoes(regra):
            if not texto.strip():
                raise RegraInvalida(f"regra {i}, {campo}: vazio casaria com qualquer texto")
            if len(texto) > MAX_PADRAO:
                raise RegraInvalida(f"regra {i}, {campo}: acima de {MAX_PADRAO} caracteres")
            # A que já está no pacote rodou na base inteira: só a nova passa pela conferência.
            if texto not in _do_pacote(bib) and (erro := repeticao_perigosa(texto)):
                raise RegraInvalida(f"regra {i}, {campo}: {erro}")
        limpas.append(regra)
    limpa: dict[str, Any] = {"regras": limpas}
    if novos := _tipos_novos(bib, indicador, limpas, definicao.get("tipos") or {}):
        limpa["tipos"] = novos
    if definicao.get("escolha"):
        limpa["escolha"] = definicao["escolha"]
    try:
        trocar_regras(bib.indicadores_pacote, {**bib.trocas, indicador: limpa})
    except BibliotecaInvalida as exc:
        raise RegraInvalida(str(exc).removeprefix("indicadores: ")) from exc
    return limpa


def _tipos_novos(
    bib: Biblioteca, indicador: str, regras: list[dict[str, Any]], ditos: dict[str, str]
) -> dict[str, str]:
    """Valor que a lista fechada não tem só entra com a definição, que o curador aprova junto com
    a regra (D-333). Sem lista no pacote (biblioteca de teste), nada a conferir."""
    do_pacote = bib.tipos.get(indicador, {})
    antes = bib.tipos_de(indicador)
    novos: dict[str, str] = {}
    for regra in regras:
        valor, definicao = regra.get("valor"), str(regra.pop("definicao", None) or "").strip()
        if valor is None or valor in do_pacote or not bib.tipos:
            continue
        definicao = definicao or ditos.get(valor) or antes.get(valor) or novos.get(valor) or ""
        if len(definicao) < 10:
            aceitos = ", ".join(antes) or "nenhum ainda"
            raise RegraInvalida(
                f"{valor!r} não está na lista de {indicador} ({aceitos}). Se é um tipo novo, diga "
                "o que ele significa em definicao: o curador aprova junto com a regra"
            )
        novos[valor] = definicao[:300]
    return novos


def tipos_novos(bib: Biblioteca, indicador: str, definicao: dict[str, Any]) -> list[str]:
    """Os que esta proposta acrescenta ao que está em uso."""
    em_uso = bib.tipos_de(indicador)
    return [v for v in definicao.get("tipos") or {} if v not in em_uso]


def _do_pacote(bib: Biblioteca) -> set[str]:
    return {t for r in bib.indicadores_pacote.get("regras", []) for _, t in _expressoes(r)}


def _expressoes(regra: dict[str, Any]) -> list[tuple[str, str]]:
    """Todas as expressões de uma regra, com o nome do campo."""
    soltas = [(k, str(regra[k])) for k in ("padrao", "ignorar", "ignorar_tipo") if k in regra]
    return soltas + [(f"apos.{k}", str(v)) for k, v in (regra.get("apos") or {}).items()]


def do_pacote(bib: Biblioteca, indicador: str) -> dict[str, Any] | None:
    regras = [
        {k: v for k, v in r.items() if k != "indicador"}
        for r in bib.indicadores_pacote.get("regras", [])
        if r["indicador"] == indicador
    ]
    if not regras:
        return None
    escolha = bib.indicadores_pacote.get("escolha", {}).get(indicador)
    return {"regras": regras, **({"escolha": escolha} if escolha else {})}


def existe(bib: Biblioteca, indicador: str) -> bool:
    return indicador in bib.trocas or do_pacote(bib, indicador) is not None


def _sha(definicao: dict[str, Any] | None) -> str:
    return hashlib.sha256(json.dumps(definicao, sort_keys=True).encode()).hexdigest()[:12]


def aplicar(bib: Biblioteca, trocas: dict[str, dict[str, Any]]) -> Biblioteca:
    """Põe as regras aprovadas sobre as do pacote. Uma imagem nova pode ter tirado a lista que a
    regra lê: essa troca fica de fora, com aviso, e o serviço sobe do mesmo jeito."""
    for nome, troca in trocas.items():
        try:
            novas = trocar_regras(bib.indicadores_pacote, {**bib.trocas, nome: troca})
        except (BibliotecaInvalida, KeyError) as exc:
            log.error("regra de %s não vale mais nesta versão: %s", nome, exc)
            continue
        bib.trocas = {**bib.trocas, nome: troca}
        bib.indicadores = novas
    return bib


# --- Medição --------------------------------------------------------------------------------


async def medir(
    conn: AsyncConnection,
    executor: Executor,
    bib: Biblioteca,
    indicador: str,
    definicao: dict[str, Any],
    ultimas: int,
) -> dict[str, Any]:
    """O que a mudança faria nas ``ultimas`` fichas atualizadas. Não grava nada. Se o tempo
    acabar antes, ``fichas`` diz quantas leu, e ``na_base``, quantas há (D-289)."""
    listas = list(bib.indicadores_pacote["listas"])
    na_base, nomes = await _ultimas(conn, ultimas)
    grupos: dict[str, list[dict[str, Any]]] = {"ganham": [], "perdem": [], "mudam": []}
    lidas = com_antes = com_depois = 0
    gasto = pior = 0.0
    valores: Counter[str] = Counter()
    fim = time.monotonic() + SEGUNDOS
    for i in range(0, len(nomes), LOTE):
        if time.monotonic() > fim:
            break
        linhas = await _listas(conn, nomes[i : i + LOTE], listas)
        fichas = [(r[0], {n: v for n, v in zip(listas, r[1:], strict=True) if v}) for r in linhas]
        r = await _rodar(executor, bib, indicador, definicao, fichas)
        lidas += len(linhas)
        gasto += r["segundos"]
        pior = max(pior, r["pior"])
        for item in r["itens"]:
            antes, depois = item["antes"], item["depois"]
            com_antes += antes is not None
            com_depois += depois is not None
            if depois is not None:
                valores[str(depois["valor"])] += 1
            if antes is None and depois is not None:
                grupos["ganham"].append(item)
            elif antes is not None and depois is None:
                grupos["perdem"].append(item)
            elif antes is not None and any(
                antes.get(k) != depois.get(k) for k in ("valor", "data", "montante", "alvo")
            ):
                grupos["mudam"].append(item)
    if pior > LENTA_SEGUNDOS:
        raise RegraInvalida(
            f"a regra levou {pior:.1f} s numa única ficha: limite as repetições, como .{{0,120}}"
        )
    return {
        "fichas": lidas,
        "na_base": na_base,
        "com_indicador_hoje": com_antes,
        "com_indicador_depois": com_depois,
        "valores_depois": dict(valores.most_common(20)),
        **{k: len(v) for k, v in grupos.items()},
        "exemplos": {k: v[:EXEMPLOS] for k, v in grupos.items() if v},
        "segundos": round(gasto, 3),
    }


async def _ultimas(conn: AsyncConnection, quantas: int) -> tuple[int, list[str]]:
    e = entidades.c
    na_base = await conn.scalar(select(func.count()).where(e.consolidado.is_not(None)))
    q = select(e.entidade).where(e.consolidado.is_not(None))
    q = q.order_by(e.atualizado_em.desc(), e.entidade).limit(quantas)
    return na_base or 0, list(await conn.scalars(q))


async def _listas(conn: AsyncConnection, nomes: list[str], listas: list[str]) -> Any:
    ficha = em_texto(entidades.c.consolidado)
    q = select(entidades.c.entidade, *(func.json_extract(ficha, f"$.listas.{n}") for n in listas))
    q = q.where(entidades.c.entidade.in_(nomes)).order_by(
        entidades.c.atualizado_em.desc(), entidades.c.entidade
    )
    return (await conn.execute(q)).all()


async def sem_regra(
    conn: AsyncConnection, executor: Executor, bib: Biblioteca, ultimas: int, limite: int
) -> dict[str, Any]:
    """Os andamentos que nenhuma regra entende, do que aparece em mais processos ao que aparece
    em menos: é onde se acha o que falta ensinar (D-289)."""
    if bib.marcos is None or not bib.indicadores_pacote:
        raise RegraInvalida("esta biblioteca não tem marcos e indicadores")
    m = bib.marcos
    na_base, nomes = await _ultimas(conn, ultimas)
    formas: dict[str, dict[str, Any]] = {}
    lidas = total = sem = 0
    fim = time.monotonic() + SEGUNDOS
    for i in range(0, len(nomes), LOTE_ANDAMENTOS):
        if time.monotonic() > fim:
            break
        linhas = await _listas(conn, nomes[i : i + LOTE_ANDAMENTOS], [m.lista])
        r = await executor.rodar(
            medicao.sem_regra,
            bib.indicadores_pacote,
            bib.trocas,
            [p for _, p in m.regras],
            m.lista,
            m.texto,
            [x[1] for x in linhas if x[1]],
        )
        if r["status"] != "ok":
            raise RegraInvalida(f"a leitura falhou: {r.get('erro', r['status'])}")
        lidas += len(linhas)
        total += r["total"]
        sem += r["sem_regra"]
        for forma, g in r["formas"].items():
            junto = formas.setdefault(forma, {"exemplo": g["exemplo"], "processos": 0, "vezes": 0})
            junto["processos"] += g["processos"]
            junto["vezes"] += g["vezes"]
    ordem = sorted(formas.values(), key=lambda g: (-g["processos"], -g["vezes"], g["exemplo"]))
    return {
        "fichas": lidas,
        "na_base": na_base,
        "andamentos": total,
        "sem_regra": sem,
        "formas": len(formas),
        "itens": ordem[:limite],
    }


async def _rodar(
    executor: Executor,
    bib: Biblioteca,
    indicador: str,
    definicao: dict[str, Any],
    fichas: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    args = (bib.indicadores_pacote, bib.trocas, definicao, indicador, fichas)
    r = await executor.rodar(medicao.comparar, *args)
    if r["status"] == "timeout":
        raise RegraInvalida(
            f"a regra não terminou {len(fichas)} ficha(s) a tempo ({r['erro']}): limite as "
            "repetições, como .{0,120}"
        )
    if r["status"] != "ok":
        raise RegraInvalida(f"a regra falhou no teste: {r.get('erro', r['status'])}")
    return r


async def no_texto(
    executor: Executor,
    bib: Biblioteca,
    indicador: str,
    definicao: dict[str, Any],
    *,
    texto: str,
    lista: str,
    tipo: str | None,
    numero: str | None,
) -> dict[str, Any]:
    """O que as regras de hoje e as novas acham num texto só."""
    listas = bib.indicadores_pacote["listas"]
    if lista not in listas:
        raise RegraInvalida(f"lista: use {' ou '.join(listas)}")
    campos = listas[lista]
    item = {campos["texto"]: texto, campos["data"]: time.strftime("%Y-%m-%d")}
    if tipo and campos.get("tipo"):
        item[campos["tipo"]] = tipo
    fichas = [(numero or "", {lista: [item]})]
    r = await _rodar(executor, bib, indicador, definicao, fichas)
    return {k: r["itens"][0][k] for k in ("antes", "depois")}


# --- Banco ----------------------------------------------------------------------------------


async def ativas(conn: AsyncConnection) -> dict[str, dict[str, Any]]:
    t = regras_indicadores.c
    linhas = await conn.execute(
        select(t.indicador, t.definicao).where(t.estado == ATIVA).order_by(t.indicador)
    )
    return {r.indicador: r.definicao for r in linhas}


async def _versoes(conn: AsyncConnection, indicador: str | None) -> list[dict[str, Any]]:
    t = regras_indicadores.c
    q = select(*(c for c in t if c.name not in ("autor", "decidido_por"))).order_by(t.id.desc())
    if indicador:
        q = q.where(t.indicador == indicador)
    return [dict(r) for r in (await conn.execute(q)).mappings()]


async def listar(conn: AsyncConnection, bib: Biblioteca) -> list[dict[str, Any]]:
    """Todos os indicadores: de onde vem a regra em uso e o que espera decisão."""
    por_nome: dict[str, list[dict[str, Any]]] = {}
    for v in await _versoes(conn, None):
        por_nome.setdefault(v["indicador"], []).append(v)
    do_cfg = [r["indicador"] for r in bib.indicadores_pacote.get("regras", [])]
    saida = []
    for nome in dict.fromkeys([*do_cfg, *sorted(por_nome)]):
        versoes = por_nome.get(nome, [])
        ativa = next((v for v in versoes if v["estado"] == ATIVA), None)
        em_uso = bib.trocas.get(nome) or do_pacote(bib, nome)
        saida.append(
            {
                "indicador": nome,
                "origem": "producao" if ativa and nome in bib.trocas else "pacote",
                "versao": ativa["versao"] if ativa else None,
                "regras": len(em_uso["regras"]) if em_uso else 0,
                "listas": sorted(
                    {x for r in (em_uso or {"regras": []})["regras"] for x in r.get("em", [])}
                ),
                "rascunhos": [v["id"] for v in versoes if v["estado"] == RASCUNHO],
                "avisos": _avisos(bib, nome, ativa),
            }
        )
    return saida


def _avisos(bib: Biblioteca, nome: str, ativa: dict[str, Any] | None) -> list[str]:
    if ativa is None:
        return []
    if nome not in bib.trocas:
        return ["a regra aprovada não vale mais nesta versão do pacote: proponha outra"]
    if (ativa["avaliacao"] or {}).get("pacote_sha") != _sha(do_pacote(bib, nome)):
        return ["o pacote mudou as regras deste indicador depois desta troca: compare e decida"]
    return []


async def detalhe(conn: AsyncConnection, bib: Biblioteca, indicador: str) -> dict[str, Any]:
    versoes = await _versoes(conn, indicador)
    pacote = do_pacote(bib, indicador)
    if pacote is None and not versoes:
        raise NaoEncontrado(f"indicador {indicador!r} não existe: veja a lista")
    ativa = next((v for v in versoes if v["estado"] == ATIVA), None)
    return {
        "indicador": indicador,
        "em_uso": bib.trocas.get(indicador) or pacote,
        "origem": "producao" if indicador in bib.trocas else "pacote",
        "versao": ativa["versao"] if ativa else None,
        "pacote": pacote,
        "avisos": _avisos(bib, indicador, ativa),
        "versoes": versoes,
        "listas": bib.indicadores_pacote.get("listas", {}),
    }


async def propor(
    conn: AsyncConnection,
    bib: Biblioteca,
    indicador: str,
    definicao: dict[str, Any],
    motivo: str,
    avaliacao: dict[str, Any],
    quem: str,
) -> dict[str, Any]:
    if segredos(motivo):
        raise RegraInvalida("parece haver uma senha, token ou chave no motivo")
    if definicao == (bib.trocas.get(indicador) or do_pacote(bib, indicador)):
        raise Conflito("estas regras já são as que estão em uso")
    t = regras_indicadores.c
    versao = await conn.scalar(select(func.max(t.versao)).where(t.indicador == indicador))
    em_uso = await conn.scalar(select(t.versao).where(t.indicador == indicador, t.estado == ATIVA))
    linha = {
        "indicador": indicador,
        "versao": (versao or 0) + 1,
        "definicao": definicao,
        "estado": RASCUNHO,
        "motivo": motivo,
        "avaliacao": {
            **avaliacao,
            "sobre_versao": em_uso,
            "pacote_sha": _sha(do_pacote(bib, indicador)),
        },
        "autor": quem,
        "criado_em": time.time(),
    }
    codigo = await conn.scalar(insert(regras_indicadores).values(**linha).returning(t.id))
    return {"id": codigo, "indicador": indicador, "versao": linha["versao"], "estado": RASCUNHO}


async def obter(conn: AsyncConnection, codigo: int) -> dict[str, Any]:
    q = select(regras_indicadores).where(regras_indicadores.c.id == codigo)
    linha = (await conn.execute(q)).mappings().first()
    if linha is None:
        raise NaoEncontrado(f"não há proposta de regra {codigo}")
    return dict(linha)


async def recusar(conn: AsyncConnection, codigo: int, quem: str) -> dict[str, Any]:
    p = await obter(conn, codigo)
    if p["estado"] != RASCUNHO:
        raise Conflito(f"a proposta {codigo} já foi decidida: {p['estado']}")
    await _marcar(conn, codigo, RECUSADA, quem)
    return {"id": codigo, "indicador": p["indicador"], "estado": RECUSADA}


async def ativar(conn: AsyncConnection, bib: Biblioteca, codigo: int, quem: str) -> dict[str, Any]:
    """Aprova o rascunho, ou volta a uma versão que já esteve em uso."""
    p = await obter(conn, codigo)
    if p["estado"] in (ATIVA, RECUSADA):
        raise Conflito(f"a proposta {codigo} está {p['estado']}: nada a fazer")
    t = regras_indicadores.c
    atual = (
        await conn.execute(
            select(t.id, t.versao).where(t.indicador == p["indicador"], t.estado == ATIVA)
        )
    ).first()
    sobre = (p["avaliacao"] or {}).get("sobre_versao")
    if p["estado"] == RASCUNHO and sobre != (atual.versao if atual else None):
        raise Conflito(
            f"as regras de {p['indicador']} mudaram depois desta proposta: teste de novo e "
            "proponha sobre a versão em uso"
        )
    conferir(bib, p["indicador"], p["definicao"])
    if atual:
        await conn.execute(
            update(regras_indicadores).where(t.id == atual.id).values(estado=SUBSTITUIDA)
        )
    await _marcar(conn, codigo, ATIVA, quem)
    return {
        "id": codigo,
        "indicador": p["indicador"],
        "versao": p["versao"],
        "estado": ATIVA,
        "antes": atual.versao if atual else None,
    }


async def voltar_ao_pacote(conn: AsyncConnection, indicador: str) -> dict[str, Any]:
    t = regras_indicadores.c
    feito = await conn.execute(
        update(regras_indicadores)
        .where(t.indicador == indicador, t.estado == ATIVA)
        .values(estado=SUBSTITUIDA)
    )
    if not feito.rowcount:
        raise Conflito(f"{indicador} já usa as regras do pacote")
    return {"indicador": indicador, "estado": "pacote"}


async def _marcar(conn: AsyncConnection, codigo: int, estado: str, quem: str) -> None:
    await conn.execute(
        update(regras_indicadores)
        .where(regras_indicadores.c.id == codigo)
        .values(estado=estado, decidido_em=time.time(), decidido_por=quem)
    )


async def pendentes(conn: AsyncConnection) -> list[dict[str, Any]]:
    t = regras_indicadores.c
    linhas = await conn.execute(
        select(t.id, t.indicador, t.versao)
        .where(
            t.estado == RASCUNHO,
            # A que tem prazo aparece à parte, com a contagem (D-326).
            func.json_extract(t.avaliacao, "$.esteira.entra_em").is_(None),
        )
        .order_by(t.id)
    )
    return [dict(r) for r in linhas.mappings()]
