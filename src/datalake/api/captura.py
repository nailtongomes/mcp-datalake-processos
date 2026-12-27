# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1", "pypdf>=6,<8"]
# ///
"""Captura na sua máquina, com o seu IP: busca o que falta, roda os scripts e entrega.

    uv run captura.py                      # tudo o que falta capturar, pedidos e vigias
    uv run captura.py --conferir           # só mostra o que faria
    uv run captura.py --repetir 60         # de novo a cada 60 minutos
    uv run captura.py importar PASTA       # reconhece o que você já tem; nada é enviado
    uv run captura.py importar PASTA --enviar

PDF também entra: o texto é lido aqui e vai junto. O número do processo sai do nome do arquivo ou
da pasta; ``--endereco https://meu-storage/autos`` guarda também onde cada arquivo está, e
``--so-link`` guarda só isso, sem o texto.

No Jupyter, com este arquivo ao lado do notebook:

    from captura import coletar, entregar
    df = coletar("djen", ["0801234-12.2024.8.20.0001"])      # um DataFrame, nada é enviado
    df = coletar("djen", oab="RN1234", desde="2026-01-01")
    entregar(df)

DATALAKE_URL e DATALAKE_TOKEN (papel robo ou ia) vêm do ambiente ou do ``.env`` da pasta atual,
junto com as credenciais das APIs privadas. Só roda script que o curador pôs em uso.

Cada captura vai para o disco antes de ser enviada: ``capturas/a-enviar`` e, entregue,
``capturas/enviadas``. Se cair no meio, rode de novo: o que está no disco é enviado e só o que
falta é capturado.
"""

import argparse
import ast
import contextlib
import csv
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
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
AMOSTRA = 20
CNJ = re.compile(r"(?<!\d)(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})(?!\d)")
UFS = "ac al ap am ba ce df es go ma mt ms mg pa pb pr pe pi rj rn rs ro rr sc se sp to".split()  # noqa: SIM905
SISTEMAS = ("eproc", "esaj", "projudi", "pje")
LIDOS = {".json", ".jsonl", ".ndjson", ".html", ".htm", ".txt", ".csv", ".pdf"}
TEXTO_MAX = 3_000_000  # caracteres por PDF: o corpo que o serviço aceita
ANEXO_MAX = 1_500_000  # caracteres por captura: abaixo do corpo que o serviço aceita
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
        ler_env()
        url = url or os.environ.get("DATALAKE_URL")
        token = token or os.environ.get("DATALAKE_TOKEN")
        if not url or not token:
            raise Parar("falta DATALAKE_URL ou DATALAKE_TOKEN, no ambiente ou no .env desta pasta")
        partes = urlsplit(url)
        local = partes.hostname in ("localhost", "127.0.0.1", "::1")
        if partes.scheme != "https" and not (local and partes.scheme == "http"):
            raise Parar("DATALAKE_URL precisa começar com https:// (o token vai junto)")
        self.base = f"{partes.scheme}://{partes.netloc}"
        self.http = http or httpx.Client(timeout=120, follow_redirects=False)
        self.headers = {"Authorization": f"Bearer {token}"}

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


def _entregar_arquivo(servico: Servico, pasta: Path, caminho: Path) -> Counter[str]:
    """Envia um arquivo do disco e o move. Enviar de novo é seguro: igual não duplica."""
    dados = json.loads(caminho.read_text(encoding="utf-8"))
    contagem, recusados = _enviar_itens(servico, dados["itens"])
    if vigia := dados.get("vigia"):
        numeros = sorted({i["entidade"] for i in dados["itens"]})
        corpo = {"coletor": dados["coletor"], "numeros": numeros[:5_000]}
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


# --- PDF ------------------------------------------------------------------------------------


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


def _endereco(base: str, rel: str) -> str:
    return f"{base.rstrip('/')}/{quote(rel)}"


