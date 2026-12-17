"""Linha de comando: ``serve``, ``migrate``, ``manutencao``, ``biblioteca`` e ``classificar``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .biblioteca import BibliotecaInvalida, carregar, fixtures
from .config import get_settings
from .executor import Executor
from .formatos import detectar

_EXTENSOES = {".html", ".htm", ".json", ".txt"}


def _serve(_: argparse.Namespace) -> int:
    import uvicorn

    from .api.app import create_app

    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")
    return 0


def _migrate(_: argparse.Namespace) -> int:
    from .db import migrate

    migrate(get_settings())
    print("migrations aplicadas")
    return 0


def _manutencao(_: argparse.Namespace) -> int:
    from .manutencao import descartar_corpos
    from .servicos import Servicos

    async def rodar() -> dict[str, Any]:
        servicos = Servicos(get_settings())
        try:
            await servicos.iniciar()
            return await descartar_corpos(servicos.db)
        finally:
            await servicos.fechar()

    print(json.dumps(asyncio.run(rodar()), ensure_ascii=False))
    return 0


async def verificar_fixtures(
    pastas: list[Path], limite_seconds: float = 10.0
) -> list[dict[str, Any]]:
    """Roda cada caso aprovado contra a biblioteca inteira (D-07).

    Um caso falha se outro script o "roubar", se a saída mudar ou se não passar no schema.
    É o que garante que corrigir um formato não quebra outro.
    """
    from .pipeline import validar

    bib = carregar(pastas)
    executor = Executor(processos=2, timeout=limite_seconds)
    resultados = []
    try:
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
                bib.candidatos(
                    script.tipo, fx.formato, script.motores[0] if script.motores else None
                ),
            )
            r = validar(bib.schemas, script.tipo, saida)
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
    finally:
        executor.fechar()
    return resultados


def _biblioteca(args: argparse.Namespace) -> int:
    pastas = [Path(p) for p in args.pacotes] or get_settings().pacotes
    try:
        bib = carregar(pastas)
        resultados = asyncio.run(verificar_fixtures(pastas))
    except BibliotecaInvalida as exc:
        print(f"biblioteca inválida: {exc}", file=sys.stderr)
        return 1
    print(f"tipos: {', '.join(sorted(bib.schemas))}")
    print(f"scripts: {', '.join(f'{s.nome}@{s.versao}' for s in bib.scripts.values())}")
    falhas = [r for r in resultados if not r["ok"]]
    for r in resultados:
        print(
            f"  {'ok   ' if r['ok'] else 'FALHA'} {r['caso']}"
            + (f": {r['erro']}" if r["erro"] else "")
        )
    print(f"{len(resultados) - len(falhas)}/{len(resultados)} casos ok")
    return 1 if falhas else 0


def _classificar(args: argparse.Namespace) -> int:
    """Mede a taxa de acerto da biblioteca sobre uma pasta de amostras, sem banco (offline)."""
    from .pipeline import validar

    pastas = [Path(p) for p in args.pacotes] or get_settings().pacotes
    bib = carregar(pastas)
    arquivos = sorted(
        p
        for alvo in args.alvos
        for p in ([Path(alvo)] if Path(alvo).is_file() else Path(alvo).rglob("*"))
        if p.is_file() and p.suffix in _EXTENSOES
    )

    async def rodar() -> list[tuple[Path, Any]]:
        executor = Executor(processos=2, timeout=get_settings().script_timeout_seconds)
        try:
            saida = []
            for arq in arquivos:
                texto = arq.read_text(encoding="utf-8", errors="replace")
                fmt = detectar(texto)
                r = await executor.executar(texto, bib.candidatos(args.tipo, fmt, args.motor))
                saida.append((arq, validar(bib.schemas, args.tipo, r)))
            return saida
        finally:
            executor.fechar()

    contagem: Counter[str] = Counter()
    for arq, r in asyncio.run(rodar()):
        rotulo = "ok" if r.motivo is None else r.motivo
        contagem[rotulo] += 1
        if args.verbose or r.motivo is not None:
            print(
                f"{rotulo:16} {arq}"
                + (f"  [{r.script}]" if r.script else "")
                + (f"  {r.erro}" if r.erro else "")
            )
    total = sum(contagem.values())
    pct = 100 * contagem["ok"] / total if total else 0.0
    print(
        f"\n{total} arquivos; {contagem['ok']} ok ({pct:.1f}%); "
        + ", ".join(f"{k}: {v}" for k, v in contagem.items() if k != "ok")
    )
    return 0


def _catalogo(args: argparse.Namespace) -> int:
    """Regrava ``pedidos.tribunais`` e ``pedidos.sistemas`` do pacote a partir do mapa."""
    from .catalogo import atualizar_pacote

    try:
        n = atualizar_pacote(Path(args.pacote), args.sistemas, args.sinonimos)
        carregar([Path(args.pacote)])  # o pacote continua válido?
    except (OSError, ValueError) as exc:
        print(f"catálogo não atualizado: {exc}", file=sys.stderr)
        return 1
    print(f"{n['tribunais']} tribunais e {n['sistemas']} sistemas em {args.pacote}/pacote.json")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="datalake")
    sub = parser.add_subparsers(dest="comando", required=True)
    sub.add_parser("serve", help="sobe a API e o worker").set_defaults(func=_serve)
    sub.add_parser("migrate", help="aplica as migrations").set_defaults(func=_migrate)
    sub.add_parser("manutencao", help="aplica a retenção dos brutos").set_defaults(func=_manutencao)
    b = sub.add_parser("biblioteca", help="valida schemas e scripts e roda as fixtures")
    b.add_argument("pacotes", nargs="*", help="pastas de pacotes (padrão: DATALAKE_PACOTES)")
    b.set_defaults(func=_biblioteca)
    c = sub.add_parser("classificar", help="taxa de acerto sobre arquivos de amostra (offline)")
    c.add_argument("alvos", nargs="+", help="arquivos ou pastas (.html, .json, .txt)")
    c.add_argument("--tipo", required=True)
    c.add_argument("--motor")
    c.add_argument("--pacotes", nargs="*", default=[])
    c.add_argument("-v", "--verbose", action="store_true")
    c.set_defaults(func=_classificar)
    k = sub.add_parser("catalogo", help="atualiza o catálogo de sistemas por tribunal (D-35)")
    k.add_argument("--sistemas", required=True, help="arquivo ou URL: sistema -> link de login")
    k.add_argument("--sinonimos", required=True, help="arquivo ou URL: J.TR -> sistemas")
    k.add_argument("--pacote", default="pacotes/juridico")
    k.set_defaults(func=_catalogo)
    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result
