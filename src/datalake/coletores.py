"""Coletores: scripts que buscam dados numa fonte pública ou privada (D-121).

O serviço guarda, mostra e entrega o código; quem executa é o agente ou a pessoa, na própria
máquina, com as credenciais do ``.env`` local. Nada daqui roda no servidor (D-08).

- Uma linha por versão. O que o curador salva já vale; o que a IA salva fica como rascunho até o
  curador aprovar, porque outro agente vai executar aquele código ao lado das suas credenciais.
- Código com cara de segredo escrito dentro é recusado, dizendo a linha e nunca o valor.
- Os padrões vêm com a imagem. Um coletor seu com o mesmo nome fica no lugar do padrão.
- Uma versão está em uso e as cinco últimas aprovadas ficam guardadas para voltar (D-128).
- Cada captura diz qual código a trouxe, e a saúde de cada versão sai daí (D-130).
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import case, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados, versionados
from .erros import NaoEncontrado
from .schema import brutos, coletores
from .versionados import NOME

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
PADRAO: dict[str, dict[str, Any]] = {
    "datajud": {
        "versao": 4,
        "descricao": "API pública DataJud (CNJ): classe, assuntos, órgão e andamentos por número. "
        "Lê sozinho a chave pública vigente. Não traz partes nem valor, então não encerra um "
        "pedido de capa.",
        "fonte": "datajud",
        "acesso": "publica",
        "uso": "uv run datajud.py 0801234-12.2024.8.20.0001",
        "variaveis": ["DATAJUD_API_KEY"],
        "pecas": ["movimentos"],
        "comando": "uv run datajud.py {numeros}",
    },
    "djen": {
        "versao": 5,
        "descricao": "API pública do DJEN (CNJ): publicações por processo, OAB, advogado ou "
        "parte. Só responde a acesso a partir do Brasil.",
        "fonte": "djen",
        "acesso": "publica",
        "uso": "uv run djen.py --oab RN1234 --desde 2026-01-01",
        "variaveis": [],
        "pecas": ["publicacoes"],
        "comando": "uv run djen.py --processo {numero}",
        "buscas": {
            "oab": "uv run djen.py --oab {valor} --desde {desde}",
            "nome": "uv run djen.py --parte {valor} --desde {desde}",
            "nome_representante": "uv run djen.py --advogado {valor} --desde {desde}",
        },
    },
    "modelo_privado": {
        "versao": 4,
        "descricao": "Modelo para começar o coletor de uma API privada: credencial no .env, "
        "repetição em queda de rede e saída no formato do Datalake.",
        "fonte": None,
        "acesso": "privada",
        "uso": "uv run --env-file .env modelo_privado.py 0801234-12.2024.8.20.0001",
        "variaveis": ["MINHA_API_TOKEN"],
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


def digital(codigo: str) -> str:
    """Identifica o código sem depender de fim de linha nem de espaço nas pontas: o arquivo salvo
    a partir de uma conversa tem de dar o mesmo resultado. O script calcula o seu (D-130)."""
    return _sha(codigo.replace("\r\n", "\n").strip())[:12]


@cache
def _codigo_padrao(nome: str) -> str:
    return (_PASTA / f"{nome}.py").read_text(encoding="utf-8")


def _padrao(nome: str) -> dict[str, Any]:
    codigo = _codigo_padrao(nome)
    return {
        "nome": nome,
        "pecas": [],
        "sistemas": [],
        "comando": None,
        "buscas": None,
        "teste": None,
        **PADRAO[nome],
        "digital": digital(codigo),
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
    d["situacao"] = versionados.situacao(d)
    d["pecas"] = d["pecas"] or []
    d["sistemas"] = d["sistemas"] or []
    return d


_RESUMO = [c for c in coletores.c if c.name not in ("codigo", "arquivado")]


async def listar(conn: AsyncConnection, *, rascunhos: bool) -> list[dict[str, Any]]:
    """Um item por nome: a versão em uso e, se houver, o rascunho à espera.

    Sem ``rascunhos`` (robô), só o que já foi aprovado."""
    linhas = (await conn.execute(select(*_RESUMO).where(coletores.c.em_uso == 1))).mappings()
    itens = {r["nome"]: _linha(r) for r in linhas}
    for nome in PADRAO:
        if nome not in itens:
            itens[nome] = {k: v for k, v in _padrao(nome).items() if k != "codigo"}
    if rascunhos:
        c = coletores.c
        for r in await versionados.rascunhos(conn, coletores):
            if r["nome"] not in itens:
                q = select(*_RESUMO).where(c.nome == r["nome"], c.versao == r["versao"])
                itens[r["nome"]] = _linha((await conn.execute(q)).mappings().one())
            itens[r["nome"]]["rascunho"] = r["versao"]
    saude_de = await saude(conn)
    saida = sorted(itens.values(), key=lambda d: (d["origem"] == "padrao", d["nome"]))
    for d in saida:
        d["linguagem"] = linguagem(d["arquivo"])
        d["saude"] = next(
            (s for s in saude_de.get(d["nome"], []) if s["versao"] == d["versao"]), None
        )
        for k in ("autor", "aprovado_por", "em_uso", "id"):
            d.pop(k, None)
    return saida


async def obter(
    conn: AsyncConnection, nome: str, versao: int | None = None, *, rascunhos: bool
) -> dict[str, Any]:
    """O coletor com o código. Sem ``versao``, a que está em uso; o rascunho só é entregue
    quando pedido pelo número, para ninguém rodar sem querer o que não foi revisto."""
    c = coletores.c
    linhas = [
        _linha(r)
        for r in (
            await conn.execute(select(coletores).where(c.nome == nome).order_by(c.versao.desc()))
        ).mappings()
    ]
    visiveis = [d for d in linhas if rascunhos or d["situacao"] == "aprovado"]
    usada = next((d for d in linhas if d["em_uso"]), None)
    padrao = _padrao(nome) if nome in PADRAO else None
    if versao is not None:
        achado = next((d for d in visiveis if d["versao"] == versao), None)
        if achado is None and padrao and padrao["versao"] == versao:
            achado = padrao
    else:
        achado = usada or padrao
    if achado is None:
        espera = next((d for d in linhas if not d["arquivado"]), None)
        if versao is None and espera and rascunhos:
            raise NaoEncontrado(
                f"coletor {nome!r} só tem rascunho: peça a versão {espera['versao']}, ou "
                "aprove-a antes"
            )
        raise NaoEncontrado(f"coletor {nome!r} não existe: veja a lista")
    vigente = usada or padrao
    achado["linguagem"] = linguagem(achado["arquivo"])
    achado["versao_em_uso"] = vigente["versao"] if vigente else None
    da_versao = {s["versao"]: s for s in (await saude(conn, nome)).get(nome, [])}
    achado["saude"] = da_versao.get(achado["versao"])
    achado["versoes"] = [
        {
            **{k: d[k] for k in ("versao", "situacao", "criado_em", "sha", "teste")},
            "em_uso": bool(d["em_uso"]),
            "recusado": bool(d["arquivado"]) and d["situacao"] == "rascunho",
            "saude": da_versao.get(d["versao"]),
        }
        for d in visiveis
    ]
    for k in ("arquivado", "em_uso", "id"):
        achado.pop(k, None)
    return achado


async def comparar(
    conn: AsyncConnection, nome: str, versao: int, com: int | None, *, rascunhos: bool
) -> dict[str, Any]:
    """O que mudou de ``com`` (sem dizer, a versão em uso) para ``versao``."""
    depois = await obter(conn, nome, versao, rascunhos=rascunhos)
    if com is None:
        com = depois["versao_em_uso"]
    if com is None:
        raise NaoEncontrado(f"{nome} ainda não tem versão em uso para comparar")
    antes = await obter(conn, nome, com, rascunhos=rascunhos)
    ficha = (
        *("descricao", "acesso", "fonte", "arquivo", "uso"),
        *("comando", "pecas", "sistemas", "buscas"),
    )
    de, para = f"{nome} v{com}", f"{nome} v{versao}"
    return {
        "nome": nome,
        "de": com,
        "para": versao,
        "ficha": [
            {"campo": k, "antes": antes[k], "depois": depois[k]}
            for k in (*ficha, "variaveis")
            if antes[k] != depois[k]
        ],
        "linhas": versionados.lado_a_lado(antes["codigo"], depois["codigo"]),
        "texto": versionados.unificado(antes["codigo"], depois["codigo"], de, para),
    }


# O que uma busca procura. CPF e nome são da parte, a não ser que digam o representante; a OAB é
# sempre dele (D-345). A API do CNJ separa os dois, e o comando é outro.
Busca = Literal["oab", "cpf", "cnpj", "nome", "cpf_representante", "nome_representante"]
_CAMPOS_COMANDO = {"numero", "numeros", "alvo", "pecas", "documento"}
# Sem saber qual é o documento, a opção inteira sai: ``--documento {documento}``.
_SEM_DOCUMENTO = re.compile(r"\s+(?:--?[\w-]+[ =])?\{documento\}")
_CAMPOS_BUSCA = {"valor", "desde", "vigia", "etiqueta"}


def _conferir(dados: dict[str, Any], codigo: str) -> None:
    arquivo = dados["arquivo"]
    if not ARQUIVO.fullmatch(arquivo) or "." not in arquivo:
        raise ColetorInvalido("arquivo: só o nome, com a extensão (ex.: minha_api.py)")
    comando = dados["comando"]
    if comando:
        campos = set(re.findall(r"\{(\w*)\}", comando))
        if not campos & {"numero", "numeros"} or campos - _CAMPOS_COMANDO:
            raise ColetorInvalido(
                "comando: escreva {numero} (um processo por vez) ou {numeros} (vários) onde o "
                "número entra e, se servir, {pecas} (as peças pedidas), {alvo} (o documento) e "
                "{documento} (o id da inicial, quando a ficha já sabe)"
            )
        if {"numeros", "documento"} <= campos:
            raise ColetorInvalido("comando: {documento} é de um processo; use com {numero}")
    for por, busca in (dados["buscas"] or {}).items():
        campos = set(re.findall(r"\{(\w*)\}", busca))
        if "valor" not in campos or campos - _CAMPOS_BUSCA:
            raise ColetorInvalido(
                f"buscas.{por}: escreva {{valor}} onde entra o que se busca e, se servir, "
                "{desde} (AAAA-MM-DD), {vigia} e {etiqueta}"
            )
    if dados["pecas"] and not comando:
        raise ColetorInvalido("com pecas, diga o comando: uv run x.py {numero}")
    exemplos = (dados["uso"] or "", comando or "", *(dados["buscas"] or {}).values())
    for texto in (codigo, *exemplos, dados["descricao"]):
        if linhas := segredos(texto):
            onde = "no código" if texto is codigo else "na descrição ou no exemplo de uso"
            raise ColetorInvalido(
                f"parece haver uma senha, token ou chave {onde} (linha "
                f"{', '.join(map(str, linhas[:5]))}). Leia do ambiente "
                '(os.environ["NOME"]) e deixe o valor no .env local'
            )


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
    pecas: list[str] | None = None,
    sistemas: list[str] | None = None,
    comando: str | None = None,
    buscas: dict[str, str] | None = None,
    versao_base: int | None = None,
    teste: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Guarda uma versão nova. O mesmo conteúdo de novo não vira versão.

    O que não vier na ficha (fonte, uso, peças, comando) continua como estava na última versão;
    texto vazio apaga."""
    if not NOME.fullmatch(nome):
        raise ColetorInvalido("nome: minúsculas, números, _ e -, começando por letra")
    codigo = codigo.replace("\r\n", "\n")
    if not codigo.strip():
        raise ColetorInvalido("código vazio")
    if len(codigo.encode()) > MAX_CODIGO:
        raise ColetorInvalido(f"código acima de {MAX_CODIGO // 1000} KB")
    ultima = await versionados.ultima(conn, coletores, nome)
    padrao = _padrao(nome) if nome in PADRAO else {}
    antes = ultima or padrao
    dados: dict[str, Any] = {
        "descricao": descricao.strip(),
        "acesso": acesso,
        **{
            k: (antes.get(k) if v is None else v) or None
            for k, v in {
                "fonte": fonte,
                "uso": uso,
                "arquivo": arquivo,
                "comando": comando,
                "pecas": pecas,
                "sistemas": sistemas,
                "buscas": buscas,
            }.items()
        },
    }
    dados["arquivo"] = dados["arquivo"] or f"{nome}.py"
    dados["sha"] = _sha(codigo)
    _conferir(dados, codigo)
    if ultima and not ultima["arquivado"] and all(ultima[k] == v for k, v in dados.items()):
        if aprovado and not ultima["em_uso"]:
            await versionados.usar(conn, coletores, nome, ultima["versao"], quem)
        aprovada = aprovado or bool(ultima["aprovado_em"])
        return {
            "nome": nome,
            "versao": ultima["versao"],
            "situacao": "aprovado" if aprovada else "rascunho",
            "status": "sem_mudanca",
            "variaveis": ultima["variaveis"],
        }
    aviso = await versionados.conferir_base(conn, coletores, nome, versao_base)
    # Um seu no lugar do padrão continua a contagem dele: a captura diz só nome e versão.
    versao = max(ultima["versao"] if ultima else 0, padrao.get("versao", 0)) + 1
    nomes = variaveis(codigo)
    await conn.execute(
        insert(coletores).values(
            nome=nome,
            versao=versao,
            **dados,
            digital=digital(codigo),
            variaveis=nomes,
            codigo=codigo,
            teste=teste,
            autor=quem,
            criado_em=time.time(),
        )
    )
    if aprovado:
        await versionados.usar(conn, coletores, nome, versao, quem)
    return {
        "nome": nome,
        "versao": versao,
        "situacao": "aprovado" if aprovado else "rascunho",
        "status": "nova_versao" if ultima or padrao else "novo",
        "variaveis": nomes,
        **({"aviso": aviso} if aviso else {}),
    }


