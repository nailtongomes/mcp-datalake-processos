"""Inspeção de proveniência e ensaios descartáveis para a bancada local."""

import asyncio
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import consultas, estados, limpeza_html, propostas, radar, reanalise, referencias
from .biblioteca import Biblioteca, fixtures, script_de_codigo
from .chaves import normalizar_entidade
from .isolamento import AvaliacaoInterrompida, Isolado
from .pipeline import Conflito, NaoEncontrado, carregar_corpo, validar
from .schema import brutos, entidades, limpos, scripts

LIMPEZA = Path(limpeza_html.__file__).read_text(encoding="utf-8")
KIT_CASOS = 20  # de cada tipo
KIT_BYTES = 20_000_000  # de texto, no kit inteiro


class Ensaio(BaseModel):
    nome: str = Field(pattern=r"^[a-z][a-z0-9_]{0,119}$")
    codigo: str = Field(min_length=1, max_length=500000)


class Parser(Ensaio):
    referencia_id: int | None = Field(None, gt=0)
    bruto_id: int | None = Field(None, gt=0)
    entrada: str | None = Field(None, min_length=1, max_length=2000000)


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
        # A pergunta é se a proposta lê diferente do que se lê hoje. O parser da época só vale
        # quando não há um em uso com esse nome: o que se aprendeu depois não é erro (D-287).
        em_uso = bib.scripts.get(ref["script"]) or await referencias.original(conn, ref)
        candidatos = [reanalise._candidato(em_uso)]
    antes = await executar(candidatos)
    depois = await executar([reanalise._candidato(script)])
    r = validar(bib.schemas, script.tipo, depois, entidade, entrada=texto)
    if ref:
        # A ficha é montada do que o parser lê: lendo igual, ela fica igual. Comparar com a ficha
        # de hoje acusava o andamento novo, e não o parser (D-284).
        return dict(
            isolamento="seccomp-v1",
            referencia_id=ref["id"],
            valido=r.motivo is None,
            motivo=r.motivo,
            # Se o parser em uso não lê a referência, não há leitura para piorar.
            extracao_igual=antes.get("status") != "ok" or antes.get("dados") == depois.get("dados"),
            diff=reanalise.comparar_campos(antes.get("dados"), depois.get("dados")),
        )
    return dict(
        isolamento="seccomp-v1",
        valido=r.motivo is None,
        motivo=r.motivo,
        erro=r.erro,
        saida=depois.get("dados"),
        diff=reanalise.comparar_campos(antes.get("dados"), depois.get("dados")),
    )


async def kit(
    conn: AsyncConnection,
    bib: Biblioteca,
    grupo_id: int | None,
    nome: str | None,
    original: bool,
    tipo: str | None = None,
) -> dict[str, Any]:
    """Tudo o que ``/reparo.py`` precisa para consertar um parser fora do serviço (D-179): o código
    em uso, o schema, a limpeza do HTML e os casos. ``pendente``: o que ninguém entende hoje;
    ``em_uso``: o que o parser já lê e não pode piorar; ``exemplo``: caso aprovado. Só com o
    ``tipo``, vem sem casos: quem escreve o parser usa os arquivos que tem (D-186)."""
    b = brutos.c
    atual = None
    if grupo_id is not None:
        q = select(b.tipo, b.script).where(b.grupo_id == grupo_id, b.estado.in_(estados.PENDENTES))
        linhas = (await conn.execute(q.order_by(b.id.desc()).limit(10))).all()
        if not linhas:
            raise NaoEncontrado("grupo sem pendências")
        tipo = linhas[0].tipo
        nomes = {r.script for r in linhas}
        nome = nome or (nomes.pop() if len(nomes) == 1 else None)
    if nome is not None:
        atual = bib.scripts.get(nome)
        if atual is None and grupo_id is None:
            raise NaoEncontrado("script não encontrado")
    if atual is not None:
        tipo = atual.tipo
    elif grupo_id is None:
        if tipo is None:
            raise ValueError("informe grupo_id, script ou tipo")
        if tipo not in bib.schemas:
            raise NaoEncontrado(f"não há tipo {tipo}: são {', '.join(sorted(bib.schemas))}")
    filtro = radar.Sanitizador()
    casos: list[dict[str, Any]] = []
    tamanho = 0

    async def juntar(origem: str, consulta: Any) -> None:
        nonlocal tamanho
        vistos: set[str] = set()
        for r in (await conn.execute(consulta)).all():
            texto = None if r.hash_bruto in vistos else await carregar_corpo(conn, r.hash_bruto)
            vistos.add(r.hash_bruto)
            if not texto or tamanho + len(texto) > KIT_BYTES:
                continue
            if not original:
                texto = await asyncio.to_thread(filtro.entrada, texto)
            tamanho += len(texto)
            caso = {"nome": f"{origem}-{r.id}", "origem": origem, "bruto_id": r.id}
            casos.append({**caso, "entrada": texto})

    campos = select(b.id, b.hash_bruto).where(b.corpo_descartado_em.is_(None))
    if grupo_id is not None:
        do_grupo = campos.where(b.grupo_id == grupo_id, b.estado.in_(estados.PENDENTES))
        await juntar("pendente", do_grupo.order_by(b.id.desc()).limit(KIT_CASOS))
    if atual is not None:
        em_uso = campos.where(b.script == atual.nome, b.estado == estados.LIMPO)
        await juntar("em_uso", em_uso.order_by(b.id.desc()).limit(KIT_CASOS))
        casos += [
            {
                "nome": f"exemplo-{f.caso}",
                "origem": "exemplo",
                "entrada": f.caminho.read_text(encoding="utf-8"),
                "esperado": f.esperado,
            }
            for f in fixtures(bib)
            if f.script == atual.nome
        ]
    schema = bib.schemas.get(tipo) if tipo else None
    return {
        "nome": atual.nome if atual else None,
        "tipo": tipo,
        "grupo_id": grupo_id,
        "versao": atual.versao if atual else None,
        "codigo": atual.codigo if atual else None,
        "schema": schema.documento if schema else None,
        "limpeza": LIMPEZA,
        "mascarado": not original,
        "casos": casos,
    }
