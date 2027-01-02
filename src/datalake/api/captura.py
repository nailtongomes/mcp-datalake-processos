# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1", "pypdf>=6,<8"]
# ///
"""Captura na sua máquina, com o seu IP: busca o que falta, roda os coletores e entrega.

    uv run .datalake/datalake.py capturar                 # o que falta: pedidos e vigias
    uv run .datalake/datalake.py capturar --conferir      # só mostra o que faria
    uv run .datalake/datalake.py capturar --repetir 60    # de novo a cada 60 minutos
    uv run .datalake/datalake.py coletar djen --oab RN1234 --desde 2026-01-01   # uma consulta
    uv run .datalake/datalake.py coletar datajud 0801234-12.2024.8.20.0001 --enviar
    uv run .datalake/datalake.py consultar                # as fontes escolhidas, uma a uma

``consultar`` serve para um job, sem pasta ligada. Pede o uv, ou um Python que já tenha as
bibliotecas dos coletores (o do shutup-and-run tem). O que fazer vem do ambiente: DATALAKE_FONTES
(coletores, na ordem: ``djen,apicnj``; vazio são todos), DATALAKE_PROCESSOS (números ou um arquivo
com eles) ou DATALAKE_ETIQUETA (os processos dela), e DATALAKE_DIAS: da etiqueta, só o que não foi
visto nestes dias. Com uma delas no ambiente, nem precisa dizer ``consultar``.

    uv run https://SEU-DATALAKE/captura.py consultar --conferir   # o que faria, sem consultar
    uv run https://SEU-DATALAKE/captura.py consultar

Para testar um rascunho antes de o curador aprovar, diga a versão: ``coletar apicnj@4 NUMERO``.

No Jupyter, na pasta ligada:

    import sys; sys.path.insert(0, ".datalake")
    from captura import coletar, entregar
    df = coletar("djen", ["0801234-12.2024.8.20.0001"])      # um DataFrame, nada é enviado
    df = coletar("djen", oab="RN1234", desde="2026-01-01")
    entregar(df)

O acesso é o da pasta ligada, ou DATALAKE_URL e DATALAKE_TOKEN (papel robo ou ia) no ambiente ou no
``.env``, onde ficam também as credenciais das APIs privadas. Só roda script que o curador pôs em
uso. O que você já tem em arquivos vai por ``olhar`` e ``enviar``, do datalake.py.

Cada captura vai para o disco antes de ser enviada: ``capturas/a-enviar`` e, entregue,
``capturas/enviadas``. Se cair no meio, rode de novo: o que está no disco é enviado e só o que
falta é capturado.
"""

import argparse
import contextlib
import hashlib
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

PASTA = Path("capturas")
EXECUTOR = ["uv", "run", "--quiet", "--no-project"]
TENTATIVAS = 5
POR_LOTE = 250
BYTES_POR_LOTE = 20_000_000
POR_ARQUIVO = 50
POR_COMANDO = 5  # processos por vez: o resultado chega ao disco aos poucos
LIMITE_DO_COMANDO = 1_800  # segundos
DESCANSO = 86_400  # o que não trouxe resultado só é tentado de novo no dia seguinte
VALIDADE = 12 * 3_600  # no Jupyter, a mesma consulta reaproveita o que está no disco
CNJ = re.compile(r"(?<!\d)(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})(?!\d)")
TEXTO_MAX = 3_000_000  # caracteres por PDF: o corpo que o serviço aceita
BUSCAS = ("oab", "nome", "cpf", "cnpj", "cpf_representante", "nome_representante")
PECA = re.compile(r"[a-z][a-z0-9_]{0,39}(?::[a-z]{1,20})?")  # capa, peticao_inicial:pdf
DESISTIR = 3  # falhas seguidas de uma fonte: ela descansa até a próxima rodada
IMAGEM = 25  # menos letras que isto por página, em média: é digitalizado

Item = dict[str, Any]


class Parar(Exception):
    """Não adianta continuar: a mensagem diz o que fazer."""


class ForaDoAr(Exception):
    """O serviço não respondeu. As capturas ficam no disco."""


def avisar(texto: str) -> None:
    print(texto, file=sys.stderr, flush=True)


def ler_env(caminho: Path = Path(".env")) -> None:
    """Põe no ambiente o que está no ``.env`` local; o que já estiver definido vale mais."""
    if caminho.is_file():
        for linha in caminho.read_text(encoding="utf-8").splitlines():
            nome, igual, valor = linha.strip().removeprefix("export ").partition("=")
            if igual and nome and not nome.startswith("#"):
                os.environ.setdefault(nome.strip(), valor.strip().strip("\"'"))


# --- O serviço ------------------------------------------------------------------------------


class Servico:
    def __init__(
        self, url: str | None = None, token: str | None = None, http: httpx.Client | None = None
    ) -> None:
        ler_env(Path(".datalake/acesso"))  # a pasta ligada pelo datalake.py
        ler_env()
        url = url or os.environ.get("DATALAKE_URL")
        token = token or os.environ.get("DATALAKE_TOKEN")
        if not url or not token:
            raise Parar(
                "ligue esta pasta (datalake.py ligar), ou ponha DATALAKE_URL e "
                "DATALAKE_TOKEN no .env"
            )
        partes = urlsplit(url)
        local = partes.hostname in ("localhost", "127.0.0.1", "::1")
        if partes.scheme != "https" and not (local and partes.scheme == "http"):
            raise Parar("DATALAKE_URL precisa começar com https:// (o token vai junto)")
        self.base = f"{partes.scheme}://{partes.netloc}"
        self.http = http or httpx.Client(timeout=120, follow_redirects=False)
        self.headers = {"Authorization": f"Bearer {token}"}
        self.lento = False

    def chamar(self, metodo: str, rota: str, **kw: Any) -> httpx.Response:
        """Insiste em queda de rede, 429 e 5xx; outro erro volta para quem chamou."""
        for tentativa in range(1, TENTATIVAS + 1):
            motivo = ""
            try:
                r = self.http.request(metodo, self.base + rota, headers=self.headers, **kw)
            except httpx.TransportError as exc:
                motivo = type(exc).__name__
            else:
                detalhe = _detalhe(r)
                if r.status_code in (401, 403):
                    porque = detalhe or "confira o papel"
                    raise Parar(f"o Datalake recusou o token ({r.status_code}): {porque}")
                if r.status_code == 429 and detalhe and "retry-after" not in r.headers:
                    raise Parar(detalhe)  # limite do dia: esperar segundos não adianta
                if not self.lento and "x-datalake-lento" in r.headers:
                    self.lento = True
                    avisar("  passou do limite por minuto: o serviço responde devagar, sem perder")
                if r.status_code != 429 and r.status_code < 500:
                    return r
                motivo = str(r.status_code)
                if r.status_code == 429 and tentativa < TENTATIVAS:
                    pausa = _pausa(r, tentativa)
                    avisar(f"  limite do serviço por minuto: continuo em {pausa} s")
                    time.sleep(pausa)
                    continue
            if tentativa < TENTATIVAS:
                time.sleep(2**tentativa)
        raise ForaDoAr(f"o Datalake não respondeu ({motivo})")

    def ler(self, rota: str, **params: Any) -> Any:
        r = self.chamar("GET", rota, params={k: v for k, v in params.items() if v is not None})
        return _corpo(r)


def _pausa(r: httpx.Response, tentativa: int) -> int:
    """O tempo que o serviço pediu. Insistir antes disso só gasta as tentativas."""
    pedida = r.headers.get("retry-after", "")
    return min(int(pedida), 120) if pedida.isdigit() else 2**tentativa


def _detalhe(r: httpx.Response) -> str:
    with contextlib.suppress(ValueError, AttributeError, TypeError):
        return str(r.json().get("detail") or "")
    return ""