def _ler_anexo(
    caminho: Path,
    rel: str,
    numero: str | None,
    endereco: str | None,
    so_link: bool = False,
    **dito: str | None,
) -> Item | str:
    """Um PDF do disco. ``dito``: a peça, o nome, o link e o id que o script informou."""
    try:
        lido = ler_pdf(caminho)
    except (ValueError, OSError) as exc:
        return str(exc) or type(exc).__name__
    # O caminho diz de quem é: 0801234-…/contestacao.pdf ou 0801234-…_inicial.pdf.
    numeros = [numero] if numero else _numeros(caminho.name) or _numeros(rel)
    if not numeros and lido.get("texto"):
        numeros = _numeros(lido["texto"][:3_000])
    if len(numeros) != 1 or not numeros[0]:
        return "ponha o número do processo no nome do arquivo ou da pasta"
    nome = re.sub(r"[\s_-]+", " ", CNJ.sub(" ", caminho.stem)).strip()
    link = dito.get("link")
    if endereco and not link:
        link = _endereco(endereco, Path(rel).as_posix())
    if so_link:
        lido = {k: v for k, v in lido.items() if k not in ("texto", "origem")}
    elif not lido.get("texto") and not link:
        return "é imagem, sem texto: passe por um OCR (ocrmypdf) ou diga --endereco"
    return anexo(
        numeros[0],
        lido,
        peca=dito.get("peca") or _peca(nome),
        nome=dito.get("nome") or nome or None,
        link=link,
        documento=dito.get("documento"),
    )


def _juntar_anexos(itens: list[Item]) -> list[Item]:
    """Os documentos de um processo vão numa captura só, até o tamanho que o serviço aceita."""
    saida: list[Item] = []
    abertos: dict[str, tuple[Item, int]] = {}
    for item in itens:
        if item.get("tipo") != "arquivo" or item.get("fonte") != "anexo":
            saida.append(item)
            continue
        [arquivo] = item["conteudo"]["arquivos"]
        arquivo["texto"] = str(arquivo.get("texto") or "")
        if not arquivo["texto"]:
            del arquivo["texto"]
        peso = len(arquivo.get("texto", ""))
        aberto = abertos.get(item["entidade"])
        if aberto and aberto[1] + peso <= ANEXO_MAX:
            aberto[0]["conteudo"]["arquivos"].append(arquivo)
            abertos[item["entidade"]] = aberto[0], aberto[1] + peso
        else:
            saida.append(item)
            abertos[item["entidade"]] = item, peso
    return saida


# --- Rodar os scripts -----------------------------------------------------------------------


class Ritmo:
    """No máximo ``por_minuto`` consultas em cada fonte, somando tudo o que roda em paralelo."""

    def __init__(self, por_minuto: int) -> None:
        self.intervalo = 60 / por_minuto if por_minuto else 0.0
        self.proxima: dict[str, float] = defaultdict(float)
        self.trava = threading.Lock()

    def esperar(self, fonte: str, consultas: int) -> None:
        with self.trava:
            agora = time.monotonic()
            vez = max(agora, self.proxima[fonte])
            self.proxima[fonte] = vez + consultas * self.intervalo
        time.sleep(max(0.0, vez - agora))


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


