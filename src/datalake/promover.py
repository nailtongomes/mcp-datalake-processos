"""Da produção para o repositório (D-139): o parser aprovado lá vira arquivo e caso de teste aqui.

Trabalha sobre o pacote de amostras (D-120), na máquina de quem desenvolve. O servidor não tem
chave do GitHub nem abre PR: quem promove confere os nomes, roda as verificações e abre.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .anonimizar import (
    Anonimizador,
    compacto,
    conferir,
    dados_que_parecem_reais,
    nomes_em,
    palavras,
)
from .biblioteca import Biblioteca, carregar, fixtures
from .config import Settings
from .db import Database
from .desenvolvimento import ErroAmostras, _so_na_producao, biblioteca_da_producao
from .executor import Executor
from .pipeline import carregar_corpo, validar
from .propostas import rodar_fixtures
from .reanalise import comparar_campos
from .schema import brutos, entidades

CANDIDATAS = 60  # capturas lidas para escolher os casos
_EXTENSAO = {"json": ".json", "html": ".html", "texto": ".txt"}


def _caminhos(dados: Any, prefixo: str = "") -> set[str]:
    """Os campos preenchidos, sem o índice da lista: mede o quanto um caso exercita o parser."""
    if isinstance(dados, dict):
        return {c for k, v in dados.items() for c in _caminhos(v, f"{prefixo}.{k}")}
    if isinstance(dados, list):
        return {c for v in dados for c in _caminhos(v, f"{prefixo}[]")}
    return set() if dados in (None, "") else {prefixo}


async def _rodar(bib: Biblioteca, executor: Executor, tipo: str, formato: str, texto: str) -> Any:
    saida = await executor.executar(texto, bib.candidatos(tipo, formato, None))
    return validar(bib.schemas, tipo, saida, entrada=texto)


async def _escolher(
    db: Database, producao: Biblioteca, executor: Executor, nome: str, quantos: int
) -> list[dict[str, Any]]:
    """As capturas que, juntas, cobrem mais campos; entre iguais, a menor."""
    b = brutos.c
    async with db.leitura() as conn:
        linhas = (
            await conn.execute(
                select(b.id, b.tipo, b.formato, b.hash_bruto)
                .where(b.script == nome)
                .order_by(b.id.desc())
                .limit(CANDIDATAS)
            )
        ).all()
    lidas = []
    for linha in linhas:
        async with db.leitura() as conn:
            texto = await carregar_corpo(conn, linha.hash_bruto)
        if texto is None:
            continue
        r = await _rodar(producao, executor, linha.tipo, linha.formato, texto)
        if r.motivo is None and r.script == nome:
            item = {"tipo": linha.tipo, "formato": linha.formato, "texto": texto}
            lidas.append({**item, "dados": r.dados, "campos": _caminhos(r.dados)})
    escolhidas: list[dict[str, Any]] = []
    cobertos: set[str] = set()
    while lidas and len(escolhidas) < quantos:
        melhor = max(lidas, key=lambda x: (len(x["campos"] - cobertos), -len(x["texto"])))
        if escolhidas and not melhor["campos"] - cobertos:
            break
        cobertos |= melhor["campos"]
        escolhidas.append(melhor)
        lidas.remove(melhor)
    return escolhidas


async def _nomes_da_base(db: Database) -> list[str]:
    async with db.leitura() as conn:
        fichas = (await conn.scalars(select(entidades.c.consolidado))).all()
    return [n for f in fichas for n in nomes_em(f)]


async def promover(pacote: Path, destino: Path, nome: str, casos: int = 2) -> dict[str, Any]:
    """Escreve o parser e os casos em ``destino`` (o pacote do repositório) e roda os testes de
    todos os casos. Não mexe em caso que já existe."""
    producao, aqui = biblioteca_da_producao(pacote), carregar([destino])
    script = producao.scripts.get(nome)
    if script is None:
        so_la = ", ".join(s["script"] for s in _so_na_producao(producao, aqui)) or "nenhum"
        raise ErroAmostras(f"a produção não usa {nome}. Só existem lá: {so_la}")
    atual = aqui.scripts.get(nome)
    if atual is not None and atual.versao >= script.versao:
        if atual.sha == script.sha:
            raise ErroAmostras(f"{nome} v{atual.versao} já está no repositório, igual")
        raise ErroAmostras(
            f"o repositório já tem {nome} v{atual.versao}, e a produção usa a v{script.versao}. "
            f"Junte à mão o que faltar, com VERSAO {atual.versao + 1}: {script.caminho}"
        )
    comuns = palavras(script.codigo)
    for fx in fixtures(aqui):
        comuns |= palavras(fx.caminho.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="promover-") as tmp:
        shutil.copy2(pacote / "datalake.db", Path(tmp) / "datalake.db")
        s = Settings(
            database_url=f"sqlite+aiosqlite:///{tmp}/datalake.db",
            data_dir=Path(tmp),
            pacotes=[destino],
        )
        db, executor = Database(s), Executor(2, s.script_timeout_seconds)
        try:
            escolhidas = await _escolher(db, producao, executor, nome, casos)
            if not escolhidas:
                raise ErroAmostras(
                    f"as amostras não têm captura que {nome} leia: gere o link com os processos "
                    "que ele atende"
                )
            anonimo = Anonimizador(
                [*await _nomes_da_base(db), *(n for e in escolhidas for n in nomes_em(e["dados"]))]
            )
            gravados = []
            pasta = destino / "fixtures" / nome
            ja = len(list(pasta.glob("caso_producao_*.esperado.json")))
            for n, e in enumerate(escolhidas, ja + 1):
                if e["formato"] == "json":
                    texto = compacto(anonimo.dados(json.loads(e["texto"])))
                else:
                    texto = anonimo.texto(e["texto"])
                r = await _rodar(producao, executor, e["tipo"], e["formato"], texto)
                caso = f"caso_producao_{n}"
                if r.motivo is not None or r.script != nome:
                    raise ErroAmostras(
                        f"{caso}: anonimizada, a captura deixou de ser lida "
                        f"({r.motivo or r.script}: {r.erro or ''}). Nada foi gravado"
                    )
                esperado = compacto(r.dados)
                if reais := dados_que_parecem_reais(texto + esperado):
                    raise ErroAmostras(f"{caso}: sobrou dado real ({', '.join(reais[:3])})")
                mudou = comparar_campos(e["dados"], r.dados)["totais"]
                gravados.append(
                    {
                        "caso": caso,
                        "arquivo": pasta / f"{caso}{_EXTENSAO[e['formato']]}",
                        "texto": texto,
                        "esperado": esperado,
                        "campos": len(e["campos"]),
                        "perdeu": mudou["removido"],
                        "conferir": conferir(texto, comuns),
                    }
                )
            arquivo = destino / "scripts" / f"{nome}.py"
            arquivo.write_text(script.codigo, encoding="utf-8")
            pasta.mkdir(parents=True, exist_ok=True)
            for g in gravados:
                g["arquivo"].write_text(g.pop("texto"), encoding="utf-8")
                g["arquivo"].with_name(f"{g['caso']}.esperado.json").write_text(
                    g.pop("esperado"), encoding="utf-8"
                )
            testes = await rodar_fixtures(carregar([destino]), executor)
        finally:
            executor.fechar()
            await db.close()
    return {
        "script": nome,
        "de": atual.versao if atual else None,
        "para": script.versao,
        "arquivo": str(arquivo),
        "casos": gravados,
        "testes": len(testes),
        "falhas": [t for t in testes if not t["ok"]],
    }


def texto(r: dict[str, Any]) -> str:
    antes = f"v{r['de']} -> v{r['para']}" if r["de"] else f"v{r['para']}, novo aqui"
    linhas = [f"{r['script']} ({antes}): {r['arquivo']}"]
    for c in r["casos"]:
        linhas.append(f"- {c['caso']}: {c['campos']} campos exercitados, em {c['arquivo']}")
        if c["perdeu"]:
            linhas.append(f"    atenção: anonimizar tirou {c['perdeu']} valor(es) da leitura")
        if c["conferir"]:
            linhas.append("    confira se é nome de gente, e troque nos dois arquivos:")
            linhas += [f"      {n}" for n in c["conferir"][:40]]
    if r["falhas"]:
        linhas.append(f"{len(r['falhas'])} de {r['testes']} casos falham com este parser:")
        linhas += [f"- {f['caso']}: {f['erro']}" for f in r["falhas"][:10]]
    else:
        linhas.append(f"Os {r['testes']} casos da biblioteca passam.")
    linhas.append(
        "O repositório é público: leia os casos inteiros antes do commit. Depois: ./verificar.sh, "
        "datalake amostras comparar e o PR."
    )
    return "\n".join(linhas)
