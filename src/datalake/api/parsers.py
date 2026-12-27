# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1", "selectolax>=0.3.21,<1", "jsonschema>=4,<5"]
# ///
"""Os parsers do Datalake na sua máquina: ler, comparar, melhorar e devolver.

No terminal, na pasta ligada, depois de ``uv run .datalake/datalake.py``:

    parsers lista                              # o que há para cada sistema
    parsers ler pagina.html                    # ou uma pasta: uma linha por arquivo
    parsers copiar eproc_captura_html          # o código, para você mudar
    parsers comparar eproc_captura_html eproc_captura_html.py capturas/
    parsers propor eproc_captura_html eproc_captura_html.py capturas/ --motivo "..."

No Jupyter, na mesma pasta (``pip install httpx selectolax jsonschema``):

    import sys; sys.path.insert(0, ".datalake")
    from parsers import Parsers
    p = Parsers()                       # baixa só o que mudou; sem rede, usa a cópia que tem
    p.ler("pagina.html")                # ou o HTML que você acabou de capturar
    p.ler_pasta("capturas/")            # tabela, se houver pandas
    p.comparar("eproc_captura_html", "meu_eproc.py", "capturas/")
    p.propor("eproc_captura_html", "meu_eproc.py", "lê a comarca no layout novo")

Nada do que você lê sai daqui: a proposta leva o código e a contagem do que mudou. O serviço testa
de novo com os casos dele, e o curador decide.

Para consertar o que o serviço já recebeu e não entendeu, com os casos dele:

    parsers baixar                             # pega a próxima tarefa de parser, só para você
    parsers baixar --grupo 12                  # ou um grupo de capturas que ninguém entende
    parsers baixar --script pje_capa           # ou um parser que já existe
    parsers testar                             # roda o antigo e o novo em todos os casos
    parsers enviar                             # propõe; o curador decide

Fica na pasta ``reparo``: edite ``parser.py`` e deixe o resto como veio. ``casos/`` tem três tipos:
``pendente`` (o que ninguém entende hoje, e o novo precisa ler), ``em_uso`` (o que o antigo já lê,
e o novo não pode piorar) e ``exemplo`` (caso aprovado).

O acesso é o da pasta ligada, ou DATALAKE_URL e DATALAKE_TOKEN (papel ia, ou agente que pode
``propor``) no ambiente ou no ``.env``. Os casos são dados reais: não os ponha em repositório nem
em chat.
Os parsers baixados rodam aqui, na sua máquina, sem isolamento: são os que o curador aprovou.
"""

import argparse
import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import httpx

PASTA = Path("reparo")
TENTATIVAS = 4
MOSTRAR = 12
NAO_RECONHECE = "não reconhece"
MODELO = '''"""Lê {tipo}. Função pura: recebe o texto e devolve um dicionário do schema."""

from selectolax.lexbor import LexborHTMLParser

TIPO = "{tipo}"
VERSAO = 1


def reconhece(item: str) -> bool:
    return False  # o que só esta página tem


def extrai(item: str) -> dict:
    dom = LexborHTMLParser(item)
    return {{}}
'''


class Parar(Exception):
    """O que a pessoa precisa resolver, em uma frase."""


def ler_env(caminho: Path = Path(".env")) -> None:
    if not caminho.is_file():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        nome, igual, valor = linha.strip().removeprefix("export ").partition("=")
        if igual and not nome.startswith("#"):
            os.environ.setdefault(nome.strip(), valor.strip().strip("\"'"))


