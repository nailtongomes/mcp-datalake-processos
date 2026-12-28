"""Higiene do texto que vem dos tribunais e dos robôs (D-37).

Página de tribunal não é fonte confiável: traz HTML e JavaScript no meio do texto, caracteres
invisíveis, entidades HTML escapadas duas vezes e, às vezes, texto injetado de propósito. Tudo
o que um script extrai passa por aqui antes da validação, igual para todos os scripts e para a
classificação externa. O serviço não confia que cada script faça a sua parte.

O que sai: o mesmo dado com cada texto limpo, e avisos (``caminho: o que foi feito``) que
vão para a auditoria. Instrução embutida em texto ("ignore as instruções anteriores") não tem
como ser removida sem estragar o texto: fica marcada como ``suspeito`` e a ficha avisa o
agente que lê que o conteúdo é de terceiros.
"""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

# Blocos inteiros que nunca são texto: some o conteúdo junto com a tag.
_BLOCO = re.compile(
    r"<\s*(script|style|iframe|object|embed|noscript|template)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.I | re.S,
)
_ABERTURA_SOLTA = re.compile(r"<\s*(script|style|iframe)\b[^>]*>.*\Z", re.I | re.S)
# Só tags HTML conhecidas: "valor < 100", "<fulano@x.com>" e "<NOME DO AUTOR>" num modelo de
# petição ficam como estão.
_NOMES_TAG = (
    "a|abbr|article|b|blockquote|body|br|button|center|code|div|em|font|footer|form|h[1-6]|"
    "head|header|hr|html|i|img|input|label|li|link|meta|nav|ol|option|p|pre|section|select|"
    "small|span|strong|sub|sup|svg|table|tbody|td|textarea|tfoot|th|thead|title|tr|u|ul"
)
_TAG = re.compile(
    rf"<!--.*?-->|<\s*/?\s*(?:{_NOMES_TAG})(?:\s[^<>]*)?/?\s*>",
    re.I | re.S,
)
_INVISIVEIS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_CONTROLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_LINK_PERIGOSO = re.compile(r"^\s*(javascript|vbscript|data)\s*:", re.I)
_EVENTO = re.compile(r"\bon(load|error|click|mouseover|focus)\s*=", re.I)

# Poucas frases, e bem específicas (D-278): petição diz "ignora as regras do edital" e "para que
# aja como determina a lei", e nada disso é recado para uma IA. Marcar à toa ensina a não olhar.
_IA = (
    r"(?:intelig[êe]ncia artificial|modelo de linguagem|language model|chatgpt|(?-i:IA|AI|LLM)|"
    r"assistente (?:de (?-i:IA)|virtual))\b"
)
SUSPEITOS = {
    "instrucao": re.compile(
        r"\b(?:ignor[ea]m?|desconsider[ea]m?|esque[çc]am?|disregard|forget)\b.{0,30}?"
        r"(?:\b(?:instru[çc][õo]es|comandos?|orienta[çc][õo]es|prompts?)\s+(?:que (?:recebeu|lhe)|"
        r"anterior(?:es)?|acima|pr[ée]vi[ao]s|recebid[ao]s?|do sistema|do usu[áa]rio)|"
        r"\b(?:previous|prior|above|system)\s+(?:instructions?|prompts?|rules)|"
        r"\binstructions\s+(?:above|before))\b",
        re.I | re.S,
    ),
    "papel": re.compile(
        r"\b(?:system prompt|prompt do sistema|you are now an?|act as an? \w+ (?:model|assistant)|"
        r"voc[êe] agora [ée] uma?|aja como uma? (?:assistente|modelo|(?-i:IA)))\b",
        re.I,
    ),
    "chamado": re.compile(
        rf"\b(?:aten[çc][ãa]o|car[oa]|prezad[oa])\s*[,:!]?\s*{_IA}\s*[,:!]|"
        rf"\b(?:se voc[êe] [ée]|if you are)\s+(?:uma?|an?)\s+(?:sistema de )?{_IA}",
        re.I,
    ),
}
MAX_AVISOS = 20
# Suspeita de instrução injetada tem cota própria (D-54): numa página de tribunal com dezenas
# de campos com HTML, os avisos de "html" não podem empurrar a suspeita para fora da auditoria.
MAX_SUSPEITOS = 50
# Campo de texto maior que isso é cortado no dado limpo (D-46): uma petição inteira cabe; um
# HTML colado por engano num campo não vira ficha de 5 MB para o agente ler.
MAX_CHARS_CAMPO = 100_000


def limpar_texto(texto: str) -> tuple[str, list[str]]:
    """Devolve o texto limpo e o que foi feito (vazio: nada relevante mudou)."""
    feito: list[str] = []
    for nome, padrao in SUSPEITOS.items():
        if padrao.search(texto):
            feito.append(f"suspeito:{nome}")
    if _LINK_PERIGOSO.match(texto):
        return "", [*feito, "link_perigoso"]
    s = texto
    for _ in range(2):  # a segunda volta pega tag escapada (&lt;script&gt;)
        if "<" in s:
            sem = _ABERTURA_SOLTA.sub("", _BLOCO.sub("", s))
            sem = _TAG.sub("", sem)
            if sem != s:
                if "html" not in feito:
                    feito.append("html")
                s = sem
        if "&" in s:
            s = html.unescape(s)
        if "<" not in s:
            break
    if _EVENTO.search(s) and "html" not in feito:
        feito.append("html")
    sem = _CONTROLE.sub("", s)
    if sem != s:
        feito.append("controle")
        s = sem
    sem = _INVISIVEIS.sub("", s)
    if sem != s:
        feito.append("invisivel")
        s = sem
    s = unicodedata.normalize("NFC", s)
    if s != texto and feito:
        s = s.strip()
    if len(s) > MAX_CHARS_CAMPO:
        s = f"{s[:MAX_CHARS_CAMPO]} […truncado: {len(s)} caracteres]"
        feito.append("truncado")
    return s, feito


def limpar(dados: Any, caminho: str = "") -> tuple[Any, list[str]]:
    """Percorre o dado inteiro. Chaves de dicionário não mudam (o schema cuida delas)."""
    avisos: list[str] = []
    suspeitos: list[str] = []

    def visitar(valor: Any, onde: str) -> Any:
        if isinstance(valor, str):
            limpo, feito = limpar_texto(valor)
            if feito:
                aviso = f"{onde or '(raiz)'}: {', '.join(feito)}"
                if any(f.startswith("suspeito:") for f in feito):
                    if len(suspeitos) < MAX_SUSPEITOS:
                        suspeitos.append(aviso)
                elif len(avisos) < MAX_AVISOS:
                    avisos.append(aviso)
            return limpo
        if isinstance(valor, dict):
            return {k: visitar(v, f"{onde}.{k}" if onde else str(k)) for k, v in valor.items()}
        if isinstance(valor, list):
            return [visitar(v, f"{onde}.{i}" if onde else str(i)) for i, v in enumerate(valor)]
        return valor

    limpo = visitar(dados, caminho)
    return limpo, suspeitos + avisos
