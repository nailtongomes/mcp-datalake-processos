"""Capturas em JSON do fluxo JusBR + DJEN + autos (n8n), inteiras ou em pedaços.

Formas reconhecidas (todas viram fragmentos, D-18):

- consolidado: ``{"numero_processo", "dados_processo"?, "publicacoes"?, "peticao_inicial"?}``
  -> capa e movimentação (fonte ``jusbr``), publicações (``djen``), petição inicial (``autos``);
- processo solto: o próprio ``dados_processo`` (tem ``partes`` e ``movimentos``) -> capa e
  movimentação (``jusbr``);
- publicações soltas: uma publicação ou uma lista delas (``texto`` + campos do DJEN) ->
  publicações (``djen``);
- (v2) captura JusBR por processo: ``{"processo": {"numero_cnj", ...}, "partes", "movimentos",
  "documentos", "peticao_inicial", "publicacoes", "coletado_em"}`` -> capa (datada pela
  coleta), movimentação e índice de documentos (``jusbr``), petição (``autos``), publicações;
- (v2) item cru do DJEN (resposta da API de comunicações: um item, uma lista ou ``{"items"}``)
  -> publicações (``djen``) com advogados, OAB, destinatários e link;
- (v3) resposta crua da API do PDPJ/JusBR: ``[{"numeroProcesso", "siglaTribunal",
  "tramitacaoAtual", "tramitacoes"}]`` -> capa (da tramitação atual, datada pelo andamento mais
  recente, porque a resposta não diz quando foi consultada), movimentação de todas as
  tramitações (com o ``grau`` de cada uma; processo migrado de sistema traz duas) e índice de
  documentos (``jusbr``).

(v5) Capa, movimentação e documentos levam a fonte do envio (``pdpj:<cnj>:captura`` vira
``pdpj``), não mais ``jusbr`` fixo: duas fontes não se sobrescrevem. Pelo n8n (transporte), vale
a fonte do formato: ``pdpj`` para a resposta crua do PDPJ, ``jusbr`` para as outras.

Publicação vinda de caminhos diferentes (resumo do n8n ou item cru do DJEN) recebe o mesmo
``id`` (hash do texto sem HTML), para virar um item só na coleção.

Sujeira conhecida e tratada: campos vazios (``""``), comarca ``JurisdicaoLocal#0001``,
documento ``"CPF 00000000191"``, publicações repetidas, andamentos repetidos no mesmo segundo,
petição truncada pelo pipeline (``[TRUNCADO PELO PIPELINE...]``), petição sem texto
(``texto: null``: não vira registro vazio; o índice de documentos mostra que ela existe),
texto UTF-8 gravado como GBK por algum dump (``"C铆vel"`` volta a ser ``"Cível"``).

(v10) O mesmo andamento em duas tramitações do mesmo grau vira um só também quando o sistema novo
prefixa o texto do antigo (PJe migrado para o eproc); fica a descrição mais completa. Advogado
listado entre os destinatários do DJEN não vira parte.

(v11) O texto da petição inicial sai sem o ruído do OCR, com início e fim quando é longo, e a peça
aparece na lista de arquivos da ficha (D-151).

(v12) A resposta do PDPJ diz em que sistema cada tramitação corre (``sistemaProcessual``, ou o
código da fonte no Codex): vira o endereço do processo naquele sistema, com o último andamento.
Quando o processo foi migrado (o PJe passou para o eproc), a tramitação que ficou para trás leva
``migrado_em`` e não dá mais a capa, mesmo que a resposta ainda a chame de atual (D-274).

(v15) Resposta do PDPJ sem órgão julgador ou sem partes não perde mais a capa: a classe e o resto
valem, e o que a origem não trouxe aparece em "O que falta".

(v16) Item do DJEN que o diário cancelou leva ``cancelada``, e a capa não sai dele.

(v18) Processo com 1º e 2º grau: quem é autor e quem é réu vem do 1º grau. No recurso, o polo é de
quem recorreu, e às vezes todos vêm como ``ATIVO``; dali só entra quem falta. O item da consulta por
CPF, CNPJ, nome ou OAB traz o órgão na própria tramitação, e também é lido. ``INCONSISTENTE``, que
a origem escreve no lugar do nome, é falta de informação (D-343).

(v4) Documentos guardam os ids em cada sistema (``ids``: origem, codex) e os links estáveis
(``links``: binário, texto) para o robô ir direto ao arquivo. Parâmetro de sessão em link
(``jsessionid``, ``token``, assinatura...) é removido: expira e é credencial.
"""

import hashlib
import html
import json
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TIPO = "captura"
VERSAO = 18
FORMATOS = ("json",)
MOTORES = ("jusbr", "n8n")