def _corpo(r: httpx.Response) -> Any:
    if r.is_success:
        return r.json()
    raise Parar(f"{r.request.url.path}: {_detalhe(r) or r.text[:300]}")


# --- O disco --------------------------------------------------------------------------------


def _preparar(pasta: Path) -> None:
    for nome in ("a-enviar", "enviadas", "scripts", "notebook"):
        (pasta / nome).mkdir(parents=True, exist_ok=True)
    ignorar = pasta / ".gitignore"  # são dados reais: não vão para repositório
    if not ignorar.exists():
        ignorar.write_text("*\n", encoding="utf-8")


def _gravar(caminho: Path, dados: Any) -> None:
    """Inteiro ou nada: uma queda no meio não deixa arquivo pela metade."""
    provisorio = caminho.with_name(caminho.name + ".parcial")
    provisorio.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    provisorio.replace(caminho)


def _guardar(pasta: Path, itens: list[Item], rotulo: str, **extra: Any) -> Path:
    momento = f"{time.time_ns():020d}"
    caminho = pasta / "a-enviar" / f"{momento}-{re.sub(r'[^a-z0-9_-]+', '-', rotulo.lower())}.json"
    _gravar(caminho, {**extra, "itens": itens})
    return caminho


def _lotes(itens: list[Item]) -> Iterator[list[Item]]:
    lote: list[Item] = []
    tamanho = 0
    for item in itens:
        peso = len(json.dumps(item))
        if lote and (len(lote) == POR_LOTE or tamanho + peso > BYTES_POR_LOTE):
            yield lote
            lote, tamanho = [], 0
        lote.append(item)
        tamanho += peso
    if lote:
        yield lote


def _enviar_itens(servico: Servico, itens: list[Item]) -> tuple[Counter[str], list[Item]]:
    contagem: Counter[str] = Counter()
    recusados = []
    for lote in _lotes(itens):
        r = _corpo(servico.chamar("POST", "/v1/brutos:lote", json={"itens": lote}))
        for item, x in zip(lote, r["resultados"], strict=True):
            contagem["recusada" if x.get("erro") else x["status"]] += 1
            if x.get("erro"):
                recusados.append({"erro": x["erro"], "item": item})
            if aviso := x.get("erro") or x.get("aviso"):
                avisar(f"  {x['chave']}: {aviso}")
    return contagem, recusados


# Como a fonte chama o processo que acabou e o que segue. O arquivado provisoriamente, o suspenso e
# o que voltou seguem no acervo; a ordem das três conta.
_SEGUE = re.compile(r"provis|desarquiv|reativ")
_ACABOU = re.compile(r"\b(?:inativ|baixad|baixa def|arquivad|arquivamento|encerrad|extint|finaliz)")
_TRAMITA = re.compile(r"\b(?:ativ|tramit|em andamento|em curso|pendente|suspens|sobrest|julgad)")
_BAIXA = re.compile(r"\b(?:baixa def|arquivamento def|arquivado def)")


def _dito(valor: Any) -> str:
    """O texto de um campo, que pode vir como ``{"descricao": ...}``."""
    if isinstance(valor, dict):
        valor = valor.get("descricao") or valor.get("nome")
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def _ler_situacao(texto: str) -> str | None:
    limpo = unicodedata.normalize("NFD", texto.lower())
    limpo = "".join(c for c in limpo if not unicodedata.combining(c))
    if _SEGUE.search(limpo):
        return "ativo"
    if _ACABOU.search(limpo):
        return "encerrado"
    return "ativo" if _TRAMITA.search(limpo) else None


def _tramitacoes(d: dict[str, Any]) -> list[dict[str, Any]]:
    atual, todas = d.get("tramitacaoAtual"), d.get("tramitacoes")
    if isinstance(atual, dict):
        return [atual]
    return [t for t in todas if isinstance(t, dict)] if isinstance(todas, list) else []


def situacao(item: Item) -> dict[str, Any]:
    """O que a busca disse deste processo, com as palavras dela em ``base`` (D-363). Vale, nesta
    ordem: a ``situacao`` que o script pôs na linha, a situação da fonte, a baixa no último
    movimento e a marca da tramitação. Nada disso? Sai sem situação: não se adivinha."""
    d = item.get("conteudo")
    if isinstance(d, list):
        d = d[0] if len(d) == 1 else None
    d = d if isinstance(d, dict) else {}
    partes = _tramitacoes(d)
    movimentos = [m for x in (d, *partes) if isinstance(m := x.get("ultimoMovimento"), dict)]
    datas = [item.get("ultimo_movimento"), d.get("dataHoraUltimoMovimento")]
    datas += [m.get("dataHora") for m in movimentos]
    dias = [x[:10] for x in datas if isinstance(x, str) and _dia(x[:10])]
    saida: dict[str, Any] = {"ultimo_movimento": dias[0]} if dias else {}

    def com(qual: str | None, base: str) -> dict[str, Any]:
        return {**saida, "situacao": qual, "base": base[:160]}

    ditas = [_dito(item.get("situacao"))]
    ditas += [_dito(d.get("situacaoAtual")) or _dito(d.get("situacao"))]
    for texto in filter(None, ditas):
        return com(_ler_situacao(texto), texto)
    das_partes = [_dito(t.get("situacaoAtual")) or _dito(t.get("situacao")) for t in partes]
    if das_partes := [t for t in das_partes if t]:
        lidas = {_ler_situacao(t): t for t in reversed(das_partes)}
        # Basta uma tramitando; para estar encerrado, todas.
        qual = next(q for q in ("ativo", None, "encerrado") if q in lidas)
        return com(qual, lidas[qual])
    ultimos = [_dito(m) for m in movimentos]
    if ultimos and all(_BAIXA.search(u.lower()) for u in ultimos):
        return com("encerrado", f"último movimento: {ultimos[0]}")
    marcas = [t["ativo"] for t in partes if isinstance(t.get("ativo"), bool)]
    if marcas:
        qual = "ativo" if any(marcas) else "encerrado"
        return com(qual, f"tramitação marcada como {'ativa' if any(marcas) else 'inativa'}")
    return saida


def _dia(texto: str) -> bool:
    try:
        date.fromisoformat(texto)
    except ValueError:
        return False
    return True


def _entregar_arquivo(servico: Servico, pasta: Path, caminho: Path) -> Counter[str]:
    """Envia um arquivo do disco e o move. Enviar de novo é seguro: igual não duplica."""
    dados = json.loads(caminho.read_text(encoding="utf-8"))
    situacoes = {i["entidade"]: s for i in dados["itens"] if (s := situacao(i))}
    for item in dados["itens"]:  # é da busca, e não da captura
        item.pop("situacao", None)
        item.pop("ultimo_movimento", None)
    contagem, recusados = _enviar_itens(servico, dados["itens"])
    if vigia := dados.get("vigia"):
        numeros = sorted({i["entidade"] for i in dados["itens"]})
        corpo = {"coletor": dados["coletor"], "numeros": numeros[:5_000]}
        if situacoes and dados.get("acervo"):
            corpo["situacoes"] = {n: situacoes[n] for n in corpo["numeros"] if n in situacoes}
        r = servico.chamar("POST", f"/v1/vigias/{vigia}/achados", json=corpo)
        if r.status_code != 404:  # a vigia pode ter sido removida nesse meio-tempo
            d = _corpo(r)
            avisar(
                f"  vigia {vigia}: {len(numeros)} processo(s), {len(d['novos'])} novo(s)"
                + (f"; não entraram: {d['suspensa']}" if d.get("suspensa") else "")
            )
    if recusados:
        (pasta / "recusadas").mkdir(exist_ok=True)
        _gravar(pasta / "recusadas" / caminho.name, recusados)
    caminho.replace(pasta / "enviadas" / caminho.name)
    return contagem


