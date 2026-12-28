"""Página que não traz processo nenhum: login, captcha, erro do site, "não encontrado" ou vazia.

Vale para qualquer fonte e tipo. Roda por último, só quando nenhum outro parser reconheceu a
captura, que então é descartada com o motivo, em vez de virar pendência (D-249).

Na dúvida, não reconhece: página com número de processo, com texto longo ou que fale em segredo
de justiça pode ter informação, e segue para a equipe. Layout novo de lixo entra aqui, com a
página de exemplo ao lado.
"""

import json
import re
import unicodedata

from selectolax.lexbor import LexborHTMLParser as HTMLParser

TIPO = "pagina-lixo"
VERSAO = 2
FORMATOS = ("html", "json", "texto")

_CNJ = re.compile(r"\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}")
_INFORMA = re.compile(r"segredo de justica|sigilo|sigiloso")
_CAPTCHA = re.compile(
    r"captcha|nao sou um robo|not a robot|verifi\w+ (?:que|se) voce e humano|"
    r"verify(?:ing)? (?:that )?you are (?:a )?human|just a moment|checking your browser"
)
_LOGIN = re.compile(
    r"sessao (?:foi )?(?:expirad|expirou|invalid)|sua sessao (?:foi |esta )?encerrad|"
    r"session (?:has )?(?:expired|timed out)|"
    r"(?:faca|efetue|realize) (?:o )?(?:seu )?login|usuario nao autenticado|login required|"
    r"requisicao nao autenticada|nao_autenticado|token (?:de acesso )?(?:invalido|expirado)"
)
_ERRO = re.compile(
    r"\b(?:http |status |erro |error )?(?:40[0134589]|429|50[0-4]|52[0-7])\b[ :.-]*"
    r"(?:bad|unauthorized|forbidden|not found|method|request|conflict|too many|internal|"
    r"service|gateway|web server|connection|origin|erro|servico|pagina|acesso)|"
    r"bad gateway|gateway time-?out|service (?:temporarily )?unavailable|internal server error|"
    r"too many requests|erro interno|access denied|acesso negado|request rejected|"
    r"(?:servico|sistema|pagina|site) (?:esta )?(?:temporariamente |momentaneamente )?"
    r"(?:indisponivel|fora do ar|em manutencao)"
)
_NADA = re.compile(
    r"processo (?:(?:n[o.]* ?)?[\d.-]+ )?nao (?:foi )?(?:encontrado|localizado)|"
    r"nenhum (?:processo|registro|resultado) (?:foi )?(?:encontrado|localizado)|"
    r"nao foram (?:encontrados|localizados) (?:processos|registros|resultados)|"
    r"nao encontrou nenhum processo"
)
# (motivo, o que procurar, maior texto em que isso ainda é a página inteira)
_REGRAS = (
    ("captcha", _CAPTCHA, 1500),
    ("login", _LOGIN, 800),
    ("erro_do_site", _ERRO, 800),
    ("nao_encontrado", _NADA, 800),
)
_DE_ERRO = {"error", "erro", "errors", "erros", "message", "mensagem", "detail", "msg"}
_JUNTO_DO_ERRO = {
    *("status", "statuscode", "code", "codigo", "path", "timestamp", "success", "title"),
    *("correlationid", "externalurlservice", "requestid", "traceid"),
}


def _plano(texto):
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(sem_acento.lower().split())


def _por_texto(texto, limite=None):
    if _INFORMA.search(texto):
        return None
    for motivo, padrao, maximo in _REGRAS:
        if len(texto) <= min(maximo, limite or maximo) and padrao.search(texto):
            # "Processo 000… não encontrado" repete o número pesquisado, e só.
            if _CNJ.search(texto) and (motivo != "nao_encontrado" or len(texto) > 300):
                continue
            return motivo
    return None


def _de_html(item):
    pagina = HTMLParser(item)
    titulo = pagina.css_first("title")
    pagina.strip_tags(["script", "style", "noscript"])
    corpo = pagina.body.text(separator=" ") if pagina.body else ""
    texto = _plano(f"{titulo.text() if titulo else ''} {corpo}")
    if not texto:
        # Moldura, imagem ou PDF embutido: o conteúdo está em outro lugar, mas existe.
        return None if pagina.css_first("iframe,frame,embed,object,img,canvas") else "vazia"
    if len(texto) <= 3000 and not _CNJ.search(texto) and not _INFORMA.search(texto):
        if pagina.css_first('input[type="password"]'):
            return "login"
        if pagina.css_first(".g-recaptcha,.h-captcha,#challenge-form,#captcha,#cf-challenge"):
            return "captcha"
    return _por_texto(texto)


def _de_json(d):
    if d in (None, {}, [], ""):
        return "vazia"
    if not isinstance(d, dict):
        return None
    chaves = {str(k).lower() for k, v in d.items() if v not in (None, "", [], {})}
    if not chaves & _DE_ERRO or chaves - _DE_ERRO - _JUNTO_DO_ERRO:
        return None
    # O endereço pedido repete o número do processo, e não é informação sobre ele.
    dito = {k: v for k, v in d.items() if str(k).lower() != "path"}
    texto = _plano(json.dumps(dito, ensure_ascii=False))
    if len(texto) > 800 or _INFORMA.search(texto):
        return None
    return _por_texto(texto) or "erro_do_site"


def _motivo(item):
    texto = item.strip()
    if texto.startswith("<"):
        return _de_html(texto)
    try:
        return _de_json(json.loads(texto))
    except ValueError:
        return _por_texto(_plano(texto), 300)


def reconhece(item):
    return _motivo(item) is not None


def extrai(item):
    return {"lixo": _motivo(item)}
