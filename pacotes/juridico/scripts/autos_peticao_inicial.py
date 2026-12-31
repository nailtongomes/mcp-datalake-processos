"""Petição inicial (``autos:<cnj>:peticao-inicial``): o texto, o endereço do arquivo ou os dois.

Aceita o texto puro (OCR ou extraído do PDF), o objeto da extração (``{"status", "paginas",
"texto"}``) e o objeto com o arquivo guardado fora da API: ``{"local": "s3://...", "sha256",
"mime", "tamanho", "paginas", "origem", "texto"?}`` (D-151). ``link`` e ``url`` valem como
``local``.

O texto sai sem o ruído do OCR e, se for longo, com o início e o fim: é onde estão a
qualificação, os pedidos, o valor da causa e a assinatura. O resto é lido por quem classifica.
``documento`` é o id, no tribunal, do documento lido como inicial: a ficha mostra qual foi (D-344).
Mesmas regras do ``captura_jusbr_json``: o bloco do texto é igual nos dois, e um teste confere.
"""

import json
import re
import unicodedata

TIPO = "peticao-inicial"
VERSAO = 4
FORMATOS = ("json", "texto")

_LOCAL = re.compile(r"^(https?|s3|file|smb)://\S+$", re.I)
_SHA = re.compile(r"^[0-9a-f]{64}$")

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


def _local(d):
    for campo in ("local", "link", "url", "storage_url"):
        valor = str(d.get(campo) or "").strip()
        if _LOCAL.match(valor):
            return valor[:2000]
    return None


def _ler(item):
    try:
        d = json.loads(item)
    except ValueError:
        return {"texto": item}
    if not isinstance(d, dict) or not isinstance(d.get("texto") or "", str):
        return None
    return d if d.get("texto") or _local(d) else None


def reconhece(item):
    d = _ler(item)
    if d is None or d.get("escopo") or d.get("peca") not in (None, "peticao_inicial"):
        return False
    # Quem envia dizendo que é a inicial não precisa provar pelo tamanho.
    minimo = 1 if d.get("peca") == "peticao_inicial" else 50
    return _local(d) is not None or len(d["texto"].strip()) >= minimo


def _inteiro(*valores):
    return next((v for v in valores if isinstance(v, int) and v >= 0), None)


def extrai(item):
    d = _ler(item)
    if d.get("status") not in (None, "ok"):
        raise ValueError(f"extração do PDF com status {d.get('status')!r}")
    saida = {"truncado": False, "paginas": _inteiro(d.get("paginas"))}
    if texto := (d.get("texto") or "").strip():
        saida = _inicial(texto, d.get("paginas"), d.get("caracteres_originais"), d.get("truncado"))
    arquivo = _arquivo_inicial(saida)
    if local := _local(d):
        arquivo["local"] = local
    sha = str(d.get("sha256") or "").strip().lower()
    if sha:
        if not _SHA.match(sha):
            raise ValueError("sha256 deve ter 64 caracteres hexadecimais")
        arquivo["sha256"] = sha
    if (tamanho := _inteiro(d.get("tamanho"), d.get("tamanho_bytes"))) is not None:
        arquivo["tamanho"] = tamanho
    for campo, valor in (
        ("mime", d.get("mime") or d.get("mime_type")),
        ("origem", d.get("origem")),
        ("documento", d.get("documento")),
    ):
        if valor:
            arquivo[campo] = str(valor)[:100]
    if d.get("numero_processo"):
        saida = {"numero_processo": str(d["numero_processo"]), **saida}
    return {**saida, "arquivos": [arquivo]}
