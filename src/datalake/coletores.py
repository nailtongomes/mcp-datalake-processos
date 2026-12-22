"""Coletores: scripts que buscam dados numa fonte pública ou privada (D-121).

O serviço guarda, mostra e entrega o código; quem executa é o agente ou a pessoa, na própria
máquina, com as credenciais do ``.env`` local. Nada daqui roda no servidor (D-08).

- Uma linha por versão. O que o curador salva já vale; o que a IA salva fica como rascunho até o
  curador aprovar, porque outro agente vai executar aquele código ao lado das suas credenciais.
- Código com cara de segredo escrito dentro é recusado, dizendo a linha e nunca o valor.
- Os padrões vêm com a imagem. Um coletor seu com o mesmo nome fica no lugar do padrão.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .pipeline import NaoEncontrado
from .schema import coletores

NOME = re.compile(r"[a-z][a-z0-9_-]{1,79}")
ARQUIVO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
MAX_CODIGO = 300_000
LINGUAGENS = {
    "py": "python",
    "js": "javascript",
    "mjs": "javascript",
    "ts": "typescript",
    "sh": "bash",
    "ps1": "powershell",
    "sql": "sql",
    "ipynb": "json",
}

_PASTA = Path(__file__).parent / "api" / "coletores"
_DATALAKE = ["DATALAKE_URL", "DATALAKE_TOKEN"]
PADRAO: dict[str, dict[str, Any]] = {
    "datajud": {
        "versao": 1,
        "descricao": "API pública DataJud (CNJ): classe, assuntos, órgão e andamentos por número. "
        "Lê sozinho a chave pública vigente. Não traz nome de parte.",
        "fonte": "datajud",
        "acesso": "publica",
        "uso": "uv run datajud.py 0801234-12.2024.8.20.0001 --enviar",
        "variaveis": ["DATAJUD_API_KEY", *_DATALAKE],
    },
    "djen": {
        "versao": 1,
        "descricao": "API pública do DJEN (CNJ): publicações por processo, OAB, advogado ou "
        "parte. Só responde a acesso a partir do Brasil.",
        "fonte": "djen",
        "acesso": "publica",
        "uso": "uv run djen.py --oab RN1234 --desde 2026-01-01 --enviar",
        "variaveis": _DATALAKE,
    },
    "modelo_privado": {
        "versao": 1,
        "descricao": "Modelo para começar o coletor de uma API privada: credencial no .env, "
        "repetição em queda de rede e entrega ao Datalake prontas.",
        "fonte": None,
        "acesso": "privada",
        "uso": "uv run modelo_privado.py 0801234-12.2024.8.20.0001 --enviar",
        "variaveis": ["MINHA_API_TOKEN", *_DATALAKE],
    },
}

_VARIAVEL = re.compile(
    r"(?:environ(?:\.get|\.setdefault)?\s*[\[(]|getenv\(|process\.env\.|process\.env\[|\$env:|\$\{)"
    r"\s*[\"']?([A-Z][A-Z0-9_]{2,60})\b"
)
_ATRIBUIDO = re.compile(
    r"(?i)(?:senha|password|passwd|secret|token|api[_-]?key|chave_api|credencial)\w*[\"']?\s*"
    r"(?::\s*\w+\s*)?[:=]\s*[bf]?[\"']([^\"'\s]{8,})[\"']"
)
_FORMAS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\beyJ[\w-]{10,}\.[\w-]{10,}\."
    r"|\b(?:sk-|ghp_|github_pat_|xox[bp]-|AKIA|dl[ra]_)[\w-]{16,}"
    r"|(?i:\b(?:bearer|basic|apikey)\s+)(?=[A-Za-z0-9+/_.-]*\d)[A-Za-z0-9+/_.-]{20,}"
    r"|://[^/\s:@{}\"']+:[^/\s@{}\"']{3,}@"
)
# O que claramente não é um segredo: exemplo, nome de variável, texto a preencher.
_EXEMPLO = re.compile(
    r"(?i)exempl|example|placeholder|coloque|aqui|seu[_-]|sua[_-]|your|\.\.\.|x{4}"
)
_NOME_DE_VARIAVEL = re.compile(r"[A-Z][A-Z0-9_]*")


class ColetorInvalido(ValueError):
    pass


def segredos(codigo: str) -> list[int]:
    """Linhas com cara de senha, token ou chave escrita no código."""
    linhas = []
    for n, linha in enumerate(codigo.splitlines(), 1):
        valores = [
            v
            for v in _ATRIBUIDO.findall(linha)
            if not (_EXEMPLO.search(v) or _NOME_DE_VARIAVEL.fullmatch(v) or set("{}<>$") & set(v))
        ]
        if valores or any(not _EXEMPLO.search(m[0]) for m in _FORMAS.finditer(linha)):
            linhas.append(n)
    return linhas


def variaveis(codigo: str) -> list[str]:
    """Nomes de variáveis de ambiente que o código lê, na ordem em que aparecem."""
    return list(dict.fromkeys(_VARIAVEL.findall(codigo)))


def linguagem(arquivo: str) -> str:
    return LINGUAGENS.get(arquivo.rpartition(".")[2].lower(), "texto")


def _sha(codigo: str) -> str:
    return hashlib.sha256(codigo.encode()).hexdigest()


def _padrao(nome: str) -> dict[str, Any]:
    codigo = (_PASTA / f"{nome}.py").read_text(encoding="utf-8")
    return {
        "nome": nome,
        **PADRAO[nome],
        "arquivo": f"{nome}.py",
        "codigo": codigo,
        "sha": _sha(codigo),
        "origem": "padrao",
        "situacao": "aprovado",
        "criado_em": None,
    }


def _linha(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["origem"] = "seu"
    d["situacao"] = "aprovado" if d["aprovado_em"] else "rascunho"
    return d


_RESUMO = [c for c in coletores.c if c.name not in ("codigo", "arquivado")]


async def listar(conn: AsyncConnection, *, rascunhos: bool) -> list[dict[str, Any]]:
    """Um item por nome: a versão aprovada mais nova e, se houver, o rascunho à espera.

    Sem ``rascunhos`` (robô), só o que já foi aprovado."""
    linhas = (
        await conn.execute(
            select(*_RESUMO).where(coletores.c.arquivado == 0).order_by(coletores.c.versao)
        )
    ).mappings()
    itens: dict[str, dict[str, Any]] = {}
    for r in linhas:
        d = _linha(r)
        atual = itens.get(d["nome"])
        if d["situacao"] == "aprovado":
            itens[d["nome"]] = d
        elif rascunhos:
            if atual is None or atual["situacao"] == "rascunho":
                itens[d["nome"]] = d
            itens[d["nome"]]["rascunho"] = d["versao"]
    for nome in PADRAO:
        if nome not in itens or itens[nome]["situacao"] == "rascunho":
            padrao = {k: v for k, v in _padrao(nome).items() if k != "codigo"}
            if nome in itens:
                padrao["rascunho"] = itens[nome]["versao"]
            itens[nome] = padrao
    saida = sorted(itens.values(), key=lambda d: (d["origem"] == "padrao", d["nome"]))
    for d in saida:
        d["linguagem"] = linguagem(d["arquivo"])
        d.pop("autor", None)
        d.pop("aprovado_por", None)
    return saida


async def obter(
    conn: AsyncConnection, nome: str, versao: int | None = None, *, rascunhos: bool
) -> dict[str, Any]:
    """O coletor com o código. Sem ``versao``, a aprovada mais nova; o rascunho só é entregue
    quando pedido pelo número, para ninguém rodar sem querer o que não foi revisto."""
    c = coletores.c
    linhas = [
        _linha(r)
        for r in (
            await conn.execute(select(coletores).where(c.nome == nome).order_by(c.versao.desc()))
        ).mappings()
    ]
    vigente = bool(linhas) and not linhas[0]["arquivado"]
    visiveis = [d for d in linhas if rascunhos or d["situacao"] == "aprovado"]
    if versao is not None:
        achado = next((d for d in visiveis if d["versao"] == versao), None)
    else:
        achado = next((d for d in visiveis if vigente and d["situacao"] == "aprovado"), None)
        if achado is None and nome in PADRAO:
            achado = _padrao(nome)
    if achado is None:
        if versao is None and vigente and rascunhos:
            raise NaoEncontrado(
                f"coletor {nome!r} só tem rascunho: peça a versão {linhas[0]['versao']}, ou "
                "aprove-a antes"
            )
        raise NaoEncontrado(f"coletor {nome!r} não existe: veja a lista")
    achado.pop("arquivado", None)
    achado["linguagem"] = linguagem(achado["arquivo"])
    achado["versoes"] = [
        {k: d[k] for k in ("versao", "situacao", "criado_em", "sha")} for d in visiveis
    ]
    return achado


async def salvar(
    conn: AsyncConnection,
    *,
    nome: str,
    codigo: str,
    descricao: str,
    acesso: str,
    quem: str,
    aprovado: bool,
    arquivo: str | None = None,
    fonte: str | None = None,
    uso: str | None = None,
) -> dict[str, Any]:
    """Guarda uma versão nova. O mesmo conteúdo de novo não vira versão."""
    if not NOME.fullmatch(nome):
        raise ColetorInvalido("nome: minúsculas, números, _ e -, começando por letra")
    codigo = codigo.replace("\r\n", "\n")
    if not codigo.strip():
        raise ColetorInvalido("código vazio")
    if len(codigo.encode()) > MAX_CODIGO:
        raise ColetorInvalido(f"código acima de {MAX_CODIGO // 1000} KB")
    arquivo = arquivo or f"{nome}.py"
    if not ARQUIVO.fullmatch(arquivo) or "." not in arquivo:
        raise ColetorInvalido("arquivo: só o nome, com a extensão (ex.: minha_api.py)")
    for texto in (codigo, uso or "", descricao):
        if linhas := segredos(texto):
            onde = "no código" if texto is codigo else "na descrição ou no exemplo de uso"
            raise ColetorInvalido(
                f"parece haver uma senha, token ou chave {onde} (linha "
                f"{', '.join(map(str, linhas[:5]))}). Leia do ambiente "
                '(os.environ["NOME"]) e deixe o valor no .env local'
            )
    c = coletores.c
    ultima = (
        (
            await conn.execute(
                select(coletores).where(c.nome == nome).order_by(c.versao.desc()).limit(1)
            )
        )
        .mappings()
        .first()
    )
    dados = {
        "descricao": descricao.strip(),
        "fonte": fonte,
        "acesso": acesso,
        "arquivo": arquivo,
        "uso": uso,
        "sha": _sha(codigo),
    }
    agora = time.time()
    if ultima and not ultima["arquivado"] and all(ultima[k] == v for k, v in dados.items()):
        if aprovado and not ultima["aprovado_em"]:
            await aprovar(conn, nome, ultima["versao"], quem)
        aprovada = aprovado or bool(ultima["aprovado_em"])
        return {
            "nome": nome,
            "versao": ultima["versao"],
            "situacao": "aprovado" if aprovada else "rascunho",
            "status": "sem_mudanca",
            "variaveis": ultima["variaveis"],
        }
    versao = (ultima["versao"] if ultima else 0) + 1
    nomes = variaveis(codigo)
    await conn.execute(
        insert(coletores).values(
            nome=nome,
            versao=versao,
            **dados,
            variaveis=nomes,
            codigo=codigo,
            autor=quem,
            criado_em=agora,
            aprovado_em=agora if aprovado else None,
            aprovado_por=quem if aprovado else None,
        )
    )
    return {
        "nome": nome,
        "versao": versao,
        "situacao": "aprovado" if aprovado else "rascunho",
        "status": "novo" if versao == 1 else "nova_versao",
        "variaveis": nomes,
    }


async def aprovar(conn: AsyncConnection, nome: str, versao: int, quem: str) -> None:
    c = coletores.c
    feito = await conn.execute(
        update(coletores)
        .where(c.nome == nome, c.versao == versao, c.aprovado_em.is_(None))
        .values(aprovado_em=time.time(), aprovado_por=quem)
    )
    if not feito.rowcount:
        raise NaoEncontrado(f"não há rascunho {nome}@{versao} para aprovar")


async def arquivar(conn: AsyncConnection, nome: str) -> None:
    """Tira da lista sem apagar: as versões ficam, e salvar de novo traz o nome de volta."""
    c = coletores.c
    feito = await conn.execute(
        update(coletores).where(c.nome == nome, c.arquivado == 0).values(arquivado=1)
    )
    if not feito.rowcount:
        raise NaoEncontrado(f"coletor {nome!r} não existe entre os seus")


async def rascunhos(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Rascunhos mais novos que a versão aprovada, para a fila do curador."""
    c = coletores.c
    aprovadas = (
        select(c.nome, func.max(c.versao).label("versao"))
        .where(c.aprovado_em.is_not(None))
        .group_by(c.nome)
        .subquery()
    )
    linhas = await conn.execute(
        select(c.nome, func.max(c.versao).label("versao"))
        .outerjoin(aprovadas, aprovadas.c.nome == c.nome)
        .where(
            c.aprovado_em.is_(None),
            c.arquivado == 0,
            c.versao > func.coalesce(aprovadas.c.versao, 0),
        )
        .group_by(c.nome)
        .order_by(c.nome)
    )
    return [dict(r) for r in linhas.mappings()]
