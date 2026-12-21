"""Inspeção de proveniência e ensaios descartáveis para a bancada local."""

import asyncio
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import adaptadores, conhecimento, consultas, propostas, radar, reanalise, referencias
from .biblioteca import Biblioteca, script_de_codigo
from .chaves import normalizar_entidade
from .isolamento import AvaliacaoInterrompida, Isolado
from .pipeline import Conflito, NaoEncontrado, carregar_corpo, validar
from .schema import adaptadores as tabela
from .schema import brutos, entidades, limpos, scripts


class Ensaio(BaseModel):
    nome: str = Field(pattern=r"^[a-z][a-z0-9_]{0,119}$")
    codigo: str = Field(min_length=1, max_length=500000)


class Parser(Ensaio):
    referencia_id: int | None = Field(None, gt=0)
    bruto_id: int | None = Field(None, gt=0)
    entrada: str | None = Field(None, min_length=1, max_length=2000000)


class Saida(Ensaio):
    cliente: str | None = None
    entidade: str | None = None
    entrada: dict[str, Any] | None = None


class Lote(BaseModel):
    entidades: list[str] = Field(min_length=1, max_length=25)


async def inspecionar(
    conn: AsyncConnection, bib: Biblioteca, entidade: str, bruto_id: int | None, sanitizar: bool
) -> dict[str, Any]:
    nome = normalizar_entidade(entidade)
    nota = await consultas.nota_entidade(conn, nome, bib=bib, cliente=None)
    b = brutos.c
    limpo = limpos.c
    q = select(
        b.id,
        b.fonte,
        b.capturado_em,
        b.historico,
        b.recebido_em,
        b.hash_bruto,
        b.estado,
        b.erro,
        b.script,
        b.script_versao,
        b.grupo_id,
        b.tipo,
    ).where(b.entidade == nome)
    if bruto_id is not None:
        q = q.where(b.id == bruto_id)
    else:
        ids = {r["bruto"]["id"] for r in nota["registros"]}
        if ids:
            q = q.where(b.id.in_(ids))
    filtro = radar.Sanitizador()
    capturas = []
    campos = (nota.get("consolidado") or {}).get("campos", {})
    for row in await conn.execute(q.order_by(b.id.desc()).limit(10)):
        texto = await carregar_corpo(conn, row.hash_bruto)
        if sanitizar and texto:
            texto = await asyncio.to_thread(filtro.entrada, texto)
        partes = []
        versoes = set()
        for f in await conn.execute(
            select(
                limpo.tipo,
                limpo.versao,
                limpo.dados,
                limpo.script,
                limpo.script_versao,
                limpo.script_sha,
            )
            .where(limpo.bruto_id == row.id, limpo.entidade == nome)
            .order_by(limpo.id)
        ):
            versoes.add((f.script, f.script_versao))
            partes.append(
                dict(
                    tipo=f.tipo,
                    versao=f.versao,
                    script=f.script,
                    script_versao=f.script_versao,
                    sha=f.script_sha,
                    divergencias=[
                        k for k, v in f.dados.items() if k in campos and v != campos[k].get("valor")
                    ],
                    dados=filtro.objeto(f.dados) if sanitizar else f.dados,
                )
            )
        if row.script:
            versoes.add((row.script, row.script_versao))
        fontes = []
        for script, v in sorted(versoes, key=str):
            codigo = await conn.scalar(
                select(scripts.c.codigo).where(scripts.c.nome == script, scripts.c.versao == v)
            )
            fontes.append(dict(nome=script, versao=v, codigo=codigo))
        capturas.append(
            dict(
                bruto_id=row.id,
                fonte=row.fonte,
                capturado_em=row.capturado_em,
                historico=bool(row.historico),
                recebido_em=row.recebido_em,
                estado=row.estado,
                erro=filtro.texto(row.erro) if sanitizar and row.erro else row.erro,
                proxima_acao={"sem_script": "propor_script", "falhou": "testar_script"}.get(
                    row.estado, "verificar_consolidado"
                ),
                grupo_id=row.grupo_id,
                tipo=row.tipo,
                entrada=texto,
                scripts=fontes,
                fragmentos=partes,
            )
        )
    if not capturas:
        raise NaoEncontrado("captura não encontrada nessa entidade")
    essenciais = (
        "classe",
        "orgao_julgador",
        "data_distribuicao",
        "valor_causa",
        "assuntos",
        "partes",
    )
    listas = (nota.get("consolidado") or {}).get("listas", {})
    faltantes = [
        k
        for k in essenciais
        if campos.get(k, {}).get("valor") in (None, "", []) and not listas.get(k)
    ]
    ultima = await conn.scalar(
        select(entidades.c.atualizado_em).where(entidades.c.entidade == nome)
    )
    conflitos = (nota.get("consolidado") or {}).get("conflitos", [])
    return dict(
        sanitizado=sanitizar,
        qualidade=dict(
            completude_pct=round(100 * (1 - len(faltantes) / len(essenciais))),
            faltantes=faltantes,
            conflitos=len(conflitos),
            atualizado_em=ultima,
        ),
        campos=filtro.objeto(campos) if sanitizar else campos,
        origem={
            k: {
                "fonte": v.get("fonte"),
                "criterio": v.get("criterio", "prioridade"),
                "conflito": v.get("conflito", False),
            }
            for k, v in campos.items()
            if radar.estrutural(k) and isinstance(v, dict)
        },
        capturas=capturas,
        conflitos=filtro.objeto(conflitos) if sanitizar else conflitos,
    )


