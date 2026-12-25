"""Toda resposta do MCP cabe numa conversa (D-217).

Um agente que recebe 300 mil caracteres trava, corta em silêncio ou esquece o que veio antes. Aqui
fica o teto e as duas saídas: a lista vem com menos itens e o ``proximo`` da própria API, e o texto
longo de uma leitura sai em partes, com o "continue daqui" escrito no fim.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from mcp_types import CallToolResult, TextContent

from .declaracao import FERRAMENTAS

TETO = 30_000  # caracteres: perto de 9 mil tokens, abaixo do aviso dos programas mais apertados

# Endereço público deste serviço, para o link da ficha; vem da conexão (``servidor_mcp``).
BASE: ContextVar[str] = ContextVar("endereco_publico", default="")


def link_da_ficha(numero: str = "NUMERO") -> str:
    """Abre a ficha no painel, com o mesmo código de acesso. O número vai depois do ``#``: não
    chega a log nem a proxy."""
    return f"{BASE.get()}/ui#processo={numero}"


def com_link(texto: str, numero: str = "NUMERO") -> str:
    return f"{texto}\n\nPara a pessoa abrir no painel: {link_da_ficha(numero)}"


def partes(texto: str, teto: int = TETO) -> list[str]:
    """Corta em fim de linha, ou em vírgula no JSON de uma linha só."""
    saida = []
    while len(texto) > teto:
        janela = texto[:teto]
        corte = max(janela.rfind("\n"), teto // 2)
        if corte == teto // 2:
            corte = max(janela.rfind(","), corte)
        saida.append(texto[: corte + 1])
        texto = texto[corte + 1 :]
    return [*saida, texto]


def na_parte(resultado: Any, nome: str, parte: int) -> Any:
    """O que a ferramenta devolveu, se couber; senão, a ``parte`` pedida. Só leitura: a parte
    seguinte refaz a mesma consulta."""
    if not isinstance(resultado, CallToolResult) or resultado.is_error:
        return resultado
    texto = "\n".join(c.text for c in resultado.content if isinstance(c, TextContent))
    if len(texto) <= TETO and parte == 1:
        return resultado
    pedacos = partes(texto)
    if parte > len(pedacos):
        return CallToolResult(
            is_error=True,
            content=[
                TextContent(
                    type="text",
                    text=f"{nome} só tem {len(pedacos)} parte(s) com estes argumentos.\n"
                    "next_action: Tire parte, ou peça uma que exista.",
                )
            ],
        )
    fim = f"[parte {parte} de {len(pedacos)}]"
    if parte < len(pedacos):
        fim += f" Continue daqui: repita {nome} com os mesmos argumentos e parte={parte + 1}."
        fim += " Se basta um pedaço, use os filtros."
    return CallToolResult(content=[TextContent(type="text", text=f"{pedacos[parte - 1]}\n\n{fim}")])


def em_partes(nome: str) -> bool:
    """Ferramenta que aceita ``parte``: toda leitura que não promete um formato fixo de saída. Só
    as que costumam passar do teto anunciam o argumento; nas outras, a resposta ensina."""
    f = FERRAMENTAS.get(nome)
    return f is not None and f.tipo == "leitura" and f.saida is None