_SECOES = ("dados_processo", "publicacoes", "peticao_inicial")
_CAMPOS_PUB = {
    "data_disponibilizacao",
    "tipo_comunicacao",
    "tipo_documento",
    "nome_classe",
    "nome_orgao",
    "texto",
    "numero_processo",
    "tribunal",
}
_POLOS = {"ATIVO": "ativo", "PASSIVO": "passivo"}
_OPOSTO = {"ATIVO": "PASSIVO", "PASSIVO": "ATIVO"}
_DOC = re.compile(r"^\s*(CPF|CNPJ)?\s*([\d./-]+)\s*$", re.I)
_DATA = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_DATA_BR = re.compile(r"^(\d{2})/(\d{2})/(\d{4})")
_OAB = re.compile(r"OAB\s*[/-]?\s*([A-Z]{2})\s*[-–]?\s*(\d[\d.]{2,9}\d)")
_BLOCOS = re.compile(r"<(style|script|head|title)\b[^>]*>.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_TAGS = re.compile(r"<[^<>]+>")
_MIMES = {
    "PDF": "application/pdf",
    "HTML": "text/html",
    "TXT": "text/plain",
    "TEXT": "text/plain",
}


def _eh_pdpj(x):
    return (
        isinstance(x, dict)
        and "numeroProcesso" in x
        and (isinstance(x.get("tramitacaoAtual"), dict) or isinstance(x.get("tramitacoes"), list))
    )


def _itens_pdpj(d):
    itens = d if isinstance(d, list) else [d]
    return itens if itens and all(_eh_pdpj(x) for x in itens) else None


def _eh_djen(x):
    return isinstance(x, dict) and "siglaTribunal" in x and "texto" in x


def _itens_djen(d):
    if isinstance(d, dict) and isinstance(d.get("items"), list):
        d = d["items"]
    itens = d if isinstance(d, list) else [d]
    return itens if itens and all(_eh_djen(x) for x in itens) else None


def _eh_publicacao(x):
    return (
        isinstance(x, dict)
        and "texto" in x
        and "data_disponibilizacao" in x
        and set(x) <= _CAMPOS_PUB
    )


def _forma(d):
    processo = d.get("processo") if isinstance(d, dict) else None
    if isinstance(processo, dict) and processo.get("numero_cnj"):
        return "jusbr_v2"
    if _itens_pdpj(d):
        return "pdpj"
    if _vazia(d) or _itens_djen(d):
        return "djen"
    if isinstance(d, dict) and "numero_processo" in d and any(k in d for k in _SECOES):
        return "consolidado"
    if isinstance(d, dict) and "partes" in d and "movimentos" in d and "numero_processo" in d:
        return "processo"
    if isinstance(d, list) and d and all(_eh_publicacao(x) for x in d):
        return "publicacoes"
    if _eh_publicacao(d):
        return "publicacoes"
    return None


def _vazia(d):
    return (
        isinstance(d, dict)
        and d.get("status") == "success"
        and type(d.get("count")) is int
        and d["count"] == 0
        and d.get("items") == []
    )


def reconhece(item):
    try:
        return _forma(json.loads(item)) is not None
    except ValueError:
        return False


def _sem_mojibake(texto):
    """UTF-8 lido como GBK por algum dump ("C铆vel"): desfaz quando a volta é exata."""
    if not any("\u3000" <= c <= "\u9fff" for c in texto):
        return texto
    try:
        return texto.encode("gbk").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return texto


def _texto(valor):
    return " ".join(_sem_mojibake(str(valor or "")).split())


def _sem_html(valor):
    return _texto(html.unescape(_TAGS.sub(" ", _BLOCOS.sub(" ", str(valor or "")))))


_LIMITE = 50_000  # caracteres do texto limpo; o bruto guarda a íntegra
_MARCA = " [... TRECHO TRUNCADO: {} caracteres no meio; íntegra na captura original ...] "


def _recortado(texto):
    """Começo e fim de um texto enorme: o dispositivo fica no fim, o cabeçalho no começo."""
    if len(texto) <= _LIMITE:
        return texto
    metade = (_LIMITE - len(_MARCA) - 12) // 2
    return texto[:metade] + _MARCA.format(len(texto) - 2 * metade) + texto[-metade:]


def _mime(valor):
    """``APPLICATION_PDF`` ou ``PDF`` -> ``application/pdf``; o que já é mídia fica como veio."""
    valor = _texto(valor)
    if not valor or "/" in valor:
        return valor.lower() or None
    chave = valor.upper()
    if chave in _MIMES:
        return _MIMES[chave]
    familia, _, resto = chave.partition("_")
    if familia in ("APPLICATION", "TEXT", "IMAGE", "AUDIO", "VIDEO") and resto:
        return f"{familia}/{resto}".lower().replace("_", "-")
    return valor


def _ou_nada(valor):
    valor = _texto(valor)
    return valor or None


def _hash(prefixo, *partes):
    base = "|".join(partes)
    return prefixo + hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def _data(valor):
    valor = _texto(valor)
    if m := _DATA.match(valor):
        return m.group(1)
    if m := _DATA_BR.match(valor):
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return None


_OAB_NUM = re.compile(r"^([A-Z]{2})(\d{1,7}[A-Z]?)$|^(\d{1,7}[A-Z]?)([A-Z]{2})$")
_PREFIXO_OAB = re.compile(r"\s*[-–(,]?\s*\(?OAB\b.*$", re.IGNORECASE)


def _norm_oab(uf, numero):
    """``RN`` + ``12.345`` -> ``RN12345`` (zeros à esquerda ficam; a chave da pessoa os tira)."""
    uf = _texto(uf).upper()
    num = re.sub(r"[^\dA-Z]", "", _texto(numero).upper())
    oab = f"{uf}{num}"
    return oab if re.match(r"^[A-Z]{2}\d{1,7}[A-Z]?$", oab) else None


def _oab_solta(valor):
    """OAB em texto (``RN12345``, ``12.345/RN``, ``OAB/RN 12.345``) ou lista/objeto do PDPJ."""
    if isinstance(valor, list):
        return next((o for o in map(_oab_solta, valor) if o), None)
    if isinstance(valor, dict):
        uf = valor.get("uf") or valor.get("estado") or valor.get("uf_oab")
        numero = valor.get("numero") or valor.get("inscricao") or valor.get("numero_oab")
        return _norm_oab(uf, numero) if uf and numero else None
    texto = _texto(valor).upper()
    if not texto:
        return None
    if m := _OAB.search(texto if "OAB" in texto else f"OAB/{texto}"):
        return _norm_oab(m.group(1), m.group(2))
    compacto = re.sub(r"[\s./-]", "", texto.replace("OAB", ""))
    if m := _OAB_NUM.match(compacto):
        return _norm_oab(m.group(1) or m.group(4), m.group(2) or m.group(3))
    return None


def _advogado(a):
    """Advogado como texto (``Nome - OAB/RN 12345``) ou objeto; a OAB sai do nome."""
    if isinstance(a, str):
        texto = _texto(a)
        oab = _oab_solta(texto) if "OAB" in texto.upper() else None
        nome = _texto(_PREFIXO_OAB.sub("", texto)) if oab else texto
        return {"nome": nome, "oab": oab} if len(nome) >= 2 else None
    if not isinstance(a, dict) or len(_texto(a.get("nome"))) < 2:
        return None
    oab = _oab_solta(a.get("oab"))
    if not oab and a.get("numero_oab") and a.get("uf_oab"):
        oab = _norm_oab(a["uf_oab"], a["numero_oab"])
    return {"nome": _texto(a["nome"]), "oab": oab}


def _cpf(valor):
    """Só com o dígito verificador certo. O Jus.br manda como número: o zero da frente some."""
    d = re.sub(r"\D", "", str(valor or "")).zfill(11)
    if len(d) != 11 or d == d[0] * 11:
        return None
    for n in (9, 10):
        resto = sum(int(c) * (n + 1 - i) for i, c in enumerate(d[:n])) * 10 % 11 % 10
        if resto != int(d[n]):
            return None
    return d


def _advogado_da_parte(a):
    """O CPF só liga o advogado à OAB que a publicação traz: a ficha não o mostra."""
    adv = _advogado(a)
    if adv and isinstance(a, dict) and (cpf := _cpf(a.get("cpf"))):
        adv["cpf"] = cpf
    return adv


def _parte(p):
    documento, tipo_doc = None, None
    if m := _DOC.match(str(p.get("documento") or "")):
        documento = re.sub(r"\D", "", m.group(2)) or None
        if documento:
            declarado = m.group(1) or p.get("documento_tipo")
            tipo_doc = (declarado or ("CPF" if len(documento) == 11 else "CNPJ")).lower()
    advogados = [a for a in map(_advogado_da_parte, p.get("advogados") or []) if a]
    return {
        "polo": _POLOS.get(str(p.get("polo") or "").upper(), "outros"),
        "nome": _texto(p.get("nome")),
        "papel": _ou_nada(p.get("papel")),
        "documento": documento,
        "tipo_documento": tipo_doc if tipo_doc in ("cpf", "cnpj") else None,
        "advogados": sorted(advogados, key=lambda a: a["nome"]),
    }


def _capa(dp):
    comarca = _ou_nada(dp.get("comarca"))
    if comarca and "#" in comarca:  # "JurisdicaoLocal#0001": código interno, não é comarca
        comarca = None
    valor = dp.get("valor_acao")
    assuntos = dp.get("assuntos")
    if not isinstance(assuntos, list):
        assuntos = [dp.get("assunto")]
    assuntos = [a for a in (_ou_nada(x) for x in assuntos) if a and len(a) >= 2]
    capa = {
        "numero": dp["numero_processo"],
        "tribunal": _ou_nada(dp.get("tribunal")),
        "classe": _texto(dp.get("classe") or dp.get("classe_cnj_bruta")),
        "assuntos": assuntos,
        "orgao_julgador": _texto(dp.get("orgao_julgador")),
        "comarca": comarca,
        "grau": _ou_nada(dp.get("grau")),
        "data_distribuicao": _data(dp.get("data_ajuizamento")),
        # Há origem que guarda em precisão simples: 42939.42 chega como 42939.421875.
        "valor_causa": round(float(valor), 2) if isinstance(valor, int | float) else None,
        "partes": sorted(
            (_parte(p) for p in dp.get("partes") or [] if _texto(p.get("nome"))),
            key=lambda p: (p["polo"], p["nome"]),
        ),
    }
    if consultado := _ou_nada(dp.get("consultado_em")):
        capa["consultado_em"] = consultado  # data da foto: a classe mais recente vence (D-22)
    return capa


def _movimentos(numero, movimentos, grau=None, segundos=False):
    vistos = {}
    saida = []
    for m in movimentos or []:
        data_hora = _texto(m.get("dataHora") or m.get("data_hora"))
        if segundos:
            data_hora = data_hora[:19]
        descricao = _texto(m.get("descricao"))
        if not data_hora or not descricao:
            continue
        base = (data_hora, descricao.casefold())
        vistos[base] = vistos.get(base, 0) + 1
        mov = {
            "id": _hash("m", *base, str(vistos[base])),
            "data_hora": data_hora,
            "descricao": descricao,
        }
        if tipo := _nome(m.get("tipo")):
            mov["tipo"] = tipo
        if doc := _texto(m.get("idDocumento") or m.get("id_documento")):
            mov["id_documento"] = doc
        if isinstance(juiz := m.get("magistrado"), dict) and len(_texto(juiz.get("nome"))) >= 3:
            mov["magistrado"] = _texto(juiz["nome"])  # o CPF que vem junto não sai
        if grau:
            mov["grau"] = grau
        saida.append(mov)
    saida.sort(key=lambda x: (x["data_hora"], x["id"]))
    return {"numero_processo": numero, "movimentos": saida} if saida else None


def _chave_nome(nome):
    """Nome sem acento, caixa e espaço repetido: o mesmo advogado sai escrito de dois jeitos."""
    solto = unicodedata.normalize("NFKD", str(nome or ""))
    return " ".join("".join(c for c in solto if not unicodedata.combining(c)).casefold().split())


def _nomes_de_advogado(itens):
    """Quem aparece como advogado em qualquer publicação do lote. O DJEN também os lista entre os
    destinatários, até com polo, e advogado não é parte."""
    return {
        _chave_nome(a["advogado"].get("nome"))
        for i in itens
        for a in i.get("destinatarioadvogados") or []
        if isinstance(a, dict) and isinstance(a.get("advogado"), dict)
    }


def _partes_djen(p, advogados):
    vistas = {}
    for d in p.get("destinatarios") or []:
        nome = _texto(d.get("nome"))
        polo = {"A": "ativo", "P": "passivo"}.get(_texto(d.get("polo")).upper(), "outros")
        if len(nome) >= 2 and _chave_nome(nome) not in advogados:
            vistas.setdefault(nome.casefold(), {"nome": nome, "polo": polo})
    return list(vistas.values())


def _completar(atual, outra):
    """A mesma publicação para outro destinatário: junta quem falta."""
    for campo in ("destinatarios", "partes", "advogados"):
        for x in outra.get(campo) or []:
            if x not in atual.setdefault(campo, []):
                atual[campo].append(x)
    return atual


def _cancelada(i):
    """O diário tirou a publicação do ar. Só aparece quando é verdade: o que a leu antes do
    cancelamento não o desfaz ao chegar de novo."""
    dia = str(i.get("data_cancelamento") or "")[:10]
    motivo = " ".join(str(i.get("motivo_cancelamento") or "").split())[:500]
    if i.get("ativo") is not False and not dia and not motivo:
        return {}
    em = dia if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dia) else None
    return {"cancelada": {"em": em, "motivo": motivo or None}}


