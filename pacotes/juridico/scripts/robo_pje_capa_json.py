"""Ficha do robô de capa (PJe e afins), em JSON: capa, endereço e andamentos (D-18, D-31).

Forma: o documento do robô inteiro (``{"chave_busca", "cliente_id", "dados": {...}}``) ou só o
``dados``: ``{"numero_processo", "tribunal": "TJMA-1G-PJE", "link_processo",
"detalhes_capa_processual": "<dl>...</dl>", "polo_ativo": "<table>...", "polo_passivo",
"dados_formatados": {"system_code", "court_level", "people_names", "cover_details",
"advogados", "updates_history", "last_checked_at", ...}}``.

Fragmentos (fonte: a da chave):

- capa: ``cover_details`` primeiro; o que falta vem do ``<dl>`` da capa (segredo de justiça,
  justiça gratuita, tutela/liminar e prioridade só existem lá). Classe e assuntos sem o código
  entre parênteses (``PROCEDIMENTO COMUM CÍVEL (7)`` -> ``PROCEDIMENTO COMUM CÍVEL``, código em
  ``classe_codigo``), para concordar com as outras fontes. Partes de ``people_names`` (ou do
  HTML do polo), com o papel tirado do HTML (``(RECLAMANTE)``) e os advogados ligados pela
  ``parte``; OAB sem espaço nem barra e com os zeros como vieram (``XX00001``); CPF de advogado
  descartado (não é dado do processo).
- acesso: o sistema (``system_code`` em minúsculas: ``tjma-1g-pje``), o grau e o id interno
  (``idProcesso`` do link), com o link sem parâmetro de sessão.
- movimentação: ``updates_history`` e ``linha_tempo_otimizada`` (itens com data e descrição) e o
  último andamento solto; o id é o mesmo hash da captura JusBR, para o mesmo andamento vindo de
  fontes diferentes virar um item só.

``last_checked_at`` (hora local) vira ``consultado_em``: a classe mais recente vence (D-22).
"""

import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TIPO = "captura"
VERSAO = 1
FORMATOS = ("json",)
MOTORES = ("robo-pje", "pje")