def _entregar_pendentes(servico: Servico, pasta: Path) -> Counter[str]:
    total: Counter[str] = Counter()
    arquivos = sorted((pasta / "a-enviar").glob("*.json"))
    if arquivos:
        avisar(f"{len(arquivos)} arquivo(s) esperando envio")
    for caminho in arquivos:
        total += _entregar_arquivo(servico, pasta, caminho)
    return total


# --- Documento: PDF, HTML ou só o texto -----------------------------------------------------


def ler_pdf(caminho: str | Path) -> dict[str, Any]:
    """``{"texto", "paginas", "sha256", "tamanho", "origem"}``. Usa o ``pdftotext`` se ele existir;
    senão, o pypdf. PDF digitalizado vem sem ``texto``: passe por um OCR antes."""
    caminho = Path(caminho)
    corpo = caminho.read_bytes()
    dados: dict[str, Any] = {
        "sha256": hashlib.sha256(corpo).hexdigest(),
        "tamanho": len(corpo),
        "mime": "application/pdf",
    }
    paginas: list[str] = []
    if programa := shutil.which("pdftotext"):
        with contextlib.suppress(subprocess.SubprocessError, OSError):
            r = subprocess.run(  # noqa: S603
                [programa, "-enc", "UTF-8", str(caminho.resolve()), "-"],
                capture_output=True,
                timeout=300,
                check=True,
                stdin=subprocess.DEVNULL,
            )
            paginas = r.stdout.decode("utf-8", "replace").removesuffix("\f").split("\f")
    if not paginas:
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise Parar("para ler PDF, instale o pdftotext (poppler) ou o pypdf") from exc
        try:
            paginas = [p.extract_text() or "" for p in PdfReader(caminho).pages]
        except Exception as exc:  # cada PDF quebrado quebra de um jeito
            raise ValueError(f"não consegui abrir o PDF: {type(exc).__name__}") from exc
    texto = "\n".join(p.strip() for p in paginas).strip()
    dados["paginas"] = len(paginas)
    if len(texto) >= IMAGEM * len(paginas):
        dados |= {"texto": texto[:TEXTO_MAX], "origem": "pdf_texto"}
    return dados