def _argumentos(comando: str, coletor: dict[str, Any], script: Path) -> list[str] | None:
    """O comando do serviço, sem passar por um terminal e sem ``--enviar``: quem entrega é este
    programa. ``None``: não roda o script pelo nome, então fica para você rodar à mão."""
    partes = shlex.split(comando)
    if coletor["arquivo"] not in partes[:4] or partes[0] not in ("uv", "python", "python3"):
        return None
    depois = partes[partes.index(coletor["arquivo"]) + 1 :]
    return [*EXECUTOR, str(script.resolve()), *(p for p in depois if p != "--enviar")]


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
    except FileNotFoundError as exc:
        raise Parar(
            "não achei o uv: instale em https://docs.astral.sh/uv/getting-started/installation/"
        ) from exc
    itens = []
    for linha in r.stdout.decode("utf-8", "replace").splitlines():
        if not linha.startswith("{"):
            continue
        try:
            item = json.loads(linha)
        except ValueError:
            continue
        if {"entidade", "pdf"} <= set(item) and "conteudo" not in item:
            # O script baixou o PDF: o texto é lido aqui.
            dito = {k: item.get(k) for k in ("peca", "nome", "link", "documento")}
            lido = _ler_anexo(Path(item["pdf"]), "", item["entidade"], None, **dito)
            if isinstance(lido, str):
                avisar(f"  {item['pdf']}: {lido}")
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
            rotulo = f"vigia {b['id']}, {b['por']} {b['valor']}"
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
    for b in d["buscas_sem_coletor"]:
        print(f"sem script: vigia {b['id']}, busca por {b['por']}")
    print(f"{len(tarefas)} comando(s) para {d['total']} pedido(s) em aberto")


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
) -> int:
    """Uma volta completa. Devolve 1 se algo falhou ou ficou por enviar."""
    pasta = Path(pasta)
    filtros = {"sistema": sistema, "peca": peca, "limite": 1000}
    d = servico.ler("/v1/pedidos/a-capturar", **filtros)
    if conferir:
        _conferir(d, _tarefas(d, {} if insistir else _tentados(pasta), so))
        return 0
    _preparar(pasta)
    total = _entregar_pendentes(servico, pasta)
    if total:  # o que acabou de ser entregue pode ter fechado pedido
        d = servico.ler("/v1/pedidos/a-capturar", **filtros)
    tentados = {} if insistir else _tentados(pasta)
    ritmo = Ritmo(por_minuto)
    falhas = fora = vazias = feitas = 0
    scripts: dict[tuple[str, int], Path] = {}
    vistas: set[str] = set()  # nesta volta, nenhum comando roda duas vezes
    while tarefas := [t for t in _tarefas(d, tentados, so) if t["comando"] not in vistas]:
        prontas = []
        for t in tarefas:
            vistas.add(t["comando"])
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

        def fazer(t: dict[str, Any], argumentos: list[str]) -> tuple[list[Item], str | None]:
            consultas = len({p["numero"] for p in t["pedidos"]}) or 1
            ritmo.esperar(t["coletor"]["nome"], consultas)
            return _rodar(argumentos, t["coletor"])

        fila = ThreadPoolExecutor(max_workers=paralelo)
        try:
            futuros = {fila.submit(fazer, t, a): t for t, a in prontas}
            for futuro in as_completed(futuros):
                t = futuros[futuro]
                itens, erro = futuro.result()
                c = t["coletor"]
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
                    caminho = _guardar(pasta, itens, c["nome"], coletor=nome, vigia=vigia)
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
    if vazias:
        avisar(f"{vazias} sem resultado: tento de novo amanhã, ou já com --insistir.")
    if sem := sum(g["total"] for g in d["sem_coletor"]):
        avisar(f"{sem} pedido(s) sem script que os atenda: veja com --conferir.")
    if fora:
        avisar(f"O que falta enviar está em {pasta / 'a-enviar'}: rode de novo para entregar.")
    return int(bool(falhas or fora))


# --- Importar o que já existe ---------------------------------------------------------------


def _valido(m: re.Match[str]) -> str | None:
    n, dv, ano, j, tr, origem = m.groups()
    if 98 - int(f"{n}{ano}{j}{tr}{origem}00") % 97 != int(dv):
        return None
    return f"{n}-{dv}.{ano}.{j}.{tr}.{origem}"


def _numeros(texto: str) -> list[str]:
    return list(dict.fromkeys(n for m in CNJ.finditer(texto) if (n := _valido(m))))


_CAMPO_DO_NUMERO = re.compile(r"(n|nr|num|numero|cnj|processo|autos|unico|judicial|entidade)+")


def _coluna_do_numero(nome: Any) -> bool:
    """``Processo``, ``Nº do Processo``, ``num_proc``: como quem exporta chama o número."""
    solto = unicodedata.normalize("NFKD", str(nome)).encode("ascii", "ignore").decode()
    junto = re.sub(r"\bd[aeo]s?\b", "", solto.lower().replace("_", " "))
    junto = re.sub(r"proc$", "processo", re.sub(r"[^a-z]", "", junto))
    return bool(_CAMPO_DO_NUMERO.fullmatch(junto))


