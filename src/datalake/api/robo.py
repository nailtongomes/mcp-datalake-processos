# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27,<1"]
# ///
"""Robô modelo do Datalake: pega os pedidos da fila, captura e entrega.

O laço inteiro está pronto (reserva, entrega, resposta quando não dá, queda de rede). Falta só o
que é de cada tribunal: escreva a função ``capturar`` e mude ``PRONTO`` para ``True``.

    export DATALAKE_TOKEN=...            # token de papel robo
    uv run robo.py https://datalake.exemplo --sistema tjrn-1g-pje --conferir   # só olha a fila
    uv run robo.py https://datalake.exemplo --sistema tjrn-1g-pje

Sem programar nada, ``--pasta capturas`` entrega os arquivos que outro programa (ou você, pelo
navegador) salvou como ``NUMERO.capa.html``, ``NUMERO.movimentacao.json``... e os move para
``capturas/enviados``. Entregar fecha o pedido: é o jeito de testar o caminho todo.

Se o robô cair no meio, nada se perde: a reserva vence e o pedido volta para a fila.
"""

import argparse
import json
import os
import re
import socket
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

TENTATIVAS = 5
ESPERA = 25  # segundos que o serviço segura a resposta à espera de pedido novo
PAUSA = 60  # depois de erro, para não gastar as tentativas do pedido em segundos
PRONTO = False  # mude para True quando escrever ``capturar``


class NaoEncontrado(Exception):
    """O processo não está neste sistema: o serviço tenta o próximo."""


class SemAcesso(Exception):
    """Segredo de justiça ou sigilo: não adianta tentar de novo."""


class Inexistente(Exception):
    """O processo existe, mas não tem esta peça."""


class ForaDoAr(Exception):
    """O site do tribunal não responde: a fonte para e volta mais tarde, sozinha."""


class LoginVencido(Exception):
    """A senha ou o certificado não entra mais: a fonte para até alguém renovar."""


@dataclass
class Pagina:
    """Uma página como veio do tribunal. O serviço é que a entende: não limpe nada aqui."""

    tipo: str  # capa, movimentacao, documentos, publicacao, captura...
    conteudo: str | dict[str, Any] | list[Any]
    origem: str | None = None  # o endereço de onde saiu


@dataclass
class Pdf:
    """Um PDF já guardado (https, s3, file ou smb): só o link vai para a ficha."""

    peca: str  # copia_integral, peticao_inicial ou documento
    link: str
    paginas: int | None = None


RESPOSTAS: dict[type[Exception], str] = {
    NaoEncontrado: "nao_encontrado",
    SemAcesso: "sem_acesso",
    Inexistente: "inexistente",
    ForaDoAr: "fora_do_ar",
    LoginVencido: "login_vencido",
}
PARAM = ("fora_do_ar", "login_vencido")
ARQUIVO = re.compile(r"(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})\.([a-z-]+)\.(?:html|json|txt)")
Captura = Callable[[str, list[str], list[dict[str, Any]]], list[Pagina | Pdf]]


def capturar(numero: str, pecas: list[str], acessos: list[dict[str, Any]]) -> list[Pagina | Pdf]:
    """ESCREVA AQUI. Chamada uma vez por processo, com todas as peças pedidas dele.

    ``acessos``: links e ids internos que a base já conhece neste sistema, para ir direto.
    Levante NaoEncontrado, SemAcesso, Inexistente, ForaDoAr ou LoginVencido quando for o caso;
    qualquer outro erro é informado e o pedido volta para a fila.

        html = sessao.get(url_do_processo(numero)).text
        return [Pagina("capa", html, origem=url_do_processo(numero))]
    """
    raise NotImplementedError


