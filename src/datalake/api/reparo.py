# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1", "selectolax>=0.3.21,<1", "jsonschema>=4,<5"]
# ///
"""Conserta um parser na sua máquina: baixa os casos, testa em segundos e envia a proposta.

    uv run reparo.py baixar                    # pega a próxima tarefa de parser, só para você
    uv run reparo.py baixar --grupo 12         # ou um grupo de capturas que ninguém entende
    uv run reparo.py baixar --script pje_capa  # ou um parser que já existe
    uv run reparo.py testar                    # roda o antigo e o novo em todos os casos
    uv run reparo.py enviar                    # propõe; o curador decide

Tudo fica na pasta ``reparo``: edite ``parser.py`` e deixe o resto como veio. ``casos/`` tem três
tipos: ``pendente`` (o que ninguém entende hoje, e o novo precisa ler), ``em_uso`` (o que o antigo
já lê, e o novo não pode piorar) e ``exemplo`` (caso aprovado). O serviço testa tudo de novo antes
de aceitar: aqui é só para errar rápido.

DATALAKE_URL e DATALAKE_TOKEN (papel ia, ou agente que pode ``propor``) vêm do ambiente ou do
``.env`` da pasta atual. Os casos são dados reais: não os ponha em repositório nem em chat.
O parser baixado roda aqui, na sua máquina, sem isolamento: leia antes.
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import httpx

PASTA = Path("reparo")
TENTATIVAS = 4
MOSTRAR = 12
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
        ler_env()
        url, token = os.environ.get("DATALAKE_URL"), os.environ.get("DATALAKE_TOKEN")
        if not url or not token:
            raise Parar("falta DATALAKE_URL ou DATALAKE_TOKEN, no ambiente ou no .env desta pasta")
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
    mod = ModuleType(caminho.stem)
    exec(compile(caminho.read_text(encoding="utf-8"), str(caminho), "exec"), mod.__dict__)  # noqa: S102
    return mod


def _rodar(mod: ModuleType | None, texto: str) -> tuple[Any, str | None]:
    """(o que saiu, por que não saiu)."""
    if mod is None:
        return None, "não havia parser"
    try:
        if not mod.reconhece(texto):
            return None, "não reconhece"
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


def _validador(pasta: Path) -> Callable[[Any], str | None]:
    schema = json.loads((pasta / "schema.json").read_text(encoding="utf-8"))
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


def testar(pasta: Path) -> dict[str, Any]:
    """Roda os dois parsers em cada caso. ``pronto``: lê as pendentes e não perde nada."""
    if not (pasta / "parser.py").exists():
        raise Parar(f"não há reparo em {pasta}: comece por baixar")
    limpar = _modulo(pasta / "limpeza.py").limpar_html
    try:
        novo = _modulo(pasta / "parser.py")
    except Exception as exc:
        raise Parar(f"parser.py não abre: {type(exc).__name__}: {exc}") from exc
    for nome in ("TIPO", "VERSAO", "reconhece", "extrai"):
        if not hasattr(novo, nome):
            raise Parar(f"parser.py precisa de {nome}")
    original = pasta / "original.py"
    antigo = _modulo(original) if original.exists() else None
    conferir = _validador(pasta)
    linhas = []
    for caminho in sorted((pasta / "casos").iterdir()):
        if caminho.suffix == ".esperado":
            continue
        origem = caminho.stem.partition("-")[0]
        texto = limpar(caminho.read_text(encoding="utf-8"))
        saida, erro = _rodar(novo, texto)
        erro = erro or conferir(saida)
        antes, _ = _rodar(antigo, texto)
        aprovado = caminho.with_suffix(".esperado")
        if antes is None and aprovado.exists():
            antes = json.loads(aprovado.read_text(encoding="utf-8"))
        linha: dict[str, Any] = {"caso": caminho.stem, "origem": origem, "erro": erro}
        if erro and antes is None and origem != "pendente":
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
    ruins = [x for x in linhas if x["situacao"] in ("falhou", "perdeu")]
    return {"pronto": bool(linhas) and not ruins and not avisos, "avisos": avisos, "casos": linhas}


def mostrar(r: dict[str, Any]) -> None:
    contagem: dict[str, int] = {}
    for x in r["casos"]:
        contagem[x["situacao"]] = contagem.get(x["situacao"], 0) + 1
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
            entrada = arquivo.read_text(encoding="utf-8")
            teste = {"nome": nome, "codigo": codigo, "entrada": entrada}
            saida = servico.chamar("POST", "/v1/testes/script", json=teste)
            if saida["valido"]:
                corpo["exemplos"] = [{"entrada": entrada, "esperado": saida["saida"]}]
    return dict(servico.chamar("POST", "/v1/propostas", json=corpo))


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Conserta um parser do Datalake aqui.")
    sub = parser.add_subparsers(dest="acao", required=True)
    b = sub.add_parser("baixar", help="código, schema e casos de um parser")
    b.add_argument("--grupo", type=int, help="grupo de capturas que ninguém entende")
    b.add_argument("--script", help="nome de um parser que já existe")
    t = sub.add_parser("testar", help="roda o antigo e o novo em todos os casos")
    t.add_argument("--json", action="store_true", help="a resposta inteira, para um programa")
    e = sub.add_parser("enviar", help="testa e propõe")
    e.add_argument("--nome", help="nome do parser, se é novo")
    e.add_argument("--assim-mesmo", action="store_true", help="a perda ou a mudança é de propósito")
    for s in (b, t, e):
        s.add_argument("--pasta", type=Path, default=PASTA)
    args = parser.parse_args(argv)
    try:
        if args.acao == "baixar":
            f = baixar(Servico(http), args.pasta, args.grupo, args.script)
            print(f"{f['casos']} casos em {args.pasta}/casos")
            if f["por_que"]:
                print(f["por_que"])
            if f["mascarado"]:
                print("Os casos vieram mascarados: datas e valores não são os verdadeiros.")
            print(f"Edite {args.pasta}/parser.py e rode: uv run reparo.py testar")
        elif args.acao == "testar":
            r = testar(args.pasta)
            if args.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                mostrar(r)
            return 0 if r["pronto"] else 1
        else:
            r = enviar(Servico(http), args.pasta, args.nome, args.assim_mesmo)
            print(f"Proposta {r['id']}: {r['script']}")
            for motivo in r["bloqueios"]:
                print(f"bloqueio: {motivo}")
            print("Agora o curador decide." if r["aprovavel"] else "Corrija e envie de novo.")
            return 0 if r["aprovavel"] else 1
    except Parar as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
