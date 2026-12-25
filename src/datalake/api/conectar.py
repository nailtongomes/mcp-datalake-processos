"""``/conectar``: o passo a passo de cada agente, com o endereço já preenchido (D-140).

Um agente novo é uma linha em ``AGENTES``. ``{mcp}`` e ``{base}`` viram o endereço do serviço.
Nenhum exemplo leva o código de acesso: onde ele entra, o texto diz ``SEU_CODIGO``.
"""

from __future__ import annotations

import html
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .oauth import origem

router = APIRouter()
_MOLDE = Path(__file__).with_name("conectar.html").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Agente:
    nome: str
    passos: tuple[str, ...]
    copiar: str = ""
    grupo: str = "Assistentes"
    abrir: str = ""  # link que já abre a tela do programa com tudo preenchido


CODIGO = "Na página que abrir, digite o código de acesso e toque em Conectar."
AGENTES = (
    Agente(
        "Claude",
        (
            "Toque em Abrir no Claude: a tela já vem preenchida. Toque em Adicionar e em Conectar.",
            CODIGO + " Vale para o site, o computador, o celular e o Claude Duet.",
            "Se o botão não abrir: em Configurações, Conectores, Adicionar conector personalizado, "
            "cole o endereço abaixo.",
        ),
        "{mcp}",
        abrir="https://claude.ai/customize/connectors?modal=add-custom-connector"
        "&connectorName=Datalake&connectorUrl={mcp_url}",
    ),
    Agente(
        "Claude Tag, no Slack",
        (
            "Quem administra a organização abre Configurações da organização, Claude Tag, "
            "conectores do Claude, e adiciona um conector personalizado com o endereço abaixo.",
            CODIGO + " Se a tela pedir um cabeçalho, use Authorization com Bearer e o código.",
            "Todos no canal usam a mesma conexão. Peça um código só para o canal, com os "
            "processos que todos ali podem ver e pedidos de captura com revisão.",
        ),
        "{mcp}",
    ),
    Agente(
        "ChatGPT",
        (
            "No site, abra Configurações e ligue o modo de desenvolvedor na área de aplicativos. "
            "O nome do menu e a disponibilidade mudam conforme o plano.",
            "Crie um aplicativo com o endereço abaixo e autenticação OAuth.",
            CODIGO,
        ),
        "{mcp}",
    ),
    Agente(
        "Grok e Grok Bot",
        (
            "Em grok.com/connectors, escolha New Connector e depois Custom.",
            "Cole o endereço abaixo e entre com OAuth.",
            CODIGO,
        ),
        "{mcp}",
    ),
    Agente(
        "Muse",
        (
            "O Muse não tem tela de MCP: ele monta a conexão a partir de uma mensagem. Envie a "
            "mensagem abaixo.",
            "Quando ele pedir a credencial, use o campo seguro. Não cole o código na conversa.",
        ),
        "Crie um conector para o servidor MCP em {mcp} (Streamable HTTP). A autenticação é o "
        "cabeçalho Authorization: Bearer com o meu código de acesso: peça-o pelo campo seguro de "
        "credenciais, nunca na conversa. Depois liste as ferramentas e me diga o que dá para "
        "consultar.",
    ),
    Agente(
        "Nod",
        ("Escolha Connect MCP, cole o endereço abaixo e entre.", CODIGO),
        "{mcp}",
    ),
    Agente(
        "Outro agente",
        (
            "Procure por conector, MCP ou servidor MCP remoto e cole o endereço abaixo.",
            "Se ele abrir uma página nossa, digite o código de acesso. Se pedir um token ou uma "
            "chave, informe o código como Bearer.",
        ),
        "{mcp}",
    ),
    Agente(
        "Claude Code",
        ("Rode o comando e, dentro do Claude Code, use /mcp para entrar com o código.",),
        "claude mcp add --transport http datalake {mcp}",
        "No computador",
    ),
    Agente(
        "Hermes",
        (
            "Em ~/.hermes/config.yaml, acrescente o trecho abaixo.",
            "Guarde o código em ~/.hermes/.env, como DATALAKE_TOKEN=SEU_CODIGO.",
        ),
        "mcp_servers:\n  datalake:\n    url: {mcp}\n    headers:\n"
        '      Authorization: "Bearer ${DATALAKE_TOKEN}"',
        "No computador",
    ),
    Agente(
        "Cursor, VS Code, Gemini CLI e outros com arquivo JSON",
        (
            "Acrescente ao arquivo de servidores MCP do programa. Uns usam mcpServers e outros "
            "servers, e o Gemini CLI chama url de httpUrl.",
            "Troque SEU_CODIGO pelo código, ou tire headers e entre pela página, se o programa "
            "souber OAuth.",
        ),
        '{\n  "mcpServers": {\n    "datalake": {\n      "type": "http",\n      "url": "{mcp}",\n'
        '      "headers": {"Authorization": "Bearer SEU_CODIGO"}\n    }\n  }\n}',
        "No computador",
    ),
    Agente(
        "n8n",
        (
            "Num agente de IA: ferramenta MCP Client, transporte HTTP Streamable, o endereço "
            "abaixo e credencial Bearer com o código.",
            "Num fluxo sem IA: nó HTTP Request na API, com a mesma credencial. Comece por "
            "GET {base}/v1/eventos, que diz o que mudou.",
        ),
        "{mcp}",
        "Automação e código",
    ),
    Agente(
        "Seu sistema, pela API",
        (
            "O contrato, com cada rota e resposta, está em {base}/docs/cliente.",
            "Guarde o código numa variável de ambiente, nunca no código-fonte.",
        ),
        'curl -H "Authorization: Bearer $DATALAKE_TOKEN" "{base}/v1/entidades?q=NOME"',
        "Automação e código",
    ),
)
EXEMPLOS = (
    "Como está o processo 0000000-00.0000.0.00.0000?",
    "O que mudou nos meus processos desde segunda-feira?",
    "Peça a petição inicial deste processo e me avise quando chegar.",
    "Quais processos existem em nome desta empresa? O CNPJ é...",
)


