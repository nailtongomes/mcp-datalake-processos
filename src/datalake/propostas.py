"""Propostas de script: avaliar antes, aprovar com um clique, valer sem deploy (D-48).

O ciclo para dado sem script (ou com script quebrado):

1. ``GET /v1/pendencias/exportar``: as capturas pendentes, com o conteúdo, em JSONL.
2. Fora daqui (IA, n8n, você), cada captura vira dado e alguém escreve ou corrige o script.
3. ``POST /v1/pendencias/devolver``: os dados processados (publicam na hora, se passarem no
   schema) e, opcionalmente, o código do script que os gerou.
4. A proposta é avaliada sem gravar nada: fixtures aprovadas (nenhuma pode quebrar),
   pendências do tipo (quantas o script resolve), backtest contra as capturas guardadas
   (``piorou`` trava) e, se veio de uma devolução, se o script reproduz o que foi devolvido.
5. O curador aprova: o arquivo vai para o pacote local (no volume ``/data``), a biblioteca é
   recarregada e as pendências voltam para a fila. O código fica disponível para o commit no
   repositório; quando a imagem trouxer a mesma versão, o local deixa de valer sozinho.

O código proposto nunca roda no processo da API: só a AST é lida aqui (D-08); a execução é
no pool isolado do executor, como a de qualquer script.
"""

from __future__ import annotations

import ast
import dataclasses
import time
from typing import Any

from sqlalchemy import ColumnElement, and_, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados
from .biblioteca import LIXO, Biblioteca, BibliotecaInvalida, Script, fixtures, script_de_codigo
from .config import Settings
from .db import Database
from .executor import Executor
from .isolamento import Isolado
from .pipeline import Conflito, NaoEncontrado, carregar_corpo, validar
from .reanalise import _candidato, backtest
from .schema import brutos, propostas

AVALIADA = "avaliada"
APROVADA = "aprovada"
RECUSADA = "recusada"


async def rodar_fixtures(bib: Biblioteca, executor: Executor | Isolado) -> list[dict[str, Any]]:
    """Cada caso aprovado contra a biblioteca inteira (D-07): roubo, mudança ou schema."""
    resultados = []
    for fx in fixtures(bib):
        script = bib.scripts.get(fx.script)
        if script is None:
            resultados.append(
                {
                    "caso": f"{fx.script}/{fx.caso}",
                    "ok": False,
                    "erro": "pasta de fixtures sem script com esse nome",
                }
            )
            continue
        texto = fx.caminho.read_text(encoding="utf-8")
        saida = await executor.executar(
            texto,
            bib.candidatos(script.tipo, fx.formato, script.motores[0] if script.motores else None),
        )
        r = validar(bib.schemas, script.tipo, saida, entrada=texto)
        erro = None
        if r.motivo is not None:
            erro = f"{r.motivo}: {r.erro}"
        elif r.script != fx.script:
            erro = f"quem reconheceu foi {r.script}, não {fx.script}"
        elif r.dados != fx.esperado:
            erro = "saída diferente do esperado"
        resultados.append(
            {
                "caso": f"{fx.script}/{fx.caso}",
                "ok": erro is None,
                "erro": erro,
                "obtido": r.dados if erro else None,
            }
        )
    return resultados


def ler(codigo: str, nome: str, bib: Biblioteca) -> Script:
    """Contrato do script proposto (sem executar). Mesmo nome de um script existente: a
    ``VERSAO`` tem de ser maior (é uma correção dele)."""
    script = script_de_codigo(codigo, nome, "proposta")
    if script.tipo not in bib.schemas:
        raise BibliotecaInvalida(f"tipo {script.tipo!r} não tem schema; publique o schema antes")
    atual = bib.scripts.get(nome)
    if atual is not None and atual.tipo != script.tipo:
        raise BibliotecaInvalida("uma correção deve preservar o tipo do script")
    if atual is not None and script.versao <= atual.versao:
        raise BibliotecaInvalida(
            f"{nome} já está na versão {atual.versao}: a proposta precisa de VERSAO maior"
        )
    return script


