"""O que um script resolve não precisa de IA: uma função por pergunta, com o nome dela.

uv run .datalake/datalake.py trabalho rodar revisao_acme responder.py
"""

import re

ACORDO = re.compile(r"homolog\w+ (?:o|do|de)?\s*(?:acordo|transação)", re.I)


def houve_acordo(caso):
    """Devolve o valor e o trecho que comprova. ``None`` quer dizer: li e não consta."""
    for item in caso.andamentos + caso.publicacoes:
        if ACORDO.search(item["texto"]):
            return True, item["texto"][:500]
    return False