def _publicacoes(numero, itens, tribunal=None):
    unicas = {}
    nomes_adv = _nomes_de_advogado(p for p in itens or [] if isinstance(p, dict))
    for p in itens or []:
        if not isinstance(p, dict):
            continue
        texto = _sem_html(p.get("texto"))
        if len(texto) < 10:
            continue
        data = _data(p.get("data_disponibilizacao"))
        # O mesmo texto em dias diferentes são duas publicações (o mesmo id do DJEN direto).
        pid = _hash("t", *([data] if data else []), texto.casefold())
        texto = _recortado(texto)
        if _eh_djen(p):
            pub = {
                "id": pid,
                "id_origem": _ou_nada(p.get("id")),
                "data_disponibilizacao": _data(p.get("data_disponibilizacao")),
                "tribunal": _ou_nada(p.get("siglaTribunal")) or tribunal,
                "orgao": _ou_nada(p.get("nomeOrgao")),
                "tipo_comunicacao": _ou_nada(p.get("tipoComunicacao")),
                "tipo_documento": _ou_nada(p.get("tipoDocumento")),
                "classe": _ou_nada(p.get("nomeClasse")),
                "texto": texto,
                "destinatarios": [
                    _texto(x.get("nome")) for x in p.get("destinatarios") or [] if x.get("nome")
                ],
                "partes": _partes_djen(p, nomes_adv),
                "advogados": sorted(
                    (
                        a
                        for a in (
                            _advogado(x.get("advogado"))
                            for x in p.get("destinatarioadvogados") or []
                        )
                        if a
                    ),
                    key=lambda a: a["nome"],
                ),
                "link": _ou_nada(p.get("link")),
                **_cancelada(p),
            }
        else:
            pub = {
                "id": pid,
                "id_origem": None,
                "data_disponibilizacao": _data(p.get("data_disponibilizacao")),
                "tribunal": _ou_nada(p.get("tribunal")) or tribunal,
                "orgao": _ou_nada(p.get("nome_orgao")),
                "tipo_comunicacao": _ou_nada(p.get("tipo_comunicacao")),
                "tipo_documento": _ou_nada(p.get("tipo_documento")),
                "classe": _ou_nada(p.get("nome_classe")),
                "texto": texto,
            }
        # A mesma publicação duas vezes na captura: fica a versão com mais campos preenchidos.
        atual = unicas.get(pid)
        if atual is None or sum(1 for v in pub.values() if v) > sum(1 for v in atual.values() if v):
            unicas[pid] = _completar(pub, atual) if atual else pub
        else:
            _completar(atual, pub)
    if not unicas:
        return None
    lista = sorted(unicas.values(), key=lambda x: (x["data_disponibilizacao"] or "", x["id"]))
    return {"numero_processo": numero, "publicacoes": lista}