# Nomes que um script de extração não precisa: a AST é lida sem executar (D-08). O audit hook
# do executor continua sendo a trava em tempo de execução; esta é a de antes (D-73).
_MODULOS_PROIBIDOS = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "socket",
        "shutil",
        "ctypes",
        "cffi",
        "pty",
        "importlib",
        "urllib.request",
        "http.client",
        "http.server",
        "requests",
        "httpx",
        "ftplib",
        "smtplib",
        "pathlib",
        "tempfile",
        "pickle",
        "marshal",
        "multiprocessing",
        "threading",
        "asyncio",
        "sqlite3",
        "builtins",
    }
)
_CHAMADAS_PROIBIDAS = frozenset(
    {"eval", "exec", "compile", "__import__", "globals", "vars", "getattr", "setattr", "input"}
)


def _proibido(modulo: str) -> bool:
    partes = modulo.split(".")
    return any(".".join(partes[: i + 1]) in _MODULOS_PROIBIDOS for i in range(len(partes)))


def usos_proibidos(codigo: str) -> list[str]:
    """O que o código importa ou chama e um script nunca precisa (rede, disco, processos,
    execução dinâmica). Sem executar nada."""
    achados: set[str] = set()
    for no in ast.walk(ast.parse(codigo)):
        if isinstance(no, ast.Import):
            for a in no.names:
                if _proibido(a.name):
                    achados.add(f"import {a.name}")
        elif isinstance(no, ast.ImportFrom):
            if _proibido(no.module or "") or any(
                _proibido(f"{no.module}.{a.name}") for a in no.names
            ):
                achados.add(f"from {no.module} import")
        elif isinstance(no, ast.Call) and isinstance(no.func, ast.Name):
            nome = no.func.id
            if nome in _CHAMADAS_PROIBIDAS:
                achados.add(f"{nome}()")
            elif nome == "open":
                achados.add("open()")
        elif (
            isinstance(no, ast.Attribute)
            and no.attr.startswith("__")
            and no.attr
            not in (
                "__name__",
                "__init__",
            )
        ):
            achados.add(f"atributo {no.attr}")
    return sorted(achados)


async def _exemplos(
    bib: Biblioteca, executor: Executor | Isolado, script: Script, exemplos: list[dict[str, Any]]
) -> dict[str, Any]:
    """Cada exemplo (entrada e, se houver, a saída esperada) roda no processo isolado."""
    candidato = _candidato(script)
    ok = 0
    falhas: list[dict[str, Any]] = []
    proibido = False
    for i, ex in enumerate(exemplos):
        saida = await executor.executar(str(ex.get("entrada") or ""), [candidato])
        erro = str(saida.get("erro") or "")
        proibido = proibido or "ScriptProibido" in erro
        if saida.get("status") != "ok":
            falhas.append({"exemplo": i, "erro": f"{saida.get('status')}: {erro}"[:500]})
            continue
        r = validar(
            bib.schemas,
            script.tipo,
            saida,
            ex.get("entidade"),
            entrada=str(ex.get("entrada") or ""),
        )
        if r.motivo is not None:
            falhas.append({"exemplo": i, "erro": f"{r.motivo}: {r.erro}"[:500]})
        elif ex.get("esperado") is not None and r.dados != ex["esperado"]:
            falhas.append({"exemplo": i, "erro": "saída diferente da esperada", "saida": r.dados})
        else:
            ok += 1
    return {"total": len(exemplos), "ok": ok, "falhas": falhas[:10], "proibido": proibido}