def _numero_de(r: dict[str, Any]) -> str | None:
    fonte: dict[str, Any] = r["_source"] if isinstance(r.get("_source"), dict) else r
    processo: dict[str, Any] = fonte["processo"] if isinstance(fonte.get("processo"), dict) else {}
    for campo in (
        *("numeroprocessocommascara", "numeroProcesso", "numero_processo", "numero_cnj"),
        *("numero", "cnj", "processo", "entidade", "nr_processo", "num_processo"),
    ):
        for onde in (fonte, processo):
            if isinstance(v := onde.get(campo), str | int) and (achados := _numeros(str(v))):
                return achados[0]
    for campo, v in fonte.items():
        if isinstance(v, str) and _coluna_do_numero(campo) and (achados := _numeros(v)):
            return achados[0]
    return None


def _tribunal(numero: str) -> str | None:
    ramo, tr = numero[16], int(numero[18:20])
    if ramo == "8" and 1 <= tr <= len(UFS):
        return "tjdft" if UFS[tr - 1] == "df" else f"tj{UFS[tr - 1]}"
    return {"4": f"trf{tr}", "5": f"trt{tr}"}.get(ramo) if tr else None


def _formato(r: dict[str, Any]) -> tuple[str, str] | None:
    """De que fonte é este registro, pela forma que ele tem: (fonte, tipo)."""
    if "siglaTribunal" in r and "texto" in r:
        return "djen", "publicacao" if "numeroprocessocommascara" in r else "captura"
    if "tramitacoes" in r or "tramitacaoAtual" in r:
        return "jusbr", "captura"
    fonte = r.get("_source")
    if isinstance(fonte, dict) or ("numeroProcesso" in r and {"grau", "movimentos"} & set(r)):
        return "datajud", "captura"
    if isinstance(p := r.get("processo"), dict) and p.get("numero_cnj"):
        return "jusbr", "captura"
    if "numero_processo" in r and ("dados_processo" in r or {"partes", "movimentos"} <= set(r)):
        return "jusbr", "captura"
    return None


def _registros(dados: Any) -> Iterator[tuple[dict[str, Any], str | None]]:
    """Abre os embrulhos comuns (resposta de API, lista, dicionário por número)."""
    if isinstance(dados, list):
        for x in dados:
            yield from _registros(x)
    elif isinstance(dados, dict):
        if isinstance(dados.get("hits"), dict | list):
            yield from _registros(dados["hits"])
            return
        for embrulho in ("itens", "items"):
            if isinstance(dados.get(embrulho), list) and _formato(dados) is None:
                yield from _registros(dados[embrulho])
                return
        if dados and all(isinstance(k, str) and CNJ.fullmatch(k.strip()) for k in dados):
            for k, v in dados.items():
                for registro, numero in _registros(v):
                    yield registro, numero or next(iter(_numeros(k)), None)
            return
        yield dados, None


def _celula(v: str) -> Any:
    """Célula de CSV: lista e dicionário voltam a ser o que eram antes do ``to_csv``."""
    if v[:1] in "[{" and v[-1:] in "]}":
        for ler in (json.loads, ast.literal_eval):
            with contextlib.suppress(ValueError, SyntaxError, MemoryError, RecursionError):
                return ler(v)
    return v


def _ler_csv(caminho: Path) -> list[dict[str, Any]]:
    corpo = caminho.read_bytes()
    try:
        texto = corpo.decode("utf-8-sig")
    except UnicodeDecodeError:  # o Excel em português salva CSV assim
        texto = corpo.decode("cp1252", "replace")
    csv.field_size_limit(50_000_000)
    separador = max(",;\t|", key=texto.partition("\n")[0].count)
    linhas = csv.DictReader(texto.splitlines(keepends=True), delimiter=separador)
    return [{k: _celula(v) for k, v in linha.items() if k and v} for linha in linhas]