# --- Texto da petição inicial (igual em autos_peticao_inicial e captura_jusbr_json) ---
_GUARDADO = (30_000, 20_000)  # início e fim: 50 mil caracteres bastam para ler a peça (D-151)
_VALOR = re.compile(r"R\$\s*([\d.]{1,15},\d{2})")
_DA_SE = re.compile(r"(?:d[aá]|atribui)-se\s+[aà]\s+(?:presente\s+)?causa", re.I)
_CAUSA = re.compile(r"valor\s+da\s+causa", re.I)
_OUTRA_FRASE = re.compile(r"\.\s|\bcondena[cç][aã]o\b", re.I)
_OAB_TEXTO = re.compile(
    r"OAB\s*[/-]?\s*([A-Z]{2})\s*[-–]?\s*(?:N[.º°O]*\s*)?(\d[\d.]{2,9}\d)"
    r"|OAB\s*(?:N[.º°O]*\s*)?(\d[\d.]{2,9}\d)\s*[/-]\s*([A-Z]{2})\b"
)
_GRATUIDADE = re.compile(
    r"gratuidade\s+(?:d[aeo]\s+)?(?:justi[cç]a|judici[aá]ria)|justi[cç]a\s+gratuita"
    r"|assist[eê]ncia\s+judici[aá]ria\s+gratuita",
    re.I,
)
_URGENCIA = re.compile(
    r"tutela\s+(?:provis[oó]ria\s+)?(?:de\s+)?(?:urg[eê]ncia|antecipada)"
    r"|antecipa[cç][aã]o\s+d[aeo]s?\s+(?:efeitos\s+d[ae]\s+)?tutela|\bliminar(?:mente)?\b",
    re.I,
)
_PAGINA = re.compile(
    r"\s*(?:[-–—|•]\s*)?\bp[aá]g(?:ina|\.)?\s*(\d{1,4})(?:\s*(?:de|/)\s*(\d{1,4}))?\s*[-–—|•]?\s*$",
    re.I,
)
_ENFEITE = re.compile(r"^[\s_\-=*.·•—–~|]{5,}$")
_CONTATO = re.compile(
    r"@|www\.|https?:|\btel(?:efone)?s?\b|\bfone\b|\bcep\b|\(\d{2}\)\s*\d{4,5}-?\d{4}|^endere[cç]o\b",
    re.I,
)
_SO_NUMERO = re.compile(r"R\$|^[\W\d]+$")
_TRUNCADO = "[TRUNCADO PELO PIPELINE"


def _chave_linha(linha):
    sem = unicodedata.normalize("NFKD", linha.casefold())
    return "".join(c for c in sem if c.isalnum())


def _maiuscula(linha):
    letras = [c for c in linha if c.isalpha()]
    return bool(letras) and sum(c.isupper() for c in letras) > 0.7 * len(letras)


def _continua(anterior, linha):
    """A quebra entre as duas é do papel, não do texto."""
    if not anterior or not linha or anterior[-1] in ".:;!?" or _maiuscula(anterior):
        return False
    if linha[0].islower():
        return True
    return len(anterior) >= 60 and not _maiuscula(linha) and linha[0].isalnum()


def _cabecalhos(linhas, marcadas):
    """Índices do cabeçalho e do rodapé que voltam a cada página (3 vezes ou mais), menos o
    primeiro. Frase que se repete no corpo do texto fica: só sai a linha de contato, de logotipo
    (em maiúsculas), com a paginação, ou colada numa dessas e sem cara de frase."""
    onde = {}
    for i, linha in enumerate(linhas):
        if (chave := _chave_linha(linha)) and not _SO_NUMERO.search(linha):
            onde.setdefault(chave, []).append(i)
    # "Sim" numa tabela volta na linha seguinte; o cabeçalho, só na outra página.
    vezes = [v for v in onde.values() if len(v) >= 3 and v[-1] - v[0] >= 5 * (len(v) - 1)]
    repetidas = {i for v in vezes for i in v}
    certas = {
        i for i in repetidas if i in marcadas or _CONTATO.search(linhas[i]) or _maiuscula(linhas[i])
    }
    frase = {i for i in repetidas if linhas[i][-1] in ".,;:" or linhas[i][0].islower()}
    fila = list(certas)
    while fila:
        i = fila.pop()
        for j in (i - 1, i + 1):
            if j in repetidas and j not in certas and j not in frase:
                certas.add(j)
                fila.append(j)
    return {i for v in vezes if set(v) & certas for i in v[1:] if i in certas}


def _sem_ruido(texto):
    """Tira do OCR o cabeçalho e o rodapé repetidos, a paginação, os traços e as quebras de linha
    do papel. O que se repete fica uma vez: nada some do texto. Devolve também a última página."""
    paginas, linhas, marcadas = 0, [], set()
    for crua in texto.replace("\r", "").replace("\f", "\n").split("\n"):
        linha = " ".join(crua.split())
        if m := _PAGINA.search(linha):
            paginas = max(paginas, int(m.group(1)), int(m.group(2) or 0))
            linha = linha[: m.start()].rstrip(" -–—|•")
            if not linha:
                continue  # o marcador sozinho não separa parágrafos
            marcadas.add(len(linhas))
        if not _ENFEITE.match(linha):
            linhas.append(linha)
    fora = _cabecalhos(linhas, marcadas)
    saida = []
    for i, linha in enumerate(linhas):
        if i in fora:
            continue
        if saida and _continua(saida[-1], linha):
            saida[-1] += linha if saida[-1].endswith("-") else " " + linha
        elif linha or (saida and saida[-1]):
            saida.append(linha)
    return "\n".join(saida).strip(), paginas or None


