"""Projeção transitória para parsers e amostras. Nunca substitui o bruto."""

import re

from selectolax.lexbor import LexborHTMLParser

VERSAO = 1


def limpar_html(texto: str) -> str:
    if not texto.lstrip().startswith("<") or not re.search(
        r"<(?:html|body|div|table|form|section|head)\b", texto, re.I
    ):
        return texto
    dom = LexborHTMLParser(texto)
    dom.strip_tags(["script", "style", "link", "meta", "svg"])
    if dom.root is None:
        return texto
    for no in list(dom.root.traverse(include_text=True)):
        if no.tag == "-comment" or (
            no.tag == "input"
            and no.attributes.get("type") == "hidden"
            and any(
                re.search(
                    r"(?:javax\.faces\.ViewState|OpenedState|autoScroll)$",
                    no.attributes.get(k) or "",
                )
                for k in ("name", "id")
            )
        ):
            no.decompose()
        elif no.tag and not no.tag.startswith("-"):
            for k, v in no.attributes.items():
                # Handlers podem ser a única fonte de um id, URL ou chave textual.
                if k == "style" or (
                    (k or "").startswith("on")
                    and re.fullmatch(
                        r"\s*(?:return (?:true|false)|[a-zA-Z_.]+\((?:this|event)?\));?\s*", v or ""
                    )
                ):
                    del no.attrs[k]
    return re.sub(r">[ \t]*[\r\n]\s*<", "><", dom.html or texto)