class Robo:
    def __init__(
        self,
        url: str,
        token: str,
        sistema: str,
        captura: Captura,
        http: httpx.Client | None = None,
    ) -> None:
        self.http = http or httpx.Client(base_url=url, timeout=ESPERA + 35)
        self.headers = {"Authorization": f"Bearer {token}"}
        self.sistema = sistema
        self.captura = captura
        self.nome = f"{socket.gethostname()}-{os.getpid()}"[:80]

    def chamar(self, metodo: str, rota: str, **kw: Any) -> dict[str, Any]:
        """Insiste em queda de rede, 429 e 5xx; erro do robô (outro 4xx) sobe na hora."""
        for tentativa in range(1, TENTATIVAS + 1):
            try:
                r = self.http.request(metodo, rota, headers=self.headers, **kw)
            except httpx.TransportError:
                if tentativa == TENTATIVAS:
                    raise
            else:
                if (r.status_code != 429 and r.status_code < 500) or tentativa == TENTATIVAS:
                    r.raise_for_status()
                    return dict(r.json())
                pausa = r.headers.get("retry-after", "")
                if r.status_code == 429 and pausa.isdigit():  # antes disso não adianta insistir
                    time.sleep(min(int(pausa), 120))
                    continue
            time.sleep(2**tentativa)
        raise AssertionError

    def uma_volta(self, n: int = 10, espera: float = 0) -> bool:
        """Reserva até ``n`` pedidos e trata todos. ``False``: algum deu erro."""
        corpo = {"sistema": self.sistema, "worker": self.nome, "n": n, "espera": espera}
        por_processo: dict[str, list[dict[str, Any]]] = {}
        for p in self.chamar("POST", "/v1/pedidos:reservar", json=corpo)["pedidos"]:
            por_processo.setdefault(p["entidade"], []).append(p)
        fila = list(por_processo.items())
        certo = True
        for i, (numero, pedidos) in enumerate(fila):
            resultado = self.tratar(numero, pedidos)
            certo = certo and resultado != "erro"
            if resultado in PARAM:  # insistir com o resto só gastaria tempo
                for _, outros in fila[i + 1 :]:
                    self.responder(outros, "devolvido", Exception("a fonte parou"))
                break
        return certo

    def tratar(self, numero: str, pedidos: list[dict[str, Any]]) -> str:
        pecas = list(dict.fromkeys(p["peca"] for p in pedidos))
        try:
            achados = self.captura(numero, pecas, pedidos[0]["acessos"])
        except Exception as exc:  # o que for: informa e segue para o próximo processo
            resultado = RESPOSTAS.get(type(exc), "erro")
            self.responder(pedidos, resultado, exc)
            return resultado
        for a in achados:
            self.entregar(numero, a)
        diga(numero, "entregue", ", ".join(pecas))
        return "entregue"

    def da_pasta(self, pasta: Path) -> int:
        """Entrega ``NUMERO.tipo.html|json|txt`` e move para ``enviados``."""
        feitos = 0
        enviados = pasta / "enviados"
        enviados.mkdir(exist_ok=True)
        for a in sorted(pasta.iterdir()):
            achado = ARQUIVO.fullmatch(a.name)
            if achado is None or not a.is_file():
                continue
            self.entregar(achado[1], Pagina(achado[2], a.read_text("utf-8")))
            a.replace(enviados / a.name)
            diga(achado[1], "entregue", a.name)
            feitos += 1
        return feitos

    def entregar(self, numero: str, a: Pagina | Pdf) -> None:
        """Entregar já fecha o pedido: não há mais nada a avisar."""
        if isinstance(a, Pdf):
            dados = {"link": a.link, "peca": a.peca, "paginas": a.paginas}
            self.chamar("POST", f"/v1/entidades/{numero}/arquivos", json=dados)
            return
        captura = {
            "fonte": self.sistema,
            "motor": self.sistema,
            "entidade": numero,
            "tipo": a.tipo,
            "conteudo": a.conteudo,
            "origem": a.origem,
        }
        self.chamar("POST", "/v1/brutos", json=captura)

    def responder(self, pedidos: list[dict[str, Any]], resultado: str, exc: Exception) -> None:
        motivo = f"{type(exc).__name__}: {exc}"[:500]
        for p in pedidos:
            corpo = {"resultado": resultado, "sistema": self.sistema, "motivo": motivo}
            self.chamar("POST", f"/v1/pedidos/{p['id']}/responder", json=corpo)
        diga(pedidos[0]["entidade"], resultado, motivo)


def diga(numero: str, resultado: str, detalhe: str) -> None:
    linha = {"processo": numero, "resultado": resultado, "detalhe": detalhe}
    print(json.dumps(linha, ensure_ascii=False), flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Robô modelo, com DATALAKE_TOKEN.")
    parser.add_argument("url")
    parser.add_argument("--sistema", required=True, help="onde o robô está logado: tjrn-1g-pje")
    parser.add_argument("--conferir", action="store_true", help="mostra a fila e sai")
    parser.add_argument("--uma-vez", action="store_true", help="reserva um bloco, trata e sai")
    parser.add_argument("--pasta", type=Path, help="entrega arquivos já salvos nesta pasta")
    args = parser.parse_args(argv)
    token = os.getenv("DATALAKE_TOKEN", "")
    if not token:
        print("Configure DATALAKE_TOKEN no ambiente.", file=sys.stderr)
        return 1
    robo = Robo(args.url, token, args.sistema, capturar)
    try:
        if args.conferir:
            print(json.dumps(robo.chamar("GET", "/v1/pedidos/resumo")["filas"], indent=1))
            return 0
        if args.pasta:
            print(json.dumps({"entregues": robo.da_pasta(args.pasta)}))
            return 0
        if not PRONTO:  # antes de reservar: um robô sem captura só prenderia os pedidos
            print("Escreva a função capturar e mude PRONTO, ou use --pasta.", file=sys.stderr)
            return 1
        while True:
            certo = robo.uma_volta(espera=0 if args.uma_vez else ESPERA)
            if args.uma_vez:
                return 0
            if not certo:
                time.sleep(PAUSA)
    except KeyboardInterrupt:
        return 0
    except httpx.HTTPStatusError as exc:
        detalhe = {401: "token inválido", 403: "o token precisa ser de papel robo"}
        codigo = exc.response.status_code
        print(f"HTTP {codigo}: {detalhe.get(codigo, 'confira os dados')}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Pasta: {exc}", file=sys.stderr)
        return 1
    except httpx.TransportError:
        print("Sem conexão com o serviço.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