def _valor_causa(texto):
    """A frase que declara o valor ("dá-se à causa"). Só sem ela, "valor da causa", que também
    aparece em jurisprudência citada: ali o valor tem de estar na mesma frase."""
    corrido = " ".join(texto.split())
    achado = None
    for m in _DA_SE.finditer(corrido):
        if v := _VALOR.search(corrido, m.end(), m.end() + 200):
            achado = v.group(1)
    if achado is None:
        for m in _CAUSA.finditer(corrido):
            v = _VALOR.search(corrido, m.end(), m.end() + 200)
            if v and not _OUTRA_FRASE.search(corrido, m.end(), v.start()):
                achado = v.group(1)
    if achado is None:
        return None
    return float(achado.replace(".", "").replace(",", "."))


def _oabs(texto):
    corrido = " ".join(texto.upper().split())
    achadas = _OAB_TEXTO.findall(corrido)
    return sorted({(a or d) + (b or c).replace(".", "") for a, b, c, d in achadas})


def _pedido(padrao, texto, truncado):
    """Num texto cortado ou curto demais, não achar o pedido não prova que ele não foi feito."""
    return True if padrao.search(texto) else None if truncado or len(texto) < 500 else False


def _inicial(texto, paginas=None, originais=None, truncado=False):
    texto = texto.strip()
    originais = originais if isinstance(originais, int) else len(texto)
    truncado = bool(truncado) or _TRUNCADO in texto
    texto, lidas = _sem_ruido(texto)
    saida = {
        "paginas": paginas if isinstance(paginas, int) else lidas,
        "caracteres_originais": originais,
        "valor_causa": _valor_causa(texto),
        "oabs": _oabs(texto),
        "pedido_gratuidade": _pedido(_GRATUIDADE, texto, truncado),
        "pedido_tutela_urgencia": _pedido(_URGENCIA, texto, truncado),
    }
    comeco, fim = _GUARDADO
    if len(texto) > comeco + fim:
        fora = len(texto) - comeco - fim
        texto = f"{texto[:comeco]}\n\n[… {fora} caracteres do meio omitidos …]\n\n{texto[-fim:]}"
        truncado = True
    return {"texto": texto, "truncado": truncado, **saida}


def _arquivo_inicial(d):
    """A peça na lista de arquivos da ficha: o mesmo ``id`` de quem anexa só o link."""
    paginas, texto = d.get("paginas"), d.get("texto")
    item = {"id": "doc:peticao_inicial", "escopo": "documento", "nome": "Petição inicial"}
    if isinstance(paginas, int):
        item["paginas"] = paginas
    return {**item, "tem_texto": bool(texto), **({"caracteres": len(texto)} if texto else {})}


# --- fim do texto da petição inicial ---


def _peticao(numero, pi, meta):
    texto = str(pi.get("texto") or "").strip()
    if pi.get("status") not in (None, "ok") or len(texto) < 50:
        return None
    saida = _inicial(
        texto, pi.get("paginas"), meta.get("pdf_chars_originais"), meta.get("pdf_truncado")
    )
    return {"numero_processo": numero, **saida, "arquivos": [_arquivo_inicial(saida)]}


_SESSAO = re.compile(
    r"^(jsessionid|sessionid|session|sid|token|access_token|auth|key|apikey|signature|sig"
    r"|expires|x-amz-.*|x-goog-.*|cid|conversationid)$",
    re.I,
)
_NOME_CHAVE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _link_estavel(url):
    url = _texto(url)
    if not url:
        return None
    partes = urlsplit(url)
    if partes.scheme and partes.scheme.lower() not in ("http", "https"):
        return None
    caminho = re.sub(r";jsessionid=[^/?#]*", "", partes.path, flags=re.I)
    query = [(k, v) for k, v in parse_qsl(partes.query, keep_blank_values=True)]
    query = [(k, v) for k, v in query if not _SESSAO.match(k)]
    return urlunsplit((partes.scheme, partes.netloc, caminho, urlencode(query), ""))[:2000]


def _mapa(valor, limpar):
    if not isinstance(valor, dict):
        return {}
    saida = {}
    for k, v in valor.items():
        k = str(k).lower()
        if _NOME_CHAVE.match(k) and (v := limpar(v)):
            saida[k] = v
    return saida


def _documentos(numero, docs):
    saida = {}
    for d in docs or []:
        if not isinstance(d, dict):
            continue
        nome, tipo = _texto(d.get("nome")), _texto(d.get("tipo"))
        ident = _texto(d.get("documento_id") or d.get("id"))
        if not ident and isinstance(d.get("sequencia"), int):
            ident = f"seq{d['sequencia']}"
        if not ident or not (nome or tipo):
            continue
        tamanho_texto = d.get("tamanho_texto")
        tamanho = d.get("tamanho_bytes")
        seq = d.get("sequencia")
        saida[ident[:100]] = {
            "id": ident[:100],
            "sequencia": seq if isinstance(seq, int) else None,
            "nome": nome or tipo,
            "tipo": tipo or nome,
            "data_juntada": _ou_nada(d.get("data_juntada")),
            "sigilo": _ou_nada(d.get("sigilo")),
            "mime": _mime(d.get("mime")),
            "tamanho_bytes": tamanho if isinstance(tamanho, int) and tamanho >= 0 else None,
            "tem_texto": tamanho_texto > 0 if isinstance(tamanho_texto, int) else None,
        }
        ids = _mapa(d.get("ids"), lambda v: _texto(v)[:200] if _texto(v) not in ("", "0") else None)
        links = d.get("links") if isinstance(d.get("links"), dict) else {}
        links = _mapa({**links, "url": d.get("url")}, _link_estavel)
        if ids:
            saida[ident[:100]]["ids"] = ids
        if links:
            saida[ident[:100]]["links"] = links
    if not saida:
        return None
    lista = sorted(saida.values(), key=lambda x: (x["data_juntada"] or "", x["id"]))
    return {"numero_processo": numero, "documentos": lista}