def _preencher(texto: str, base: str) -> str:
    texto = texto.replace("{mcp_url}", quote(f"{base}/mcp", safe=""))
    return html.escape(texto.replace("{mcp}", f"{base}/mcp").replace("{base}", base))


def _bloco(texto: str) -> str:
    return (
        f'<div class="copiar"><pre>{texto}</pre><button type="button" data-copiar>Copiar</button>'
        "</div>"
    )


def pagina(base: str, nonce: str) -> str:
    grupos: dict[str, list[str]] = {}
    for a in AGENTES:
        passos = "".join(f"<li>{_preencher(p, base)}</li>" for p in a.passos)
        passos = f"<ol>{passos}</ol>"
        trecho = _bloco(_preencher(a.copiar, base)) if a.copiar else ""
        if a.abrir:
            passos = (
                f'<p><a class="botao" href="{_preencher(a.abrir, base)}" target="_blank" '
                f'rel="noopener noreferrer">Abrir no Claude</a></p>{passos}'
            )
        grupos.setdefault(a.grupo, []).append(
            f"<details><summary>{html.escape(a.nome)}</summary>{passos}{trecho}</details>"
        )
    return (
        _MOLDE.replace("[[NONCE]]", nonce)
        .replace("[[ENDERECO]]", _bloco(html.escape(f"{base}/mcp")))
        .replace(
            "[[AGENTES]]",
            "".join(f"<h2>{html.escape(g)}</h2>{''.join(itens)}" for g, itens in grupos.items()),
        )
        .replace("[[EXEMPLOS]]", "".join(f"<li>{html.escape(e)}</li>" for e in EXEMPLOS))
    )


@router.get("/conectar", include_in_schema=False)
def conectar(request: Request) -> HTMLResponse:
    nonce = secrets.token_urlsafe(16)
    return HTMLResponse(
        pagina(origem(request), nonce),
        headers={
            "Content-Security-Policy": f"default-src 'none'; img-src 'self'; "
            f"style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'"
        },
    )