def _ler_dados(caminho: Path) -> Any:
    if caminho.suffix == ".csv":
        return _ler_csv(caminho)
    texto = caminho.read_text(encoding="utf-8-sig", errors="replace")
    if caminho.suffix in (".jsonl", ".ndjson"):
        return [json.loads(linha) for linha in texto.splitlines() if linha.strip()]
    return json.loads(texto)


def _embrulhar(fonte: str, tipo: str, registros: list[dict[str, Any]]) -> Any:
    """Junta os registros de um processo do jeito que a fonte os entrega."""
    if fonte == "djen":
        return {"status": "success", "count": len(registros), "items": registros}
    if fonte == "datajud":
        return {"total": {"value": len(registros), "relation": "eq"}, "hits": registros}
    return registros if len(registros) > 1 else registros[0]


def _ler_pagina(caminho: Path, fonte: str | None, tipo: str | None) -> Item | str:
    """Página salva. O número vem do nome do arquivo ou, se for o único, do texto."""
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    numeros = _numeros(caminho.name) or _numeros(texto)
    if len(numeros) != 1:
        return "ponha o número do processo no nome do arquivo"
    if fonte is None:
        sistema = next(
            (s for s in SISTEMAS if re.search(rf"(?<![a-z]){s}(?![a-z])", texto[:200_000], re.I)),
            None,
        )
        tribunal = _tribunal(numeros[0])
        if not sistema or not tribunal:
            return "não reconheci a fonte: diga qual é com --fonte"
        fonte = f"{tribunal}-{sistema}"
    no_nome = re.search(r"\d{4}\.([a-z]+)\.(?:html?|txt)$", caminho.name)
    tipo = tipo or (no_nome[1] if no_nome else "captura")
    return {"fonte": fonte, "entidade": numeros[0], "tipo": tipo, "conteudo": texto}


def reconhecer(
    pasta: Path,
    fonte: str | None = None,
    tipo: str | None = None,
    endereco: str | None = None,
    so_link: bool = False,
) -> tuple[list[Item], list[tuple[str, str]]]:
    """O que dá para importar de uma pasta e o que ficou de fora, com o motivo."""
    itens: list[Item] = []
    fora: list[tuple[str, str]] = []
    arquivos = [pasta] if pasta.is_file() else sorted(p for p in pasta.rglob("*") if p.is_file())
    for caminho in arquivos:
        rel = caminho.name if pasta.is_file() else str(caminho.relative_to(pasta))
        if any(p.startswith(".") for p in Path(rel).parts):
            continue
        if caminho.suffix.lower() not in LIDOS:
            fora.append(
                (rel, f"{caminho.suffix or 'sem extensão'}: leio JSON, JSONL, HTML, CSV e PDF")
            )
            continue
        quando = datetime.fromtimestamp(caminho.stat().st_mtime, UTC).isoformat(timespec="seconds")
        if caminho.suffix.lower() == ".pdf":
            pdf = _ler_anexo(caminho, rel, None, endereco, so_link)
            if isinstance(pdf, str):
                fora.append((rel, pdf))
            else:
                itens.append({**pdf, "capturado_em": quando, "_arquivo": rel})
            continue
        if caminho.suffix.lower() in (".html", ".htm", ".txt"):
            pagina = _ler_pagina(caminho, fonte, tipo)
            if isinstance(pagina, str):
                fora.append((rel, pagina))
            else:
                itens.append({**pagina, "capturado_em": quando, "_arquivo": rel})
            continue
        try:
            dados = _ler_dados(caminho)
        except (ValueError, csv.Error) as exc:
            fora.append((rel, f"não consegui ler: {type(exc).__name__}"))
            continue
        do_nome = _numeros(caminho.name)
        grupos: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        motivos: Counter[str] = Counter()
        for r, dica in _registros(dados):
            if "conteudo" in r and ("chave" in r or {"fonte", "entidade", "tipo"} <= set(r)):
                itens.append({"capturado_em": quando, **r, "_arquivo": rel})
                continue
            numero = _numero_de(r) or dica or (do_nome[0] if len(do_nome) == 1 else None)
            forma = _formato(r)
            if numero is None:
                motivos["sem número de processo válido"] += 1
            elif forma is None and fonte is None:
                motivos["não reconheci a fonte: diga qual é com --fonte"] += 1
            else:
                achada = (
                    (fonte or forma[0], tipo or forma[1]) if forma else (fonte, tipo or "captura")
                )
                grupos.setdefault((str(achada[0]), achada[1], numero), []).append(r)
        fora += [(rel, f"{n} registro(s) {motivo}") for motivo, n in motivos.items()]
        for (de, qual, numero), registros in grupos.items():
            itens.append(
                {
                    "fonte": de,
                    "entidade": numero,
                    "tipo": qual,
                    "capturado_em": quando,
                    "conteudo": _embrulhar(de, qual, registros),
                    "_arquivo": rel,
                }
            )
    return _juntar_anexos(itens), fora