def conferir(codigo: str) -> None:
    try:
        if propostas.usos_proibidos(codigo):
            raise Conflito("operação proibida")
    except (SyntaxError, RecursionError) as e:
        raise ValueError("código inválido") from e


async def testar_parser(
    conn: AsyncConnection, bib: Biblioteca, corpo: Parser, limite: float
) -> dict[str, Any]:
    conferir(corpo.codigo)
    script = script_de_codigo(corpo.codigo, corpo.nome, "ensaio")
    ref = None
    if corpo.referencia_id is not None:
        if corpo.entrada is not None or corpo.bruto_id is not None:
            raise ValueError("use apenas referencia_id")
        ref = await referencias.obter(conn, corpo.referencia_id)
        corpo = corpo.model_copy(update={"bruto_id": ref["bruto_id"]})
    texto = corpo.entrada
    if (texto is None) == (corpo.bruto_id is None):
        raise ValueError("informe entrada ou bruto_id")
    entidade = None
    vigente = bib.scripts.get(corpo.nome)
    candidatos = [reanalise._candidato(vigente)] if vigente else []
    if corpo.bruto_id is not None:
        b = brutos.c
        linha = (
            await conn.execute(
                select(b.hash_bruto, b.entidade, b.tipo, b.formato, b.motor).where(
                    b.id == corpo.bruto_id
                )
            )
        ).first()
        if not linha:
            raise NaoEncontrado("bruto não encontrado")
        if linha.tipo != script.tipo:
            raise ValueError("tipo do script difere do bruto")
        texto = await carregar_corpo(conn, linha.hash_bruto)
        entidade = linha.entidade
        candidatos = bib.candidatos(linha.tipo, linha.formato, linha.motor)
    if texto is None:
        raise NaoEncontrado("corpo indisponível")

    async def executar(lista: Any) -> dict[str, Any]:
        filho = Isolado(limite)
        try:
            assert texto is not None
            return await filho.executar(texto, lista)
        except (AvaliacaoInterrompida, TimeoutError) as exc:
            raise Conflito("ensaio interrompido pelo isolamento ou tempo limite") from exc
        finally:
            await filho.fechar()

    if ref:
        candidatos = [reanalise._candidato(await referencias.original(conn, ref))]
    antes = await executar(candidatos)
    depois = await executar([reanalise._candidato(script)])
    r = validar(bib.schemas, script.tipo, depois, entidade, entrada=texto)
    if ref:
        igual = bool(r.fragmentos) and await referencias.comparar(conn, bib, ref, r.fragmentos)
        return dict(
            isolamento="seccomp-v1",
            referencia_id=ref["id"],
            valido=r.motivo is None,
            motivo=r.motivo,
            extracao_igual=antes.get("status") == "ok"
            and antes.get("dados") == depois.get("dados"),
            consolidado_igual=igual,
        )
    return dict(
        isolamento="seccomp-v1",
        valido=r.motivo is None,
        motivo=r.motivo,
        erro=r.erro,
        saida=depois.get("dados"),
        diff=reanalise.comparar_campos(antes.get("dados"), depois.get("dados")),
    )


async def fichas(conn: AsyncConnection, cliente: str, nomes: list[str]) -> dict[str, Any]:
    e = entidades.c
    cliente = await conhecimento.carteira_de(conn, cliente)
    q = select(e.entidade, e.consolidado).where(
        e.entidade.in_(nomes), e.entidade.in_(conhecimento.entidades_da_visao(cliente))
    )
    dados = {k: v for k, v in await conn.execute(q) if v}
    if set(dados) != set(nomes):
        raise NaoEncontrado("ficha não encontrada na carteira")
    return dados


async def testar_saida(conn: AsyncConnection, corpo: Saida, limite: float) -> dict[str, Any]:
    conferir(corpo.codigo)
    entrada = corpo.entrada
    if (entrada is None) == (corpo.entidade is None):
        raise ValueError("informe entrada ou entidade")
    if corpo.entidade is not None:
        if not corpo.cliente:
            raise ValueError("informe o cliente")
        nome = normalizar_entidade(corpo.entidade)
        entrada = (await fichas(conn, corpo.cliente, [nome]))[nome]
    assert entrada is not None
    a = tabela.c
    vigente = await conn.scalar(
        select(a.codigo).where(
            a.cliente == corpo.cliente, a.nome == corpo.nome, a.estado == "ativa"
        )
    )
    antes = await adaptadores.transformar(vigente, entrada, limite) if vigente else None
    saida = await adaptadores.transformar(corpo.codigo, entrada, limite)
    return dict(isolamento="seccomp-v1", saida=saida, diff=reanalise.comparar_campos(antes, saida))
