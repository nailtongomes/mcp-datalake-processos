"""Linha de comando: ``serve``, ``migrate``, ``manutencao``, ``biblioteca``, ``classificar``,
``catalogo``, ``reanalisar``, ``backtest``, ``backup``, ``backup-remoto``, ``restaurar``,
``openapi``, ``verificar-config``, ``smoke``, ``amostras`` e
``compactar``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .biblioteca import BibliotecaInvalida, carregar
from .config import get_settings
from .executor import Executor
from .formatos import detectar

NAO_CABE = 3  # o ``deploy/atualizar.sh`` para antes de trocar a imagem
_EXTENSOES = {".html", ".htm", ".json", ".txt"}


def _serve(_: argparse.Namespace) -> int:
    import uvicorn

    from .api.app import create_app
    from .backup import BackupInvalido, conferir_base
    from .troca import atualizar
    from .verificacao import a_avisar

    settings = get_settings()
    try:
        conferir_base(settings)
        atualizar(settings)  # aqui, e não ao subir a API: a recusa sai em uma linha, sem rastro
    except BackupInvalido as exc:
        print(f"Nada subiu: {exc}", file=sys.stderr)
        return 2
    for aviso in a_avisar(settings):  # D-77: o risco aparece no log da subida
        logging.getLogger("datalake.config").warning("%s: %s", aviso.codigo, aviso.mensagem)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="info",
        forwarded_allow_ips=settings.proxies_confiaveis,
    )
    return 0


def _migrate(args: argparse.Namespace) -> int:
    """Com ``--conferir`` e ``--andamento``, responde ao ``deploy/atualizar.sh`` e nada muda."""
    from . import troca
    from .backup import BackupInvalido

    settings = get_settings()
    banco = troca.arquivo(settings)
    if args.andamento:
        etapa = troca.Andamento(banco).agora() if banco else None
        print(etapa or "nenhuma mudança andando")
        return 0 if etapa else 1
    try:
        if not args.conferir:
            guardado = troca.atualizar(settings, insistir=True)
            print(f"banco atualizado; o de antes está em {guardado}" if guardado else "em dia")
            return 0
        mudanca = troca.pendente(settings)
    except BackupInvalido as exc:
        print(exc, file=sys.stderr)
        return NAO_CABE
    if mudanca is None or banco is None:
        print("esta versão não muda o banco", file=sys.stderr)
        print("em-dia")  # stdout: só a palavra, para o script
        return 0
    precisa, ha = (n / troca.MB for n in troca.espaco(banco))
    print(
        f"esta versão muda o banco ({mudanca[0]} -> {mudanca[1]}), numa cópia: precisa de "
        f"{precisa:.0f} MB livres, e há {ha:.0f} MB",
        file=sys.stderr,
    )
    print("muda")
    return 0 if ha >= precisa else NAO_CABE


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


def _auxiliar(args: argparse.Namespace) -> int:
    from . import guardados
    from .auxiliar import AuxiliarFora
    from .chaves import normalizar_entidade
    from .db import Database

    async def rodar() -> int:
        db = Database(get_settings())
        try:
            await guardados.conferir_arquivo(db)
            if args.processo:
                nome = normalizar_entidade(args.processo)
                tudo = json.loads(db.auxiliar.texto(nome))
                tudo["eventos_antigos"] = db.auxiliar.eventos(nome)
                print(json.dumps(tudo, ensure_ascii=False, indent=2))
                return 0
            if args.voltar_tudo:
                print(f"voltaram para o banco: {await guardados.trazer_guardados(db)} processo(s)")
                return 0
            s = await guardados.situacao(db)
        finally:
            await db.close()
        print(f"{s['processos']} processo(s) na base auxiliar, {s['bytes'] / 1e6:.0f} MB")
        if s["motivo"]:
            print(f"com defeito: {s['motivo']}", file=sys.stderr)
            print(COMO_REPOR, file=sys.stderr)
        return 1 if s["motivo"] else 0

    try:
        return asyncio.run(rodar())
    except AuxiliarFora as exc:
        print(exc, file=sys.stderr)
        return 1


COMO_REPOR = (
    "a cópia local volta sozinha quando o arquivo some e o serviço sobe de novo. Com defeito no "
    "arquivo: pare o serviço, tire o arquivo do lugar (não apague) e suba. Sem cópia local, "
    "`datalake backup-remoto restaurar` traz a de fora"
)


def _compactar(args: argparse.Namespace) -> int:
    from .db import Database
    from .manutencao import SemEspaco, compactar, devolver_espaco

    settings = get_settings()

    async def rodar() -> dict[str, int]:
        db = Database(settings)
        try:
            return await compactar(db)
        finally:
            await db.close()

    feito = asyncio.run(rodar())
    print(
        f"compactei {feito['dados_compactados']} dado(s) de captura e "
        f"{feito['fichas_compactadas']} ficha(s) parada(s)"
    )
    try:
        r = devolver_espaco(settings, args.parado)
    except SemEspaco as exc:
        print(f"não devolvi o espaço ao disco: {exc}", file=sys.stderr)
        return 1
    print(f"banco: {r['antes'] / 1e6:.0f} MB -> {r['depois'] / 1e6:.0f} MB, {r['segundos']} s")
    return 0


async def verificar_fixtures(
    pastas: list[Path], limite_seconds: float = 10.0
) -> list[dict[str, Any]]:
    """Roda cada caso aprovado contra a biblioteca inteira (D-07).

    Um caso falha se outro script o "roubar", se a saída mudar ou se não passar no schema.
    É o que garante que corrigir um formato não quebra outro.
    """
    from .propostas import rodar_fixtures

    bib = carregar(pastas)
    executor = Executor(processos=2, timeout=limite_seconds)
    try:
        return await rodar_fixtures(bib, executor)
    finally:
        executor.fechar()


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


def _reanalisar(args: argparse.Namespace) -> int:
    """Simula (ou aplica) a reanálise de entidades com os scripts atuais (D-39)."""
    from .reanalise import defasadas, reanalisar_lote
    from .servicos import Servicos

    async def rodar() -> dict[str, Any]:
        servicos = Servicos(get_settings())
        try:
            await servicos.iniciar()

            async def lote(alvos: list[str]) -> dict[str, Any]:
                return await reanalisar_lote(
                    servicos.db,
                    servicos.biblioteca,
                    servicos.executor,
                    alvos,
                    aplicar=args.aplicar,
                    quem="cli",
                )

            alvos = list(args.entidades)
            if not (args.defasadas or args.script or args.fonte):
                return await lote(alvos[: args.limite])
            total: dict[str, Any] = {}
            depois_de = args.depois_de
            while True:
                d = await defasadas(
                    servicos.db,
                    servicos.biblioteca,
                    args.script,
                    args.limite,
                    fonte=args.fonte,
                    depois_de=depois_de,
                )
                r = await lote([*alvos, *(e for e in d["entidades"] if e not in alvos)])
                alvos = []
                if total:
                    r["entidades"] += total["entidades"]
                    r["itens"] = total["itens"] + r["itens"]
                    for k, v in total["resumo"].items():
                        r["resumo"][k] = r["resumo"].get(k, 0) + v
                total = r | {"proximo": d["proximo"]}
                depois_de = d["proximo"]
                if not (args.tudo and depois_de):
                    return total
        finally:
            await servicos.fechar()

    r = asyncio.run(rodar())
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        for item in r["itens"]:
            resumo = item.get("resumo") or {}
            partes = ", ".join(f"{k}: {v}" for k, v in resumo.items() if v)
            print(f"{item['entidade']:28} {partes or item.get('erro', '')}")
        acao = "aplicada" if r["aplicado"] else "simulada (use --aplicar para gravar)"
        print(f"\n{r['entidades']} entidade(s), reanálise {acao}: {r['resumo']}")
        if r.get("proximo"):
            print(f"Há mais: continue com --depois-de {r['proximo']}, ou use --tudo.")
    return 0


def _backtest(args: argparse.Namespace) -> int:
    """Roda um script candidato contra capturas reais guardadas, sem gravar (D-39).

    A base é a versão em produção (o retrato mais novo na tabela ``scripts`` com VERSAO menor
    que a do candidato). Sai com 1 se alguma captura piorou: serve de trava antes do commit.
    """
    from sqlalchemy import select

    from .biblioteca import _ler_script
    from .db import Database
    from .reanalise import backtest
    from .schema import scripts

    settings = get_settings()
    try:
        bib = carregar(settings.pacotes)
        cand = _ler_script(Path(args.candidato), "candidato")
    except (OSError, BibliotecaInvalida) as exc:
        print(f"backtest não rodou: {exc}", file=sys.stderr)
        return 2

    async def rodar() -> dict[str, Any]:
        db = Database(settings)
        executor = Executor(processos=2, timeout=settings.script_timeout_seconds)
        try:
            async with db.leitura() as conn:
                linha = (
                    await conn.execute(
                        select(scripts.c.nome, scripts.c.versao, scripts.c.sha, scripts.c.codigo)
                        .where(scripts.c.nome == cand.nome, scripts.c.versao < cand.versao)
                        .order_by(scripts.c.versao.desc())
                        .limit(1)
                    )
                ).first()
            base = dict(linha._mapping) if linha else None
            return await backtest(db, bib, executor, cand, base, amostra=args.amostra)
        finally:
            executor.fechar()
            await db.close()

    r = asyncio.run(rodar())
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        base = f"v{r['base']}" if r["base"] else "nenhuma"
        print(f"{r['script']}: candidato v{r['candidato']} contra {base}, {r['capturas']} capturas")
        for situacao, n in sorted(r["contagem"].items()):
            print(f"  {situacao:18} {n}")
        for situacao, exemplos in r["exemplos"].items():
            for ex in exemplos:
                print(f"  [{situacao}] {json.dumps(ex, ensure_ascii=False)}")
    if r["piorou"]:
        print(f"\n{r['piorou']} captura(s) piorou(aram): revise antes de publicar", file=sys.stderr)
        return 1
    return 0


def _backup(args: argparse.Namespace) -> int:
    from .backup import fazer

    resultado = fazer(get_settings(), args.motivo)
    print(json.dumps(resultado, ensure_ascii=False), file=sys.stderr)
    print(resultado["arquivo"])  # stdout: só o caminho, para scripts (deploy/atualizar.sh)
    return 0


def _confirmado(args: argparse.Namespace, efeito: str, palavra: str = "RESTAURAR") -> bool:
    """Trocar o banco pede a palavra digitada; sem terminal, ``--sim`` (D-255)."""
    print(efeito, file=sys.stderr)
    if args.sim:
        return True
    if not sys.stdin.isatty():
        print("Nada mudou. Se é isso mesmo, repita com --sim", file=sys.stderr)
        return False
    print(f"Para continuar, digite {palavra}: ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() == palavra:
        return True
    print("Nada mudou.", file=sys.stderr)
    return False


def _data(quando: float | None) -> str:
    if quando is None:
        return "sem captura"
    return time.strftime("última em %d/%m/%Y %H:%M UTC", time.gmtime(quando))


def _efeito(arquivo: Path) -> str:
    from .backup import o_que_se_perde

    r = o_que_se_perde(get_settings(), arquivo)
    copia, agora = r["copia"], r["agora"]
    if r["depois"] is None:
        return "O banco de agora não abre: a cópia entra no lugar dele."
    return (
        f"Cópia: {copia['capturas']} captura(s), {_data(copia['ultima'])}.\n"
        f"Banco de agora: {agora['capturas']} captura(s), {_data(agora['ultima'])}.\n"
        f"Restaurar tira {r['depois']} captura(s) que chegaram depois da cópia, e tudo o que foi "
        "decidido desde então. O banco de agora fica guardado ao lado."
    )


def _restaurar(args: argparse.Namespace) -> int:
    from .backup import BackupInvalido, boa, parado, restaurar

    s = get_settings()
    try:
        if s.arquivo_banco:
            parado(s.arquivo_banco)  # antes de abrir cópia por cópia, que pode demorar
        arquivo = Path(args.arquivo) if args.arquivo else boa(s)
        print(f"Cópia escolhida: {arquivo}", file=sys.stderr)
        banco = s.arquivo_banco  # servidor novo: não há o que perder
        if banco and banco.exists() and not _confirmado(args, _efeito(arquivo)):
            return 2
        resultado = restaurar(s, arquivo)
    except BackupInvalido as exc:
        print(f"backup inválido: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(resultado, ensure_ascii=False))
    return 0


def _voltar(args: argparse.Namespace) -> int:
    """Com ``--conferir``, responde ao ``deploy/voltar.sh`` como o ``migrate`` e nada muda."""
    from . import troca
    from .backup import BackupInvalido

    s = get_settings()
    try:
        plano = troca.planejar_volta(s, args.versao)
        banco = troca.arquivo(s)
        assert banco is not None
        rotulo = f"versão {plano.versao}" if plano.versao else f"revisão {plano.para}"
        precisa, ha = (n / troca.MB for n in troca.espaco(banco, voltando=True))
        efeito = f"Voltar para a {rotulo}: o banco não muda, e nada se perde."
        if plano.muda:
            # A tabela ``guardados`` sai vazia: antes, os processos da auxiliar voltam ao banco.
            usados = [f"{t} ({n})" for t, n in plano.sai.items() if n and t != "guardados"]
            efeito = (
                f"Voltar para a {rotulo}: o banco vai da {plano.de} para a {plano.para}, numa "
                f"cópia. Precisa de {precisa:.0f} MB livres, e há {ha:.0f} MB. As capturas, as "
                "fichas e as decisões de agora vão junto.\n"
                "Ela não guarda, e sai (tabela ou coluna, e em quantas linhas): "
                f"{', '.join(usados) or 'nada que esteja em uso'}. O banco de agora fica guardado "
                "ao lado por uma semana."
            )
        if args.conferir:
            print(efeito, file=sys.stderr)
            print("muda" if plano.muda else "em-dia")
            return NAO_CABE if plano.muda and ha < precisa else 0
        if not _confirmado(args, efeito, "VOLTAR"):
            return 2
        guardado = troca.voltar(s, plano)
    except BackupInvalido as exc:
        print(exc, file=sys.stderr)
        return NAO_CABE
    print(
        f"pronto para a {rotulo}" + (f"; o banco de agora está em {guardado}" if guardado else "")
    )
    return 0


def _ensaiar(args: argparse.Namespace) -> int:
    from .backup import BackupInvalido
    from .copia import SemEnsaio, ensaiar

    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        pode = ensaiar(get_settings(), args.arquivo, args.porta, args.ficar, args.minutos)
    except (SemEnsaio, BackupInvalido) as exc:
        print(f"ensaio não feito: {exc}", file=sys.stderr)
        return 2
    return 0 if pode else 1


def _backup_remoto(args: argparse.Namespace) -> int:
    from . import remoto
    from .backup import BackupInvalido

    s = get_settings()
    try:
        if args.acao == "enviar":
            r: Any = remoto.enviar(s)
        elif args.acao == "listar":
            for p in remoto.Deposito(s).listar():
                print(f"{p['nome']}  {p['bytes'] / 1e6:.1f} MB")
            return 0
        elif args.acao == "testar":
            r = remoto.testar(s, args.nome)
        else:
            nome = args.nome or "a cópia mais nova"
            efeito = f"O banco daqui e os scripts aprovados serão trocados por {nome}, de fora."
            ha_banco = s.arquivo_banco is not None and s.arquivo_banco.exists()
            guarda = f"{efeito} O que há aqui fica guardado ao lado."
            if ha_banco and not _confirmado(args, guarda):
                return 2
            r = remoto.restaurar(s, args.nome)
    except (remoto.RemotoInvalido, BackupInvalido) as exc:
        print(f"backup remoto: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def _ferramentas(_: argparse.Namespace) -> int:
    from .api.app import create_app
    from .api.declaracao import em_markdown
    from .api.servidor_mcp import criar_servidor_mcp
    from .config import Settings

    # Montar o servidor é o que declara as ferramentas.
    criar_servidor_mcp(create_app(Settings(tokens=[]), tarefas=False))
    print(em_markdown(), end="")
    return 0


def _openapi(_: argparse.Namespace) -> int:
    from .api.app import create_app
    from .config import Settings

    app = create_app(Settings(tokens=[]), tarefas=False)
    print(json.dumps(app.openapi(), ensure_ascii=False, indent=1))
    return 0


def _verificar_config(args: argparse.Namespace) -> int:
    from .verificacao import ERRO, como_dict, verificar_config

    avisos = verificar_config(get_settings())
    if args.json:
        print(json.dumps(como_dict(avisos), ensure_ascii=False, indent=2))
    else:
        for a in avisos:
            print(f"{a.nivel:7} {a.codigo:20} {a.mensagem}")
            if a.correcao:
                print(f"{'':28} {a.correcao}")
        if not avisos:
            print("nada a apontar")
    return 1 if any(a.nivel == ERRO for a in avisos) else 0


def _smoke(args: argparse.Namespace) -> int:
    from .verificacao import como_dict, smoke, token_padrao

    settings = get_settings()
    token = args.token or os.environ.get("DATALAKE_SMOKE_TOKEN") or token_padrao(settings)
    if not token:
        print("sem token: use --token, DATALAKE_SMOKE_TOKEN ou um curador em DATALAKE_TOKENS")
        return 2
    url = args.url or f"http://127.0.0.1:{settings.port}"
    logging.getLogger("httpx").setLevel(logging.WARNING)  # o relatório abaixo já diz tudo
    passos = smoke(url, token)
    if args.json:
        print(json.dumps(como_dict(passos), ensure_ascii=False, indent=2))
    else:
        for p in passos:
            print(f"{'ok ' if p.ok else 'FALHOU'} {p.passo:14} {p.ms:5} ms  {p.detalhe}")
    return 0 if all(p.ok for p in passos) else 1


def _ingerir(args: argparse.Namespace) -> int:
    """Envia manifesto JSONL em blocos, sem carregar toda a pasta em memória."""
    from itertools import islice

    import httpx

    from .api.entradas import BrutoIn

    token = os.getenv("DATALAKE_INGESTAO_TOKEN")
    if not token or not 1 <= args.lote <= 500:
        print("Defina DATALAKE_INGESTAO_TOKEN e lote de 1 a 500.", file=sys.stderr)
        return 2
    falha = False
    linha = 0
    try:
        with (
            args.manifesto.open(encoding="utf-8") as arquivo,
            httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=120) as cliente,
        ):
            while bloco := list(islice(arquivo, args.lote)):
                itens = []
                for texto in bloco:
                    linha += 1
                    item = json.loads(texto)
                    if not isinstance(item, dict):
                        raise ValueError("esperava objeto JSON")
                    if "arquivo" in item:
                        if "conteudo" in item:
                            raise ValueError("use arquivo ou conteudo")
                        pasta = args.manifesto.resolve().parent
                        caminho = (pasta / item.pop("arquivo")).resolve()
                        if not caminho.is_relative_to(pasta) or not caminho.is_file():
                            raise ValueError("arquivo fora da pasta")
                        # Sem traduzir CRLF: o bruto é o que o arquivo tem (D-109).
                        item["conteudo"] = caminho.read_bytes().decode("utf-8")
                    if args.historico:
                        item["historico"] = True
                    itens.append(
                        BrutoIn.model_validate(item).model_dump(mode="json", exclude_none=True)
                    )
                r = cliente.post(args.url.rstrip("/") + "/v1/brutos:lote", json={"itens": itens})
                r.raise_for_status()
                for resultado in r.json()["resultados"]:
                    print(json.dumps(resultado, ensure_ascii=False))
                    falha |= resultado["status"] == "invalido"
    except (ValueError, TypeError, OSError, httpx.HTTPError, KeyError) as exc:
        print(
            f"Falha até a linha {linha}: {type(exc).__name__}. Confira manifesto, URL e token.",
            file=sys.stderr,
        )
        return 2
    return int(falha)


def _amostras(args: argparse.Namespace) -> int:
    from . import desenvolvimento as dev

    for nome in ("httpx", "alembic"):  # o resultado impresso já diz tudo
        logging.getLogger(nome).setLevel(logging.WARNING)
    try:
        if args.acao == "problemas":
            print(dev.problemas(args.link, args.limite))
            return 0
        if args.acao == "baixar":
            pacote = dev.baixar(args.link, args.pasta)
            m = dev.ler_manifesto(pacote)
            print(
                f"{pacote}: {m['processos']} de {m['processos_na_base']} processos, "
                f"{m['capturas_com_conteudo']} capturas com conteúdo, da versão {m['versao']}.\n"
                "São dados reais, sem máscara: não copie para o repositório.\n"
                "Agora: datalake amostras comparar"
            )
            return 0
        pacote = dev.ultimo(args.pasta)
        pacotes = get_settings().pacotes
        if args.acao == "comparar":
            r = asyncio.run(dev.comparar(pacote, pacotes))
            print(json.dumps(r, ensure_ascii=False, indent=2) if args.json else dev.texto(r))
            return int(r["regressao"])
        if args.acao == "promover":
            from . import promover

            r = asyncio.run(promover.promover(pacote, pacotes[0], args.nome, args.casos))
            print(promover.texto(r))
            return int(bool(r["falhas"]))
        dev.subir(dev.ambiente(pacote, pacotes, args.porta, args.recomecar))
        return 0
    except dev.ErroAmostras as exc:
        print(exc, file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="datalake")
    sub = parser.add_subparsers(dest="comando", required=True)
    ing = sub.add_parser("ingerir", help="envia arquivos de um manifesto JSONL pela API")
    ing.add_argument("manifesto", type=Path)
    ing.add_argument("--url", required=True)
    ing.add_argument("--lote", type=int, default=10)
    ing.add_argument("--historico", action="store_true")
    ing.set_defaults(func=_ingerir)
    sub.add_parser("serve", help="sobe a API e o worker").set_defaults(func=_serve)
    mi = sub.add_parser("migrate", help="deixa o banco no formato desta versão (D-294)")
    so = mi.add_mutually_exclusive_group()
    so.add_argument("--conferir", action="store_true", help="só diz se muda e se cabe no disco")
    so.add_argument("--andamento", action="store_true", help="só diz se há uma mudança andando")
    mi.set_defaults(func=_migrate)
    sub.add_parser("manutencao", help="aplica a retenção dos brutos").set_defaults(func=_manutencao)
    x = sub.add_parser("auxiliar", help="a base dos processos que ninguém usa (D-303)")
    x.add_argument("processo", nargs="?", help="mostra o que há dele lá, em JSON")
    x.add_argument("--voltar-tudo", action="store_true", help="traz todos de volta para o banco")
    x.set_defaults(func=_auxiliar)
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
    r = sub.add_parser("reanalisar", help="simula ou aplica a reanálise de fichas (D-39)")
    r.add_argument("entidades", nargs="*", help="números CNJ")
    r.add_argument("--script", help="as entidades com saída de versão velha deste script")
    r.add_argument("--fonte", help="só as defasadas desta fonte (pje, pdpj...)")
    r.add_argument("--defasadas", action="store_true", help="as defasadas de qualquer script")
    r.add_argument("--limite", type=int, default=200, help="processos por lote")
    r.add_argument("--depois-de", help="continua a partir deste número")
    r.add_argument("--tudo", action="store_true", help="todos os lotes, um depois do outro")
    r.add_argument("--aplicar", action="store_true", help="grava; sem isso só simula")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=_reanalisar)
    t = sub.add_parser("backtest", help="script candidato contra capturas guardadas (D-39)")
    t.add_argument("candidato", help="arquivo .py do script candidato")
    t.add_argument("--amostra", type=int, default=200, help="capturas mais recentes do tipo")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=_backtest)
    co = sub.add_parser("compactar", help="compacta o que está parado e encolhe o banco (D-210)")
    co.add_argument("--parado", action="store_true", help="o serviço está parado: sem teto")
    co.set_defaults(func=_compactar)
    bk = sub.add_parser("backup", help="cópia consistente do banco em <data>/backups (D-43)")
    bk.add_argument("--motivo", default="manual", choices=["manual", "diario", "atualizacao"])
    bk.set_defaults(func=_backup)
    br = sub.add_parser("backup-remoto", help="cópia cifrada fora do servidor: R2 ou S3 (D-138)")
    br.add_argument("acao", choices=("enviar", "listar", "testar", "restaurar"))
    br.add_argument("nome", nargs="?", help="testar e restaurar: outro que não o mais novo")
    br.add_argument("--sim", action="store_true", help="restaurar sem perguntar")
    br.set_defaults(func=_backup_remoto)
    rs = sub.add_parser("restaurar", help="põe um backup no lugar do banco (serviço parado)")
    rs.add_argument("arquivo", nargs="?", help="sem isto, a última cópia boa")
    rs.add_argument("--sim", action="store_true", help="não pergunta: para roteiros")
    rs.set_defaults(func=_restaurar)
    vo = sub.add_parser(
        "voltar", help="põe o banco no formato da versão anterior, com o que chegou depois (D-297)"
    )
    vo.add_argument("versao", nargs="?", help="0.54.0 ou a revisão 0037; sem isto, a de antes")
    vo.add_argument("--sim", action="store_true", help="não pergunta: para roteiros")
    vo.add_argument("--conferir", action="store_true", help="só diz o que faria (serviço no ar)")
    vo.set_defaults(func=_voltar)
    en = sub.add_parser("ensaiar", help="sobe esta versão sobre uma cópia do último backup (D-202)")
    en.add_argument("arquivo", nargs="?", type=Path, help="outro backup que não o mais novo")
    en.add_argument("--porta", type=int, default=8090)
    en.add_argument("--ficar", action="store_true", help="deixa a cópia no ar para você olhar")
    en.add_argument("--minutos", type=float, default=30, help="espera máxima pela releitura")
    en.set_defaults(func=_ensaiar)
    sub.add_parser("openapi", help="imprime o OpenAPI (site)").set_defaults(func=_openapi)
    fe = sub.add_parser("ferramentas", help="imprime docs/ferramentas.md, tirado do código (D-142)")
    fe.set_defaults(func=_ferramentas)
    vc = sub.add_parser("verificar-config", help="configuração arriscada antes do Go Live")
    vc.add_argument("--json", action="store_true")
    vc.set_defaults(func=_verificar_config)
    sm = sub.add_parser("smoke", help="teste de fumaça do serviço no ar, sem gravar (D-77)")
    sm.add_argument("--url", help="padrão: http://127.0.0.1:<porta>")
    sm.add_argument("--token", help="padrão: DATALAKE_SMOKE_TOKEN ou o curador do ambiente")
    sm.add_argument("--json", action="store_true")
    sm.set_defaults(func=_smoke)
    am = sub.add_parser("amostras", help="recorte da produção para desenvolver (D-120)")
    acoes = am.add_subparsers(dest="acao", required=True)
    acao = acoes.add_parser("baixar", help="baixa o pacote pelo link do dia")
    acao.add_argument("link", help='entre aspas: o link traz um "#"')
    prob = acoes.add_parser("problemas", help="o que a operação anotou de errado na produção")
    prob.add_argument("link", help="o mesmo link do dia, entre aspas")
    prob.add_argument("--limite", type=int, default=20)
    comp = acoes.add_parser(
        "comparar", help="o código daqui contra o da produção; 1 se perder dado"
    )
    comp.add_argument("--json", action="store_true")
    sobe = acoes.add_parser("subir", help="serviço local com as amostras: painel, API e MCP")
    sobe.add_argument("--porta", type=int, default=8100)
    sobe.add_argument("--recomecar", action="store_true", help="descarta o que foi feito nele")
    prom = acoes.add_parser(
        "promover", help="traz para o repositório um parser aprovado na produção (D-139)"
    )
    prom.add_argument("nome", help="o parser, como aparece em comparar")
    prom.add_argument("--casos", type=int, default=2, help="quantas capturas viram teste")
    for x in (acao, prob, comp, sobe, prom):
        x.add_argument("--pasta", type=Path, default=Path("amostras"))
        x.set_defaults(func=_amostras)
    args = parser.parse_args(argv)
    try:
        get_settings()
    except ValidationError as exc:
        for erro in exc.errors():
            onde = ".".join(f"{x}" for x in erro["loc"])
            print(
                f"Configuração: {onde and onde + ': '}{erro['msg'].removeprefix('Value error, ')}",
                file=sys.stderr,
            )
        print("Nada subiu: corrija o .env e repita", file=sys.stderr)
        return 2
    result: int = args.func(args)
    return result