class Servico:
    def __init__(self, http: httpx.Client | None = None) -> None:
        ler_env(Path(".datalake/acesso"))  # a pasta ligada pelo datalake.py
        ler_env()
        url, token = os.environ.get("DATALAKE_URL"), os.environ.get("DATALAKE_TOKEN")
        if not url or not token:
            raise Parar(
                "ligue esta pasta (datalake.py ligar), ou ponha DATALAKE_URL e "
                "DATALAKE_TOKEN no .env"
            )
        p = urlsplit(url)
        local = p.hostname in ("localhost", "127.0.0.1", "::1")
        if p.scheme != "https" and not (local and p.scheme == "http"):
            raise Parar("DATALAKE_URL precisa começar com https:// (o token vai junto)")
        self.base = f"{p.scheme}://{p.netloc}"
        self.http = http or httpx.Client(timeout=180)
        self.headers = {"Authorization": f"Bearer {token}"}

    def chamar(self, metodo: str, rota: str, **kw: Any) -> Any:
        for tentativa in range(1, TENTATIVAS + 1):
            r = None
            try:
                r = self.http.request(metodo, self.base + rota, headers=self.headers, **kw)
            except httpx.TransportError as exc:
                motivo = type(exc).__name__
            else:
                motivo = str(r.status_code)
                if r.is_success:
                    return r.json()
            # O limite por minuto diz quanto esperar; o do dia não diz, e esperar não adianta.
            pausa = r.headers.get("retry-after", "") if r is not None else ""
            if motivo == "429" and pausa.isdigit() and tentativa < TENTATIVAS:
                time.sleep(min(int(pausa), 120))
                continue
            if r is not None and r.status_code < 500 and r.status_code != 409:
                break
            if tentativa < TENTATIVAS:
                time.sleep(2**tentativa)
        detalhe = motivo
        if r is not None:
            try:
                detalhe = r.json()["detail"]
            except (ValueError, KeyError, TypeError):
                detalhe = r.text[:300]
        raise Parar(f"{rota.partition('?')[0]} ({motivo}): {detalhe}")


# --- Baixar ---------------------------------------------------------------------------------


def _extensao(texto: str) -> str:
    inicio = texto.lstrip()[:1]
    return ".html" if inicio == "<" else ".json" if inicio in "{[" and inicio else ".txt"


