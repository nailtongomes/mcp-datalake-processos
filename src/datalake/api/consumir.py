# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""Cliente de consumo do Datalake: uv run consumir.py URL --help.

No seu código: ``with Datalake(url, token) as d: d.ficha("0801234-12.2024.8.20.0001")``.
"""

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

CNJ = re.compile(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}")
POR_CHAMADA = 20
TENTATIVAS = 5


class ErroConsumo(ValueError):
    """Mensagem local segura para o terminal."""


def origem(texto: str) -> httpx.URL:
    """O token só vai para HTTPS, ou para a própria máquina."""
    url = httpx.URL(texto)
    local = url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
    if (
        not url.host
        or (url.scheme != "https" and not local)
        or url.userinfo
        or url.raw_path != b"/"
        or url.fragment
    ):
        raise ErroConsumo("Use uma origem HTTPS sem caminho ou HTTP em localhost.")
    return url


class Datalake:
    """Leitura e pedidos de captura com o token de cliente."""

    def __init__(self, url: str, token: str, http: httpx.Client | None = None) -> None:
        if not token or not token.isascii() or not token.isprintable():
            raise ErroConsumo("Configure DATALAKE_TOKEN no ambiente.")
        self.http = http or httpx.Client(base_url=origem(url), timeout=60, follow_redirects=False)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._guardadas: dict[str, tuple[str, dict[str, Any]]] = {}
        self.dias_do_token: int | None = None  # preenchido quando o token está para vencer

    def __enter__(self) -> "Datalake":
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def _chamar(self, metodo: str, rota: str, **kw: Any) -> httpx.Response:
        headers = {**self._headers, **kw.pop("headers", {})}
        for tentativa in range(1, TENTATIVAS + 1):
            # Ler de novo é seguro, e o pedido repetido devolve o mesmo protocolo. Serviço em
            # atualização derruba a conexão ou responde 502 por alguns segundos.
            try:
                r = self.http.request(metodo, rota, headers=headers, **kw)
            except httpx.TransportError:
                if tentativa == TENTATIVAS:
                    raise
                time.sleep(2**tentativa)
                continue
            if r.status_code not in (429, 502, 503, 504) or tentativa == TENTATIVAS:
                break
            pausa = r.headers.get("Retry-After", "")
            time.sleep(min(int(pausa) if pausa.isdigit() else 2**tentativa, 60))
        if (dias := r.headers.get("X-Datalake-Token-Dias", "")).isdigit():
            self.dias_do_token = int(dias)
        return r

    def _ler(self, rota: str, **params: Any) -> dict[str, Any]:
        limpos = {k: v for k, v in params.items() if v is not None}
        return dict(self._chamar("GET", rota, params=limpos).raise_for_status().json())

    def buscar(self, **filtros: Any) -> Iterator[dict[str, Any]]:
        """Todos os processos do recorte (``q="maria", classe="..."``), página a página."""
        depois = None
        while True:
            pagina = self._ler("/v1/entidades", limite=500, depois_de=depois, **filtros)
            yield from pagina["itens"]
            depois = pagina["proximo"]
            if not depois:
                return

    def ficha(self, numero: str) -> dict[str, Any]:
        """A ficha completa. Repetir a chamada só baixa de novo se algo mudou (ETag)."""
        etag, guardada = self._guardadas.get(numero, ("", {}))
        r = self._chamar(
            "GET", f"/v1/entidades/{numero}", headers={"If-None-Match": etag} if etag else {}
        )
        if r.status_code == 304:
            return guardada
        ficha = dict(r.raise_for_status().json())
        if novo := r.headers.get("ETag"):
            self._guardadas[numero] = (novo, ficha)
        return ficha

    def carteira(self, em_nome_de: str, **filtros: Any) -> dict[str, Any]:
        """O que pede atenção e como a carteira está indo, do lado do cliente que você disser:
        CPF, CNPJ, OAB, "parte autora" ou "parte ré". ``por="orgao_julgador"`` separa por
        vara; ``lista="pagar"`` traz os processos daquele grupo, em páginas."""
        return self._ler("/v1/analises/carteira", em_nome_de=em_nome_de, **filtros)

    def fichas(
        self, numeros: list[str], formato: str = "json", em_nome_de: str | None = None
    ) -> Iterator[dict[str, Any]]:
        """Várias fichas, na ordem pedida, cada uma com o ``estado`` dela. ``resumida``: uma tela
        por processo, com o que se usa no dia a dia; ``em_nome_de``, só nela, diz se o cliente
        ganhou ou perdeu."""
        fila = list(dict.fromkeys(numeros))
        while fila:
            r = self._ler(
                "/v1/fichas",
                numeros=",".join(fila[:POR_CHAMADA]),
                formato=formato,
                em_nome_de=em_nome_de,
            )
            yield from r["itens"]
            fila = r["faltam"] + fila[POR_CHAMADA:]

    def mudadas(
        self,
        depois_de: str | None = None,
        formato: str = "resumida",
        em_nome_de: str | None = None,
    ) -> Iterator[tuple[list[dict[str, Any]], str | None]]:
        """A carteira toda na primeira vez e, depois, só o que mudou ou entrou nela.

        Cada volta traz as fichas de uma página e o cursor novo: grave as fichas, guarde o cursor
        e mande-o em ``depois_de`` na vez seguinte. Parou no meio? Nada se perde."""
        while True:
            r = self._ler(
                "/v1/fichas",
                formato=formato,
                depois_de=depois_de,
                limite=100,
                em_nome_de=em_nome_de,
            )
            depois_de = r["proximo"]
            yield [i["ficha"] for i in r["itens"] if i["estado"] == "ok"], depois_de
            if not r["mais"]:
                return

    def andamentos(self, numero: str, **filtros: Any) -> Iterator[dict[str, Any]]:
        """Do mais novo para o mais antigo. Filtros: lista, q, desde, ate."""
        depois = None
        while True:
            pagina = self._ler(
                f"/v1/entidades/{numero}/andamentos", limite=200, depois_de=depois, **filtros
            )
            yield from pagina["itens"]
            depois = pagina["proximo"]
            if not depois:
                return

    def mudancas(self, depois_de: int = 0, **filtros: Any) -> tuple[list[dict[str, Any]], int]:
        """Eventos depois do cursor e o cursor novo. Guarde o cursor só depois de tratar."""
        itens: list[dict[str, Any]] = []
        while True:
            pagina = self._ler("/v1/eventos", depois_de=depois_de, limite=1000, **filtros)
            itens += pagina["itens"]
            depois_de = pagina["proximo"]
            if len(pagina["itens"]) < 1000:
                return itens, depois_de

    def obter(
        self, numeros: list[str], pecas: list[str] | None = None, **opcoes: Any
    ) -> dict[str, Any]:
        """Quero estes processos: entrega o que está em dia e pede a captura do resto.

        Chame de novo mais tarde para acompanhar; repetir não duplica o pedido. Até 20 por vez.
        Opções: ``max_dias``, ``atualizar``, ``etiqueta``, ``formato`` (simples, md, resumo)."""
        corpo = {"numeros": numeros, "pecas": pecas or [], **opcoes}
        return dict(self._chamar("POST", "/v1/processos", json=corpo).raise_for_status().json())

    def solicitar(self, numeros: list[str], pecas: list[str]) -> dict[str, Any]:
        """Pede captura: dados, peticao_inicial, copia_integral. Até 100 processos."""
        r = self._chamar("POST", "/v1/solicitacoes:lote", json={"numeros": numeros, "pecas": pecas})
        return dict(r.raise_for_status().json())

    def sincronizar(self, pasta: Path, formato: str = "json") -> dict[str, int]:
        """Mantém uma pasta com um JSON por processo da carteira, baixando só o que mudou.
        ``formato="resumida"``: a ficha que cabe numa tela. Use uma pasta para cada formato.

        Compara a lista com o que já foi baixado, em vez de seguir os eventos: assim entra também
        o processo antigo que só agora foi liberado para este token. Interromper é seguro."""
        pasta.mkdir(parents=True, exist_ok=True)
        controle = pasta / "_estado.json"
        antes = json.loads(controle.read_text("utf-8")) if controle.exists() else {}
        atuais = {
            i["entidade"]: i["atualizado_em"]
            for i in self.buscar()
            if CNJ.fullmatch(i["entidade"])  # o nome vira arquivo: só número CNJ
        }
        pendentes = [
            n
            for n, quando in atuais.items()
            if antes.get(n) != quando or not (pasta / f"{n}.json").exists()
        ]
        baixadas = 0
        for i in range(0, len(pendentes), POR_CHAMADA):
            for item in self.fichas(pendentes[i : i + POR_CHAMADA], formato):
                numero = item["numero"]
                if item["estado"] != "ok" or numero not in atuais:
                    continue
                _gravar(pasta / f"{numero}.json", item["ficha"])
                antes[numero] = atuais[numero]
                baixadas += 1
            _gravar(controle, antes)
        # Fora da carteira: o arquivo fica (a decisão de apagar é sua), mas é contado.
        return {
            "processos": len(atuais),
            "baixadas": baixadas,
            "sem_mudanca": len(atuais) - len(pendentes),
            "fora_da_carteira": len(antes.keys() - atuais.keys()),
        }


def _gravar(destino: Path, dados: Any) -> None:
    """Grava ao lado e troca: quem lê nunca vê um arquivo pela metade."""
    provisorio = destino.with_suffix(".parcial")
    provisorio.write_text(json.dumps(dados, ensure_ascii=False, indent=1), "utf-8")
    provisorio.replace(destino)


def _numero(texto: str) -> str:
    if not texto.isascii() or not texto.replace("-", "").replace(".", "").isdigit():
        raise ErroConsumo("Informe o número CNJ com ou sem pontuação.")
    return texto


def executar(d: Datalake, args: argparse.Namespace) -> Any:
    if args.comando == "buscar":
        return list(d.buscar(q=args.texto))
    if args.comando == "ficha":
        return d.ficha(_numero(args.cnj))
    if args.comando == "carteira":
        return d.carteira(args.em_nome_de, etiqueta=args.etiqueta, por=args.por, lista=args.lista)
    if args.comando == "obter":
        numeros = [_numero(n) for n in args.cnj]
        return d.obter(numeros, args.pecas, max_dias=args.max_dias)
    if args.comando == "resumos":
        return list(d.fichas([_numero(n) for n in args.cnj], "resumo"))
    if args.comando == "andamentos":
        filtros = {"lista": args.lista, "q": args.q, "desde": args.desde, "ate": args.ate}
        return list(d.andamentos(_numero(args.cnj), **filtros))
    if args.comando == "mudancas":
        itens, proximo = d.mudancas(args.depois_de)
        return {"itens": itens, "proximo": proximo}
    if args.comando == "solicitar":
        return d.solicitar([_numero(args.cnj)], args.pecas)
    return d.sincronizar(Path(args.pasta), "resumida" if args.resumida else "json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Consumo do Datalake, com DATALAKE_TOKEN.")
    parser.add_argument("url", help="Origem HTTPS ou HTTP local")
    sub = parser.add_subparsers(dest="comando", required=True)
    p = sub.add_parser("obter", help="Traz o processo; se faltar ou estiver velho, PEDE a captura")
    p.add_argument("cnj", nargs="+")
    p.add_argument("--pecas", nargs="+", help="dados (padrão), peticao_inicial, copia_integral")
    p.add_argument("--max-dias", type=int, help="aceita captura de até N dias (padrão 7)")
    sub.add_parser("buscar", help="Processos por nome, número ou assunto").add_argument("texto")
    sub.add_parser("ficha", help="A ficha completa em JSON").add_argument("cnj")
    sub.add_parser("resumos", help="O essencial de vários").add_argument("cnj", nargs="+")
    p = sub.add_parser("andamentos", help="Todos os andamentos ou publicações")
    p.add_argument("cnj")
    p.add_argument("--lista", choices=("andamentos", "publicacoes"), default="andamentos")
    p.add_argument("--q", help="palavras que precisam aparecer")
    p.add_argument("--desde", help="AAAA-MM-DD")
    p.add_argument("--ate", help="AAAA-MM-DD")
    p = sub.add_parser("carteira", help="O que pede atenção e se o cliente ganha ou perde")
    p.add_argument("em_nome_de", help='CPF, CNPJ, OAB, "parte autora" ou "parte ré"')
    p.add_argument("--etiqueta", help="só os processos com esta etiqueta")
    p.add_argument("--por", help="separa por coluna: tribunal, classe, orgao_julgador")
    p.add_argument("--lista", help="os processos de um grupo: pagar, cobrar, sentenca_nova...")
    p = sub.add_parser("mudancas", help="O que mudou depois do cursor")
    p.add_argument("--depois-de", type=int, default=0, help="o proximo da chamada anterior")
    p = sub.add_parser("solicitar", help="PEDE uma captura")
    p.add_argument("cnj")
    p.add_argument("pecas", nargs="+", help="dados, peticao_inicial, copia_integral")
    p = sub.add_parser("sincronizar", help="Um JSON por processo numa pasta, só o que mudou")
    p.add_argument("pasta")
    p.add_argument("--resumida", action="store_true", help="a ficha que cabe numa tela")
    args = parser.parse_args(argv)
    try:
        with Datalake(args.url, os.getenv("DATALAKE_TOKEN", "")) as d:
            resultado = executar(d, args)
            if d.dias_do_token is not None:
                aviso = f"O token vence em {d.dias_do_token} dia(s). Peça a renovação."
                print(json.dumps({"aviso": aviso}, ensure_ascii=False), file=sys.stderr)
    except ErroConsumo as exc:
        erro = str(exc)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        dicas = {
            401: "Token inválido ou vencido: peça a renovação a quem o forneceu.",
            403: "Este token não permite isso.",
            404: "Sem ficha para este token.",
            422: "Confira os argumentos.",
            429: "Muitas chamadas: aguarde um minuto.",
        }
        erro = f"HTTP {status}. " + dicas.get(status, "Confira a URL e o estado do serviço.")
    except (httpx.RequestError, httpx.InvalidURL):
        erro = "Falha de conexão. Confira o endereço e tente de novo."
    except OSError:
        erro = "Não foi possível gravar na pasta."
    except (KeyError, TypeError, AttributeError, ValueError):
        erro = "Resposta inesperada. Confira a origem e a pasta."
    else:
        print(json.dumps(resultado, ensure_ascii=False))
        return 0
    print(json.dumps({"erro": erro}, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