_CNJ = re.compile(r"^(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})$")
_CODIGO = re.compile(r"^(.*?)\s*\((\d{1,8})\)\s*$")
_DL = re.compile(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", re.S | re.I)
_TAGS = re.compile(r"<[^>]+>")
_DATA_BR = re.compile(r"^(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?")
_DATA_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?")
_DATA_EXTENSO = re.compile(r"^(\d{1,2})\s+([a-zç]{3})\w*\.?\s+(\d{4})$", re.I)
_MESES = {
    m: i + 1
    for i, m in enumerate(
        ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")
    )
}
_VALOR = re.compile(r"R\$\s*([\d.]{1,15},\d{2})")
_PESSOA = re.compile(r"([^()]+?)\s+-\s+(CPF|CNPJ):\s*([\d./-]+)\s*\(([^)]+)\)", re.I)
_TD = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_OAB = re.compile(r"^([A-Z]{2})(\d{1,7}[A-Z]?)$")
_SESSAO = re.compile(
    r"^(jsessionid|sessionid|session|sid|token|access_token|auth|key|apikey|signature|sig"
    r"|expires|x-amz-.*|x-goog-.*|cid|conversationid)$",
    re.I,
)


def _dados(d):
    if isinstance(d, dict) and isinstance(d.get("dados"), dict):
        d = d["dados"]
    if not isinstance(d, dict):
        return None
    formatados = d.get("dados_formatados")
    numero = d.get("numero_processo") or (formatados or {}).get("case_number")
    tem_capa = isinstance(formatados, dict) or isinstance(d.get("detalhes_capa_processual"), str)
    return d if numero and tem_capa and (d.get("tribunal") or formatados) else None


def reconhece(item):
    try:
        return _dados(json.loads(item)) is not None
    except ValueError:
        return False


def _texto(valor):
    return " ".join(str(valor if valor is not None else "").split())


def _sem_html(valor):
    return _texto(_TAGS.sub(" ", str(valor or "")))


def _ou_nada(valor):
    return _texto(valor) or None


def _cnj(valor):
    m = _CNJ.match(_texto(valor))
    return "{}-{}.{}.{}.{}.{}".format(*m.groups()) if m else None


def _data(valor):
    """``03/12/2026``, ``2026-12-03`` ou ``03 dez 2026`` -> ``2026-12-03``."""
    valor = _texto(valor)
    if m := _DATA_ISO.match(valor):
        return m.group(1)
    if m := _DATA_BR.match(valor):
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    if (m := _DATA_EXTENSO.match(valor)) and m.group(2).lower() in _MESES:
        return f"{m.group(3)}-{_MESES[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    return None


def _data_hora(valor):
    """Data e hora local (``15/12/2026 03:12:53``) -> ``2026-12-15T03:12:53``."""
    valor = _texto(valor)
    if m := _DATA_BR.match(valor):
        dia, mes, ano, h, mi, s = m.groups()
        if h is None:
            return f"{ano}-{mes}-{dia}T00:00:00"
        return f"{ano}-{mes}-{dia}T{h}:{mi}:{s or '00'}"
    if m := _DATA_ISO.match(valor):
        hora = m.group(2) or "00:00:00"
        return f"{m.group(1)}T{hora if len(hora) == 8 else hora + ':00'}"
    return None


def _sim_nao(valor):
    v = _texto(valor).upper()
    return (
        True if v in ("SIM", "S", "TRUE") else False if v in ("NÃO", "NAO", "N", "FALSE") else None
    )


def _sem_codigo(valor):
    """``PROCEDIMENTO COMUM CÍVEL (7)`` -> (``PROCEDIMENTO COMUM CÍVEL``, ``7``)."""
    texto = _texto(valor)
    m = _CODIGO.match(texto)
    return (m.group(1), m.group(2)) if m else (texto, None)


def _dl(html):
    """Pares rótulo -> valor da capa (``<dt>Valor da causa</dt> <dd>R$ 10.000,00</dd>``)."""
    pares = {}
    for rotulo, valor in _DL.findall(str(html or "")):
        chave = _sem_html(rotulo).rstrip("?:").lower()
        itens = re.findall(r"<li>(.*?)</li>", valor, re.S | re.I)
        pares[chave] = [_sem_html(i) for i in itens if _sem_html(i)] if itens else _sem_html(valor)
    return pares


def _valor(valor):
    if isinstance(valor, int | float) and not isinstance(valor, bool):
        return float(valor) if valor >= 0 else None
    if m := _VALOR.search(str(valor or "")):
        return float(m.group(1).replace(".", "").replace(",", "."))
    return None


def _oab(valor):
    oab = re.sub(r"[\s/.-]", "", _texto(valor).upper())
    m = _OAB.match(oab)
    return f"{m.group(1)}{m.group(2)}" if m else None


def _papeis(html):
    """Pessoas do HTML do polo, com o papel (``(RECLAMANTE)``) e os advogados que vêm logo
    depois delas (``NOME - OAB XX0001 - CPF: ... (ADVOGADO)``): serve de papel para quem veio
    de ``people_names`` e de lista inteira quando ela falta."""
    pessoas = []
    celulas = " ) ".join(_sem_html(c) for c in _TD.findall(str(html or "")))
    for nome, tipo, doc, papel in _PESSOA.findall(celulas):
        nome = _texto(nome)
        if papel.upper() == "ADVOGADO":
            if pessoas:
                nome_adv, _, oab = nome.partition(" - OAB ")
                pessoas[-1]["advogados"].append({"nome": _texto(nome_adv), "oab": oab})
            continue
        pessoas.append(
            {"nome": nome, "documento": doc, "tipo": tipo, "papel": papel, "advogados": []}
        )
    return pessoas


def _documento(valor):
    digitos = re.sub(r"\D", "", str(valor or ""))
    if len(digitos) == 11:
        return digitos, "cpf"
    if len(digitos) == 14:
        return digitos, "cnpj"
    return None, None


def _partes(d, f):
    nomes = f.get("people_names") if isinstance(f.get("people_names"), dict) else {}
    advogados = f.get("advogados") if isinstance(f.get("advogados"), dict) else {}
    partes = []
    for polo in ("ativo", "passivo"):
        do_html = _papeis(d.get(f"polo_{polo}"))
        papel = {p["nome"].casefold(): p["papel"] for p in do_html}
        pessoas = nomes.get(f"polo_{polo}") or do_html
        for p in pessoas if isinstance(pessoas, list) else []:
            nome = _texto(p.get("nome")) if isinstance(p, dict) else ""
            if len(nome) < 2:
                continue
            documento, tipo = _documento(p.get("documento"))
            advs = {}
            lista = advogados.get(f"polo_{polo}") if advogados else None
            if lista is None:  # sem a lista formatada: os advogados do HTML, depois da parte
                lista = [
                    {**a, "parte": h["nome"]}
                    for h in do_html
                    if h["nome"].casefold() == nome.casefold()
                    for a in h["advogados"]
                ]
            for a in lista:
                if not isinstance(a, dict) or len(_texto(a.get("nome"))) < 2:
                    continue
                if _texto(a.get("parte")).casefold() not in ("", nome.casefold()):
                    continue
                advs[_texto(a["nome"])] = {"nome": _texto(a["nome"]), "oab": _oab(a.get("oab"))}
            partes.append(
                {
                    "polo": polo,
                    "nome": nome,
                    "papel": _ou_nada(papel.get(nome.casefold())),
                    "documento": documento,
                    "tipo_documento": tipo,
                    "advogados": sorted(advs.values(), key=lambda a: a["nome"]),
                }
            )
    return sorted(partes, key=lambda p: (p["polo"], p["nome"]))


def _grau(f, sistema):
    nivel = f.get("court_level")
    if isinstance(nivel, int) and not isinstance(nivel, bool) and 0 < nivel < 10:
        return f"G{nivel}"
    if m := re.search(r"(?:^|-)([12])g(?:-|$)", sistema):
        return f"G{m.group(1)}"
    return None


def _capa(numero, d, f, sistema):
    cd = f.get("cover_details") if isinstance(f.get("cover_details"), dict) else {}
    dl = _dl(d.get("detalhes_capa_processual"))
    classe, classe_codigo = _sem_codigo(cd.get("classe_judicial") or dl.get("classe judicial"))
    assuntos = cd.get("assunto") or dl.get("assunto") or []
    if isinstance(assuntos, str):
        assuntos = [assuntos]
    assuntos = [a for a in (_sem_codigo(x)[0] for x in assuntos) if len(a) >= 2]
    orgao = _texto(cd.get("orgao_julgador") or dl.get("órgão julgador") or f.get("court_local"))
    partes = _partes(d, f)
    if len(classe) < 2 or len(orgao) < 2 or not partes:
        return None
    prioridades = cd.get("prioridade") or dl.get("prioridade") or []
    if isinstance(prioridades, str):
        prioridades = [] if _sim_nao(prioridades) is False else [prioridades]
    tribunal = sistema.split("-")[0].upper()
    capa = {
        "numero": numero,
        "tribunal": tribunal if re.fullmatch(r"[A-Z0-9]{2,10}", tribunal) else None,
        "classe": classe,
        "classe_codigo": classe_codigo,
        "assuntos": assuntos,
        "orgao_julgador": orgao,
        "comarca": _ou_nada(cd.get("jurisdicao") or dl.get("jurisdição")),
        "grau": _grau(f, sistema),
        "data_distribuicao": _data(
            cd.get("data_distribuicao")
            or f.get("distribution_date")
            or dl.get("última distribuição")
        ),
        "data_autuacao": _data(dl.get("autuação")),
        "valor_causa": _valor(cd.get("valor_causa", dl.get("valor da causa"))),
        "competencia": _ou_nada(cd.get("competencia") or dl.get("competência")),
        "cargo_judicial": _ou_nada(cd.get("cargo_judicial") or dl.get("cargo judicial")),
        "segredo_justica": _sim_nao(dl.get("segredo de justiça")),
        "justica_gratuita": _sim_nao(dl.get("justiça gratuita")),
        "tutela_liminar": _sim_nao(dl.get("tutela/liminar")),
        "prioridades": sorted({_texto(p) for p in prioridades if len(_texto(p)) >= 2}),
        "partes": partes,
    }
    if consultado := _data_hora(f.get("last_checked_at") or d.get("data_extracao_dados")):
        capa["consultado_em"] = consultado
    return capa


def _link(url):
    url = _texto(url)
    p = urlsplit(url)
    if not url or p.scheme.lower() not in ("http", "https"):
        return None
    caminho = re.sub(r";jsessionid=[^/?#]*", "", p.path, flags=re.I)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _SESSAO.match(k)]
    return urlunsplit((p.scheme.lower(), p.netloc, caminho, urlencode(query), ""))[:2000]