def baixar(
    servico: Servico, pasta: Path, grupo: int | None, script: str | None, tipo: str | None = None
) -> dict[str, Any]:
    """``tipo``: parser novo, com casos que já estão nesta máquina (é o ``datalake.py`` que usa)."""
    if (pasta / "parser.py").exists():
        raise Parar(f"{pasta} já tem um reparo: envie, apague a pasta ou use --pasta outra")
    tarefa = None
    if grupo is None and script is None and tipo is None:
        for tipo in ("parser", "fonte"):
            r = servico.chamar("POST", "/v1/tarefas:proxima", json={"tipo": tipo})
            if tarefa := r["tarefa"]:
                break
        else:
            raise Parar("nenhum parser precisando de conserto agora")
        grupo, script = tarefa.get("grupo_id"), tarefa.get("script")
    params = {
        k: v for k, v in (("grupo_id", grupo), ("script", script), ("tipo", tipo)) if v is not None
    }
    kit = servico.chamar("GET", "/v1/operacao/kit", params=params)
    casos = pasta / "casos"
    casos.mkdir(parents=True, exist_ok=True)
    (pasta / ".gitignore").write_text("*\n", encoding="utf-8")  # são dados reais
    for c in kit["casos"]:
        nome = "".join(x if x.isalnum() or x in "-_" else "_" for x in c["nome"])
        (casos / (nome + _extensao(c["entrada"]))).write_text(c["entrada"], encoding="utf-8")
        if "esperado" in c:
            texto = json.dumps(c["esperado"], ensure_ascii=False, indent=2)
            (casos / f"{nome}.esperado").write_text(texto, encoding="utf-8")
    (pasta / "limpeza.py").write_text(kit["limpeza"], encoding="utf-8")
    (pasta / "schema.json").write_text(
        json.dumps(kit["schema"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if kit["codigo"]:
        (pasta / "original.py").write_text(kit["codigo"], encoding="utf-8")
    ficha = {k: kit[k] for k in ("nome", "tipo", "grupo_id", "versao", "mascarado")}
    ficha["chave"] = tarefa["chave"] if tarefa else None
    (pasta / "tarefa.json").write_text(json.dumps(ficha, ensure_ascii=False, indent=2), "utf-8")
    codigo = kit["codigo"] or MODELO.format(tipo=kit["tipo"])
    (pasta / "parser.py").write_text(codigo, encoding="utf-8")
    return ficha | {"casos": len(kit["casos"]), "por_que": tarefa["por_que"] if tarefa else None}


# --- Testar ---------------------------------------------------------------------------------


def _modulo(caminho: Path) -> ModuleType:
    return _codigo(caminho.stem, caminho.read_text(encoding="utf-8"))


def _codigo(nome: str, codigo: str) -> ModuleType:
    mod = ModuleType(nome)
    exec(compile(codigo, f"{nome}.py", "exec"), mod.__dict__)  # noqa: S102
    return mod


def _rodar(mod: ModuleType | None, texto: str) -> tuple[Any, str | None]:
    """(o que saiu, por que não saiu)."""
    if mod is None:
        return None, "não havia parser"
    try:
        if not mod.reconhece(texto):
            return None, NAO_RECONHECE
        return json.loads(json.dumps(mod.extrai(texto), ensure_ascii=False)), None
    except Exception as exc:
        quadro = exc.__traceback__
        while quadro and quadro.tb_next:
            quadro = quadro.tb_next
        linha = quadro.tb_lineno if quadro else "?"
        return None, f"{type(exc).__name__}: {exc} (linha {linha})"


def _folhas(x: Any, onde: str = "") -> dict[str, Any]:
    if isinstance(x, dict) and x:
        return {k: v for c, i in x.items() for k, v in _folhas(i, f"{onde}.{c}".strip(".")).items()}
    if isinstance(x, list) and x:
        return {k: v for n, i in enumerate(x) for k, v in _folhas(i, f"{onde}[{n}]").items()}
    return {} if x in (None, "", [], {}) else {onde: x}


def comparar(antes: Any, depois: Any) -> dict[str, list[str]]:
    a, d = _folhas(antes), _folhas(depois)
    return {
        "perdeu": sorted(a.keys() - d.keys()),
        "ganhou": sorted(d.keys() - a.keys()),
        "mudou": sorted(k for k in a.keys() & d.keys() if a[k] != d[k]),
    }


def _validador(schema: Any) -> Callable[[Any], str | None]:
    if not schema:
        return lambda _: None
    from jsonschema import Draft202012Validator

    v = Draft202012Validator(schema)

    def conferir(dados: Any) -> str | None:
        for erro in v.iter_errors(dados):
            onde = ".".join(str(p) for p in erro.absolute_path) or "raiz"
            return f"schema, em {onde}: {erro.message[:200]}"
        return None

    return conferir


def _abrir(caminho: Path) -> ModuleType:
    try:
        novo = _modulo(caminho)
    except Exception as exc:
        raise Parar(f"{caminho.name} não abre: {type(exc).__name__}: {exc}") from exc
    for nome in ("TIPO", "VERSAO", "reconhece", "extrai"):
        if not hasattr(novo, nome):
            raise Parar(f"{caminho.name} precisa de {nome}")
    return novo


def _julgar(
    novo: ModuleType,
    antigo: ModuleType | None,
    schema: Any,
    casos: Iterable[tuple[str, str, str, Any]],
) -> dict[str, Any]:
    """Os dois parsers em cada caso (nome, origem, texto limpo, saída aprovada). ``pronto``: lê as
    pendentes e não perde nada."""
    conferir = _validador(schema)
    linhas = []
    for nome, origem, texto, aprovado in casos:
        saida, erro = _rodar(novo, texto)
        erro = erro or conferir(saida)
        antes, _ = _rodar(antigo, texto)
        antes = aprovado if antes is None else antes
        linha: dict[str, Any] = {"caso": nome, "origem": origem, "erro": erro}
        nao_e_dele = erro == NAO_RECONHECE if origem == "arquivo" else origem != "pendente"
        if erro and antes is None and nao_e_dele:
            # O antigo também não lê (outro parser venceu, ou a máscara tirou o que ele usa).
            linha["situacao"] = "ignorado"
        elif erro:
            linha["situacao"] = "falhou"
        elif antes is None or origem == "pendente":
            linha |= {"situacao": "leu", "campos": len(_folhas(saida))}
        else:
            linha |= {k: v for k, v in comparar(antes, saida).items() if v}
            linha["situacao"] = (
                "perdeu"
                if "perdeu" in linha
                else "mudou"
                if linha.keys() & {"ganhou", "mudou"}
                else "igual"
            )
        linhas.append(linha)
    avisos = []
    if antigo and novo.VERSAO <= antigo.VERSAO:
        avisos.append(f"aumente VERSAO: ainda é {novo.VERSAO}, e a em uso é {antigo.VERSAO}")
    if linhas and all(x["situacao"] == "ignorado" for x in linhas):
        avisos.append("nenhum dos dois parsers lê estes arquivos")
    ruins = [x for x in linhas if x["situacao"] in ("falhou", "perdeu")]
    return {"pronto": bool(linhas) and not ruins and not avisos, "avisos": avisos, "casos": linhas}


def testar(pasta: Path) -> dict[str, Any]:
    if not (pasta / "parser.py").exists():
        raise Parar(f"não há reparo em {pasta}: comece por baixar")
    limpar = _modulo(pasta / "limpeza.py").limpar_html
    original = pasta / "original.py"

    def casos() -> Iterable[tuple[str, str, str, Any]]:
        for caminho in sorted((pasta / "casos").iterdir()):
            if caminho.suffix == ".esperado":
                continue
            esperado = caminho.with_suffix(".esperado")
            aprovado = json.loads(esperado.read_text("utf-8")) if esperado.exists() else None
            texto = limpar(caminho.read_text(encoding="utf-8"))
            yield caminho.stem, caminho.stem.partition("-")[0], texto, aprovado

    schema = json.loads((pasta / "schema.json").read_text(encoding="utf-8"))
    antigo = _modulo(original) if original.exists() else None
    return _julgar(_abrir(pasta / "parser.py"), antigo, schema, casos())


def mostrar(r: dict[str, Any]) -> None:
    contagem = _contar(x["situacao"] for x in r["casos"])
    for x in r["casos"]:
        if x["situacao"] in ("igual", "ignorado"):
            continue
        print(f"{x['situacao']:8} {x['caso']}" + (f": {x['erro']}" if x["erro"] else ""))
        if "campos" in x:
            print(f"         {x['campos']} valores lidos")
        for o_que in ("perdeu", "ganhou", "mudou"):
            if caminhos := x.get(o_que):
                resto = f" (+{len(caminhos) - MOSTRAR})" if len(caminhos) > MOSTRAR else ""
                print(f"         {o_que}: {', '.join(caminhos[:MOSTRAR])}{resto}")
    for a in r["avisos"]:
        print(f"atenção: {a}")
    print("; ".join(f"{k}: {n}" for k, n in sorted(contagem.items())) or "nenhum caso")
    print("Pronto para enviar." if r["pronto"] else "Ainda não: corrija e teste de novo.")


# --- Enviar ---------------------------------------------------------------------------------


def _exemplo(servico: Servico, corpo: dict[str, Any], entrada: str) -> list[dict[str, Any]]:
    """O caso que acompanha a proposta, com a saída que o próprio serviço obteve."""
    teste = {"nome": corpo["nome"], "codigo": corpo["codigo"], "entrada": entrada}
    r = servico.chamar("POST", "/v1/testes/script", json=teste)
    return [{"entrada": entrada, "esperado": r["saida"]}] if r["valido"] else []


def enviar(servico: Servico, pasta: Path, nome: str | None, assim_mesmo: bool) -> dict[str, Any]:
    r = testar(pasta)
    if not r["pronto"] and not assim_mesmo:
        mostrar(r)
        raise Parar("não enviei. Se a diferença é de propósito, use --assim-mesmo")
    ficha = json.loads((pasta / "tarefa.json").read_text(encoding="utf-8"))
    nome = nome or ficha["nome"]
    if not nome:
        raise Parar("parser novo precisa de nome: enviar --nome tjxx_capa")
    codigo = (pasta / "parser.py").read_text(encoding="utf-8")
    corpo: dict[str, Any] = {"nome": nome, "codigo": codigo}
    if ficha["grupo_id"]:
        corpo["grupo_id"] = ficha["grupo_id"]
    # Parser sem exemplo aprovado precisa de um: vai um caso que ele leu, com a saída do serviço.
    if not any(x["origem"] == "exemplo" for x in r["casos"]):
        lidos = [x for x in r["casos"] if not x["erro"]]
        lidos.sort(key=lambda x: x["origem"] != "pendente")
        if lidos:
            [arquivo] = [
                c
                for c in (pasta / "casos").iterdir()
                if c.stem == lidos[0]["caso"] and c.suffix != ".esperado"
            ]
            corpo["exemplos"] = _exemplo(servico, corpo, arquivo.read_text(encoding="utf-8"))
    return dict(servico.chamar("POST", "/v1/propostas", json=corpo))


# --- Ler por aqui ---------------------------------------------------------------------------

LEGIVEIS = {".html", ".htm", ".xhtml", ".json", ".txt", ""}
PARECE_HTML = re.compile(r"<\s*(!doctype|html|head|body|div|table|span|p|tr|td|a|ul|li)\b", re.I)
# Reconhecem quase tudo: só valem se nenhum outro parser reconheceu.
POR_ULTIMO = ("peticao-inicial", "descoberta", "pagina-lixo")


def _texto(entrada: Any) -> str:
    """Um arquivo, o texto que você acabou de capturar ou o JSON já aberto."""
    if isinstance(entrada, (dict, list)):
        return json.dumps(entrada, ensure_ascii=False)
    if isinstance(entrada, str) and (
        entrada.lstrip()[:1] in tuple("<{[") or "\n" in entrada or len(entrada) > 1_000
    ):
        return entrada
    if isinstance(entrada, bytes):
        corpo = entrada
    elif (caminho := Path(entrada)).is_file():
        corpo = caminho.read_bytes()
    else:
        raise Parar(f"não achei o arquivo {caminho}")
    try:
        return corpo.decode("utf-8-sig")
    except UnicodeDecodeError:  # página antiga
        return corpo.decode("cp1252", "replace")


def _formato(texto: str) -> str:
    if texto.lstrip()[:1] in ("{", "["):
        with contextlib.suppress(ValueError):
            json.loads(texto)
            return "json"
    return "html" if PARECE_HTML.search(texto[:4096]) else "texto"


def _linha(leitura: dict[str, Any]) -> dict[str, Any]:
    """A leitura numa linha: valor simples vira coluna, e lista vira a contagem."""
    colunas: dict[str, Any] = {}
    dados = leitura["dados"] or {}
    for parte in [f["dados"] for f in dados["fragmentos"]] if "fragmentos" in dados else [dados]:
        for campo, valor in parte.items():
            if isinstance(valor, list):
                colunas[campo] = colunas.get(campo, 0) + len(valor)
            elif valor is not None and not isinstance(valor, dict):
                nome = "numero" if campo == "numero_processo" else campo
                colunas.setdefault(nome, valor)
    return colunas


class Parsers:
    """Os parsers em uso no serviço, numa pasta daqui."""

    def __init__(
        self,
        pasta: str | Path = ".parsers",
        http: httpx.Client | None = None,
        atualizar: bool = True,
    ) -> None:
        self.pasta, self._http = Path(pasta), http
        self._modulos: dict[str, ModuleType] = {}
        self._comparados: dict[str, dict[str, Any]] = {}
        self._bib: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):  # sem cópia, ou cópia estragada: baixa
            self._bib = json.loads((self.pasta / "biblioteca.json").read_text(encoding="utf-8"))
        if atualizar or not self._bib:
            try:
                self.atualizar()
            except Parar as exc:
                if not self._bib:
                    raise
                print(f"Sem o serviço ({exc}). Vale a cópia de {self._bib['baixada_em']}.")

    def atualizar(self) -> list[str]:
        """Baixa o que mudou no serviço e diz o quê."""
        servico = Servico(self._http)
        novo = servico.chamar("GET", "/v1/operacao/parsers")
        antes = {p["nome"]: p for p in self._bib.get("parsers", [])}
        mudou = []
        for p in novo["parsers"]:
            a = antes.get(p["nome"], {})
            if (a.get("sha"), a.get("schema_versao")) == (p["sha"], p["schema_versao"]):
                p |= {"codigo": a["codigo"], "schema": a["schema"]}
                continue
            r = servico.chamar("GET", f"/v1/operacao/scripts/{p['nome']}")
            p |= {k: r[k] for k in ("versao", "sha", "codigo", "schema")}
            mudou.append(f"{p['nome']} v{p['versao']}")
        novo["baixada_em"] = time.strftime("%d/%m/%Y %H:%M")
        self.pasta.mkdir(parents=True, exist_ok=True)
        (self.pasta / ".gitignore").write_text("*\n", encoding="utf-8")
        provisorio = self.pasta / "biblioteca.tmp"
        provisorio.write_text(json.dumps(novo, ensure_ascii=False), encoding="utf-8")
        provisorio.replace(self.pasta / "biblioteca.json")
        self._bib = novo
        print(f"{len(novo['parsers'])} parsers; baixados agora: {', '.join(mudou) or 'nenhum'}")
        return mudou

    def lista(self) -> list[dict[str, Any]]:
        """Um item por parser: sistema, o que lê, versão e quanto acerta."""
        campos = ("nome", "versao", "sistema", "tipo", "formatos", "descricao", "leituras")
        return [{k: p[k] for k in (*campos, "sucesso_pct")} for p in self._bib["parsers"]]

    def _parser(self, nome: str) -> dict[str, Any] | None:
        return next((p for p in self._bib["parsers"] if p["nome"] == nome), None)

    def _abrir(self, p: dict[str, Any]) -> ModuleType:
        if p["sha"] not in self._modulos:
            self._modulos[p["sha"]] = _codigo(p["nome"], p["codigo"])
        return self._modulos[p["sha"]]

    def _limpar(self, texto: str) -> str:
        if "limpeza" not in self._modulos:
            self._modulos["limpeza"] = _codigo("limpeza", self._bib["limpeza"])
        return str(self._modulos["limpeza"].limpar_html(texto))

    def _candidatos(self, formato: str, tipo: str | None) -> list[list[dict[str, Any]]]:
        """Grupos em ordem: o primeiro em que alguém reconhece decide, como no serviço. Lá o tipo
        vem com a captura; aqui, sem ele, a captura completa vem antes das partes."""
        grupos: dict[Any, list[dict[str, Any]]] = {}
        for p in self._bib["parsers"]:
            t = p["tipo"]
            if (tipo and t not in (tipo, "pagina-lixo")) or (
                p["formatos"] and formato not in p["formatos"]
            ):
                continue
            ultimo = POR_ULTIMO.index(t) + 1 if t in POR_ULTIMO else 0
            grupos.setdefault((ultimo, t != "captura", t, -p["prioridade"]), []).append(p)
        return [grupos[k] for k in sorted(grupos)]

    def ler(self, entrada: Any, tipo: str | None = None) -> dict[str, Any]:
        """{parser, versao, tipo, dados, erro}. ``entrada``: arquivo, texto ou JSON aberto.
        ``tipo``: só quando mais de um parser serve e você sabe qual quer (capa, publicacao...)."""
        texto = _texto(entrada)
        r: dict[str, Any] = dict.fromkeys(("parser", "versao", "tipo", "dados", "erro"))
        formato, texto = _formato(texto), self._limpar(texto)
        for grupo in self._candidatos(formato, tipo):
            lidos = [(p, *_rodar(self._abrir(p), texto)) for p in grupo]
            lidos = [x for x in lidos if x[2] != NAO_RECONHECE]
            if len(lidos) > 1:
                return r | {
                    "erro": f"mais de um reconhece: {', '.join(x[0]['nome'] for x in lidos)}"
                }
            if lidos:
                [(p, dados, erro)] = lidos
                quem = {"parser": p["nome"], "versao": p["versao"], "tipo": p["tipo"]}
                return r | quem | {"dados": dados, "erro": erro}
        return r | {"erro": "nenhum parser reconhece"}

    def ler_pasta(self, pasta: str | Path, tipo: str | None = None) -> Any:
        """Uma linha por arquivo, com quem leu, os valores simples e o tamanho das listas. ``dados``
        tem tudo. DataFrame, se houver pandas."""
        linhas = []
        for c in self._arquivos(pasta):
            r = self.ler(c, tipo)
            linhas.append({"arquivo": str(c.relative_to(pasta)), **_linha(r), **r})
        try:
            import pandas  # type: ignore[import-untyped]
        except ImportError:
            return linhas
        return pandas.DataFrame(linhas)

    def _arquivos(self, pasta: str | Path) -> list[Path]:
        raiz = Path(pasta)
        if not raiz.is_dir():
            raise Parar(f"não achei a pasta {raiz}")
        todos = [
            c
            for c in sorted(raiz.rglob("*"))
            if c.is_file() and not any(p.startswith(".") for p in c.relative_to(raiz).parts)
        ]
        servem = [c for c in todos if c.suffix.lower() in LEGIVEIS]
        if len(todos) > len(servem):
            print(f"{len(todos) - len(servem)} arquivo(s) de fora: só leio HTML, JSON e texto.")
        return servem

    def copiar(self, nome: str, destino: str | Path | None = None) -> Path:
        """O código em uso, num arquivo para você mudar."""
        p, caminho = self._parser(nome), Path(destino or f"{nome}.py")
        if p is None:
            raise Parar(f"não há parser {nome}: veja lista()")
        if caminho.exists():
            raise Parar(f"{caminho} já existe: escolha outro nome")
        caminho.write_text(p["codigo"], encoding="utf-8")
        return caminho

    def comparar(self, nome: str, arquivo: str | Path, pasta: str | Path) -> dict[str, Any]:
        """O parser em uso e o seu, nos mesmos arquivos: o que ganhou, perdeu e mudou."""
        novo, atual = _abrir(Path(arquivo)), self._parser(nome)
        if atual:
            schema = atual["schema"]
        else:
            schema = Servico(self._http).chamar("GET", f"/v1/tipos/{novo.TIPO}/schema")
        raiz = Path(pasta)
        r = _julgar(
            novo,
            self._abrir(atual) if atual else None,
            schema,
            (
                (str(c.relative_to(raiz)), "arquivo", self._limpar(_texto(c)), None)
                for c in self._arquivos(raiz)
            ),
        )
        self._comparados[Path(arquivo).read_text(encoding="utf-8")] = r
        mostrar(r)
        return r

    def propor(
        self,
        nome: str,
        arquivo: str | Path,
        motivo: str,
        exemplo: str | Path | None = None,
        assim_mesmo: bool = False,
    ) -> dict[str, Any]:
        """Manda o código e a contagem do que mudou na última comparação. ``exemplo``: um arquivo
        que você aceita mandar junto, para virar caso de teste; parser novo precisa de um."""
        codigo = Path(arquivo).read_text(encoding="utf-8")
        r = self._comparados.get(codigo)
        if r is None:
            raise Parar(
                "compare antes: comparar(nome, arquivo, pasta), com o arquivo como está agora"
            )
        if not r["pronto"] and not assim_mesmo:
            raise Parar("não enviei: veja a comparação. É de propósito? use assim_mesmo=True")
        corpo: dict[str, Any] = {"nome": nome, "codigo": codigo, "motivo": motivo}
        corpo["comparacao"] = _resumo(r["casos"])
        servico = Servico(self._http)
        if exemplo is not None:
            corpo["exemplos"] = _exemplo(servico, corpo, _texto(Path(exemplo)))
            if not corpo["exemplos"]:
                raise Parar(f"não enviei: no serviço, o seu parser não lê {exemplo}")
        p = dict(servico.chamar("POST", "/v1/propostas", json=corpo))
        _dizer(p)
        return p


def _resumo(casos: list[dict[str, Any]]) -> dict[str, Any]:
    """Só nomes de campo e contagens: nem valor, nem nome de arquivo."""
    r: dict[str, Any] = {"arquivos": len(casos), "situacoes": _contar(x["situacao"] for x in casos)}
    for o_que in ("ganhou", "perdeu", "mudou"):
        campos = (c for x in casos for c in {re.sub(r"\[\d+\]", "[]", c) for c in x.get(o_que, [])})
        r[o_que] = _contar(campos)
    return r


def _contar(itens: Iterable[str]) -> dict[str, int]:
    r: dict[str, int] = {}
    for i in itens:
        r[i] = r.get(i, 0) + 1
    return r


def _dizer(r: dict[str, Any]) -> None:
    print(f"Proposta {r['id']}: {r['script']}")
    for motivo in r["bloqueios"]:
        print(f"bloqueio: {motivo}")
    if r["estado"] == "aprovada":
        print("Já vale: a aprovação automática deste parser está ligada.")
    elif r["aprovavel"]:
        print("Agora o curador decide.")
    else:
        print(
            "Só com o curador aceitando a perda." if r["so_perda"] else "Corrija e envie de novo."
        )


def _por_aqui(args: argparse.Namespace, http: httpx.Client | None) -> int:
    with contextlib.redirect_stdout(sys.stderr):  # a saída fica só com o resultado
        p = Parsers(http=http)
    if args.acao == "lista":
        for x in p.lista():
            acerto = f", acerta {x['sucesso_pct']}%" if x["leituras"] else ""
            print(f"{x['sistema'] or '-':8} {x['nome']} v{x['versao']}{acerto}: {x['descricao']}")
    elif args.acao == "ler":
        varios = args.caminho.is_dir()
        with contextlib.redirect_stdout(sys.stderr):
            arquivos = p._arquivos(args.caminho) if varios else [args.caminho]
        falhas = 0
        for c in arquivos:
            r = p.ler(c, args.tipo)
            falhas += r["erro"] is not None
            print(
                json.dumps(
                    {"arquivo": str(c)} | r, ensure_ascii=False, indent=None if varios else 1
                )
            )
        return 1 if falhas else 0
    elif args.acao == "copiar":
        print(p.copiar(args.nome))
    else:
        r = p.comparar(args.nome, args.arquivo, args.capturas)
        if args.acao == "comparar":
            return 0 if r["pronto"] else 1
        r = p.propor(args.nome, args.arquivo, args.motivo, args.exemplo, args.assim_mesmo)
        return 0 if r["aprovavel"] else 1
    return 0


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Os parsers do Datalake na sua máquina.")
    sub = parser.add_subparsers(dest="acao", required=True)
    sub.add_parser("lista", help="os parsers em uso, por sistema")
    o = sub.add_parser("ler", help="lê um arquivo ou uma pasta; a saída é JSON")
    o.add_argument("caminho", type=Path)
    o.add_argument("--tipo", help="quando mais de um parser serve")
    c = sub.add_parser("copiar", help="o código de um parser, para mudar")
    c.add_argument("nome")
    m = sub.add_parser("comparar", help="o parser em uso e o seu, nos mesmos arquivos")
    q = sub.add_parser("propor", help="compara e manda o seu para o curador decidir")
    for s in (m, q):
        s.add_argument("nome", help="o parser em uso, ou o nome do novo")
        s.add_argument("arquivo", type=Path, help="o seu .py")
        s.add_argument("capturas", type=Path, help="a pasta com os arquivos")
    q.add_argument("--motivo", required=True, help="o que melhora, em uma frase")
    q.add_argument("--exemplo", type=Path, help="um arquivo que pode ir junto, como caso de teste")
    b = sub.add_parser("baixar", help="código, schema e casos de um parser")
    b.add_argument("--grupo", type=int, help="grupo de capturas que ninguém entende")
    b.add_argument("--script", help="nome de um parser que já existe")
    t = sub.add_parser("testar", help="roda o antigo e o novo em todos os casos")
    t.add_argument("--json", action="store_true", help="a resposta inteira, para um programa")
    e = sub.add_parser("enviar", help="testa e propõe")
    e.add_argument("--nome", help="nome do parser, se é novo")
    e.add_argument("--assim-mesmo", action="store_true", help="a perda ou a mudança é de propósito")
    q.add_argument("--assim-mesmo", action="store_true", help="a perda é de propósito")
    for s in (b, t, e):
        s.add_argument("--pasta", type=Path, default=PASTA)
    args = parser.parse_args(argv)
    try:
        if args.acao in ("lista", "ler", "copiar", "comparar", "propor"):
            return _por_aqui(args, http)
        if args.acao == "baixar":
            f = baixar(Servico(http), args.pasta, args.grupo, args.script)
            print(f"{f['casos']} casos em {args.pasta}/casos")
            if f["por_que"]:
                print(f["por_que"])
            if f["mascarado"]:
                print("Os casos vieram mascarados: datas e valores não são os verdadeiros.")
            print(
                f"Edite {args.pasta}/parser.py e rode: uv run .datalake/datalake.py parsers testar"
            )
        elif args.acao == "testar":
            r = testar(args.pasta)
            if args.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                mostrar(r)
            return 0 if r["pronto"] else 1
        else:
            r = enviar(Servico(http), args.pasta, args.nome, args.assim_mesmo)
            _dizer(r)
            return 0 if r["aprovavel"] else 1
    except Parar as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