# --- Quem trouxe a captura (D-130) ----------------------------------------------------------

DECLARADO = re.compile(r"([a-z][a-z0-9_-]{1,79})(?:@(\d{1,6})|#([0-9a-f]{12}))?")
JANELA_DIAS = 7
MINIMO_DE_FALHAS = 3
TAXA_DE_FALHA = 0.2


async def procedencia(
    conn: AsyncConnection, declarados: Iterable[str]
) -> dict[str, tuple[str, int | None, int | None]]:
    """``nome``, ``nome@versao`` ou ``nome#digital`` -> (nome, versão, versão em uso)."""
    c = coletores.c
    saida: dict[str, tuple[str, int | None, int | None]] = {}
    for texto in set(declarados):
        m = DECLARADO.fullmatch(texto)
        if m is None:
            continue
        nome = m[1]
        linhas = (
            await conn.execute(select(c.versao, c.digital, c.em_uso).where(c.nome == nome))
        ).all()
        versoes = {r.digital: r.versao for r in linhas}
        em_uso = next((r.versao for r in linhas if r.em_uso), None)
        if nome in PADRAO:
            versoes.setdefault(digital(_codigo_padrao(nome)), PADRAO[nome]["versao"])
            em_uso = em_uso or PADRAO[nome]["versao"]
        saida[texto] = (nome, int(m[2]) if m[2] else versoes.get(m[3] or "-"), em_uso)
    return saida


