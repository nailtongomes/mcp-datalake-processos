"""Receitas: como fazer as tarefas comuns, servidas pela API e pelo MCP (D-62).

O texto fica em ``receitas.md`` ao lado deste arquivo (vai na imagem com o código). Cada receita
é uma seção ``## `caso` — Título``; o índice e a busca por caso saem desses cabeçalhos.

Quem não sabe o nome escreve o que quer fazer (D-352): a busca por palavras olha as receitas e os
guias de ``docs/`` que servem a quem pergunta. Um trecho de guia se pede como ``guia.titulo``.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from functools import cache
from pathlib import Path

from .acentos import sem_acento

_ARQUIVO = Path(__file__).with_name("receitas.md")
_CABECALHO = re.compile(r"^## `([a-z0-9-]+)` — (.+)$", re.M)


@cache
def texto() -> str:
    return _ARQUIVO.read_text(encoding="utf-8")


@cache
def _secoes() -> dict[str, tuple[str, str]]:
    conteudo = texto()
    achados = list(_CABECALHO.finditer(conteudo))
    secoes = {}
    for i, m in enumerate(achados):
        fim = achados[i + 1].start() if i + 1 < len(achados) else len(conteudo)
        secoes[m.group(1)] = (m.group(2).strip(), conteudo[m.start() : fim].rstrip() + "\n")
    return secoes


# O que serve a um cliente (D-107): o resto cita rotas que o token dele não alcança.
CLIENTE = (
    "cliente",
    "carteira",
    "solicitar",
    "formato",
    "formato-padrao",
    "novidades",
    "problema",
)


def do_cliente() -> str:
    return "# Guia do cliente\n\n" + "\n".join(_secoes()[caso][1] for caso in CLIENTE)


# O índice por assunto (D-369). Receita nova entra num destes: o teste cobra.
ASSUNTOS = {
    "Para o cliente": (*CLIENTE,),
    "Começar": ("onboarding", "agente", "hoje", "saude"),
    "Mandar dados": ("relacao", "lote-cnj", "enviar", "pasta", "links", "devolver", "publicar"),
    "Pedir e acompanhar": ("pedidos", "capturar", "frescor", "revisar-pedidos"),
    "Achar processos de alguém": (
        "acervo",
        "vigiar",
        "descoberta",
        "pessoa",
        "advogado",
        "contatos",
    ),
    "Analisar e entregar": ("trabalho", "sintese", "ia", "exportar", "sql", "classificar"),
    "Buscar nas fontes": ("coletores", "roteiros", "ler-fora"),
    "Parsers e correções": (
        *("curadoria", "formato-novo", "replay", "indicadores", "scripts-locais", "amostras"),
    ),
}


def indice(cliente: bool = False) -> list[dict[str, str]]:
    """Por assunto. O do cliente vem primeiro só para ele; para a equipe, no fim."""
    secoes, grupos = _secoes(), list(ASSUNTOS.items())
    return [
        {"caso": caso, "titulo": secoes[caso][0], "assunto": assunto}
        for assunto, casos in (grupos[:1] if cliente else grupos[1:] + grupos[:1])
        for caso in casos
    ]


def em_lista(itens: list[dict[str, str]]) -> str:
    linhas, assunto = [], ""
    for i in itens:
        if i["assunto"] != assunto:
            assunto = i["assunto"]
            linhas.append(f"{assunto}:")
        linhas.append(f"- {i['caso']}: {i['titulo']}")
    return "\n".join(linhas)


def receita(caso: str, cliente: bool = False, equipe: bool = False) -> str | None:
    nome = caso.strip().lower()
    achado = _acervo(cliente, equipe).get(nome)
    return achado[1] if achado else None


# --- Busca por palavras (D-352) -----------------------------------------------------------------

# Na imagem, o Dockerfile copia os guias para dentro do pacote; no repositório, eles estão em docs/.
GUIAS_DO_CLIENTE = ("cliente",)
GUIAS_DA_EQUIPE = (
    *("cliente", "duvidas", "curador"),
    *("sucessor", "etiquetas", "emergencia", "preco"),
)
_PASTAS = (Path(__file__).with_name("guias"), Path(__file__).parents[2] / "docs")
# Pergunta é o negrito que abre um parágrafo; no meio do texto, é só destaque.
_TITULO = re.compile(
    r"^#{2,3} (?P<secao>.+)|(?<=\n\n)(?:<a id=[^>]+></a>)?\*\*(?P<pergunta>.+?)\*\*", re.M
)
_LINK_LOCAL = re.compile(r"\[([^\]]+)\]\((?!https?:)[^)]*\)")
_ANCORA = re.compile(r"<a id=[^>]+></a>")
_COMUNS = frozenset(
    re.findall(
        r"\w+",
        "a ao aos as com como da das de do dos e ela ele em entre essa esse esta este eu faco "
        "fazer isso ja mais meu meus minha minhas na nao nas no nos o os ou para pela pelo por "
        "posso qual quais quando que quero se sem ser seu sobre sua tem ter um uma voce",
    )
)
_RAIZ = 6  # letras: "acompanhar" acha "acompanhamento"
_NO_TITULO, _REPETE = 4, 3
# Quem pergunta usa a palavra dele, e não a do guia (D-369). Cada linha é um sentido só: palavra de
# dois sentidos puxa o trecho errado. Entra a que uma pergunta real não achou.
_SINONIMOS = (
    "caiu queda parou derrubou",
    "backup copia",
    "apagar excluir remover retirar deletar",
    "cobrar cobranca preco custa custo valor pagar fatura plano",
    "codigo token senha credencial",
    "vazou vazado vazamento",
    "trocar renovar",
    "agendar cron rotina",
    "lento demora lentidao",
    "disco espaco",
    "parser script leitor",
    "alerta avisar monitor",
    "monitorar vigiar acompanhar",
    "limite chamada requisicao",
    "cuidar cuida cuidando",
    "capturar baixar captura",
    "descobrir achar encontrar",
    "lgpd titular",
    "planilha excel csv",
    "voltar desfazer",
    "empresa cnpj",
)
_VALE_MENOS = 0.6  # o sinônimo, perto da palavra que foi escrita


def _palavras(frase: str) -> list[str]:
    achadas = re.findall(r"[a-z0-9]{2,}", sem_acento(frase).lower())
    return [w[:_RAIZ] for w in achadas if w not in _COMUNS]


@cache
def _parecidas(palavra: str) -> frozenset[str]:
    """As outras palavras do mesmo sentido, já cortadas na raiz."""
    linhas = [set(_palavras(linha)) for linha in _SINONIMOS]
    return frozenset().union(*(x for x in linhas if palavra in x)) - {palavra}


@cache
def _guia(nome: str) -> dict[str, tuple[str, str]]:
    """Os trechos de um guia: cada seção e, nas dúvidas, cada pergunta. Guia que não veio na
    instalação fica de fora da busca, e as receitas continuam."""
    arquivo = next((p for pasta in _PASTAS if (p := pasta / f"{nome}.md").is_file()), None)
    if arquivo is None:
        return {}
    conteudo = _LINK_LOCAL.sub(r"\1", arquivo.read_text(encoding="utf-8"))
    achados = [m for m in _TITULO.finditer(conteudo) if m["secao"] or nome == "duvidas"]
    trechos = {}
    for i, m in enumerate(achados):
        fim = achados[i + 1].start() if i + 1 < len(achados) else len(conteudo)
        corpo = _ANCORA.sub("", conteudo[m.start() : fim]).strip()
        if "\n" not in corpo and m["secao"]:  # só o título: o texto está nas perguntas dele
            continue
        titulo = (m["secao"] or m["pergunta"]).strip()
        codigo = "-".join(re.findall(r"[a-z0-9]+", sem_acento(titulo).lower())[:8])
        trechos[f"{nome}.{codigo}"] = (titulo, corpo + "\n")
    return trechos


@cache
def _acervo(cliente: bool, equipe: bool) -> dict[str, tuple[str, str]]:
    """O que quem pergunta pode ler. ``cliente``: só as receitas dele; ``equipe``: todo guia."""
    acervo = {k: v for k, v in _secoes().items() if not cliente or k in CLIENTE}
    for nome in GUIAS_DA_EQUIPE if equipe and not cliente else GUIAS_DO_CLIENTE:
        acervo |= _guia(nome)
    return acervo


@cache
def _contagens(cliente: bool, equipe: bool) -> dict[str, tuple[frozenset[str], Counter[str]]]:
    return {
        caso: (frozenset(_palavras(f"{caso} {titulo}")), Counter(_palavras(corpo)))
        for caso, (titulo, corpo) in _acervo(cliente, equipe).items()
    }


def buscar(
    frase: str, cliente: bool = False, equipe: bool = False, limite: int = 5
) -> list[dict[str, str]]:
    """Do mais perto ao menos. Palavra rara pesa mais, e no título mais ainda. De um grupo de
    sinônimos conta só o melhor: senão o trecho que usa todos passaria na frente."""
    trechos, pedidas = _contagens(cliente, equipe), set(_palavras(frase))
    grupos = [{w: 1.0} | dict.fromkeys(_parecidas(w), _VALE_MENOS) for w in sorted(pedidas)]
    peso = {
        w: math.log((1 + len(trechos)) / n)
        for w in set().union(*grupos)
        if (n := sum(w in titulo or w in corpo for titulo, corpo in trechos.values()))
    }
    pontos = {
        caso: sum(
            max(
                vale * peso.get(w, 0) * (_NO_TITULO * (w in titulo) + min(corpo[w], _REPETE))
                for w, vale in grupo.items()
            )
            for grupo in grupos
        )
        for caso, (titulo, corpo) in trechos.items()
    }
    ordem = sorted((c for c, n in pontos.items() if n), key=lambda c: (-pontos[c], c))
    acervo = _acervo(cliente, equipe)
    return [{"caso": c, "titulo": acervo[c][0]} for c in ordem[:limite]]
