"""Limite iterativo antes dos decodificadores e validadores recursivos."""

import re

MAX_NIVEIS = 64
MENSAGEM = f"JSON excede o limite de {MAX_NIVEIS} níveis de aninhamento"
_MARCAS = re.compile(rb'["{}\[\]]')


def excessiva(dados: bytes) -> bool:
    if dados.count(b"{") + dados.count(b"[") <= MAX_NIVEIS:
        return False
    # O decodificador JSON também aceita UTF-16 e UTF-32.
    if b"\x00" in dados[:4]:
        dados = dados.replace(b"\x00", b"")
    nivel = 0
    em_texto = False
    for marca in _MARCAS.finditer(dados):
        c = marca[0]
        if c == b'"':
            i = marca.start()
            while i and dados[i - 1] == 92:
                i -= 1
            if (marca.start() - i) % 2 == 0:
                em_texto = not em_texto
        elif not em_texto:
            if c in (b"{", b"["):
                nivel += 1
                if nivel > MAX_NIVEIS:
                    return True
            else:
                nivel = max(0, nivel - 1)
    return False