def _limpo(item: Item) -> Item:
    return {k: v for k, v in item.items() if k != "_arquivo"}


def _rotulo(item: Item) -> str:
    if "chave" in item:
        fonte, _, resto = str(item["chave"]).partition(":")
        return f"{fonte} ({resto.rpartition(':')[2]})"
    return f"{item['fonte']} ({item['tipo']})"


def importar(
    servico: Servico,
    origem: Path,
    *,
    pasta: Path = PASTA,
    fonte: str | None = None,
    tipo: str | None = None,
    etiquetas: Iterable[str] = (),
    enviar: bool = False,
    endereco: str | None = None,
    so_link: bool = False,
) -> int:
    """Mostra o que reconheceu e testa uma amostra no serviço. Só grava com ``enviar``."""
    origem, pasta = Path(origem), Path(pasta)
    if not origem.exists():
        raise Parar(f"não achei {origem}")
    if so_link and not endereco:
        raise Parar("--so-link precisa de --endereco: onde os PDFs estão")
    itens, fora = reconhecer(origem, fonte, tipo, endereco, so_link)
    por_rotulo: dict[str, list[Item]] = defaultdict(list)
    for item in itens:
        if etiquetas:
            item["etiquetas"] = sorted({*etiquetas, *(item.get("etiquetas") or [])})
        por_rotulo[_rotulo(item)].append(item)
    entendidas = True
    for rotulo, lista in sorted(por_rotulo.items()):
        passo = max(1, len(lista) // AMOSTRA)  # espalhada: o fim da pasta pode ser outro formato
        amostra = lista[::passo][:AMOSTRA]
        corpo = {"itens": [_limpo(i) for i in amostra]}
        teste = _corpo(servico.chamar("POST", "/v1/testes/captura", json=corpo))
        paginas = tipo is None and all("<" in str(i["conteudo"])[:500] for i in amostra)
        if not teste["entendidas"] and paginas and rotulo.endswith("(captura)"):
            # Página avulsa costuma ser a capa do processo: o parser dela atende por esse tipo.
            corpo = {"itens": [{**_limpo(i), "tipo": "capa"} for i in amostra]}
            capa = _corpo(servico.chamar("POST", "/v1/testes/captura", json=corpo))
            if capa["entendidas"]:
                teste, rotulo = capa, rotulo.replace("(captura)", "(capa)")
                for i in lista:
                    i["tipo"] = "capa"
        processos = len({i.get("entidade") or i["chave"] for i in lista})
        print(
            f"{rotulo}: {len(lista)} captura(s) de {processos} processo(s); "
            f"o serviço entende {teste['entendidas']} de {teste['total']} testadas"
        )
        for item, x in zip(amostra, teste["itens"], strict=True):
            if not x["entendida"]:
                entendidas = False
                print(f"  {item['_arquivo']}: {x.get('dica') or x['motivo']}")
                if x.get("erro"):
                    print(f"    {str(x['erro'])[:300]}")
    pdfs = [i["conteudo"] for i in itens if i.get("fonte") == "anexo"]
    if endereco and pdfs:
        print(f"Confira se este link abre: {(pdfs[0].get('arquivos') or pdfs)[0].get('local')}")
    if fora:
        print(f"Ficam de fora ({len(fora)}):")
        for arquivo, motivo in fora[:20]:
            print(f"  {arquivo}: {motivo}")
        if len(fora) > 20:
            print(f"  e mais {len(fora) - 20}")
    if not itens:
        print("Nada para importar.")
        return 1
    if not enviar:
        print("Nada foi enviado. Para enviar, repita com --enviar.")
        if not entendidas:
            print("O que o serviço não entende vira pendência, e a captura fica guardada.")
        return 0
    _preparar(pasta)
    limpos = [_limpo(i) for i in itens]
    for n in range(0, len(limpos), POR_ARQUIVO):
        _guardar(pasta, limpos[n : n + POR_ARQUIVO], "importado")
    total = _entregar_pendentes(servico, pasta)
    print("Entregue: " + ", ".join(f"{n} {s}" for s, n in total.most_common()))
    return int(bool(total["recusada"]))


# --- Jupyter --------------------------------------------------------------------------------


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


def _comandos(
    c: dict[str, Any], numeros: list[str], busca: dict[str, str], desde: str | None
) -> list[list[str]]:
    if busca:
        [(por, valor)] = busca.items()
        if por not in (c.get("buscas") or {}):
            sabe = ", ".join(c.get("buscas") or {}) or "nada"
            raise Parar(f"{c['nome']} não busca por {por}; busca por: {sabe}")
        return [_preencher(c["buscas"][por], {"valor": valor, "desde": desde})]
    modelo = c.get("comando") or ""
    if "{numeros}" in modelo:
        partes = _preencher(modelo.replace("{numeros}", "\0"), {})
        blocos = [numeros[i : i + 20] for i in range(0, len(numeros), 20)]
        return [[x for p in partes for x in (b if p == "\0" else [p])] for b in blocos]
    if "{numero}" not in modelo or "{alvo}" in modelo:
        raise Parar(f"{c['nome']} não diz como consultar por número (campo comando)")
    return [_preencher(modelo, {"numero": n}) for n in numeros]


def coletar(
    nome: str,
    numeros: Iterable[str] | str | None = None,
    *,
    desde: str | None = None,
    enviar: bool = False,
    paralelo: int = 3,
    por_minuto: int = 60,
    novo: bool = False,
    pasta: Path = PASTA,
    servico: Servico | None = None,
    **busca: str,
) -> Any:
    """Roda um coletor do Datalake aqui e devolve um DataFrame, uma linha por captura.

    ``numeros``, ou uma busca: ``oab="RN1234"``, ``nome="..."``, ``cpf=...``, ``cnpj=...``. Nada é
    enviado sem ``enviar=True`` (ou ``entregar(df)`` depois). O resultado fica no disco: repetir
    a mesma consulta nas 12 horas seguintes não consulta a fonte outra vez, a não ser com
    ``novo=True``. Uma publicação do DJEN por linha:
    ``pd.json_normalize(df.conteudo.str["items"].explode())``.
    """
    servico = servico or Servico()
    pasta = Path(pasta)
    _preparar(pasta)
    if (numeros is None) == (not busca) or len(busca) > 1:
        raise ValueError('diga os números, ou uma busca só: oab="RN1234"')
    lista = _numeros(" ".join([numeros] if isinstance(numeros, str) else numeros or []))
    if numeros is not None and not lista:
        raise ValueError("nenhum número de processo válido")
    c = servico.ler(f"/v1/coletores/{quote(nome, safe='')}")
    script = _baixar_script(servico, pasta, c)
    ritmo = Ritmo(por_minuto)

    def fazer(partes: list[str]) -> tuple[list[Item], str | None]:
        resumo = hashlib.sha256(json.dumps([nome, c["versao"], partes]).encode()).hexdigest()[:16]
        guardado = pasta / "notebook" / f"{nome}-{resumo}.json"
        if not novo and guardado.exists() and time.time() - guardado.stat().st_mtime < VALIDADE:
            return json.loads(guardado.read_text(encoding="utf-8")), None
        argumentos = _argumentos(shlex.join(partes), c, script)
        if argumentos is None:
            raise Parar(f"não sei rodar: {shlex.join(partes)}")
        ritmo.esperar(nome, sum(n in lista for n in partes) or 1)
        itens, erro = _rodar(argumentos, c)
        if erro is None:
            _gravar(guardado, itens)
        return itens, erro

    todos: list[Item] = []
    with ThreadPoolExecutor(max_workers=paralelo) as fila:
        for itens, erro in fila.map(fazer, _comandos(c, lista, busca, desde)):
            todos += itens
            if erro:
                avisar(f"{nome}: {erro}")
    if enviar and todos:
        entregar(todos, pasta=pasta, servico=servico)
    return _tabela(todos)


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


def opcoes(parser: argparse.ArgumentParser, acao: str) -> None:
    parser.add_argument("--url", help="padrão: DATALAKE_URL")
    parser.add_argument("--pasta", type=Path, default=PASTA, help="onde guardar (capturas)")
    if acao == "importar":
        parser.add_argument("origem", type=Path, help="pasta ou arquivo com o que você já tem")
        parser.add_argument("--fonte", help="de onde veio, quando não der para reconhecer")
        parser.add_argument("--tipo", help="captura (padrão), capa, movimentacao, publicacao...")
        parser.add_argument("--etiqueta", action="append", default=[], help="pode repetir")
        parser.add_argument("--endereco", metavar="URL", help="onde os PDFs desta pasta estão")
        parser.add_argument("--so-link", action="store_true", help="do PDF, sem o texto")
        parser.add_argument("--enviar", action="store_true", help="grava; sem isto, só mostra")
        return
    parser.add_argument("--conferir", action="store_true", help="só mostra o que faria")
    parser.add_argument("--paralelo", type=int, default=3, choices=range(1, 17), metavar="1-16")
    parser.add_argument("--por-minuto", type=int, default=60, help="por fonte; 0: sem limite")
    parser.add_argument("--sistema", help="só os pedidos deste sistema")
    parser.add_argument("--peca", help="só esta peça: movimentos, publicacoes...")
    parser.add_argument("--so", metavar="COLETOR", help="só este script")
    parser.add_argument("--insistir", action="store_true", help="repete o que não deu resultado")
    parser.add_argument("--repetir", type=int, metavar="MINUTOS", help="de novo a cada N minutos")


def executar(args: argparse.Namespace, http: httpx.Client | None = None) -> int:
    fazer: Callable[[], int]
    servico = Servico(args.url, http=http)
    if "origem" in args:
        ditos = ("pasta", "fonte", "tipo", "enviar", "endereco", "so_link")
        extra = {k: getattr(args, k) for k in ditos}
        return importar(servico, args.origem, etiquetas=args.etiqueta, **extra)
    if EXECUTOR[0] == "uv" and not args.conferir and not shutil.which("uv"):
        raise Parar("não achei o uv: https://docs.astral.sh/uv/getting-started/installation/")
    nomes = ("pasta", "paralelo", "por_minuto", "sistema", "peca", "so", "conferir", "insistir")
    fazer = lambda: capturar(servico, **{k: getattr(args, k) for k in nomes})  # noqa: E731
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
        argv = ["capturar", *argv]
    parser = argparse.ArgumentParser(description="Captura na sua máquina e entrega ao Datalake.")
    acoes = parser.add_subparsers(dest="acao", required=True)
    opcoes(acoes.add_parser("capturar", help="tudo o que falta (padrão)"), "capturar")
    opcoes(acoes.add_parser("importar", help="o que você já tem em disco"), "importar")
    return rodar(parser.parse_args(argv), http)


if __name__ == "__main__":
    sys.exit(main())
