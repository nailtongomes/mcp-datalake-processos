"""Cada ferramenta MCP é declarada num lugar só, em cima da função (D-142).

O decorador guarda o que antes ficava espalhado: as rotas da API que a ferramenta chama (de onde
sai a permissão), os perfis em que aparece e se ela lê, grava ou decide. ``capacidades``, a lista
de cada conexão, o teste das instruções e ``docs/ferramentas.md`` leem daqui.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations

Tipo = Literal["leitura", "registro", "decisao"]
F = TypeVar("F", bound=Callable[..., Any])

ESSENCIAL, COMPLETO = "essencial", "completo"
# ``/mcp?perfil=`` (D-107): o mesmo token, só as ferramentas do trabalho da vez. Vale para o que
# é anunciado; a permissão continua sendo a do token.
PERFIS = {
    ESSENCIAL: "o dia a dia de quem consome; é o que o cliente recebe sem pedir perfil",
    "consulta": "ler e responder perguntas",
    "curadoria": "clientes, pedidos, conflitos e envio de dados; inclui a consulta",
    "parsers": "pendências, testes e propostas de script",
    COMPLETO: "tudo o que o token pode usar",
}
_ANOTACOES = {
    "leitura": ToolAnnotations(read_only_hint=True, destructive_hint=False),
    "registro": ToolAnnotations(read_only_hint=False, destructive_hint=False),
    "decisao": ToolAnnotations(read_only_hint=False, destructive_hint=True),
}


@dataclass(frozen=True)
class Ferramenta:
    nome: str
    tipo: Tipo
    rotas: tuple[str, ...]  # funções da API que ela chama: a permissão vem delas
    perfis: frozenset[str]
    resumo: str
    saida: dict[str, Any] | None  # outputSchema, só em quem sempre responde com dados


FERRAMENTAS: dict[str, Ferramenta] = {}


def declarar(
    servidor: MCPServer,
    tipo: Tipo,
    *rotas: str,
    perfis: str = "",
    saida: dict[str, Any] | None = None,
) -> Callable[[F], F]:
    """``perfis``: nomes separados por espaço. Quem está na consulta está na curadoria."""
    nomes = frozenset(perfis.split())
    if ruins := nomes - PERFIS.keys():
        raise ValueError(f"perfil desconhecido: {', '.join(sorted(ruins))}")
    if "consulta" in nomes:
        nomes |= {"curadoria"}

    def registrar(funcao: F) -> F:
        nome = funcao.__name__
        texto = " ".join((funcao.__doc__ or "").split())
        resumo = texto.split(". ")[0].rstrip(".") + "."
        FERRAMENTAS[nome] = Ferramenta(nome, tipo, rotas, nomes, resumo, saida)
        servidor.tool(
            # Até o Python 3.12, a docstring leva junto o recuo do código, que o agente pagaria.
            description=inspect.cleandoc(funcao.__doc__ or ""),
            annotations=_ANOTACOES[tipo],
            structured_output=False,
        )(funcao)
        return funcao

    return registrar


def do_perfil(perfil: str) -> frozenset[str]:
    if perfil == COMPLETO:
        return frozenset(FERRAMENTAS)
    return frozenset(f.nome for f in FERRAMENTAS.values() if perfil in f.perfis)


def objeto(**campos: str | dict[str, Any]) -> dict[str, Any]:
    """Esquema de saída curto: os campos do topo e o tipo de cada um."""
    return {
        "type": "object",
        "properties": {k: {"type": v} if isinstance(v, str) else v for k, v in campos.items()},
    }


def com_dados(texto: str, conteudo: Any) -> CallToolResult:
    """Texto para o modelo ler e o mesmo dado estruturado para o programa (D-143)."""
    return CallToolResult(
        content=[TextContent(type="text", text=texto)],
        structured_content=conteudo if isinstance(conteudo, dict) else {"itens": conteudo},
    )


def em_markdown() -> str:
    """``docs/ferramentas.md``: a tabela sai da declaração, e um teste confere se está em dia."""
    linhas = [
        "# Ferramentas do MCP",
        "",
        "Gerado por `uv run datalake ferramentas > docs/ferramentas.md`. Não edite à mão: cada",
        "ferramenta é declarada em cima da própria função, em `src/datalake/api/`.",
        "",
        "O token decide o que se pode usar. O perfil, no endereço, decide o que aparece:",
        "",
        "| Endereço | Para |",
        "| --- | --- |",
        *(f"| `/mcp?perfil={nome}` | {texto} |" for nome, texto in PERFIS.items()),
        "",
        "Sem perfil, o cliente recebe o essencial e a equipe recebe tudo. Uma ferramenta que não",
        "aparece continua respondendo a quem tem permissão.",
        "",
        "| Ferramenta | Faz | Perfis | O que é |",
        "| --- | --- | --- | --- |",
    ]
    faz = {"leitura": "lê", "registro": "grava", "decisao": "decide"}
    for f in sorted(FERRAMENTAS.values(), key=lambda f: (ESSENCIAL not in f.perfis, f.nome)):
        perfis = ", ".join(p for p in PERFIS if p in f.perfis) or COMPLETO
        resumo = f.resumo.replace("``", "`").replace("|", "/")
        linhas.append(f"| `{f.nome}` | {faz[f.tipo]} | {perfis} | {resumo} |")
    return "\n".join(linhas) + "\n"