async def avaliar(
    db: Database,
    bib: Biblioteca,
    executor: Isolado,
    script: Script,
    *,
    referencia: Isolado,
    grupo_id: int | None = None,
    devolvidos: dict[int, Any] | None = None,
    amostra: int = 100,
    exemplos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Tudo o que é preciso para decidir, sem gravar nada."""
    inicio = time.time()
    com_ele = dataclasses.replace(bib, scripts={**bib.scripts, script.nome: script})
    casos = await rodar_fixtures(com_ele, executor)
    quebradas = [c for c in casos if not c["ok"]]
    proprias_ok = sum(1 for c in casos if c["caso"].startswith(f"{script.nome}/") and c["ok"])
    teste_exemplos = await _exemplos(bib, executor, script, exemplos or [])
    proibido = teste_exemplos["proibido"] or any(
        "ScriptProibido" in str(c.get("erro") or "") for c in quebradas
    )

    # Pendências do tipo (ou do grupo): quantas ele resolve.
    condicoes: list[ColumnElement[bool]] = [brutos.c.estado.in_(estados.PENDENTES)]
    if script.tipo != LIXO:  # o de lixo vale para qualquer captura
        condicoes.append(brutos.c.tipo == script.tipo)
    if grupo_id is not None:
        condicoes.append(brutos.c.grupo_id == grupo_id)
    if script.formatos:
        condicoes.append(brutos.c.formato.in_(script.formatos))
    async with db.leitura() as conn:
        linhas = (
            await conn.execute(
                select(brutos.c.id, brutos.c.entidade, brutos.c.hash_bruto)
                .where(*condicoes)
                .order_by(brutos.c.id.desc())
                .limit(amostra)
            )
        ).all()
    candidato = _candidato(script)
    pendencias: dict[str, int] = {}
    exemplos_falha: list[dict[str, Any]] = []
    for b in linhas:
        async with db.leitura() as conn:
            texto = await carregar_corpo(conn, b.hash_bruto)
        if texto is None:
            continue
        r = validar(
            bib.schemas,
            script.tipo,
            await executor.executar(texto, [candidato]),
            b.entidade,
            entrada=texto,
        )
        chave = "resolve" if r.motivo is None else r.motivo
        pendencias[chave] = pendencias.get(chave, 0) + 1
        proibido = proibido or "ScriptProibido" in str(r.erro or "")
        if r.motivo and r.motivo != "sem_script" and len(exemplos_falha) < 5:
            exemplos_falha.append({"bruto_id": b.id, "erro": f"{r.motivo}: {r.erro}"[:500]})

    # Confere com o que foi devolvido processado por fora.
    conferencia = None
    if devolvidos:
        iguais = 0
        diferentes: list[dict[str, Any]] = []
        async with db.leitura() as conn:
            alvos = (
                await conn.execute(
                    select(brutos.c.id, brutos.c.entidade, brutos.c.hash_bruto).where(
                        brutos.c.id.in_(list(devolvidos))
                    )
                )
            ).all()
        for b in alvos:
            async with db.leitura() as conn:
                texto = await carregar_corpo(conn, b.hash_bruto)
            if texto is None:
                continue
            r = validar(
                bib.schemas,
                script.tipo,
                await executor.executar(texto, [candidato]),
                b.entidade,
                entrada=texto,
            )
            esperado = validar(
                bib.schemas,
                script.tipo,
                {
                    "status": "ok",
                    "script": "externo",
                    "versao": 0,
                    "sha": None,
                    "dados": devolvidos[b.id],
                },
                b.entidade,
            )
            if r.motivo is None and r.dados == esperado.dados:
                iguais += 1
            elif len(diferentes) < 10:
                diferentes.append(
                    {
                        "bruto_id": b.id,
                        "erro": f"{r.motivo}: {r.erro}"[:500] if r.motivo else None,
                        "campos": sorted(
                            k
                            for k in set(r.dados or {}) | set(esperado.dados or {})
                            if isinstance(r.dados, dict)
                            and isinstance(esperado.dados, dict)
                            and r.dados.get(k) != esperado.dados.get(k)
                        )[:20],
                    }
                )
        conferencia = {"iguais": iguais, "diferentes": diferentes}

    teste = await backtest(
        db, bib, executor, script, None, amostra, referencia=referencia, proposta=com_ele
    )
    piorou = teste["contagem"].get("piorou", 0)
    motivos = []
    perda = None
    if teste["trocas"]:
        motivos.append(f"{teste['trocas']} captura(s) mudaram de script")
    if teste["perdas"]:
        sai = "; ".join(f"{campo} em {n}" for campo, n in teste["perde"].items())
        perda = f"{teste['perdas']} captura(s) perderam campos ou itens: {sai}"
        motivos.append(perda)
    if conferencia and conferencia["diferentes"]:
        motivos.append("divergência com dados devolvidos")
    if (
        script.nome in bib.scripts
        and not proprias_ok
        and not any(ex.get("esperado") is not None for ex in exemplos or [])
    ):
        motivos.append("correção sem fixture própria: envie exemplo com saída esperada")
    if quebradas:
        quais = ", ".join(c["caso"] for c in quebradas[:3])
        motivos.append(f"{len(quebradas)} fixture(s) quebrada(s): {quais}")
    if piorou:
        motivos.append(f"piorou {piorou} captura(s) no backtest")
    if teste_exemplos["falhas"]:
        motivos.append(f"{len(teste_exemplos['falhas'])} exemplo(s) com falha")
    # D-73: aprovar exige ver o script extrair de verdade, no processo isolado, ao menos uma
    # vez: exemplo enviado, fixture dele, pendência resolvida ou devolução conferida.
    executou = (
        teste_exemplos["ok"]
        + proprias_ok
        + pendencias.get("resolve", 0)
        + (conferencia["iguais"] if conferencia else 0)
    )
    if not executou:
        motivos.append(
            "o script não extraiu nada na avaliação: mande ao menos um exemplo "
            "(entrada e saída esperada) que ele reconheça"
        )
    # Segurança: não se aprova nem com forcar (D-73).
    seguranca = [f"uso proibido: {u}" for u in usos_proibidos(script.codigo)]
    if proibido:
        seguranca.append("o audit hook barrou o script durante a avaliação")
    return {
        "script": f"{script.nome}@{script.versao}",
        "tipo": script.tipo,
        "isolamento": "seccomp-v1",
        "aprovavel": not motivos and not seguranca,
        "bloqueios": motivos + seguranca,
        # D-150: só a perda impede. O curador pode aceitá-la, vendo o que sai.
        "so_perda": perda is not None and motivos == [perda] and not seguranca,
        "seguranca": seguranca,
        "exemplos": {k: v for k, v in teste_exemplos.items() if k != "proibido"},
        "extracoes_ok": executou,
        "fixtures": {"total": len(casos), "quebradas": quebradas[:10]},
        "pendencias": pendencias,
        "exemplos_de_falha": exemplos_falha,
        "conferencia_com_devolvidos": conferencia,
        "backtest": teste,
        "segundos": round(time.time() - inicio, 2),
    }


async def registrar(
    conn: AsyncConnection,
    script: Script,
    autor: str,
    avaliacao: dict[str, Any],
    grupo_id: int | None,
) -> int:
    resultado = await conn.execute(
        insert(propostas).values(
            nome=script.nome,
            tipo=script.tipo,
            versao=script.versao,
            sha=script.sha,
            codigo=script.codigo,
            grupo_id=grupo_id,
            autor=autor,
            estado=AVALIADA,
            avaliacao=avaliacao,
            criado_em=time.time(),
        )
    )
    chave = resultado.inserted_primary_key
    assert chave is not None
    return int(chave[0])


async def obter(
    conn: AsyncConnection, proposta_id: int, *, incluir_entradas: bool = False
) -> dict[str, Any]:
    linha = (await conn.execute(select(propostas).where(propostas.c.id == proposta_id))).first()
    if linha is None:
        raise NaoEncontrado("proposta não encontrada")
    item = dict(linha._mapping)
    if item["estado"] == AVALIADA and "_entradas" not in item["avaliacao"]:
        item["avaliacao"]["aprovavel"] = False
        if not item["avaliacao"].get("bloqueios"):
            item["avaliacao"]["bloqueios"] = ["reenvie a proposta para reavaliação"]
    if not incluir_entradas:
        item["avaliacao"].pop("_entradas", None)
    return item


async def listar(conn: AsyncConnection, estado: str | None) -> list[dict[str, Any]]:
    consulta = (
        select(
            propostas.c.id,
            propostas.c.nome,
            propostas.c.tipo,
            propostas.c.versao,
            propostas.c.grupo_id,
            propostas.c.autor,
            propostas.c.estado,
            propostas.c.criado_em,
            propostas.c.decidido_em,
            propostas.c.avaliacao["aprovavel"].label("aprovavel"),
            propostas.c.avaliacao["so_perda"].as_boolean().label("so_perda"),
            propostas.c.avaliacao["_entradas"]["amostra"].as_integer().label("amostra"),
            propostas.c.avaliacao["isolamento"].as_string().label("isolamento"),
        )
        .order_by(propostas.c.id.desc())
        .limit(200)
    )
    if estado:
        consulta = consulta.where(propostas.c.estado == estado)
    itens = [dict(linha._mapping) for linha in (await conn.execute(consulta)).all()]
    for item in itens:
        isolamento = item.pop("isolamento")
        amostra = item.pop("amostra")
        if item["estado"] == AVALIADA and (isolamento != "seccomp-v1" or amostra is None):
            item["aprovavel"] = item["so_perda"] = False
        item["so_perda"] = bool(item["so_perda"])
    return itens


def gravar_no_pacote_local(settings: Settings, nome: str, codigo: str) -> str:
    pasta = settings.pacote_local / "scripts"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"{nome}.py"
    temporario = destino.with_suffix(".tmp")
    temporario.write_text(codigo, encoding="utf-8")
    temporario.replace(destino)
    return str(destino)


async def decidir(
    conn: AsyncConnection,
    proposta_id: int,
    estado: str,
    quem: str,
    motivo: str | None,
    *,
    reavaliacao: dict[str, Any] | None = None,
) -> None:
    avaliacao = (await obter(conn, proposta_id))["avaliacao"]
    if reavaliacao is not None:
        avaliacao["reavaliacao"] = reavaliacao
    feito = await conn.execute(
        update(propostas)
        .where(propostas.c.id == proposta_id, propostas.c.estado == AVALIADA)
        .values(
            avaliacao=avaliacao,
            estado=estado,
            decidido_em=time.time(),
            decidido_por=quem,
            motivo=motivo,
        )
    )
    if not feito.rowcount:
        raise Conflito("a proposta já foi decidida")


async def exportar(
    db: Database,
    *,
    tipo: str | None = None,
    grupo_id: int | None = None,
    motivo: str | None = None,
    depois_de: int = 0,
    limite: int = 500,
) -> list[dict[str, Any]]:
    """Pendências com o conteúdo, do id mais antigo para o mais novo (``depois_de`` pagina)."""
    condicoes = [
        brutos.c.estado.in_(estados.PENDENTES),
        brutos.c.corpo_descartado_em.is_(None),
        brutos.c.id > depois_de,
    ]
    if tipo:
        condicoes.append(brutos.c.tipo == tipo)
    if grupo_id is not None:
        condicoes.append(brutos.c.grupo_id == grupo_id)
    if motivo:
        condicoes.append(brutos.c.erro.like(f"{motivo}%"))
    saida = []
    async with db.leitura() as conn:
        linhas = (
            await conn.execute(
                select(
                    brutos.c.id,
                    brutos.c.chave,
                    brutos.c.entidade,
                    brutos.c.tipo,
                    brutos.c.formato,
                    brutos.c.motor,
                    brutos.c.origem,
                    brutos.c.grupo_id,
                    brutos.c.erro,
                    brutos.c.hash_bruto,
                )
                .where(*condicoes)
                .order_by(brutos.c.id)
                .limit(limite)
            )
        ).all()
        for b in linhas:
            item = dict(b._mapping)
            item["bruto_id"] = item.pop("id")
            item["conteudo"] = await carregar_corpo(conn, item.pop("hash_bruto"))
            saida.append(item)
    return saida


def _decidivel() -> ColumnElement[bool]:
    """Proposta que o curador pode aprovar: sem bloqueio, ou só com a perda a aceitar (D-150)."""
    a = propostas.c.avaliacao
    return and_(
        or_(a["aprovavel"].as_boolean().is_(True), a["so_perda"].as_boolean().is_(True)),
        a["_entradas"]["amostra"].as_integer().is_not(None),
    )


async def a_decidir(conn: AsyncConnection, limite: int) -> tuple[int, list[int]]:
    """Quantas propostas esperam o curador, e as primeiras."""
    # A que tem prazo aparece à parte, com a contagem (D-326).
    com_prazo = func.json_extract(propostas.c.avaliacao, "$.esteira.entra_em").is_not(None)
    espera = (propostas.c.estado == AVALIADA) & _decidivel() & ~com_prazo
    total = await conn.scalar(select(func.count()).select_from(propostas).where(espera))
    ids = select(propostas.c.id).where(espera).order_by(propostas.c.id).limit(limite)
    return total or 0, list((await conn.execute(ids)).scalars())