def _jusbr_v2(d):
    proc = d["processo"]
    numero = _texto(proc["numero_cnj"])
    tribunal = _ou_nada(proc.get("tribunal"))
    dp = {
        **proc,
        "numero_processo": numero,
        "partes": d.get("partes"),
        "consultado_em": d.get("coletado_em"),
    }
    fragmentos = []
    if _texto(proc.get("classe")) and _texto(proc.get("orgao_julgador")):
        fragmentos += _da_captura("jusbr", "capa", _capa(dp))
    fragmentos += _da_captura("jusbr", "movimentacao", _movimentos(numero, d.get("movimentos")))
    fragmentos += _da_captura("jusbr", "documentos", _documentos(numero, d.get("documentos")))
    if isinstance(d.get("peticao_inicial"), dict):
        fragmentos += _fragmento(
            "autos", "peticao-inicial", _peticao(numero, d["peticao_inicial"], {})
        )
    fragmentos += _fragmento(
        "djen", "publicacao", _publicacoes(numero, d.get("publicacoes"), tribunal)
    )
    return fragmentos


def _nome(x):
    return _texto(x.get("nome") or x.get("descricao")) if isinstance(x, dict) else _texto(x)


def _lugar(x):
    """O nome do órgão ou da comarca. ``INCONSISTENTE`` é o que a origem põe no que não sabe."""
    nome = _nome(x)
    return "" if nome.upper() == "INCONSISTENTE" else nome


def _ultimo(lista):
    return lista[-1] if isinstance(lista, list) and lista else {}


def _um(x):
    """O último de uma lista, o próprio objeto, ou o nome solto como objeto."""
    x = _ultimo(x) if isinstance(x, list) else x
    return x if isinstance(x, dict) else {"nome": x}


def _parte_pdpj(p):
    docs = [d for d in p.get("documentosPrincipais") or [] if isinstance(d, dict)]
    doc = next((d for d in docs if str(d.get("tipo") or "").upper() in ("CPF", "CNPJ")), {})
    advogados = [
        {
            "nome": r.get("nome"),
            "oab": r.get("oab") or r.get("inscricoesOAB") or r.get("oabs"),
            "cpf": next(
                (
                    c.get("numero")
                    for c in r.get("cadastroReceitaFederal") or []
                    if isinstance(c, dict) and c.get("tipo") == "CPF"
                ),
                None,
            ),
        }
        for r in p.get("representantes") or []
        if isinstance(r, dict) and str(r.get("tipoRepresentacao") or "ADVOGADO") == "ADVOGADO"
    ]
    return {
        "polo": p.get("polo"),
        "nome": p.get("nome"),
        "documento": doc.get("numero"),
        "documento_tipo": doc.get("tipo"),
        "advogados": advogados,
    }


def _chaves(p):
    """O que diz que é a mesma pessoa em duas tramitações: o documento e o nome só com letras."""
    lida = _parte_pdpj(p)
    doc = re.sub(r"\D", "", str(lida["documento"] or "")).lstrip("0")
    nome = re.sub(r"[^a-z0-9]", "", _chave_nome(p.get("nome")))
    return {x for x in (doc and f"{str(lida['documento_tipo']).upper()}:{doc}", nome) if x}


def _partes_pdpj(tramitacoes):
    """As partes com o polo do 1º grau (D-343).

    No recurso o polo é de quem recorreu: o réu que apelou vem como ``ATIVO``. A comparação de quem
    está nas duas diz se o recurso manteve ou inverteu os lados, e por ela entra quem só aparece lá.
    Lado que não dá para saber fica em ``outros``."""
    listas = [
        (_NIVEL.get(_grau(t), "1g"), [p for p in t["partes"] if isinstance(p, dict)])
        for t in tramitacoes
        if isinstance(t.get("partes"), list)
    ]
    listas = sorted((x for x in listas if x[1]), key=lambda x: x[0])
    if not listas:
        return []
    nivel, base = listas[0]
    base = [dict(p) for p in base]
    for outro, partes in listas[1:]:
        if outro == nivel:  # o mesmo grau em dois sistemas: a mesma lista, escrita de outro jeito
            continue
        polos = {c: p.get("polo") for p in base for c in _chaves(p)}
        novas, pares = [], []
        for p in partes:
            antes = next((polos[c] for c in _chaves(p) if c in polos), None)
            if antes is None:
                novas.append(p)
            elif antes in _OPOSTO and p.get("polo") in _OPOSTO:
                pares.append(antes == p["polo"])
        misturou = len(set(pares)) == 2
        if misturou and len({p.get("polo") for p in base}) == 1:
            # O 1º grau pôs todos de um lado só, e o recurso separa: vale a separação.
            if len({p.get("polo") for p in partes} & set(_OPOSTO)) == 2:
                base = [dict(p) for p in partes]
            continue
        for p in novas:
            polo = p.get("polo")
            if not pares or misturou:
                polo = None
            elif not pares[0]:
                polo = _OPOSTO.get(polo)
            base.append({**p, "polo": polo})
    return base


def _documentos_pdpj(docs):
    saida = []
    for d in docs or []:
        if not isinstance(d, dict):
            continue
        arquivo = d.get("arquivo") if isinstance(d.get("arquivo"), dict) else {}
        sigilo = d.get("nivelSigilo")
        saida.append(
            {
                "id": d.get("idOrigem") or d.get("idCodex"),
                "sequencia": d.get("sequencia"),
                "nome": d.get("nome"),
                "tipo": _nome(d.get("tipo")),
                "data_juntada": d.get("dataHoraJuntada"),
                "sigilo": sigilo if isinstance(sigilo, str) else None,
                "mime": arquivo.get("tipo"),
                "tamanho_bytes": arquivo.get("tamanho"),
                "tamanho_texto": arquivo.get("tamanhoTexto"),
                "ids": {
                    "pdpj": d.get("id"),
                    "origem": d.get("idOrigem"),
                    "codex": d.get("idCodex"),
                },
                "links": {"binario": d.get("hrefBinario"), "texto": d.get("hrefTexto")},
            }
        )
    return saida


def _grau(t):
    return _texto((t.get("grau") or {}).get("sigla")) or {
        "PRIMEIRO_GRAU": "G1",
        "SEGUNDO_GRAU": "G2",
        "TURMA_RECURSAL": "TR",
        "SUPERIOR": "SUP",
    }.get(t.get("instancia"))


# ``sistemaProcessual`` da resposta -> como o catálogo de tribunais chama o sistema. A resposta mais
# curta só traz o código da fonte no Codex: aqui, os que já vieram junto com o nome.
_SISTEMAS = {"PJE": "pje", "EPROC": "eproc", "ESAJ": "esaj", "SAJ": "esaj", "PROJUDI": "projudi"}
_SISTEMAS["DCP"] = "dcp"
_CODEX = {102: "pje", 1387: "dcp", 2394: "eproc"}
_NIVEL = {"G1": "1g", "JE": "1g", "G2": "2g", "TR": "2g", "SUP": "3g"}
_DATA_HORA = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
_MIGRADA = re.compile(r"^migrada a tramita[cç][aã]o do processo", re.I)


