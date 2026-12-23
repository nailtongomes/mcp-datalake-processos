"""Retorno de um classificador com IA, que roda fora do serviço (``ia:<cnj>:classificacao``).

``{"numero_processo", "produto", "valor_causa_referencia", ..., "trecho_fonte", "confianca",
"campos": [{"campo", "valor", "trecho", "confianca"}], "indicadores": [...]}``. Tudo é opcional,
menos ter alguma coisa. Aceita também uma lista com um só objeto e número escrito como texto
("15.940,00"). Quem decide o que entra na ficha é a consolidação (D-152).
"""

import json
import re

TIPO = "classificacao"
VERSAO = 1
FORMATOS = ("json",)

_VALORES = (
    "valor_causa_referencia",
    "valor_condenacao_sentenca",
    "valor_peticao_execucao",
    "valor_pedido_restituicao",
)
_TEXTOS = (
    "numero_processo",
    "produto",
    "fonte_produto",
    "trecho_fonte",
    "motivo_flag",
    "gerado_em",
    "modelo",
)
_CONTEUDO = ("produto", "motivo_flag", "campos", "indicadores", *_VALORES)
_CONFIANCA = {"alta": "alta", "alto": "alta", "media": "media", "média": "media", "medio": "media"}
_CONFIANCA |= {"médio": "media", "baixa": "baixa", "baixo": "baixa"}


def _ler(item):
    try:
        d = json.loads(item)
    except ValueError:
        return None
    if isinstance(d, list) and len(d) == 1:
        d = d[0]
    return d if isinstance(d, dict) else None


def reconhece(item):
    d = _ler(item)
    if d is None or "partes" in d or "movimentos" in d:
        return False
    return any(d.get(c) not in (None, "", []) for c in _CONTEUDO)


def _texto(valor):
    return " ".join(str(valor).split()) if valor not in (None, "") else None


def _numero(valor):
    if isinstance(valor, bool) or valor in (None, ""):
        return None
    if isinstance(valor, int | float):
        return float(valor)
    solto = str(valor).replace("R$", "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})*,\d{2}|\d+,\d{2}", solto):
        return float(solto.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d+(\.\d{1,2})?", solto):
        return float(solto)
    raise ValueError(f"valor que não é número: {valor!r}")


def _confianca(valor):
    if valor in (None, ""):
        return None
    if (dita := _CONFIANCA.get(str(valor).strip().lower())) is None:
        raise ValueError(f"confianca: use alta, media ou baixa (veio {valor!r})")
    return dita


def _itens(lista, nome, extras=()):
    saida = []
    for i in lista or []:
        novo = {nome: _texto(i.get(nome)), "valor": i.get("valor")}
        for campo in ("trecho", "motivo", "documento", *extras):
            if valor := _texto(i.get(campo)):
                novo[campo] = valor
        if dita := _confianca(i.get("confianca")):
            novo["confianca"] = dita
        saida.append(novo)
    return saida


def extrai(item):
    d = _ler(item)
    saida = {c: v for c in _TEXTOS if (v := _texto(d.get(c)))}
    saida |= {c: v for c in _VALORES if (v := _numero(d.get(c))) is not None}
    if dita := _confianca(d.get("confianca")):
        saida["confianca"] = dita
    if campos := _itens(d.get("campos"), "campo"):
        saida["campos"] = campos
    if indicadores := _itens(d.get("indicadores"), "indicador", ("data",)):
        saida["indicadores"] = indicadores
    return saida