def aviso_de_versao(nome: str, versao: int | None, em_uso: int | None) -> str | None:
    """O que dizer a quem mandou a captura com outro código que não o em uso."""
    if em_uso is None or versao == em_uso:
        return None
    if versao is None:
        return (
            f"{nome}: este código não é o de nenhuma versão guardada. Devolva com salvar_coletor "
            f"o que melhorou, ou baixe a v{em_uso}"
        )
    return f"{nome}: a v{em_uso} está em uso e esta é a v{versao}. Baixe de novo"


async def saude(
    conn: AsyncConnection, nome: str | None = None, agora: float | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Por coletor e versão, nos últimos dias: quantas capturas chegaram e quantas o serviço
    entendeu. É o que mostra que uma versão nova passou a trazer página errada."""
    b = brutos.c
    desde = (time.time() if agora is None else agora) - JANELA_DIAS * 86_400
    entendida = func.sum(case((b.estado.in_(estados.TRATADOS), 1), else_=0))
    perdida = func.sum(case((b.estado.in_((*estados.PENDENTES, estados.DESCARTADO)), 1), else_=0))
    q = (
        select(
            b.coletor,
            b.coletor_versao.label("versao"),
            func.count().label("capturas"),
            entendida.label("entendidas"),
            perdida.label("nao_entendidas"),
            func.max(b.ultimo_recebimento).label("ultima"),
        )
        .where(b.coletor.is_not(None), b.ultimo_recebimento >= desde)
        .group_by(b.coletor, b.coletor_versao)
        .order_by(b.coletor, b.coletor_versao.desc())
    )
    if nome is not None:
        q = q.where(b.coletor == nome)
    saida: dict[str, list[dict[str, Any]]] = {}
    for r in (await conn.execute(q)).mappings():
        d = dict(r)
        tratadas = d["entendidas"] + d["nao_entendidas"]
        d["taxa_de_falha"] = round(d["nao_entendidas"] / tratadas, 3) if tratadas else None
        saida.setdefault(d.pop("coletor"), []).append(d)
    return saida


def _mal(s: dict[str, Any] | None) -> bool:
    return bool(
        s and s["nao_entendidas"] >= MINIMO_DE_FALHAS and (s["taxa_de_falha"] or 0) >= TAXA_DE_FALHA
    )


async def falhando(conn: AsyncConnection, agora: float | None = None) -> list[dict[str, Any]]:
    """Coletores cuja versão em uso está trazendo o que ninguém entende. ``voltar_para`` só
    aparece se a versão anterior não falha igual: aí quem mudou foi a fonte, não o script."""
    c = coletores.c
    medidas = await saude(conn, agora=agora)
    achados = []
    for nome, versoes in medidas.items():
        linhas = (
            await conn.execute(
                select(c.versao, c.em_uso)
                .where(c.nome == nome, c.aprovado_em.is_not(None))
                .order_by(c.versao.desc())
            )
        ).all()
        em_uso = next((r.versao for r in linhas if r.em_uso), None)
        em_uso = em_uso or PADRAO.get(nome, {}).get("versao")
        por_versao = {s["versao"]: s for s in versoes}
        if em_uso is None or not _mal(por_versao.get(em_uso)):
            continue
        anterior = next((r.versao for r in linhas if r.versao < em_uso), None)
        achados.append(
            {
                "nome": nome,
                "versao": em_uso,
                "capturas": por_versao[em_uso]["capturas"],
                "nao_entendidas": por_versao[em_uso]["nao_entendidas"],
                "voltar_para": None if _mal(por_versao.get(anterior)) else anterior,
            }
        )
    return sorted(achados, key=lambda d: -d["nao_entendidas"])


# --- Do pedido ao comando (D-131) -----------------------------------------------------------

_ALVO_SEGURO = re.compile(r"\w[\w.:-]{0,119}", re.ASCII)
POR_COMANDO = 20


async def que_atendem(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Coletores em uso que dizem quais peças trazem."""
    return [c for c in await listar(conn, rascunhos=False) if c["pecas"] and c["comando"]]


def escolher(
    disponiveis: list[dict[str, Any]], peca: str, sistemas: set[str], complementares: set[str]
) -> dict[str, Any] | None:
    """O da fonte que só completa (o DataJud) fica por último (D-313). Antes dele, o mais
    específico para o sistema do pedido; depois o seu, depois o padrão."""
    servem = [
        c
        for c in disponiveis
        if peca in c["pecas"] and (not c["sistemas"] or sistemas & set(c["sistemas"]))
    ]
    return min(
        servem,
        key=lambda c: (
            c["fonte"] in complementares,
            not c["sistemas"],
            c["origem"] == "padrao",
            c["nome"],
        ),
        default=None,
    )


def para_rodar(coletor: dict[str, Any]) -> dict[str, Any]:
    """O que quem vai rodar precisa saber, sem o código."""
    nomes = ("nome", "versao", "descricao", "acesso", "variaveis", "arquivo")
    return {k: coletor[k] for k in nomes}


def comandos(
    coletor: dict[str, Any],
    pedidos: list[tuple[str, str, str | None]],
    iniciais: dict[str, str] | None = None,
) -> list[str]:
    """As linhas de comando para estes pedidos (número, peça, alvo). As peças do mesmo processo vão
    numa consulta só. O alvo pode ter vindo de um cliente: com caractere que o terminal
    interprete, fica de fora. ``iniciais``: o id da petição inicial, por número: com
    ``{documento}``, o script vai direto a ela, sem consultar o processo de novo (D-347)."""
    modelo = coletor["comando"]
    juntos: dict[tuple[str, str | None], list[str]] = {}
    for numero, peca, alvo in pedidos:
        if "{alvo}" in modelo and (not alvo or not _ALVO_SEGURO.fullmatch(alvo)):
            continue
        pecas = juntos.setdefault((numero, alvo if "{alvo}" in modelo else None), [])
        if "{pecas}" in modelo and peca not in pecas:
            pecas.append(peca)
    if "{numeros}" not in modelo:
        com_mais = {numero for numero, peca, _ in pedidos if peca != "peticao_inicial"}

        def com_documento(numero: str) -> str:
            dito = (iniciais or {}).get(numero, "")
            if numero not in com_mais and _ALVO_SEGURO.fullmatch(dito):
                return str(modelo).replace("{documento}", dito)
            return _SEM_DOCUMENTO.sub("", modelo)

        return [
            com_documento(numero)
            .replace("{numero}", numero)
            .replace("{alvo}", alvo or "")
            .replace("{pecas}", ",".join(pecas))
            for (numero, alvo), pecas in juntos.items()
        ]
    iguais: dict[str, list[str]] = {}
    for (numero, _), pecas in juntos.items():
        iguais.setdefault(",".join(sorted(pecas)), []).append(numero)
    return [
        modelo.replace("{numeros}", " ".join(numeros[i : i + POR_COMANDO])).replace(
            "{pecas}", pecas
        )
        for pecas, numeros in iguais.items()
        for i in range(0, len(numeros), POR_COMANDO)
    ]