class _Texto(HTMLParser):
    """O texto de uma página, com quebra onde a tela quebra."""

    QUEBRAM = frozenset(
        ("p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "hr")
    )
    FORA = frozenset(("script", "style", "head", "template"))

    def __init__(self) -> None:
        super().__init__()
        self.partes: list[str] = []
        self.fora = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.fora += tag in self.FORA
        if tag in self.QUEBRAM:
            self.partes.append("\n")
        elif tag in ("td", "th"):
            self.partes.append(" ")

    def handle_endtag(self, tag: str) -> None:
        self.fora = max(0, self.fora - (tag in self.FORA))
        if tag in self.QUEBRAM:
            self.partes.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.fora:
            self.partes.append(re.sub(r"\s+", " ", data))


def ler_html(caminho: str | Path) -> dict[str, Any]:
    """O mesmo que ``ler_pdf``, para a peça que a fonte entrega em HTML."""
    corpo = Path(caminho).read_bytes()
    declarado = re.search(rb"charset=[\"\']?([\w-]+)", corpo[:2048], re.I)
    texto = None
    for codec in ("utf-8-sig", declarado[1].decode() if declarado else "cp1252", "latin-1"):
        with contextlib.suppress(UnicodeDecodeError, LookupError):
            texto = corpo.decode(codec)
            break
    leitor = _Texto()
    leitor.feed(texto or "")
    leitor.close()
    linhas = (" ".join(x.split()) for x in "".join(leitor.partes).splitlines())
    dados: dict[str, Any] = {
        "sha256": hashlib.sha256(corpo).hexdigest(),
        "tamanho": len(corpo),
        "mime": "text/html",
    }
    if limpo := "\n".join(x for x in linhas if x):
        dados |= {"texto": limpo[:TEXTO_MAX], "origem": "html_texto"}
    return dados


def ler_documento(caminho: str | Path) -> dict[str, Any]:
    """PDF ou HTML, pelo que está dentro: há fonte que manda um no lugar do outro."""
    with Path(caminho).open("rb") as f:
        comeco = f.read(1024).lstrip(b"\xef\xbb\xbf \t\r\n")
    if not comeco.startswith(b"%PDF") and re.match(
        rb"<(!doctype|html|head|body|[a-z!])", comeco, re.I
    ):
        return ler_html(caminho)
    return ler_pdf(caminho)


def titulo(nome: str) -> str:
    """O nome do arquivo sem o número do processo: ``0801234-…_contestacao`` é ``contestacao``."""
    return re.sub(r"[\s_-]+", " ", CNJ.sub(" ", nome)).strip()


def _peca(nome: str) -> str:
    if re.search(r"inicial", nome, re.I):
        return "peticao_inicial"
    if re.search(r"integral|completo|autos", nome, re.I) or not re.search(r"[^\W\d_]{3}", nome):
        return "copia_integral"  # só o número no nome: são os autos
    return "documento"


def anexo(
    numero: str,
    lido: dict[str, Any],
    *,
    peca: str,
    nome: str | None = None,
    link: str | None = None,
    documento: str | None = None,
) -> Item:
    """A captura que liga um arquivo à ficha, com o texto dele."""
    arquivo = {k: v for k, v in {**lido, "local": link, "documento": documento}.items() if v}
    if peca == "peticao_inicial" and arquivo.get("texto"):
        conteudo: Any = {**arquivo, "peca": peca}
        return {
            "fonte": "anexo",
            "entidade": numero,
            "tipo": "peticao-inicial",
            "conteudo": conteudo,
        }
    arquivo["escopo"] = "integral" if peca == "copia_integral" else "documento"
    arquivo["nome"] = "Petição inicial" if peca == "peticao_inicial" else nome
    if not arquivo["nome"]:
        del arquivo["nome"]
    return {
        "fonte": "anexo",
        "entidade": numero,
        "tipo": "arquivo",
        "conteudo": {"arquivos": [arquivo]},
    }


def _anexo_do_script(item: Item) -> Item | str:
    """O documento que o script trouxe (``pdf``, ``html`` ou o ``texto`` já extraído), ou por que
    não deu (D-346)."""
    link, nome = item.get("link"), item.get("nome") or ""
    if arquivo := item.get("pdf") or item.get("html"):
        try:
            lido = ler_documento(arquivo)
        except (ValueError, OSError) as exc:
            return str(exc) or type(exc).__name__
        nome = nome or titulo(Path(arquivo).stem)
    else:
        lido = {"texto": str(item["texto"] or "").strip()[:TEXTO_MAX], "origem": "texto_da_fonte"}
        if not (item.get("peca") or nome):
            return "diga a peca (ex.: peticao_inicial) ou o nome do documento"
    if not lido.get("texto") and not link:
        return "sem texto: se for imagem, passe por um OCR (ocrmypdf), ou informe o link"
    peca = item.get("peca") or _peca(nome)
    return anexo(
        item["entidade"],
        lido,
        peca=peca,
        nome=nome or None,
        link=link,
        documento=item.get("documento"),
    )


# --- Rodar os scripts -----------------------------------------------------------------------


LOGIN_VENCIDO, FORA_DO_AR = "login_vencido", "fora_do_ar"
SEGUIDAS = 3  # recusas ou quedas seguidas para parar a fonte; o 401 para na primeira
# Em "8.20.0401" e em "line 401" não é resposta de servidor.
VENCIDO = re.compile(
    r"(?i)(?<!line )\b401\b|unauthorized|n[aã]o autorizado|token (?:foi )?(?:expir|venc|inv[aá]lid)"
)
PROIBIDO = re.compile(r"(?i)(?<!line )\b403\b|forbidden")
CAIU = re.compile(r"(?i)\b(?:429|50[234])\b|timed? ?out|connect(?:ion|error|timeout)")
POR_QUE = {
    LOGIN_VENCIDO: "o token venceu: renove a credencial aqui e rode de novo",
    FORA_DO_AR: "a fonte não responde: fica para a próxima rodada",
}


class Fontes:
    """O ritmo de cada fonte, somando tudo o que roda em paralelo, o teto do dia que o dono pôs no
    Datalake e a parada: token vencido não gasta o resto da fila (D-348)."""

    def __init__(self, servico: Servico, por_minuto: int) -> None:
        self.servico = servico
        self.por_minuto = por_minuto
        self.proxima: dict[str, float] = defaultdict(float)
        self.paradas: dict[str, str] = {}  # nome -> por quê
        self.testando: set[str] = set()  # estava com o token vencido: a primeira consulta diz
        self.recusas: Counter[str] = Counter()
        self.quedas: Counter[str] = Counter()
        self.trava = threading.Lock()

    def conhecer(self, c: dict[str, Any]) -> bool:
        """O que o Datalake já sabe. ``False``: não adianta consultar agora."""
        nome, parada, cota = c["nome"], c.get("parada"), c.get("cota") or {}
        if parada and parada["motivo"] == LOGIN_VENCIDO:
            self.testando.add(nome)
        elif parada:
            self.parar(nome, POR_QUE[FORA_DO_AR])
        if cota.get("restam") == 0:
            self.parar(nome, f"o teto de hoje acabou ({cota['por_dia']} consultas)")
        return nome not in self.paradas

    def parar(self, nome: str, por_que: str) -> None:
        with self.trava:
            nova = nome not in self.paradas
            self.paradas.setdefault(nome, por_que)
        if nova:
            avisar(f"{nome} parado: {por_que}")

    def liberar(self, c: dict[str, Any], consultas: int) -> str | None:
        """Conta no teto e espera a vez. Devolve por que não consultar, se for o caso."""
        nome, cota = c["nome"], c.get("cota") or {}
        if nome not in self.paradas and cota.get("por_dia"):
            r = self._dizer(nome, quantas=consultas)
            if r is not None and r["liberadas"] < consultas:
                self.parar(nome, f"o teto de hoje acabou ({cota['por_dia']} consultas)")
        if nome in self.paradas:
            return self.paradas[nome]
        ritmo = min((x for x in (self.por_minuto, cota.get("por_minuto")) if x), default=0)
        with self.trava:
            agora = time.monotonic()
            vez = max(agora, self.proxima[nome])
            self.proxima[nome] = vez + consultas * (60 / ritmo if ritmo else 0)
        time.sleep(max(0.0, vez - agora))
        return self.paradas.get(nome)  # pode ter parado enquanto esperava

    def resultado(self, c: dict[str, Any], erro: str | None) -> None:
        """Depois de cada consulta. O 403 sozinho pode ser segredo de justiça: só para a fonte se
        vier em seguida."""
        nome = c["nome"]
        motivo = None
        with self.trava:
            if erro is None:
                self.recusas[nome] = self.quedas[nome] = 0
                voltou = nome in self.testando
                self.testando.discard(nome)
            else:
                voltou = False
                self.recusas[nome] += bool(PROIBIDO.search(erro))
                self.quedas[nome] += bool(CAIU.search(erro))
                if VENCIDO.search(erro):
                    motivo = LOGIN_VENCIDO
                elif self.recusas[nome] >= SEGUIDAS:
                    # A fonte pública não tem token: recusa seguida é bloqueio.
                    motivo = LOGIN_VENCIDO if c["acesso"] == "privada" else FORA_DO_AR
                elif self.quedas[nome] >= SEGUIDAS:
                    motivo = FORA_DO_AR
        if voltou:
            self._dizer(nome, resultado="ok")
        if motivo and nome not in self.paradas:
            self._dizer(nome, resultado=motivo, motivo=_sem_endereco(erro or ""))
            self.parar(nome, POR_QUE[motivo])

    def _dizer(self, nome: str, **corpo: Any) -> dict[str, Any] | None:
        """``None``: o Datalake está fora do ar, ou é de antes da 0.68. Segue sem ele."""
        try:
            r = self.servico.chamar(
                "POST", f"/v1/coletores/{quote(nome, safe='')}/consultas", json=corpo
            )
        except ForaDoAr:
            return None
        return r.json() if r.is_success else None


def _sem_endereco(erro: str) -> str:
    """O erro que vai para o Datalake não leva o que vem depois do ``?``: pode ter credencial."""
    return re.sub(r"\?\S+", "", erro)[:500]


def _baixar_script(servico: Servico, pasta: Path, coletor: dict[str, Any]) -> Path:
    r = servico.chamar(
        "GET",
        f"/v1/coletores/{quote(coletor['nome'], safe='')}/codigo",
        params={"versao": coletor["versao"]},
    )
    if not r.is_success:
        _corpo(r)
    destino = pasta / "scripts" / f"{coletor['nome']}-v{coletor['versao']}"
    destino.mkdir(exist_ok=True)
    caminho = destino / Path(coletor["arquivo"]).name
    caminho.write_bytes(r.content)
    return caminho


def _executor(script: Path) -> list[str]:
    """O uv, que instala o que o script pede. Sem ele (a imagem pequena do shutup-and-run), este
    mesmo Python, se já tem as bibliotecas (D-323)."""
    if EXECUTOR[0] != "uv" or shutil.which("uv"):
        return EXECUTOR
    m = re.search(r"(?ms)^# /// script\n(.*?)^# ///$", script.read_text(encoding="utf-8"))
    pede = tomllib.loads(re.sub(r"(?m)^# ?", "", m[1])).get("dependencies", []) if m else []
    faltam = []
    for nome in (re.split(r"[^\w.-]", p.strip())[0] for p in pede):
        try:
            importlib.metadata.version(nome)
        except importlib.metadata.PackageNotFoundError:
            faltam.append(nome)
    if faltam:
        raise Parar(
            f"{script.name} pede {', '.join(faltam)}, que não está nesta máquina. Instale o uv, "
            "que cuida disso: https://docs.astral.sh/uv/getting-started/installation/"
        )
    return [sys.executable]


def _argumentos(comando: str, coletor: dict[str, Any], script: Path) -> list[str] | None:
    """O comando do serviço, sem passar por um terminal e sem ``--enviar``: quem entrega é este
    programa. ``None``: não roda o script pelo nome, então fica para você rodar à mão."""
    partes = shlex.split(comando)
    if coletor["arquivo"] not in partes[:6] or partes[0] not in ("uv", "python", "python3"):
        return None
    depois = partes[partes.index(coletor["arquivo"]) + 1 :]
    return [*_executor(script), str(script.resolve()), *(p for p in depois if p != "--enviar")]


def _rodar(argumentos: list[str], coletor: dict[str, Any]) -> tuple[list[Item], str | None]:
    """As capturas que o script escreveu (uma por linha, em JSON) e o erro, se houve."""
    try:
        r = subprocess.run(  # noqa: S603
            argumentos,
            capture_output=True,
            timeout=LIMITE_DO_COMANDO,
            check=False,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired:
        return [], f"passou de {LIMITE_DO_COMANDO // 60} minutos"
    itens = []
    for linha in r.stdout.decode("utf-8", "replace").splitlines():
        if not linha.startswith("{"):
            continue
        try:
            item = json.loads(linha)
        except ValueError:
            continue
        if "conteudo" not in item and "entidade" in item and item.keys() & {"pdf", "html", "texto"}:
            lido = _anexo_do_script(item)
            if isinstance(lido, str):
                de = item.get("pdf") or item.get("html") or f"texto de {item['entidade']}"
                avisar(f"  {de}: {lido}")
                continue
            item = lido
        if {"entidade", "conteudo"} <= set(item) or {"chave", "conteudo"} <= set(item):
            if "entidade" not in item:
                item["fonte"], item["entidade"], item["tipo"] = item.pop("chave").split(":", 2)
            item.setdefault("coletor", f"{coletor['nome']}@{coletor['versao']}")
            item.setdefault("capturado_em", datetime.now(UTC).isoformat(timespec="seconds"))
            itens.append(item)
    if r.returncode:
        fim = r.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        return itens, " | ".join(fim)[-500:] or f"terminou com código {r.returncode}"
    return itens, None


# --- Capturar -------------------------------------------------------------------------------


def _marca(coletor: dict[str, Any], pedido: dict[str, Any]) -> str:
    """O que já foi tentado, por versão do script: versão nova tenta de novo."""
    alvo = pedido.get("alvo") or ""
    return f"{coletor['nome']}@{coletor['versao']}|{pedido['numero']}|{pedido['peca']}|{alvo}"


def _tentados(pasta: Path) -> dict[str, float]:
    try:
        dados = json.loads((pasta / "tentados.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in dados.items() if time.time() - v < DESCANSO}


def _dividir(comando: str, numeros: list[str]) -> list[str]:
    """Um comando de vários processos em pedaços: uma queda perde pouco e dá para paralelizar."""
    if len(numeros) <= POR_COMANDO or not set(numeros) <= set(comando.split()):
        return [comando]
    saida = []
    for i in range(0, len(numeros), POR_COMANDO):
        fora = set(numeros[:i] + numeros[i + POR_COMANDO :])
        saida.append(" ".join(p for p in comando.split(" ") if p not in fora))
    return saida


def _tarefas(d: dict[str, Any], tentados: dict[str, float], so: str | None) -> list[dict[str, Any]]:
    """O que rodar agora: um comando por tarefa, com os pedidos que ele atende."""
    tarefas = []
    for b in d["buscas"]:
        if so in (None, b["coletor"]["nome"]):
            rotulo = f"vigia {b['id']}, {b.get('busca', b['por'])} {b['valor']}"
            tarefas.append({**b, "vigia": b["id"], "pedidos": [], "rotulo": rotulo})
    for g in d["grupos"]:
        c = g["coletor"]
        if so not in (None, c["nome"]):
            continue
        numeros_do_grupo = list(dict.fromkeys(p["numero"] for p in g["pedidos"]))
        for comando in (
            pedaco
            for inteiro in g["comandos"]
            for pedaco in _dividir(inteiro, [n for n in numeros_do_grupo if n in inteiro])
        ):
            dele = [p for p in g["pedidos"] if p["numero"] in comando]
            dele = [p for p in dele if not p["alvo"] or p["alvo"] in comando] or dele
            if dele and all(_marca(c, p) in tentados for p in dele):
                continue
            numeros = {p["numero"] for p in dele}
            rotulo = next(iter(numeros)) if len(numeros) == 1 else f"{len(numeros)} processos"
            tarefas.append(
                {"coletor": c, "comando": comando, "pedidos": dele, "vigia": None, "rotulo": rotulo}
            )
    return tarefas


def _conferir(d: dict[str, Any], tarefas: list[dict[str, Any]]) -> None:
    for t in tarefas:
        print(f"{t['coletor']['nome']} v{t['coletor']['versao']} | {t['rotulo']} | {t['comando']}")
    for g in d["sem_coletor"]:
        print(
            f"sem script: {g['total']} pedido(s) de {g['peca']} em {g['sistema'] or 'sem sistema'}"
        )
    for b in d.get("buscas_a_mao", []):
        print(f"à mão: vigia {b['id']}, {b['busca']} {b['valor']} em {b['onde']}")
    for b in d["buscas_sem_coletor"]:
        print(f"sem script: vigia {b['id']}, busca por {b['por']}")
    print(f"{len(tarefas)} comando(s) para {d['total']} pedido(s) em aberto")


def _da_vez(tarefas: list[dict[str, Any]], fontes: Fontes) -> list[dict[str, Any]]:
    """As de fonte que responde. A que parou por token vencido roda uma só, de teste: se der certo,
    o Datalake a libera e as outras vêm na próxima leva."""
    saida, testadas = [], set()
    for t in tarefas:
        c = t["coletor"]
        if not fontes.conhecer(c) or c["nome"] in testadas:
            continue
        if c["nome"] in fontes.testando:
            testadas.add(c["nome"])
        saida.append(t)
    return saida


def _avisar_da_vigia(servico: Servico, t: dict[str, Any], erro: str) -> None:
    """A busca que falhou fica escrita na vigia, e continua por fazer."""
    corpo = {"coletor": t["coletor"]["nome"], "erro": _sem_endereco(erro) or "falhou"}
    with contextlib.suppress(ForaDoAr):
        servico.chamar("POST", f"/v1/vigias/{t['vigia']}/achados", json=corpo)


def capturar(
    servico: Servico,
    *,
    pasta: Path = PASTA,
    paralelo: int = 3,
    por_minuto: int = 60,
    sistema: str | None = None,
    peca: str | None = None,
    so: str | None = None,
    conferir: bool = False,
    insistir: bool = False,
    buscas: bool = False,
) -> int:
    """Uma volta completa; com ``buscas``, só as das vigias. Devolve 1 se algo falhou ou
    ficou por enviar."""
    pasta = Path(pasta)
    if buscas and (sistema or peca):
        raise Parar("--buscas são as das vigias: não combina com --sistema nem --peca")
    filtros: dict[str, Any] = {"sistema": sistema, "peca": peca, "limite": 1000}
    if buscas:
        filtros = {"buscas": "true"}
    d = servico.ler("/v1/pedidos/a-capturar", **filtros)
    if conferir:
        _conferir(d, _tarefas(d, {} if insistir else _tentados(pasta), so))
        return 0
    _preparar(pasta)
    total = _entregar_pendentes(servico, pasta)
    if total:  # o que acabou de ser entregue pode ter fechado pedido
        d = servico.ler("/v1/pedidos/a-capturar", **filtros)
    tentados = {} if insistir else _tentados(pasta)
    fontes = Fontes(servico, por_minuto)
    falhas = fora = vazias = feitas = adiadas = 0
    scripts: dict[tuple[str, int], Path] = {}
    vistas: set[tuple[str, int | None]] = set()  # nesta volta, nenhum comando roda duas vezes
    while tarefas := _da_vez(
        [t for t in _tarefas(d, tentados, so) if (t["comando"], t["vigia"]) not in vistas], fontes
    ):
        prontas = []
        for t in tarefas:
            vistas.add((t["comando"], t["vigia"]))
            c = t["coletor"]
            chave = (c["nome"], c["versao"])
            if chave not in scripts:
                scripts[chave] = _baixar_script(servico, pasta, c)
            if argumentos := _argumentos(t["comando"], c, scripts[chave]):
                prontas.append((t, argumentos))
            else:
                falhas += 1
                avisar(f"{c['nome']}: não sei rodar isto sozinho, rode à mão: {t['comando']}")

        if prontas:
            nomes = sorted(
                {f"{t['coletor']['nome']} v{t['coletor']['versao']}" for t, _ in prontas}
            )
            avisar(f"Rodando {len(prontas)} comando(s), {paralelo} por vez: {', '.join(nomes)}")

        def fazer(t: dict[str, Any], argumentos: list[str]) -> tuple[list[Item], str | None] | None:
            consultas = len({p["numero"] for p in t["pedidos"]}) or 1
            if fontes.liberar(t["coletor"], consultas):
                return None  # a fonte parou: fica para a próxima, sem contar como falha
            feito = _rodar(argumentos, t["coletor"])
            fontes.resultado(t["coletor"], feito[1])
            return feito

        fila = ThreadPoolExecutor(max_workers=paralelo)
        try:
            futuros = {fila.submit(fazer, t, a): t for t, a in prontas}
            for futuro in as_completed(futuros):
                t = futuros[futuro]
                if (feito := futuro.result()) is None:
                    adiadas += 1
                    continue
                itens, erro = feito
                c = t["coletor"]
                if erro and t["vigia"]:
                    _avisar_da_vigia(servico, t, erro)
                feitas += 1
                falhas += erro is not None
                vazias += not itens and erro is None
                resumo = f"falhou: {erro}" if erro else f"{len(itens)} captura(s)"
                avisar(f"[{feitas}/{len(vistas)}] {c['nome']} {t['rotulo']}: {resumo}")
                if erro is None:
                    agora = time.time()
                    tentados |= {_marca(c, p): agora for p in t["pedidos"]}
                    _gravar(pasta / "tentados.json", tentados)
                if itens or (t["vigia"] and erro is None):
                    vigia = t["vigia"] if erro is None else None  # pela metade não vale
                    nome = f"{c['nome']}@{c['versao']}"
                    caminho = _guardar(
                        pasta,
                        itens,
                        c["nome"],
                        coletor=nome,
                        vigia=vigia,
                        acervo=t.get("entrega") == "acervo",
                    )
                    if not fora:
                        try:
                            total += _entregar_arquivo(servico, pasta, caminho)
                        except ForaDoAr as exc:
                            fora = 1
                            avisar(f"{exc}: sigo capturando e guardo no disco")
        except BaseException:
            fila.shutdown(wait=False, cancel_futures=True)
            raise
        fila.shutdown()
        if fora:
            break
        d = servico.ler("/v1/pedidos/a-capturar", **filtros)
    partes = [f"{n} {s}" for s, n in total.most_common()]
    avisar(f"{feitas} comando(s). Entregue: {', '.join(partes) or 'nada'}.")
    if adiadas or fontes.paradas:
        quais = "; ".join(f"{n}: {p}" for n, p in fontes.paradas.items())
        avisar(f"{adiadas} comando(s) para depois. {quais}")
    if vazias:
        avisar(f"{vazias} sem resultado: tento de novo amanhã, ou já com --insistir.")
    if sem := sum(g["total"] for g in d["sem_coletor"]):
        avisar(f"{sem} pedido(s) sem script que os atenda: veja com --conferir.")
    if fora:
        avisar(f"O que falta enviar está em {pasta / 'a-enviar'}: rode de novo para entregar.")
    return int(bool(falhas or fora or adiadas))


# --- Números --------------------------------------------------------------------------------


def _valido(m: re.Match[str]) -> str | None:
    n, dv, ano, j, tr, origem = m.groups()
    if 98 - int(f"{n}{ano}{j}{tr}{origem}00") % 97 != int(dv):
        return None
    return f"{n}-{dv}.{ano}.{j}.{tr}.{origem}"


def _numeros(texto: str) -> list[str]:
    return list(dict.fromkeys(n for m in CNJ.finditer(texto) if (n := _valido(m))))


# --- Uma consulta ---------------------------------------------------------------------------


def _preencher(modelo: str, valores: dict[str, str | None]) -> list[str]:
    """Troca os campos do comando. Campo sem valor sai, junto com a opção que o anuncia."""
    partes: list[str] = []
    for parte in shlex.split(modelo):
        campos = re.findall(r"\{(\w+)\}", parte)
        if any(valores.get(c) is None for c in campos):
            if partes and partes[-1].startswith("-") and parte.startswith("{"):
                partes.pop()
            continue
        for c in campos:
            parte = parte.replace(f"{{{c}}}", str(valores[c]))
        partes.append(parte)
    return partes


def _pecas(ditas: Iterable[str] | str | None) -> list[str]:
    """As peças pedidas: ``peticao_inicial``, ou com a forma que o script oferece, como
    ``peticao_inicial:pdf``."""
    nomes = re.split(r"[\s,;]+", ditas) if isinstance(ditas, str) else list(ditas or [])
    nomes = [n for n in nomes if n]
    if ruins := [n for n in nomes if not PECA.fullmatch(n)]:
        raise ValueError(f"peça inválida: {', '.join(ruins)}")
    return nomes


def _que_oferece(c: dict[str, Any], pecas: list[str]) -> list[str]:
    """As que este script traz quando pedidas (``{pecas}`` no comando)."""
    pede = "{pecas}" in (c.get("comando") or "")
    return [p for p in pecas if pede and p.partition(":")[0] in c["pecas"]]


def _comandos(
    c: dict[str, Any],
    numeros: list[str],
    busca: dict[str, str],
    desde: str | None,
    pecas: list[str] | None = None,
) -> list[list[str]]:
    if busca:
        [(por, valor)] = busca.items()
        if por not in (c.get("buscas") or {}):
            sabe = ", ".join(c.get("buscas") or {}) or "nada"
            raise Parar(f"{c['nome']} não busca por {por}; busca por: {sabe}")
        return [_preencher(c["buscas"][por], {"valor": valor, "desde": desde})]
    modelo = c.get("comando") or ""
    fixos = {"pecas": ",".join(pecas) if pecas else None, "documento": None}
    if "{numeros}" in modelo:
        partes = _preencher(modelo.replace("{numeros}", "\0"), fixos)
        blocos = [numeros[i : i + 20] for i in range(0, len(numeros), 20)]
        return [[x for p in partes for x in (b if p == "\0" else [p])] for b in blocos]
    if "{numero}" not in modelo or "{alvo}" in modelo:
        raise Parar(f"{c['nome']} não diz como consultar por número (campo comando)")
    return [_preencher(modelo, {"numero": n, **fixos}) for n in numeros]


def _preparar_coletor(servico: Servico, pasta: Path, nome: str) -> dict[str, Any]:
    """O coletor em uso, ou ``nome@versao``, com o script já no disco."""
    puro, _, versao = nome.partition("@")
    if versao and not versao.isdigit():
        raise Parar(f"{nome}: a versão é um número, como em {puro}@4")
    rota = f"/v1/coletores/{quote(puro, safe='')}"
    c: dict[str, Any] = servico.ler(rota, **({"versao": int(versao)} if versao else {}))
    if c["situacao"] == "rascunho":
        avisar(f"{puro} v{c['versao']} é rascunho: ninguém o reviu, e ele roda com o seu ambiente")
    return {**c, "script": _baixar_script(servico, pasta, c)}


def _consultar(
    c: dict[str, Any], partes: list[str], fontes: Fontes, *, pesa: int, novo: bool, pasta: Path
) -> tuple[list[Item], str | None]:
    """Uma linha de comando. A mesma, nas 12 horas seguintes, sai do disco."""
    resumo = hashlib.sha256(json.dumps([c["nome"], c["versao"], partes]).encode()).hexdigest()[:16]
    guardado = pasta / "notebook" / f"{c['nome']}-{resumo}.json"
    if not novo and guardado.exists() and time.time() - guardado.stat().st_mtime < VALIDADE:
        return json.loads(guardado.read_text(encoding="utf-8")), None
    argumentos = _argumentos(shlex.join(partes), c, c["script"])
    if argumentos is None:
        raise Parar(f"não sei rodar: {shlex.join(partes)}")
    if por_que := fontes.liberar(c, pesa):
        return [], por_que
    itens, erro = _rodar(argumentos, c)
    fontes.resultado(c, erro)
    if erro is None:
        _gravar(guardado, itens)
    return itens, erro


def _coletar(
    nome: str,
    numeros: Iterable[str] | str | None = None,
    *,
    desde: str | None = None,
    pecas: Iterable[str] | str | None = None,
    enviar: bool = False,
    paralelo: int = 3,
    por_minuto: int = 60,
    novo: bool = False,
    pasta: Path = PASTA,
    servico: Servico | None = None,
    **busca: str,
) -> list[Item]:
    servico = servico or Servico()
    pasta = Path(pasta)
    _preparar(pasta)
    if (numeros is None) == (not busca) or len(busca) > 1:
        raise ValueError('diga os números, ou uma busca só: oab="RN1234"')
    lista = _numeros(" ".join([numeros] if isinstance(numeros, str) else numeros or []))
    if numeros is not None and not lista:
        raise ValueError("nenhum número de processo válido")
    if (pedidas := _pecas(pecas)) and busca:
        raise ValueError("peça se pede de um processo: diga os números, e não uma busca")
    c = _preparar_coletor(servico, pasta, nome)
    if faltam := [p for p in pedidas if p not in _que_oferece(c, pedidas)]:
        sabe = ", ".join(c["pecas"]) if "{pecas}" in (c["comando"] or "") else "nada"
        raise Parar(f"{nome} não traz {', '.join(faltam)} sob pedido; traz: {sabe}")
    fontes = Fontes(servico, por_minuto)
    if c.get("parada"):  # quem consulta à mão quer tentar; se der certo, a fonte volta para todos
        fontes.testando.add(c["nome"])

    def fazer(partes: list[str]) -> tuple[list[Item], str | None]:
        pesa = sum(n in lista for n in partes) or 1
        return _consultar(c, partes, fontes, pesa=pesa, novo=novo, pasta=pasta)

    todos: list[Item] = []
    with ThreadPoolExecutor(max_workers=paralelo) as fila:
        for itens, erro in fila.map(fazer, _comandos(c, lista, busca, desde, pedidas)):
            todos += itens
            if erro:
                avisar(f"{nome}: {erro}")
    if enviar and todos:
        entregar(todos, pasta=pasta, servico=servico)
    return todos


# --- Consultar as fontes escolhidas ---------------------------------------------------------


def _por_numero(c: dict[str, Any]) -> bool:
    modelo = c.get("comando") or ""
    return "{numero" in modelo and "{alvo}" not in modelo


def _fontes(servico: Servico, ditas: str) -> list[dict[str, Any]]:
    """Os coletores escolhidos, na ordem. A API privada sem credencial no ambiente fica de fora."""
    todos = {c["nome"]: c for c in servico.ler("/v1/coletores")["coletores"]}
    nomes = [n for n in re.split(r"[\s,;]+", ditas) if n]
    if desconhecidas := [n for n in nomes if n.partition("@")[0] not in todos]:
        servem = ", ".join(n for n, c in todos.items() if _por_numero(c))
        raise Parar(f"não há coletor {', '.join(desconhecidas)}. Os que servem: {servem}")
    escolhidas = []
    for nome in nomes or [n for n, c in todos.items() if _por_numero(c)]:
        c = todos[nome.partition("@")[0]]
        if not _por_numero(c) and "@" not in nome:
            avisar(f"{nome}: fica de fora, não diz como consultar por número (campo comando)")
            continue
        faltam = [v for v in c["variaveis"] if not os.environ.get(v)]
        if c["acesso"] == "privada" and faltam and len(faltam) == len(c["variaveis"]):
            avisar(f"{nome}: fica de fora, falta no ambiente {', '.join(faltam)}")
            continue
        escolhidas.append({**c, "pedido": nome})
    if not escolhidas:
        raise Parar("nenhuma fonte para consultar")
    return escolhidas


def _processos(servico: Servico, ditos: str, etiqueta: str, dias: int) -> list[str]:
    if ditos:
        nomeia = len(ditos) < 500 and "\n" not in ditos and Path(ditos).is_file()
        texto = Path(ditos).read_text(encoding="utf-8-sig") if nomeia else ditos
        if not (numeros := _numeros(texto)):
            raise Parar("DATALAKE_PROCESSOS não tem número de processo válido, nem é um arquivo")
        return numeros
    if not etiqueta:
        raise Parar(
            "diga os processos: DATALAKE_PROCESSOS (números ou arquivo) ou DATALAKE_ETIQUETA"
        )
    rota = f"/v1/listas/{quote(etiqueta, safe='')}/consultar"
    d = servico.ler(rota, dias=dias, formato="json")
    avisar(f"{etiqueta}: {d['a_consultar']} de {d['total']} para consultar")
    return [n for i in d["entidades"] for n in _numeros(i["entidade"])]


def consultar(
    servico: Servico,
    *,
    fontes: str = "",
    processos: str = "",
    etiqueta: str = "",
    dias: int = 0,
    pecas: str = "",
    conferir: bool = False,
    por_minuto: int = 60,
    novo: bool = False,
    pasta: Path = PASTA,
) -> int:
    """Cada processo em cada fonte, um por vez. O que chega é entregue antes da consulta seguinte:
    se cair no meio, o que já veio está no Datalake."""
    escolhidas = _fontes(servico, fontes)
    try:
        pedidas = _pecas(pecas)
    except ValueError as exc:
        raise Parar(str(exc)) from exc
    trazem = {p for c in escolhidas for p in _que_oferece(c, pedidas)}
    if faltam := [p for p in pedidas if p not in trazem]:
        avisar(f"nenhuma fonte escolhida traz {', '.join(faltam)} sob pedido")
    numeros = _processos(servico, processos, etiqueta, dias)
    avisar(f"{len(numeros)} processo(s) em {len(escolhidas)} fonte(s)")
    if conferir:
        for c in escolhidas:
            print(f"{c['pedido']} ({c['acesso']}): {c['comando']}")
        return 0
    _preparar(pasta)
    prontas = [_preparar_coletor(servico, pasta, c["pedido"]) for c in escolhidas]
    _entregar_pendentes(servico, pasta)
    estado, falhas, total = Fontes(servico, por_minuto), Counter[str](), Counter[str]()
    for c in prontas:
        estado.conhecer(c)
    for i, numero in enumerate(numeros, 1):
        resumo = []
        for c in prontas:
            nome = c["nome"]
            if falhas[nome] >= DESISTIR or nome in estado.paradas:
                continue
            itens: list[Item] = []
            for partes in _comandos(c, [numero], {}, None, _que_oferece(c, pedidas)):
                novos, erro = _consultar(c, partes, estado, pesa=1, novo=novo, pasta=pasta)
                itens += novos
                falhas[nome] = falhas[nome] + 1 if erro else 0
                if erro:
                    total["falhas"] += 1
                    avisar(f"  {numero}, {nome}: {erro}")
                    if falhas[nome] == DESISTIR:
                        avisar(f"  {nome}: {DESISTIR} falhas seguidas, fica para a próxima rodada")
            if itens:
                total += _entregar_arquivo(servico, pasta, _guardar(pasta, itens, nome))
            resumo.append(f"{nome} {len(itens)}")
        avisar(f"{i}/{len(numeros)} {numero}: {', '.join(resumo) or 'nenhuma fonte respondendo'}")
        if all(falhas[c["nome"]] >= DESISTIR or c["nome"] in estado.paradas for c in prontas):
            break
    avisar("; ".join(f"{k}: {v}" for k, v in sorted(total.items())) or "nada veio")
    return int(bool(total["falhas"] or estado.paradas))


# --- Jupyter --------------------------------------------------------------------------------


def coletar(nome: str, numeros: Iterable[str] | str | None = None, **opcoes: Any) -> Any:
    """Roda um coletor do Datalake aqui e devolve um DataFrame, uma linha por captura.

    ``numeros``, ou uma busca: ``oab="RN1234"``, ``nome="..."``, ``cpf=...``, ``cnpj=...``, com
    ``desde="2026-01-01"``; do advogado, ``cpf_representante`` e ``nome_representante``.
    ``pecas="peticao_inicial"`` pede a peça junto, se o coletor a oferece. ``"apicnj@4"`` roda
    aquela versão, até um rascunho. Nada é enviado sem ``enviar=True`` (ou ``entregar(df)`` depois).
    O resultado fica no disco: repetir a mesma consulta nas 12 horas seguintes não consulta a fonte
    outra vez, a não ser com ``novo=True``. ``paralelo=3`` e ``por_minuto=60`` são o ritmo. Uma
    publicação do DJEN por linha: ``pd.json_normalize(df.conteudo.str["items"].explode())``.
    """
    return _tabela(_coletar(nome, numeros, **opcoes))


def _tabela(itens: list[Item]) -> Any:
    try:
        import pandas as pd  # type: ignore[import-untyped]
    except ImportError:
        avisar("sem pandas: devolvo uma lista de dicionários")
        return itens
    colunas = ["entidade", "fonte", "tipo", "coletor", "origem", "capturado_em", "conteudo"]
    return pd.DataFrame(
        itens, columns=list(dict.fromkeys([*colunas, *(k for i in itens for k in i)]))
    )


def entregar(dados: Any, *, pasta: Path = PASTA, servico: Servico | None = None) -> dict[str, int]:
    """Envia ao Datalake o que ``coletar`` devolveu: o DataFrame inteiro ou o que você filtrou."""
    servico = servico or Servico()
    itens = dados if isinstance(dados, list) else dados.to_dict("records")
    limpos = [{k: v for k, v in i.items() if v is not None and v == v} for i in itens]
    _preparar(Path(pasta))
    for i in range(0, len(limpos), POR_ARQUIVO):
        _guardar(Path(pasta), limpos[i : i + POR_ARQUIVO], "notebook")
    return dict(_entregar_pendentes(servico, Path(pasta)))


# --- Linha de comando -----------------------------------------------------------------------


NO_AMBIENTE = {
    "fontes": "coletores, na ordem, separados por vírgula",
    "processos": "números, ou um arquivo com eles",
    "etiqueta": "os processos dela",
    "dias": "da etiqueta, só o que não foi visto nestes dias",
    "pecas": "peças a pedir além do que o coletor sempre traz: peticao_inicial",
}


def opcoes(parser: argparse.ArgumentParser, acao: str) -> None:
    parser.add_argument("--url", help="padrão: DATALAKE_URL")
    parser.add_argument("--pasta", type=Path, default=PASTA, help="onde guardar (capturas)")
    if acao == "coletar":
        parser.add_argument("coletor", help="o nome no Datalake: datajud, djen...")
        parser.add_argument("numeros", nargs="*", help="números CNJ, ou uma das buscas")
        for por in BUSCAS:
            parser.add_argument(f"--{por.replace('_', '-')}")
        parser.add_argument("--pecas", help="peças a pedir: peticao_inicial,copia_integral")
        parser.add_argument("--desde", metavar="AAAA-MM-DD")
        parser.add_argument("--novo", action="store_true", help="consulta mesmo que já esteja aqui")
        parser.add_argument("--enviar", action="store_true", help="grava; sem isto, só mostra")
        return
    parser.add_argument("--conferir", action="store_true", help="só mostra o que faria")
    parser.add_argument("--por-minuto", type=int, default=60, help="por fonte; 0: sem limite")
    parser.add_argument("--repetir", type=int, metavar="MINUTOS", help="de novo a cada N minutos")
    if acao == "consultar":
        for nome, diz in NO_AMBIENTE.items():
            parser.add_argument(f"--{nome}", help=f"{diz}; padrão: DATALAKE_{nome.upper()}")
        parser.add_argument("--novo", action="store_true", help="consulta mesmo que já esteja aqui")
        return
    parser.add_argument("--paralelo", type=int, default=3, choices=range(1, 17), metavar="1-16")
    parser.add_argument("--sistema", help="só os pedidos deste sistema")
    parser.add_argument("--peca", help="só esta peça: movimentos, publicacoes...")
    parser.add_argument("--buscas", action="store_true", help="só as buscas das vigias e acervos")
    parser.add_argument("--so", metavar="COLETOR", help="só este script")
    parser.add_argument("--insistir", action="store_true", help="repete o que não deu resultado")


def executar(args: argparse.Namespace, http: httpx.Client | None = None) -> int:
    fazer: Callable[[], int]
    ditos: dict[str, Any]
    servico = Servico(args.url, http=http)
    if "coletor" in args:
        mais = (
            "pasta",
            "desde",
            "pecas",
            "novo",
            "enviar",
            *(b for b in BUSCAS if getattr(args, b)),
        )
        extra = {k: getattr(args, k) for k in mais}
        try:
            itens = _coletar(args.coletor, args.numeros or None, servico=servico, **extra)
        except ValueError as exc:
            raise Parar(str(exc)) from exc
        for item in [] if args.enviar else itens:
            print(json.dumps(item, ensure_ascii=False))
        avisar(f"{len(itens)} captura(s)" + ("" if args.enviar else "; para gravar, --enviar"))
        return 0
    nomes = ["pasta", "por_minuto", "conferir"]
    if "fontes" in args:
        ditos = {
            k: getattr(args, k) or os.environ.get(f"DATALAKE_{k.upper()}", "") for k in NO_AMBIENTE
        }
        ditos |= {k: getattr(args, k) for k in nomes} | {"novo": bool(args.novo or args.repetir)}
        if not str(ditos["dias"] or "0").isdigit():
            raise Parar("DATALAKE_DIAS é um número de dias")
        ditos["dias"] = int(ditos["dias"] or 0)
        fazer = lambda: consultar(servico, **ditos)  # noqa: E731
    else:
        ditos = {
            k: getattr(args, k)
            for k in (*nomes, "paralelo", "sistema", "peca", "so", "insistir", "buscas")
        }
        fazer = lambda: capturar(servico, **ditos)  # noqa: E731
    if not args.repetir:
        return fazer()
    while True:
        try:
            fazer()
        except ForaDoAr as exc:
            avisar(str(exc))
        avisar(f"De novo em {args.repetir} minuto(s). Ctrl+C para parar.")
        time.sleep(args.repetir * 60)


def rodar(args: argparse.Namespace, http: httpx.Client | None = None) -> int:
    try:
        return executar(args, http)
    except (Parar, ForaDoAr) as exc:
        avisar(str(exc))
        return 2
    except KeyboardInterrupt:
        avisar("Interrompido. O que já veio está no disco: rode de novo para continuar.")
        return 130


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help")):
        # Num job só o ambiente fala, e ele diz o que consultar.
        do_ambiente = any(os.environ.get(f"DATALAKE_{k.upper()}") for k in NO_AMBIENTE)
        argv = ["consultar" if do_ambiente else "capturar", *argv]
    parser = argparse.ArgumentParser(description="Captura na sua máquina e entrega ao Datalake.")
    acoes = parser.add_subparsers(dest="acao", required=True)
    opcoes(acoes.add_parser("capturar", help="tudo o que falta (padrão)"), "capturar")
    opcoes(acoes.add_parser("coletar", help="uma consulta em uma fonte"), "coletar")
    opcoes(acoes.add_parser("consultar", help="cada processo em cada fonte escolhida"), "consultar")
    return rodar(parser.parse_args(argv), http)


if __name__ == "__main__":
    sys.exit(main())
