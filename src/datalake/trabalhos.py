"""O trabalho feito para um cliente: processos, perguntas, respostas e o que foi entregue (D-264).

A lista de processos é a etiqueta ``projeto_<nome>``, e a captura é a de sempre. Aqui só se guarda
o que a ficha não tem: a pergunta, a resposta e a planilha que o cliente recebeu.

Cada resposta leva a ``marca`` de onde saiu: o texto da pergunta, o dado que ela lê e as respostas
que ela usa. A marca de hoje é a mesma? A resposta vale, neste trabalho e em qualquer outro. Mudou?
Responde-se de novo só ela e o que depende dela.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from datetime import date
from typing import Any

from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import analises, entender, estados
from .biblioteca import Biblioteca
from .compactado import em_texto
from .conhecimento import anotar
from .consolidacao import comparavel
from .pedidos import ATENDIDO, peca_do_arquivo
from .schema import (
    brutos,
    entidades,
    entregas,
    etiquetas,
    limpos,
    pedidos,
    perguntas,
    respostas,
    trabalhos,
)
from .textos import COM_TEXTO

NOME = r"^[a-z][a-z0-9_]{0,59}$"
LE = ("ficha", "andamentos", "publicacoes", "inicial", "documentos")
PECAS = ("inicial", "documentos", "publicacoes")  # o que se pede à parte, além da ficha
TIPOS = ("texto", "sim_nao", "numero", "data", "opcao")
LINKS = ("copia_integral", "peticao_inicial")  # a coluna leva ao arquivo no storage (D-266)
COLUNAS = ("classe", "tribunal", "orgao_julgador", "polo_ativo", "polo_passivo", *LINKS)
NAO_CONSTA = "não consta"
# O que espera uma pergunta: ``rever`` já teve resposta, mas o que ela lia mudou.
A_RESPONDER = ("falta", "rever")


def etiqueta(nome: str) -> str:
    return f"projeto_{nome}"


def _marca(*partes: Any) -> str:
    texto = json.dumps(partes, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(texto.encode()).hexdigest()[:16]


# --- Abrir e mudar --------------------------------------------------------------------------


async def ler(conn: AsyncConnection, nome: str) -> dict[str, Any]:
    linha = (await conn.execute(select(trabalhos).where(trabalhos.c.nome == nome))).first()
    if linha is None:
        raise LookupError(f"não há trabalho com o nome {nome}")
    return dict(linha._mapping)


async def _guardadas(conn: AsyncConnection, nomes: list[str]) -> dict[str, dict[str, Any]]:
    linhas = await conn.execute(select(perguntas).where(perguntas.c.nome.in_(nomes)))
    achadas = {x.nome: x.dados for x in linhas}
    return {n: achadas[n] for n in nomes if n in achadas}


async def salvar(
    conn: AsyncConnection,
    nome: str,
    novas: list[dict[str, Any]],
    ordem: list[str] | None,
    muda: dict[str, Any],
    autor: str,
) -> dict[str, Any]:
    """Cria ou muda. O que não veio fica como estava, e repetir o mesmo pedido não muda nada.
    Devolve as perguntas trocadas como eram, para a auditoria."""
    agora = time.time()
    antes: dict[str, Any] = {}
    for p in novas:
        dados = {k: v for k, v in p.items() if k != "nome"}
        atual = (
            await conn.execute(select(perguntas.c.dados).where(perguntas.c.nome == p["nome"]))
        ).scalar()
        valores = {"dados": dados, "autor": autor, "mudou_em": agora}
        if atual is None:
            await conn.execute(insert(perguntas).values(nome=p["nome"], **valores))
        elif atual != dados:
            antes[p["nome"]] = atual
            await conn.execute(
                update(perguntas).where(perguntas.c.nome == p["nome"]).values(**valores)
            )
    if ordem is not None:
        guardadas = await _guardadas(conn, ordem)
        if faltam := [n for n in ordem if n not in guardadas]:
            raise ValueError(f"pergunta que ainda não existe: {', '.join(faltam)}. Mande o texto")
        for i, n in enumerate(ordem):
            if fora := [u for u in guardadas[n]["usa"] if u not in ordem[:i]]:
                raise ValueError(
                    f"{n} usa a resposta de {', '.join(fora)}, que precisa vir antes na lista"
                )
        muda = {**muda, "perguntas": ordem}
    existe = await conn.scalar(select(trabalhos.c.nome).where(trabalhos.c.nome == nome))
    if existe:
        if muda:
            await conn.execute(update(trabalhos).where(trabalhos.c.nome == nome).values(**muda))
        return antes
    padrao: dict[str, Any] = {
        "cliente": None,
        "perguntas": [],
        "colunas": list(COLUNAS),
        "titulos": {},
        "dias": 30,
    }
    await conn.execute(
        insert(trabalhos).values(
            **{**padrao, "encerrado": False, **muda}, nome=nome, autor=autor, criado_em=agora
        )
    )
    return antes


# --- O que há e o que falta -----------------------------------------------------------------


async def _lidos(
    conn: AsyncConnection, nomes: list[str], com_arquivos: bool
) -> tuple[dict[str, int], dict[str, dict[str, str]]]:
    """De cada processo: a última versão do dado, e o que há de texto por peça.

    A versão não conta a leitura de IA nem a anotação: responder não pode envelhecer a resposta."""
    versao: dict[str, int] = {}
    textos: dict[str, dict[str, str]] = {}
    for parte in analises._pedacos(nomes):
        dos_nomes = limpos.c.entidade.in_(parte)
        versao |= {
            e: v
            for e, v in await conn.execute(
                select(limpos.c.entidade, func.max(limpos.c.id))
                .where(dos_nomes, limpos.c.tipo != "classificacao")
                .group_by(limpos.c.entidade)
            )
        }
        if not com_arquivos:
            continue
        com_texto = select(limpos.c.entidade).where(dos_nomes, limpos.c.tipo.in_(COM_TEXTO))
        lista = func.json_extract(em_texto(entidades.c.consolidado), "$.listas.arquivos")
        for nome, arquivos in await conn.execute(
            select(entidades.c.entidade, lista).where(entidades.c.entidade.in_(com_texto))
        ):
            ha = [a for a in json.loads(arquivos or "[]") if a.get("tem_texto")]
            iniciais = [a for a in ha if peca_do_arquivo(a) == "peticao_inicial"]
            textos[nome] = {
                peca: _marca(itens)
                for peca, itens in (("inicial", iniciais), ("documentos", ha))
                if itens
            }
    return versao, textos


async def _publicacoes(
    conn: AsyncConnection, nomes: list[str], dias: int
) -> tuple[dict[str, str], dict[str, str]]:
    """De cada processo: a situação da busca no diário, com as palavras de ``analises.situacao``, e
    a marca das publicações. Quem buscou e não achou nada também está em dia: é resposta (D-360)."""
    limite = time.time() - dias * 86400
    situacao = dict.fromkeys(nomes, "sem_dados")
    marcas: dict[str, str] = {}
    lista = func.json_extract(em_texto(entidades.c.consolidado), "$.listas.publicacoes")
    origem, vista = brutos.alias("origem"), brutos.alias("vista")
    for parte in analises._pedacos(nomes):
        com_publicacao = select(limpos.c.entidade).where(
            limpos.c.entidade.in_(parte), limpos.c.tipo == "publicacao"
        )
        for nome, itens in await conn.execute(
            select(entidades.c.entidade, lista).where(entidades.c.entidade.in_(com_publicacao))
        ):
            situacao[nome] = "desatualizado"
            marcas[nome] = _marca(sorted(str(p.get("id")) for p in json.loads(itens or "[]")))
        vistas = await conn.execute(
            select(limpos.c.entidade, func.max(vista.c.visto_em))
            .join(origem, origem.c.id == limpos.c.bruto_id)
            .join(vista, vista.c.chave == origem.c.chave)
            .where(
                limpos.c.entidade.in_(parte),
                limpos.c.tipo == "publicacao",
                vista.c.historico == 0,
                vista.c.estado.in_(estados.TRATADOS),
            )
            .group_by(limpos.c.entidade)
        )
        atendidos = await conn.execute(
            select(pedidos.c.entidade, func.max(pedidos.c.atendido_em))
            .where(
                pedidos.c.entidade.in_(parte),
                pedidos.c.peca == "publicacoes",
                pedidos.c.estado == ATENDIDO,
            )
            .group_by(pedidos.c.entidade)
        )
        for nome, quando in (*vistas, *atendidos):
            marcas.setdefault(nome, _marca([]))
            if (quando or 0) >= limite:
                situacao[nome] = "atual"
            elif situacao[nome] == "sem_dados":
                situacao[nome] = "desatualizado"
    return situacao, marcas


async def estado(
    conn: AsyncConnection, trabalho: dict[str, Any], so: set[str] | None = None
) -> list[dict[str, Any]]:
    """Processo a processo: a captura e a situação de cada pergunta.

    ``respondida``; ``falta`` ou ``rever``; ``espera`` (a resposta que ela usa); ``sem_texto`` (a
    peça que ela lê não chegou, ou ninguém buscou no diário) e ``sem_dados`` (o processo não
    foi capturado)."""
    nomes = await analises.entidades_da_etiqueta(conn, etiqueta(trabalho["nome"]))
    if so is not None:  # quem grava um lote não relê o trabalho inteiro
        nomes = [n for n in nomes if n in so]
    ordem = await _guardadas(conn, trabalho["perguntas"])
    le_diario = any("publicacoes" in p["le"] for p in ordem.values())
    # Quem só lê o diário não espera a capa nem os andamentos, e eles não são pedidos (D-360).
    so_diario = bool(ordem) and all(p["le"] == ["publicacoes"] for p in ordem.values())
    diario: dict[str, str] = {}
    publicadas: dict[str, str] = {}
    if le_diario:
        diario, publicadas = await _publicacoes(conn, nomes, trabalho["dias"])
    captura = diario if so_diario else await analises.situacao(conn, nomes, trabalho["dias"])
    le_arquivos = any({"inicial", "documentos"} & set(p["le"]) for p in ordem.values())
    versao, textos = await _lidos(conn, nomes, le_arquivos)
    for nome, marca in publicadas.items():
        textos.setdefault(nome, {})["publicacoes"] = marca
    dadas: dict[tuple[str, str], Any] = {}
    for parte in analises._pedacos(nomes):
        linhas = await conn.execute(
            select(respostas).where(
                respostas.c.entidade.in_(parte), respostas.c.pergunta.in_(list(ordem))
            )
        )
        dadas |= {(x.entidade, x.pergunta): x for x in linhas}

    saida = []
    for nome in nomes:
        itens: dict[str, dict[str, Any]] = {}
        for pergunta, p in ordem.items():
            dada = dadas.get((nome, pergunta))
            item: dict[str, Any] = {"resposta": dada, "marca": None}
            pecas = [x for x in p["le"] if x in PECAS]
            if captura[nome] == "sem_dados":
                item["estado"] = "sem_dados"
            elif falta := [x for x in pecas if x not in textos.get(nome, {})]:
                item |= {"estado": "sem_texto", "peca": falta[0]}
            elif any(itens[u]["estado"] != "respondida" for u in p["usa"]):
                item["estado"] = "espera"
            else:
                lido = [textos[nome][x] for x in pecas]
                if len(pecas) < len(p["le"]):
                    lido.append(str(versao.get(nome)))
                # ``na_ficha`` fica fora: para onde a resposta vai não muda a resposta.
                pedida = {k: p[k] for k in ("texto", "tipo", "opcoes", "le", "usa")}
                item["marca"] = _marca(pedida, lido, [itens[u]["resposta"].valor for u in p["usa"]])
                vale = dada is not None and dada.marca == item["marca"]
                item["estado"] = "respondida" if vale else "rever" if dada else "falta"
            itens[pergunta] = item
        # Texto que não mudou não precisa ser baixado de novo por quem responde.
        leitura = _marca(versao.get(nome), textos.get(nome))
        dado = {"captura": captura[nome], "versao": leitura}
        if le_diario:
            dado |= {"diario": diario[nome]}
        saida.append({"numero": nome, **dado, "so_diario": so_diario, "perguntas": itens})
    return saida


def resumo(trabalho: dict[str, Any], linhas: list[dict[str, Any]]) -> dict[str, Any]:
    """Os números do trabalho e o próximo passo, em uma frase."""
    captura = Counter(x["captura"] for x in linhas)
    itens = [i for x in linhas for i in x["perguntas"].values()]
    por = Counter(i["estado"] for i in itens)
    vindas = sum(
        i["estado"] == "respondida" and i["resposta"].trabalho != trabalho["nome"] for i in itens
    )
    sem_texto = {
        peca: sum(any(i.get("peca") == peca for i in x["perguntas"].values()) for x in linhas)
        for peca in PECAS
    }
    a_responder = sum(por[e] for e in A_RESPONDER)
    a_capturar = captura["sem_dados"] + captura["desatualizado"]
    if not linhas:
        proximo = "mande a lista de processos"
    elif not trabalho["perguntas"]:
        proximo = "mande as perguntas, ou entregue só com os dados da ficha"
    elif a_capturar or any(sem_texto.values()):
        proximo = "busque o que falta capturar"
        if a_responder:
            proximo += "; o resto já dá para responder"
    elif a_responder or por["espera"]:
        proximo = "responda o que falta"
    else:
        proximo = "tudo respondido: confira a planilha e registre a entrega"
    return {
        "processos": len(linhas),
        "captura": {
            "em_dia": captura["atual"],
            "velha": captura["desatualizado"],
            "nunca": captura["sem_dados"],
            "sem_texto": sem_texto,
        },
        "respostas": {
            "prontas": por["respondida"],
            "aproveitadas": vindas,
            "faltam": por["falta"],
            "rever": por["rever"],
            "esperam": por["espera"] + por["sem_texto"] + por["sem_dados"],
        },
        "proximo": proximo,
    }


def a_capturar(linhas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """O que buscar: processo que nunca veio ou envelheceu, e peça sem o texto."""
    saida = []
    for x in linhas:
        quais = {i["peca"] for i in x["perguntas"].values() if i.get("peca")}
        if x.get("diario", "atual") != "atual":
            quais.add("publicacoes")
        pecas = sorted(quais)
        if x["captura"] != "atual" or pecas:
            motivo = {"sem_dados": "nunca", "desatualizado": "velha", "atual": "em_dia"}
            # ``dados``: se também é para buscar a capa e os andamentos.
            dados = x["captura"] != "atual" and not x["so_diario"]
            item = {"numero": x["numero"], "captura": motivo[x["captura"]], "dados": dados}
            saida.append({**item, "pecas": pecas})
    return saida


async def a_responder(
    conn: AsyncConnection, trabalho: dict[str, Any], linhas: list[dict[str, Any]], limite: int
) -> dict[str, Any]:
    prontas = [
        {
            "numero": x["numero"],
            "versao": x["versao"],
            "perguntas": {
                n: i["marca"] for n, i in x["perguntas"].items() if i["estado"] in A_RESPONDER
            },
            "respostas": {
                n: i["resposta"].valor
                for n, i in x["perguntas"].items()
                if i["estado"] == "respondida"
            },
        }
        for x in linhas
        if any(i["estado"] in A_RESPONDER for i in x["perguntas"].values())
    ]
    itens = prontas[:limite]
    usadas = {n for i in itens for n in i["perguntas"]}
    todas = await _guardadas(conn, trabalho["perguntas"])
    return {
        "perguntas": {n: p for n, p in todas.items() if n in usadas},
        "itens": itens,
        "restam": len(prontas) - len(itens),
    }


# --- Responder ------------------------------------------------------------------------------


def conferir(valor: Any, p: dict[str, Any]) -> Any:
    """O valor no tipo da pergunta, aceito como se escreve aqui: "sim", "R$ 1.500,00"."""
    if valor is None or comparavel(valor) in ("", comparavel(NAO_CONSTA)):
        return None
    tipo, texto = p["tipo"], comparavel(valor)
    if tipo == "sim_nao":
        achado = {"sim": True, "true": True, "nao": False, "false": False}.get(texto)
        if achado is None:
            raise ValueError("responda sim, não ou nulo")
        return achado
    if tipo == "numero":
        numero = entender.valor(valor)
        try:
            return float(numero) if not float(numero).is_integer() else int(float(numero))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("não é um número") from exc
    if tipo == "data":
        dia = str(entender.dia(valor))[:10]
        try:
            return date.fromisoformat(dia).isoformat()
        except ValueError as exc:
            raise ValueError("use AAAA-MM-DD ou DD/MM/AAAA") from exc
    if tipo == "opcao":
        achada = next((o for o in p["opcoes"] if comparavel(o) == texto), None)
        if achada is None:
            raise ValueError(f"use uma destas: {', '.join(p['opcoes'])}")
        return achada
    if not isinstance(valor, str):
        valor = json.dumps(valor, ensure_ascii=False)
    if len(valor) > 5_000:
        raise ValueError("até 5 mil caracteres")
    return valor


async def responder(
    conn: AsyncConnection,
    bib: Biblioteca,
    trabalho: dict[str, Any],
    itens: list[dict[str, Any]],
    fonte: str,
    autor: str,
) -> dict[str, Any]:
    """Grava as respostas. A que não serve volta com o motivo, e as outras entram."""
    guardadas = await _guardadas(conn, trabalho["perguntas"])
    linhas = {x["numero"]: x for x in await estado(conn, trabalho, {i["numero"] for i in itens})}
    recusadas, anotacoes, gravadas, agora = [], [], 0, time.time()
    for item in itens:
        nome, pergunta = item["numero"], item["pergunta"]
        try:
            if nome not in linhas:
                raise ValueError("o processo não está neste trabalho")
            if pergunta not in guardadas:
                raise ValueError(f"o trabalho não tem esta pergunta: {', '.join(guardadas)}")
            valor = conferir(item["valor"], guardadas[pergunta])
            atual = linhas[nome]["perguntas"][pergunta]
            marca = item.get("marca") or atual["marca"]
            if marca is None:
                raise ValueError("ainda não dá para responder: falta o que ela lê ou usa")
        except ValueError as exc:
            recusadas.append({"numero": nome, "pergunta": pergunta, "motivo": str(exc)})
            continue
        valores = {
            "marca": marca,
            "valor": valor,
            "trecho": item.get("trecho"),
            "confianca": item.get("confianca"),
            "fonte": fonte,
            "trabalho": trabalho["nome"],
            "autor": autor,
            "criado_em": agora,
        }
        res = await conn.execute(
            update(respostas)
            .where(and_(respostas.c.entidade == nome, respostas.c.pergunta == pergunta))
            .values(**valores)
        )
        if not res.rowcount:
            await conn.execute(
                insert(respostas).values(entidade=nome, pergunta=pergunta, **valores)
            )
        gravadas += 1
        if guardadas[pergunta]["na_ficha"] and valor is not None:
            anotacoes.append(
                {
                    "entidade": nome,
                    "campo": pergunta,
                    "valor": valor,
                    "fonte": fonte,
                    "evidencia": item.get("trecho"),
                    "confianca": item.get("confianca"),
                }
            )
    if anotacoes:
        await anotar(conn, bib, anotacoes, autor)
    return {"gravadas": gravadas, "recusadas": recusadas}


# --- Planilha e entrega ---------------------------------------------------------------------


def _visivel(resposta: Any) -> Any:
    valor = resposta.valor
    if valor is None:
        return NAO_CONSTA
    return {True: "sim", False: "não"}[valor] if isinstance(valor, bool) else valor


def da_ficha(trabalho: dict[str, Any]) -> list[str]:
    fora = {*trabalho["perguntas"], *LINKS}
    return [c for c in trabalho["colunas"] if c not in fora]


async def _links(conn: AsyncConnection, nomes: list[str]) -> dict[str, dict[str, str]]:
    """O endereço de cada peça que abre no navegador. ``s3://`` e pasta de rede não vão ao
    cliente."""
    achados: dict[str, dict[str, str]] = {}
    lista = func.json_extract(em_texto(entidades.c.consolidado), "$.listas.arquivos")
    for parte in analises._pedacos(nomes):
        com_arquivo = select(limpos.c.entidade).where(
            limpos.c.entidade.in_(parte), limpos.c.tipo.in_(COM_TEXTO)
        )
        for nome, arquivos in await conn.execute(
            select(entidades.c.entidade, lista).where(entidades.c.entidade.in_(com_arquivo))
        ):
            for a in json.loads(arquivos or "[]"):
                local = a.get("local") or ""
                if local.startswith(("https://", "http://")):
                    achados.setdefault(nome, {}).setdefault(peca_do_arquivo(a), local)
    return achados


async def planilha(
    conn: AsyncConnection, bib: Biblioteca, trabalho: dict[str, Any]
) -> dict[str, Any]:
    """Uma linha por processo: os dados da ficha, os links e as respostas; à parte, o que comprova
    cada uma. Coluna de link sem nenhum link não aparece.
    Resposta a rever vai com o valor antigo e é dita em ``rever``."""
    linhas = await estado(conn, trabalho)
    fixas = da_ficha(trabalho)
    pedidas = [c for c in LINKS if c in trabalho["colunas"] and c not in trabalho["perguntas"]]
    links = await _links(conn, [x["numero"] for x in linhas]) if pedidas else {}
    com_link = [c for c in pedidas if any(c in x for x in links.values())]
    colunas = ["numero", *(c for c in trabalho["colunas"] if c not in pedidas or c in com_link)]
    colunas += [p for p in trabalho["perguntas"] if p not in colunas]
    cols = analises.Colunas(bib, ["entidade", *fixas], None)
    fichas: dict[str, Any] = {}
    for parte in analises._pedacos([x["numero"] for x in linhas]):
        achadas = await conn.execute(
            select(entidades.c.entidade, entidades.c.resumo).where(entidades.c.entidade.in_(parte))
        )
        fichas |= {x.entidade: cols.linha(x.entidade, x.resumo or {}, []) for x in achadas}
    saida, comprovacao, rever = [], [], []
    for x in linhas:
        ficha = fichas.get(x["numero"], {})
        linha = {"numero": x["numero"], **{c: ficha.get(c) for c in fixas}}
        linha |= {c: links.get(x["numero"], {}).get(c) for c in com_link}
        for pergunta, i in x["perguntas"].items():
            r = i["resposta"]
            linha[pergunta] = None if r is None else _visivel(r)
            if r is None:
                continue
            if i["estado"] != "respondida":
                rever.append({"numero": x["numero"], "pergunta": pergunta})
            comprovacao.append(
                {
                    "numero": x["numero"],
                    "pergunta": pergunta,
                    "resposta": linha[pergunta],
                    "trecho": r.trecho,
                    "confianca": r.confianca,
                    "quem_leu": r.fonte,
                    "quando": time.strftime("%Y-%m-%d", time.localtime(r.criado_em)),
                }
            )
        saida.append(linha)
    return {
        "trabalho": trabalho["nome"],
        "cliente": trabalho["cliente"],
        "colunas": colunas,
        "titulos": trabalho["titulos"],
        "links": com_link,
        "linhas": saida,
        "comprovacao": comprovacao,
        "rever": rever,
        "sem_resposta": sum(i["resposta"] is None for x in linhas for i in x["perguntas"].values()),
    }


def diferenca(antes: dict[str, Any], agora: dict[str, Any]) -> dict[str, Any]:
    """O que mudou de uma planilha para a outra, célula a célula."""
    velhas = {x["numero"]: x for x in antes["linhas"]}
    novas = {x["numero"]: x for x in agora["linhas"]}
    mudou = [
        {"numero": n, "coluna": c, "antes": velhas[n][c], "agora": linha[c]}
        for n, linha in novas.items()
        if n in velhas
        for c in agora["colunas"]
        if c in velhas[n] and comparavel(velhas[n][c]) != comparavel(linha[c])
    ]
    return {
        "mudou": mudou,
        "entraram": [n for n in novas if n not in velhas],
        "sairam": [n for n in velhas if n not in novas],
    }


async def entrega(
    conn: AsyncConnection, nome: str, numero: int | None = None
) -> dict[str, Any] | None:
    """A planilha como foi entregue; sem ``numero``, a última."""
    e = entregas.c
    consulta = select(e.numero, e.criado_em, e.dados).where(e.trabalho == nome)
    if numero is not None:
        consulta = consulta.where(e.numero == numero)
    linha = (await conn.execute(consulta.order_by(e.numero.desc()).limit(1))).first()
    if linha is None:
        return None
    return {**linha.dados, "entrega": linha.numero, "entregue_em": linha.criado_em}


async def entregar(
    conn: AsyncConnection, bib: Biblioteca, trabalho: dict[str, Any], autor: str
) -> dict[str, Any]:
    """Guarda a planilha de agora como entregue. Igual à última? Não repete."""
    pronta = await planilha(conn, bib, trabalho)
    if not pronta["linhas"]:
        raise ValueError("o trabalho ainda não tem processo")
    ultima = await entrega(conn, trabalho["nome"])
    if ultima is not None:
        pronta |= diferenca(ultima, pronta)
        iguais = pronta["colunas"] == ultima["colunas"]
        if iguais and not (pronta["mudou"] or pronta["entraram"] or pronta["sairam"]):
            return {**ultima, "repetida": True}
    numero = (ultima["entrega"] if ultima else 0) + 1
    agora = time.time()
    await conn.execute(
        insert(entregas).values(
            trabalho=trabalho["nome"],
            numero=numero,
            processos=len(pronta["linhas"]),
            autor=autor,
            criado_em=agora,
            dados=pronta,
        )
    )
    return {**pronta, "entrega": numero, "entregue_em": agora, "repetida": False}


async def listar(conn: AsyncConnection) -> dict[str, Any]:
    """Os trabalhos, o mais novo primeiro, e as perguntas que servem a um próximo."""
    quantos = (
        select(func.count())
        .where(etiquetas.c.etiqueta == "projeto_" + trabalhos.c.nome)
        .scalar_subquery()
    )
    feitas = {
        x.trabalho: x
        for x in await conn.execute(
            select(
                entregas.c.trabalho,
                func.count().label("n"),
                func.max(entregas.c.criado_em).label("ultima"),
            ).group_by(entregas.c.trabalho)
        )
    }
    dadas = dict(
        (
            await conn.execute(
                select(respostas.c.pergunta, func.count()).group_by(respostas.c.pergunta)
            )
        ).all()
    )
    itens = [
        {
            **{k: x._mapping[k] for k in ("nome", "cliente", "perguntas", "encerrado")},
            "criado_em": x.criado_em,
            "processos": x.quantos,
            "entregas": feitas[x.nome].n if x.nome in feitas else 0,
            "ultima_entrega": feitas[x.nome].ultima if x.nome in feitas else None,
        }
        for x in await conn.execute(
            select(trabalhos, quantos.label("quantos")).order_by(trabalhos.c.criado_em.desc())
        )
    ]
    guardadas = await conn.execute(select(perguntas).order_by(perguntas.c.nome))
    return {
        "trabalhos": itens,
        "perguntas": [
            {"nome": x.nome, **x.dados, "respostas": dadas.get(x.nome, 0)} for x in guardadas
        ],
    }


async def ver(conn: AsyncConnection, nome: str) -> dict[str, Any]:
    trabalho = await ler(conn, nome)
    linhas = await estado(conn, trabalho)
    feitas = await conn.execute(
        select(entregas.c.numero, entregas.c.processos, entregas.c.criado_em)
        .where(entregas.c.trabalho == nome)
        .order_by(entregas.c.numero.desc())
    )
    entregues = [dict(x._mapping) for x in feitas]
    todas = await _guardadas(conn, trabalho["perguntas"])
    r = resumo(trabalho, linhas)
    ultima = max(
        (i["resposta"].criado_em for x in linhas for i in x["perguntas"].values() if i["resposta"]),
        default=0,
    )
    entregue = bool(entregues) and entregues[0]["criado_em"] >= ultima
    if entregue and r["proximo"].startswith("tudo respondido"):
        r["proximo"] = "tudo respondido e entregue"
    return {
        **{k: trabalho[k] for k in ("nome", "cliente", "colunas", "titulos", "dias", "encerrado")},
        "etiqueta": etiqueta(nome),
        "perguntas": [{"nome": n, **p} for n, p in todas.items()],
        **r,
        "entregas": entregues,
    }