def _acesso(numero, d, f, sistema):
    url = _link(f.get("url_to_access") or d.get("link_processo"))
    interno = None
    if url:
        params = {k.lower(): v for k, v in parse_qsl(urlsplit(url).query)}
        interno = _ou_nada(params.get("idprocesso") or params.get("id"))
    if not url and not interno:
        return None
    grau = _grau(f, sistema)
    acesso = {"id": f"{sistema}@{grau.lower()}" if grau else sistema, "sistema": sistema}
    acesso["grau"] = grau
    if interno:
        acesso["id_interno"] = interno[:200]
    if url:
        acesso["url"] = url
    return {"numero_processo": numero, "acessos": [acesso]}


def _hash(prefixo, *partes):
    return prefixo + hashlib.sha256("|".join(partes).encode("utf-8")).hexdigest()[:16]


def _movimentos(numero, d, f, grau):
    """O mesmo andamento nas duas listas do robô (histórico e linha do tempo) conta uma vez;
    repetido de verdade dentro de uma lista (mesmo segundo) conta quantas vezes aparecer."""
    listas = [
        [m for m in f.get("updates_history") or [] if isinstance(m, dict)],
        [m for m in d.get("linha_tempo_otimizada") or [] if isinstance(m, dict)],
    ]
    if _texto(f.get("last_update_desc")) and f.get("last_update_date"):
        listas.append([{"data": f["last_update_date"], "descricao": f["last_update_desc"]}])
    vezes, textos = {}, {}
    for lista in listas:
        contagem = {}
        for m in lista:
            data_hora = _data_hora(
                m.get("data_hora") or m.get("dataHora") or m.get("data") or m.get("date")
            )
            descricao = _texto(
                m.get("descricao") or m.get("desc") or m.get("description") or m.get("texto")
            )
            if not data_hora or len(descricao) < 2:
                continue
            base = (data_hora, descricao.casefold())
            contagem[base] = contagem.get(base, 0) + 1
            textos.setdefault(base, descricao)
        for base, n in contagem.items():
            vezes[base] = max(vezes.get(base, 0), n)
    saida = []
    for base, n in vezes.items():
        for i in range(1, n + 1):
            mov = {"id": _hash("m", *base, str(i)), "data_hora": base[0]}
            mov["descricao"] = textos[base]
            if grau:
                mov["grau"] = grau
            saida.append(mov)
    saida.sort(key=lambda x: (x["data_hora"], x["id"]))
    return {"numero_processo": numero, "movimentos": saida} if saida else None


def extrai(item):
    d = _dados(json.loads(item))
    if d is None:
        raise ValueError("esperava a ficha do robô: numero_processo e capa")
    f = d.get("dados_formatados") if isinstance(d.get("dados_formatados"), dict) else {}
    numero = _cnj(d.get("numero_processo") or f.get("case_number"))
    if numero is None:
        raise ValueError(f"número de processo inválido: {d.get('numero_processo')!r}")
    sistema = re.sub(
        r"[^a-z0-9._-]", "-", _texto(f.get("system_code") or d.get("tribunal")).lower()
    )
    if not re.fullmatch(r"[a-z0-9._-]{1,60}", sistema):
        raise ValueError("sem o código do sistema (system_code ou tribunal)")
    fragmentos = []
    for tipo, dados in (
        ("capa", _capa(numero, d, f, sistema)),
        ("acesso", _acesso(numero, d, f, sistema)),
        ("movimentacao", _movimentos(numero, d, f, _grau(f, sistema))),
    ):
        if dados:
            fragmentos.append({"tipo": tipo, "dados": dados})
    if not fragmentos:
        raise ValueError("nada aproveitável na ficha do robô")
    return {"fragmentos": fragmentos}