def _sistema(t):
    dito = re.sub(r"[^A-Z]", "", _texto(t.get("sistemaProcessual")).upper())
    return _SISTEMAS.get(dito) if dito else _CODEX.get(t.get("idFonteDadosCodex"))


def _andamentos(t):
    """``(data, texto)`` da tramitação, do mais antigo ao mais novo."""
    datados = [
        (_texto(m.get("dataHora"))[:19], _texto(m.get("descricao")))
        for m in t.get("movimentos") or []
        if isinstance(m, dict)
    ]
    return sorted((d, texto) for d, texto in datados if _DATA_HORA.match(d))


def _migradas(tramitacoes):
    """Posição -> dia em que a tramitação passou para outro sistema. O andamento da migração
    aparece nos dois: ficou para trás a que não andou depois dele. Se nenhuma andou, é a que não
    está no eproc, para onde os tribunais estão indo."""
    ultimos = [(_andamentos(t) or [("", "")])[-1] for t in tramitacoes]
    lugares = [(_grau(t), _sistema(t)) for t in tramitacoes]
    saida = {}
    for (dia, texto), lugar, i in zip(ultimos, lugares, range(len(lugares)), strict=True):
        if not _MIGRADA.match(texto):
            continue
        seguiu = any(
            grau == lugar[0] and sistema != lugar[1] and not _MIGRADA.match(outro) and quando >= dia
            for (quando, outro), (grau, sistema) in zip(ultimos, lugares, strict=True)
        )
        if seguiu or lugar[1] != "eproc":
            saida[i] = dia
    return saida


def _acessos(numero, tribunal, tramitacoes, migradas):
    acessos = {}
    for i, t in enumerate(tramitacoes):
        sistema, grau, interno = _sistema(t), _grau(t), _texto(t.get("idOrigem"))
        sigla = re.sub(r"[^a-z0-9]", "", _texto(tribunal).lower())
        if not (sistema and grau in _NIVEL and interno and sigla):
            continue
        codigo = f"{sigla}-{_NIVEL[grau]}-{sistema}"
        andamentos = _andamentos(t)
        extras = {"ultimo_andamento": andamentos[-1][0]} if andamentos else {}
        if i in migradas:
            extras["migrado_em"] = migradas[i]
        acessos[f"{codigo}@{grau.lower()}"] = {
            "id": f"{codigo}@{grau.lower()}",
            "sistema": codigo,
            "grau": grau,
            "id_interno": interno[:200],
            **({"extras": extras} if extras else {}),
        }
    return {"numero_processo": numero, "acessos": list(acessos.values())} if acessos else None


def _juntar_tramitacoes(numero, tramitacoes):
    """Andamentos de todas as tramitações, cada um uma vez.

    O mesmo segundo e o mesmo texto em duas tramitações é o mesmo andamento. No mesmo grau, também
    quando um texto contém o outro: o eproc copia o histórico do PJe com um prefixo. Um andamento
    só casa com um da outra tramitação: repetição dentro da mesma continua contando."""
    juntos = {}  # segundo -> andamentos
    for t in tramitacoes:
        bloco = _movimentos(numero, t.get("movimentos"), _grau(t), segundos=True)
        novos = bloco["movimentos"] if bloco else []
        livres = {seg: list(ms) for seg, ms in juntos.items()}
        for igual in (True, False):  # primeiro os idênticos; depois o que sobrou
            sobra = []
            for m in novos:
                candidatos = livres.get(m["data_hora"], [])
                par = next((x for x in candidatos if _mesmo_andamento(x, m, igual)), None)
                if par is None:
                    sobra.append(m)
                    continue
                candidatos[:] = [x for x in candidatos if x is not par]
                maior, menor = sorted((par, m), key=lambda x: -len(x["descricao"]))
                completo = {**menor, **maior}
                par.clear()
                par.update(completo)
            novos = sobra
        for m in novos:
            juntos.setdefault(m["data_hora"], []).append(m)
    lista = [m for ms in juntos.values() for m in ms]
    vistos = {}
    for m in lista:
        base = (m["data_hora"], m["descricao"].casefold())
        vistos[base] = vistos.get(base, 0) + 1
        m["id"] = _hash("m", *base, str(vistos[base]))
    return sorted(lista, key=lambda x: (x["data_hora"], x["id"]))


def _mesmo_andamento(a, b, igual):
    x, y = a["descricao"].casefold(), b["descricao"].casefold()
    return x == y if igual else a.get("grau") == b.get("grau") and (x in y or y in x)


