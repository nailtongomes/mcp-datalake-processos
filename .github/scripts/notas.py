"""As notas de uma versão, tiradas de ``docs/versoes.md`` (D-174).

Uso: ``python3 .github/scripts/notas.py 0.21.0 notas.md`` grava o texto e imprime o título.
Sem a versão no arquivo, sai com 1.
"""

import re
import sys
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parents[2] / "docs" / "versoes.md"
REPOSITORIO = "https://github.com/nailtongomes/mcp-datalake-processos/blob"


def notas(texto: str, versao: str) -> tuple[str, str] | None:
    achado = re.search(
        rf"^## {re.escape(versao)}(?= |$)(.*?)$(.*?)(?=^## \d|\Z)", texto, re.M | re.S
    )
    if achado is None:
        return None
    # Na release os links relativos não abrem: apontam para o arquivo daquela versão.
    corpo = re.sub(
        r"\]\((?!https?:|#)(\.\./)?([^)]+)\)",
        lambda m: f"]({REPOSITORIO}/v{versao}/{'' if m[1] else 'docs/'}{m[2]})",
        achado[2],
    )
    corpo = re.sub(r"^#(#+ )", r"\1", corpo, flags=re.M)
    return f"v{versao}{achado[1]}", corpo.strip() + "\n"


if __name__ == "__main__":
    resultado = notas(ARQUIVO.read_text(encoding="utf-8"), sys.argv[1])
    if resultado is None:
        sys.exit(1)
    Path(sys.argv[2]).write_text(resultado[1], encoding="utf-8")
    print(resultado[0])
