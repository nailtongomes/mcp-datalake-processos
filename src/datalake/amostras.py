"""Pacote de amostras: um recorte da produção para desenvolver e testar (D-120).

É um banco SQLite pequeno, com poucos processos inteiros, mais a biblioteca que está valendo.
Vai como está na produção, **sem máscara**: é o que permite reproduzir um problema de verdade. Por
isso só sai por um link do curador que vence em horas, e do lado de lá fica fora do Git.

Os processos são escolhidos pela variedade: para cada combinação de fonte, tipo, formato e script,
os mais recentes; antes deles, os que têm problema anotado e aberto, e depois os que têm referência
salva e os de mais conflito. Ficam de fora as
tabelas de acesso (tokens, clientes, pedidos deles) e a auditoria.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import __version__, arquivo_frio, estados
from .biblioteca import Biblioteca
from .config import Settings
from .db import ESPERA_SEGUNDOS, current_revision, migrate

FORMATO = 1
POR_FORMATO = 2
MAX_PROCESSOS = 50
MAX_BYTES = 40_000_000  # corpos, já comprimidos
COM_CONFLITO = 10
COM_PROBLEMA = 20
PREFIXO = ".amostras-"

# Copiadas por processo (coluna ``entidade``).
POR_PROCESSO = (
    "brutos",
    "limpos",
    "entidades",
    "etiquetas",
    "resolucoes",
    "anotacoes",
    "enderecos",
    "vinculos",
    "lacunas",
    "contatos",
    "eventos",
    "pedidos",
)
# Existem no pacote, vazias: dizem respeito a acesso, a clientes ou a quem fez o quê.
FORA = (
    "acessos",
    "visoes",
    "compartilhamentos",
    "conexoes",
    "solicitacoes",
    "correcoes",
    "sais",
    "modelos",
    "acompanhamentos",
    "controles",
    "vigias",
    "acervo",
    "cotas",
    "fora_do_mcp",
    "aceitos",
    "sinais",
    "trilha_sinais",
    "propostas",
    "usos",
    "travas",
    "leituras",
    "guardados",
    "tamanhos",
    "etiquetas_retiradas",
    "retirados",
    "auditoria",
    "coletores",
    "roteiros",
    "regras_indicadores",
    "links_amostras",
    "releituras",
    "ligacoes",
    "ligacoes_decididas",
    "textos",
    "agentes_dia",
    "conferencias",
    "cadernos",
    "envios",
    "webhooks",
    "pausas",
    "tarefas",
    "atendimentos",
    "aprovacoes_automaticas",
    "trabalhos",
    "perguntas",
    "respostas",
    "entregas",
)


class SemAmostras(LookupError):
    pass


def _escolher(
    origem: sqlite3.Connection, numeros: list[str], por_formato: int, maximo: int
) -> list[str]:
    if numeros:
        marcas = ",".join("?" * len(numeros))
        achados = origem.execute(
            f"SELECT DISTINCT entidade FROM brutos WHERE entidade IN ({marcas})",  # noqa: S608
            numeros,
        )
        return [r[0] for r in achados][:maximo]
    pendentes = ",".join(f"'{e}'" for e in estados.PENDENTES)
    variedade = origem.execute(
        "SELECT entidade, min(n) FROM (SELECT entidade, row_number() OVER ("  # noqa: S608
        "PARTITION BY fonte, tipo, formato, coalesce(script, ''), "
        f"estado IN ({pendentes}) ORDER BY id DESC) AS n "
        "FROM brutos WHERE corpo_descartado_em IS NULL) WHERE n <= ? "
        "GROUP BY entidade ORDER BY min(n), entidade",
        (por_formato,),
    ).fetchall()
    primeiros = [e for e, n in variedade if n == 1]
    referencias = [
        r[0]
        for r in origem.execute(
            "SELECT DISTINCT b.entidade FROM referencias r JOIN brutos b ON b.id = r.bruto_id"
        )
    ]
    conflitos = [
        r[0]
        for r in origem.execute(
            "SELECT entidade FROM entidades WHERE conflitos > 0 "
            "ORDER BY conflitos DESC, atualizado_em DESC LIMIT ?",
            (COM_CONFLITO,),
        )
    ]
    # O problema anotado na produção (D-216) só se conserta com o processo dele na mão.
    problemas = [
        r[0]
        for r in origem.execute(
            "SELECT s.entidade FROM sinais s WHERE s.estado = 'aberto' AND EXISTS "
            "(SELECT 1 FROM brutos b WHERE b.entidade = s.entidade) "
            "GROUP BY s.entidade ORDER BY max(s.id) DESC LIMIT ?",
            (COM_PROBLEMA,),
        )
    ]
    ordem = [*problemas, *primeiros, *referencias, *conflitos, *(e for e, _ in variedade)]
    return list(dict.fromkeys(ordem))[:maximo]


def _colunas(conn: sqlite3.Connection, tabela: str) -> str:
    return ", ".join(r[1] for r in conn.execute(f"PRAGMA table_info({tabela})"))


def _copiar_corpos(conn: sqlite3.Connection, settings: Settings, max_bytes: int) -> int:
    """Corpos das capturas escolhidas, na ordem dos processos, até o limite. Devolve quantos
    ficaram de fora por tamanho."""
    total = fora = 0
    colunas = _colunas(conn, "conteudos")
    hashes = conn.execute(
        "SELECT b.hash_bruto, max(b.tamanho) FROM brutos b JOIN escolhidos e "
        "ON e.entidade = b.entidade GROUP BY b.hash_bruto ORDER BY min(e.ordem), min(b.id)"
    ).fetchall()
    for hash_, tamanho in hashes:
        no_banco = conn.execute(
            "SELECT length(corpo) FROM origem.conteudos WHERE hash = ?", (hash_,)
        ).fetchone()
        frio = None
        if no_banco is None and settings.arquivo_frio is not None:
            frio = arquivo_frio.ler(settings.arquivo_frio, hash_)
        if no_banco is None and frio is None:
            continue  # a retenção já apagou
        bytes_ = no_banco[0] if no_banco else len(frio[0]) if frio else 0
        if total + bytes_ > max_bytes:
            fora += 1
            continue
        total += bytes_
        if frio is None:
            conn.execute(
                f"INSERT INTO conteudos ({colunas}) "  # noqa: S608
                f"SELECT {colunas} FROM origem.conteudos WHERE hash = ?",
                (hash_,),
            )
        else:
            conn.execute(
                "INSERT INTO conteudos (hash, compressao, tamanho, corpo, criado_em) "
                "VALUES (?, ?, ?, ?, ?)",
                (hash_, frio[1], tamanho, frio[0], time.time()),
            )
    return fora


def recortar(
    settings: Settings,
    destino: Path,
    numeros: list[str],
    por_formato: int = POR_FORMATO,
    maximo: int = MAX_PROCESSOS,
    max_bytes: int = MAX_BYTES,
) -> dict[str, Any]:
    """Grava em ``destino`` um banco com o mesmo esquema e só os processos escolhidos."""
    banco = settings.arquivo_banco
    if banco is None:
        raise SemAmostras("amostras só para SQLite em arquivo")
    migrate(settings.model_copy(update={"database_url": f"sqlite+aiosqlite:///{destino}"}))
    conn = sqlite3.connect(destino, timeout=ESPERA_SEGUNDOS, uri=True)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")  # o pacote leva um arquivo só
        conn.execute("ATTACH DATABASE ? AS origem", (f"{banco.resolve().as_uri()}?mode=ro",))
        conn.execute("BEGIN")  # uma leitura só: o recorte é de um instante
        conn.execute("CREATE TEMP TABLE escolhidos (entidade TEXT PRIMARY KEY, ordem INTEGER)")
        with sqlite3.connect(f"{banco.resolve().as_uri()}?mode=ro", uri=True) as leitura:
            entidades = _escolher(leitura, numeros, por_formato, maximo)
        leitura.close()
        if not entidades:
            raise SemAmostras("nenhum processo com captura guardada para este pedido")
        conn.executemany(
            "INSERT INTO escolhidos VALUES (?, ?)", [(e, i) for i, e in enumerate(entidades)]
        )
        for tabela in POR_PROCESSO:
            colunas = _colunas(conn, tabela)
            conn.execute(
                f"INSERT INTO {tabela} ({colunas}) SELECT {colunas} "  # noqa: S608
                f"FROM origem.{tabela} WHERE entidade IN (SELECT entidade FROM escolhidos)"
            )
        for tabela, onde in (
            ("scripts", "1"),
            ("grupos", "id IN (SELECT grupo_id FROM brutos)"),
            ("referencias", "bruto_id IN (SELECT id FROM brutos)"),
        ):
            colunas = _colunas(conn, tabela)
            conn.execute(
                f"INSERT INTO {tabela} ({colunas}) "  # noqa: S608
                f"SELECT {colunas} FROM origem.{tabela} WHERE {onde}"
            )
        fora = _copiar_corpos(conn, settings, max_bytes)
        cobertura = [
            dict(
                zip(("fonte", "tipo", "formato", "script", "na_base", "no_pacote"), r, strict=True)
            )
            for r in conn.execute(
                "SELECT o.fonte, o.tipo, o.formato, o.script, count(*), count(b.id) "
                "FROM origem.brutos o LEFT JOIN brutos b ON b.id = o.id "
                "GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
            )
        ]
        capturas, com_corpo = conn.execute(
            "SELECT count(*), count(c.hash) FROM brutos b "
            "LEFT JOIN conteudos c ON c.hash = b.hash_bruto"
        ).fetchone()
        na_base = conn.execute("SELECT count(DISTINCT entidade) FROM origem.brutos").fetchone()[0]
        conn.commit()
    finally:
        conn.close()
    return {
        "processos": len(entidades),
        "processos_na_base": na_base,
        "capturas": capturas,
        "capturas_com_conteudo": com_corpo,
        "fora_por_tamanho": fora,
        "cobertura": cobertura,
    }


def _biblioteca(bib: Biblioteca, zip_: zipfile.ZipFile) -> list[str]:
    nomes: list[str] = []
    for pasta in bib.pastas:
        nome = pasta.name if pasta.name not in nomes else f"{pasta.name}-{len(nomes)}"
        nomes.append(nome)
        arquivos: Iterable[Path] = (
            pasta / "pacote.json",
            pasta / "classes.json",
            *sorted((pasta / "schemas").glob("*.json")),
            *sorted((pasta / "scripts").glob("*.py")),
        )
        zip_.writestr(f"biblioteca/{nome}/", "")
        for a in arquivos:
            if a.is_file():
                zip_.write(a, f"biblioteca/{nome}/{a.relative_to(pasta)}")
    return nomes


def montar(settings: Settings, bib: Biblioteca, **escolha: Any) -> Path:
    """O zip pronto, numa pasta temporária do volume de dados. Quem chama apaga a pasta
    (``descartar``). Síncrono: rode em thread."""
    for velha in settings.data_dir.glob(f"{PREFIXO}*"):  # sobra de uma queda no meio
        if velha.stat().st_mtime < time.time() - 3600:
            shutil.rmtree(velha, ignore_errors=True)
    pasta = Path(tempfile.mkdtemp(prefix=PREFIXO, dir=settings.data_dir))
    try:
        banco = pasta / "datalake.db"
        resumo = recortar(settings, banco, **escolha)
        destino = pasta / "amostras.zip"
        with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            z.write(banco, "datalake.db")
            nomes = _biblioteca(bib, z)
            local = bib.pastas and bib.pastas[-1] == settings.pacote_local
            manifesto = {
                "formato": FORMATO,
                "gerado_em": time.time(),
                "versao": __version__,
                "migration": current_revision(settings),
                "pacotes": nomes[:-1] if local else nomes,
                "pacote_local": nomes[-1] if local else None,
                "scripts": [
                    {"nome": s.nome, "versao": s.versao, "sha": s.sha, "pacote": s.pacote}
                    for s in sorted(bib.scripts.values(), key=lambda s: s.nome)
                ],
                **resumo,
            }
            z.writestr("manifesto.json", json.dumps(manifesto, ensure_ascii=False, indent=2))
        banco.unlink()
    except BaseException:
        descartar(pasta)
        raise
    return destino


def descartar(pasta: Path) -> None:
    shutil.rmtree(pasta, ignore_errors=True)
