# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""Guia executável do Datalake. Use uv run integrar.py URL --help."""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx


class ErroGuia(ValueError):
    """Mensagem local segura para o terminal."""


def executar(http: httpx.Client, comando: str, valor: str | None, token: str) -> dict[str, Any]:
    """Só envia credenciais à origem configurada. O catálogo é informativo."""
    if comando == "descobrir":
        catalogo = http.get("/integracoes.json").raise_for_status().json()
        contrato = http.get("/openapi.json").raise_for_status().json()
        return {"integracoes": catalogo, "rotas": sorted(contrato["paths"])}
    if not token or not token.isascii() or not token.isprintable():
        raise ErroGuia("Configure DATALAKE_TOKEN no ambiente.")
    headers = {"Authorization": f"Bearer {token}"}
    if comando == "capacidades":
        return dict(http.get("/v1/capacidades", headers=headers).raise_for_status().json())
    if comando == "identidade":
        info = http.get("/v1/quem-sou", headers=headers).raise_for_status().json()
        return {"papel": info["papel"]}
    if comando == "consultar" and valor:
        if not valor.isascii() or not valor.replace("-", "").replace(".", "").isdigit():
            raise ErroGuia("Informe o número CNJ com ou sem pontuação.")
        ficha = http.get(f"/v1/entidades/{valor}", headers=headers).raise_for_status().json()
        return {"tipos": ficha["tipos"], "registros": len(ficha["registros"])}
    if comando == "enviar" and valor:
        try:
            item = json.loads(Path(valor).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ErroGuia("Confira o arquivo JSON de captura.") from exc
        if not isinstance(item, dict) or not {"chave", "conteudo"} <= item.keys():
            raise ErroGuia("Informe um objeto JSON com chave e conteudo.")
        recebido = http.post("/v1/brutos", json=item, headers=headers).raise_for_status().json()
        return {
            "id": recebido["id"],
            "status": recebido["status"],
            "etiquetas_ignoradas": bool(recebido.get("etiquetas_ignoradas")),
        }
    if comando != "ferramentas":
        raise ErroGuia("Confira o comando e os argumentos.")

    headers["Accept"] = "application/json, text/event-stream"

    def rpc(metodo: str, params: dict[str, Any], numero: int | None) -> dict[str, Any]:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": metodo, "params": params}
        if numero is not None:
            msg["id"] = numero
        res = http.post("/mcp", json=msg, headers=headers).raise_for_status()
        if numero is None:
            return {}
        resposta = res.json()
        if "error" in resposta or resposta.get("id") != numero:
            raise ErroGuia("Falha MCP. Confira o protocolo e o perfil.")
        return dict(resposta["result"])

    inicio = rpc(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "guia-datalake", "version": "1.0"},
        },
        1,
    )
    headers["MCP-Protocol-Version"] = inicio["protocolVersion"]
    rpc("notifications/initialized", {}, None)
    lista = rpc("tools/list", {}, 2)
    return {"ferramentas": [t["name"] for t in lista["tools"]]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Use uma origem confiável e DATALAKE_TOKEN.")
    parser.add_argument("url", help="Origem HTTPS ou HTTP local")
    sub = parser.add_subparsers(dest="comando")
    sub.add_parser("descobrir", help="Lista rotas públicas e autenticadas sem usar token")
    sub.add_parser("capacidades", help="Ferramentas e restrições do token atual")
    sub.add_parser("identidade", help="Confere o perfil autenticado")
    sub.add_parser("ferramentas", help="Negocia MCP e lista ferramentas sem executá-las")
    sub.add_parser("consultar", help="Resume uma ficha sem imprimir dados pessoais").add_argument(
        "cnj"
    )
    sub.add_parser("enviar", help="GRAVA uma captura real na instância").add_argument("arquivo")
    args = parser.parse_args(argv)
    try:
        url = httpx.URL(args.url)
        local = url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.host
            or (url.scheme != "https" and not local)
            or url.userinfo
            or url.raw_path != b"/"
            or url.fragment
        ):
            raise ErroGuia("Use uma origem HTTPS sem caminho ou HTTP em localhost.")
        with httpx.Client(base_url=url, timeout=20, follow_redirects=False) as http:
            resultado = executar(
                http,
                args.comando or "descobrir",
                getattr(args, "cnj", None) or getattr(args, "arquivo", None),
                os.getenv("DATALAKE_TOKEN", ""),
            )
    except ErroGuia as exc:
        erro = str(exc)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        dicas = {
            401: "Confira o token e a validade.",
            403: "Confira as permissões do perfil.",
            404: "Confira a rota, o escopo e se a ficha já foi publicada.",
            422: "Confira os campos no OpenAPI.",
            429: "Aguarde antes de tentar novamente.",
        }
        erro = f"HTTP {status}. " + dicas.get(status, "Confira a URL e o estado do serviço.")
    except (httpx.RequestError, httpx.InvalidURL):
        erro = "Falha de conexão. Confira o serviço e verifique o recebimento antes de reenviar."
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        erro = "Confira a origem HTTPS, o token, os argumentos e o formato JSON."
    else:
        print(json.dumps(resultado, ensure_ascii=False))
        return 0
    print(json.dumps({"erro": erro}, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