def _pdpj(itens):
    numeros = {_texto(i.get("numeroProcesso")) for i in itens} - {""}
    if len(numeros) != 1:
        raise ValueError(f"esperava um processo na resposta do PDPJ, vieram {len(numeros)}")
    numero = numeros.pop()
    if re.fullmatch(r"\d{20}", numero):
        numero = re.sub(r"(\d{7})(\d{2})(\d{4})(\d)(\d{2})(\d{4})", r"\1-\2.\3.\4.\5.\6", numero)
    tramitacoes = []
    for i in itens:
        if isinstance(i.get("tramitacaoAtual"), dict):
            tramitacoes.append(i["tramitacaoAtual"])
        tramitacoes += [t for t in i.get("tramitacoes") or [] if isinstance(t, dict)]
    migradas = _migradas(tramitacoes)
    vivas = [t for i, t in enumerate(tramitacoes) if i not in migradas] or tramitacoes
    atual = vivas[0] if vivas else {}
    tribunal = itens[0].get("siglaTribunal") or (atual.get("tribunal") or {}).get("sigla")

    lista = _juntar_tramitacoes(numero, tramitacoes)

    fragmentos = []
    classe = _nome(_ultimo(atual.get("classe")))
    distribuicao = _ultimo(atual.get("distribuicao") or atual.get("distribuicoes"))
    local = distribuicao.get("orgaoJulgadorLocal") or {}
    # Na resposta por número, o órgão está na distribuição; no item de busca, na tramitação.
    orgaos = [_um(distribuicao.get("orgaoJulgador")), _um(atual.get("orgaoJulgador"))]
    orgao = next((n for n in map(_lugar, [local, *orgaos]) if n), "")
    lugares = [local.get("jurisdicaoLocal"), *(o.get("jurisdicao") for o in orgaos)]
    comarca = next((n for n in map(_lugar, lugares) if n), "")
    # No recurso o Jus.br costuma mandar 0.0: vale o da outra tramitação, que é o da causa.
    valores = [t.get("valorAcao") for t in (atual, *tramitacoes)]
    valor = next((v for v in valores if v), valores[0])
    if classe:
        dp = {
            "numero_processo": numero,
            "tribunal": tribunal,
            "classe": classe,
            "assuntos": [_nome(a) for a in atual.get("assunto") or []],
            "orgao_julgador": orgao,
            "comarca": comarca or None,
            "grau": _grau(atual),
            "data_ajuizamento": atual.get("dataHoraAjuizamento"),
            "valor_acao": valor,
            "partes": [_parte_pdpj(p) for p in _partes_pdpj(tramitacoes)],
            # A resposta não diz quando foi consultada: o andamento mais recente é a melhor data
            # da "foto" que existe nela (D-22).
            "consultado_em": lista[-1]["data_hora"] if lista else None,
        }
        capa = _capa(dp)
        for campo in ("orgao_julgador", "partes"):  # vazio não é dado: fica em "O que falta"
            if not capa[campo]:
                del capa[campo]
        codigo = _texto(_ultimo(atual.get("classe")).get("codigo"))
        if re.fullmatch(r"\d{1,8}", codigo):
            capa["classe_codigo"] = codigo
        for campo, chave in [
            ("liminar", "tutela_liminar"),
            ("justicaGratuita", "justica_gratuita"),
        ]:
            if isinstance(atual.get(campo), bool):
                capa[chave] = atual[campo]
        nivel = atual.get("nivelSigilo", itens[0].get("nivelSigilo"))
        if type(nivel) is int and nivel >= 0:
            capa["segredo_justica"] = nivel > 0
        relacionados = []
        for rel in atual.get("processosRelacionados") or []:
            cnj = re.sub(r"\D", "", _texto(rel.get("numeroProcesso")))
            if len(cnj) == 20:
                relacionados.append(
                    {
                        "numero": f"{cnj[:7]}-{cnj[7:9]}.{cnj[9:13]}."
                        f"{cnj[13]}.{cnj[14:16]}.{cnj[16:]}",
                        "tipo_relacao": _nome(rel.get("tipoRelacao")),
                        "classe": _nome(rel.get("classe")),
                    }
                )
        if relacionados:
            capa["processos_relacionados"] = relacionados
        fragmentos += _da_captura("pdpj", "capa", capa)
    if lista:
        fragmentos += _da_captura(
            "pdpj", "movimentacao", {"numero_processo": numero, "movimentos": lista}
        )
    fragmentos += _da_captura("pdpj", "acesso", _acessos(numero, tribunal, tramitacoes, migradas))
    documentos = [d for t in tramitacoes for d in _documentos_pdpj(t.get("documentos"))]
    fragmentos += _da_captura("pdpj", "documentos", _documentos(numero, documentos))
    return fragmentos


def _fragmento(fonte, tipo, dados):
    """Pedaço de outro sistema (DJEN, autos): a fonte é fixa."""
    return [{"fonte": fonte, "tipo": tipo, "dados": dados}] if dados else []


def _da_captura(sugerida, tipo, dados):
    """Pedaço do próprio sistema consultado: vale a fonte do envio; a sugerida (pelo formato)
    só quando o envio veio por um transporte como o n8n (D-50)."""
    return [{"fonte_sugerida": sugerida, "tipo": tipo, "dados": dados}] if dados else []


def extrai(item):
    d = json.loads(item)
    if _vazia(d):
        return {"sem_efeito": True}
    forma = _forma(d)
    fragmentos = []
    if forma == "jusbr_v2":
        fragmentos += _jusbr_v2(d)
    elif forma == "pdpj":
        fragmentos += _pdpj(_itens_pdpj(d))
    elif forma == "djen":
        itens = _itens_djen(d)
        numeros = {_texto(i.get("numeroprocessocommascara")) for i in itens} - {""}
        if len(numeros) > 1:
            raise ValueError(f"esperava publicações de um processo, vieram {len(numeros)}")
        numero = numeros.pop() if numeros else None
        fragmentos += _fragmento("djen", "publicacao", _publicacoes(numero, itens))
        itens = [x for x in itens if not _cancelada(x)]
        i = max(itens, key=lambda x: _data(x.get("data_disponibilizacao")) or "", default={})
        if (
            isinstance(d, dict)
            and "items" in d
            and numero
            and i.get("nomeClasse")
            and i.get("nomeOrgao")
        ):
            nomes_adv = _nomes_de_advogado(itens)
            partes = {
                (_texto(x.get("nome")), x.get("polo"))
                for pub in itens
                for x in pub.get("destinatarios") or []
                if x.get("nome") and _chave_nome(x["nome"]) not in nomes_adv
            }
            capa = {
                "numero": numero,
                "classe": _texto(i["nomeClasse"]),
                "orgao_julgador": _texto(i["nomeOrgao"]),
                "tribunal": i.get("siglaTribunal"),
                "partes": [
                    _parte({"nome": nome, "polo": {"A": "ATIVO", "P": "PASSIVO"}.get(polo, polo)})
                    for nome, polo in sorted(partes, key=str)
                ],
            }
            if re.fullmatch(r"\d{1,8}", _texto(i.get("codigoClasse"))):
                capa["classe_codigo"] = _texto(i["codigoClasse"])
            fragmentos += _fragmento("djen", "capa", capa)
        if not fragmentos:
            return {"sem_efeito": True}  # só texto de uma letra: nada a guardar, e não é erro
    elif forma == "consolidado":
        numero = d["numero_processo"]
        tribunal = _ou_nada(d.get("tribunal"))
        dp = d.get("dados_processo")
        if isinstance(dp, dict) and dp:
            dp = {"numero_processo": numero, **dp}
            fragmentos += _da_captura("jusbr", "capa", _capa(dp))
            fragmentos += _da_captura(
                "jusbr", "movimentacao", _movimentos(numero, dp.get("movimentos"))
            )
        fragmentos += _fragmento(
            "djen", "publicacao", _publicacoes(numero, d.get("publicacoes"), tribunal)
        )
        if isinstance(d.get("peticao_inicial"), dict):
            fragmentos += _fragmento(
                "autos",
                "peticao-inicial",
                _peticao(numero, d["peticao_inicial"], d.get("_meta") or {}),
            )
    elif forma == "processo":
        fragmentos += _da_captura("jusbr", "capa", _capa(d))
        fragmentos += _da_captura(
            "jusbr", "movimentacao", _movimentos(d["numero_processo"], d.get("movimentos"))
        )
    else:
        itens = d if isinstance(d, list) else [d]
        numeros = {i.get("numero_processo") for i in itens} - {None, ""}
        numero = numeros.pop() if len(numeros) == 1 else None
        fragmentos += _fragmento("djen", "publicacao", _publicacoes(numero, itens))
    if not fragmentos:
        raise ValueError("captura reconhecida, mas sem nenhum pedaço aproveitável")
    return {"fragmentos": fragmentos}
