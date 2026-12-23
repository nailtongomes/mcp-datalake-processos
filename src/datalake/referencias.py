"""Catálogo curado. Apenas cópias mascaradas persistem fora da retenção dos brutos."""

import difflib
import time
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import conhecimento, radar
from .biblioteca import Biblioteca, script_de_codigo
from .consolidacao import Registro, consolidar
from .pipeline import Conflito, NaoEncontrado, _mesclar, carregar_corpo, fonte_do_fragmento, novo_id
from .schema import brutos, entidades, limpos, referencias, scripts


async def historico(
    conn: AsyncConnection, nome: str, versao: int | None, comparar_com: int | None
) -> dict[str, Any]:
    s = scripts.c
    consulta = select(s.versao, s.sha, s.tipo, s.pacote, s.registrado_em).where(s.nome == nome)
    versoes = [dict(r) for r in (await conn.execute(consulta.order_by(s.versao.desc()))).mappings()]
    if not versoes:
        raise NaoEncontrado("script sem versões")
    resultado: dict[str, Any] = dict(nome=nome, versoes=versoes)

    async def codigo(v: int) -> str:
        texto = await conn.scalar(select(s.codigo).where(s.nome == nome, s.versao == v))
        if texto is None:
            raise NaoEncontrado("versão não encontrada")
        return str(texto)

    if comparar_com is not None and versao is None:
        raise ValueError("informe versao e comparar_com")
    if versao is not None:
        a = await codigo(versao)
        resultado.update(versao=versao, codigo=a)
        if comparar_com is not None:
            b = await codigo(comparar_com)
            resultado["diff"] = "\n".join(
                difflib.unified_diff(
                    a.splitlines(),
                    b.splitlines(),
                    f"{nome}@{versao}",
                    f"{nome}@{comparar_com}",
                    lineterm="",
                )
            )
    return resultado


async def salvar(conn: AsyncConnection, bruto_id: int) -> int:
    b = (await conn.execute(select(brutos).where(brutos.c.id == bruto_id))).first()
    if not b:
        raise NaoEncontrado("bruto não encontrado")
    pub = limpos.c
    chaves = (
        await conn.execute(
            select(pub.chave, pub.versao, pub.script, pub.script_versao)
            .where(pub.bruto_id == bruto_id)
            .order_by(pub.id.desc())
        )
    ).all()
    if not chaves:
        raise Conflito("selecione uma captura com publicação")
    nome, v = chaves[0].script, chaves[0].script_versao
    await historico(conn, nome, v, None)
    for linha in chaves:
        if linha.script != nome or linha.script_versao != v:
            continue
        if await conn.scalar(
            select(pub.id).where(pub.chave == linha.chave, pub.versao > linha.versao).limit(1)
        ):
            raise Conflito("selecione a captura vigente na ficha")
    texto = await carregar_corpo(conn, b.hash_bruto)
    e = (
        await conn.execute(
            select(entidades.c.consolidado, entidades.c.consolidado_sha).where(
                entidades.c.entidade == b.entidade
            )
        )
    ).first()
    if not texto or not e:
        raise Conflito("corpo ou ficha indisponível")
    filtro = radar.Sanitizador()
    amostra = dict(
        bruto=filtro.entrada(texto),
        consolidado=filtro.objeto(e.consolidado),
        sanitizado=True,
        assinatura=e.consolidado_sha,
    )
    return novo_id(
        await conn.execute(
            insert(referencias).values(
                bruto_id=b.id,
                fonte=b.fonte,
                tipo=b.tipo,
                formato=b.formato,
                script=nome,
                versao=v,
                criado_em=time.time(),
                amostra=amostra,
            )
        )
    )


async def obter(conn: AsyncConnection, id: int) -> dict[str, Any]:
    linha = (
        (await conn.execute(select(referencias).where(referencias.c.id == id))).mappings().first()
    )
    if not linha:
        raise NaoEncontrado("referência não encontrada")
    return dict(linha)


async def original(conn: AsyncConnection, ref: dict[str, Any]) -> Any:
    nome = ref["script"]
    dados = await historico(conn, nome, ref["versao"], None)
    return script_de_codigo(dados["codigo"], nome, "referencia")


async def comparar(
    conn: AsyncConnection, bib: Biblioteca, ref: dict[str, Any], fragmentos: Any
) -> bool:
    """Recalcula a ficha substituindo a contribuição da captura, sem publicar."""
    b = (await conn.execute(select(brutos).where(brutos.c.id == ref["bruto_id"]))).one()
    e = entidades.c
    atual = (
        await conn.execute(select(e.consolidado, e.consolidado_sha).where(e.entidade == b.entidade))
    ).one()
    if atual.consolidado_sha != ref["amostra"]["assinatura"]:
        raise Conflito("ficha mudou desde a curadoria, valide uma nova referência")
    regs = {r.chave: r for r in await conhecimento.registros_atuais(conn, b.entidade)}
    pub = limpos.c
    fontes = {f"{fonte_do_fragmento(f, b.fonte, bib)}:{b.entidade}:{f.tipo}": f for f in fragmentos}
    anteriores = set(
        (
            await conn.execute(
                select(pub.chave).where(
                    pub.bruto_id == b.id,
                    pub.script == ref["script"],
                    pub.script_versao == ref["versao"],
                )
            )
        ).scalars()
    )
    if set(fontes) != anteriores:
        return False
    for chave, f in fontes.items():
        publicado = (
            await conn.execute(
                select(pub.bruto_id, pub.versao, pub.referencia_em)
                .where(pub.chave == chave)
                .order_by(pub.versao.desc())
                .limit(1)
            )
        ).one()
        if publicado.bruto_id != b.id:
            raise Conflito("captura substituída, renove a referência")
        dados = f.dados
        if f.schema.colecao or f.schema.documento.get("x-acumular"):
            anterior = await conn.scalar(
                select(pub.dados).where(pub.chave == chave, pub.versao == publicado.versao - 1)
            )
            if publicado.versao > 1 and anterior is None:
                raise Conflito("versão anterior indisponível")
            if (
                b.historico
                and publicado.referencia_em
                and publicado.referencia_em > b.capturado_em
                and anterior
            ):
                dados = _mesclar(dados, anterior, f.schema)
            else:
                dados = _mesclar(anterior or {}, dados, f.schema)
        r = regs[chave]
        regs[chave] = Registro(chave, r.fonte, r.tipo, dados, r.publicado_em, historico=r.historico)
    sim = consolidar(
        list(regs.values()),
        bib,
        await conhecimento.resolucoes_de(conn, b.entidade),
        await conhecimento.anotacoes_atuais(conn, b.entidade),
    )
    return bool(sim == atual.consolidado)
