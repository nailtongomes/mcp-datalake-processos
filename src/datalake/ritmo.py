"""O ritmo de cada cliente e de cada acesso da equipe (D-299, D-300).

Quem passa do limite por minuto continua atendido, só que devagar, e volta ao normal sozinho. Quem
repete a mesma chamada sem ganhar nada recebe o motivo e o jeito de corrigir. Tudo na memória:
reiniciar o serviço zera a conta.
"""

from __future__ import annotations

import hashlib
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from typing import Any

COMECO, MAIOR = 0.25, 5.0  # segundos de atraso: ao passar do limite, e no dobro dele
RECUSA = 3  # vezes o limite: daqui em diante, 429
REINCIDE, CASTIGO, SOSSEGO = 3, 1.0, 10  # minutos acima em uma hora; segundos; minutos sem passar
HORA = 60  # minutos

MESMO_ERRO, MESMA_PERGUNTA = 30, 200  # seguidos; em uma hora, sem a resposta mudar
ERRO_DE_QUEM_CHAMA = frozenset({400, 403, 404, 405, 409, 413, 415, 422})
VALE = 3600  # segundos que o aviso dura depois da última vez
PERGUNTAS = 500  # endereços lembrados por cliente
ERROS = 50


@dataclass
class _Repeticao:
    desde: float
    ultima: float
    n: int = 0
    resposta: str = ""
    rota: str = ""


@dataclass
class _Quem:
    rotulo: str
    minuto: int = 0
    no_minuto: int = 0
    n: int = 0
    pico: int = 0
    atrasadas: int = 0
    recusadas: int = 0
    acima: deque[int] = field(default_factory=lambda: deque(maxlen=HORA))
    erros: dict[tuple[str, int, str], _Repeticao] = field(default_factory=dict)
    perguntas: dict[str, _Repeticao] = field(default_factory=dict)


def _minuto() -> int:
    return int(time.time() // 60)


def sem_acento(texto: str) -> str:
    """Cabeçalho HTTP só leva ASCII sem risco."""
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()


class Ritmo:
    def __init__(self, limite: int) -> None:
        self.limite = limite
        self._quem: dict[str, _Quem] = {}

    # --- Limite por minuto -----------------------------------------------------------------------

    def chamou(self, conta: str, rotulo: str) -> float | None:
        """Conta uma chamada e diz quantos segundos ela espera; ``None``, se é para recusar."""
        q = self._quem.setdefault(conta, _Quem(rotulo))
        q.rotulo = rotulo
        if (minuto := _minuto()) != q.minuto:
            q.minuto, q.no_minuto = minuto, 0
        q.n += 1
        q.no_minuto += 1
        q.pico = max(q.pico, q.no_minuto)
        if not self.limite:
            return 0.0
        passou = q.no_minuto - self.limite
        if passou > 0 and (not q.acima or q.acima[-1] != minuto):
            q.acima.append(minuto)
        if q.no_minuto > RECUSA * self.limite:
            q.recusadas += 1
            return None
        espera = CASTIGO if self._reincide(q) else 0.0
        if passou > 0:
            espera = max(espera, min(MAIOR, COMECO + MAIOR * passou / self.limite))
        q.atrasadas += espera > 0
        return espera

    def nao_coube(self, conta: str) -> None:
        """A fila de espera do cliente encheu."""
        if q := self._quem.get(conta):
            q.recusadas += 1

    def _reincide(self, q: _Quem) -> bool:
        agora = _minuto()
        recentes = sum(agora - m < HORA for m in q.acima)
        return recentes >= REINCIDE and agora - q.acima[-1] <= SOSSEGO

    def _lento(self, q: _Quem) -> str | None:
        limite = f"mais de {self.limite} chamadas por minuto"
        if self._reincide(q):
            return (
                f"respondendo devagar: {limite}, várias vezes na última hora. Volta ao normal "
                f"depois de {SOSSEGO} minutos dentro do limite"
            )
        if q.acima and q.acima[-1] == _minuto():
            return f"respondendo devagar: {limite}. Volta ao normal no próximo minuto"
        return None

    def liberar(self, conta: str) -> None:
        """Volta ao normal agora, e os avisos recomeçam do zero."""
        if q := self._quem.get(conta):
            q.no_minuto = 0
            q.acima.clear()
            q.erros.clear()
            q.perguntas.clear()

    # --- Cliente mal configurado -----------------------------------------------------------------

    def respondeu(
        self, conta: str, rota: str, endereco: str, status: int, resposta: str | None
    ) -> None:
        """``rota`` é a declarada, sem o número do processo; ``resposta``, o que identifica o
        conteúdo, se há como. A mesma pergunta só pesa enquanto a resposta não muda."""
        q = self._quem.get(conta)
        if q is None:
            return
        agora = time.time()
        marca = hashlib.sha256(f"{rota} {endereco}".encode()).hexdigest()[:16]
        if status in ERRO_DE_QUEM_CHAMA:
            # Número que a base não tem dá 404, e perguntar por outro é normal.
            qual = marca if status == 404 else ""
            r = self._lembrar(q.erros, (rota, status, qual), rota, agora, ERROS)
            r.n += 1
        elif status < 400:
            for chave in [k for k in q.erros if k[0] == rota and k[2] in ("", marca)]:
                del q.erros[chave]  # acertou: não é laço
            if status == 200 and rota.startswith("GET ") and resposta:
                r = self._lembrar(q.perguntas, marca, rota, agora, PERGUNTAS)
                if r.resposta != resposta:
                    r.desde, r.n, r.resposta = agora, 0, resposta
                r.n += 1

    @staticmethod
    def _lembrar(onde: dict[Any, Any], chave: Any, rota: str, agora: float, teto: int) -> Any:
        r = onde.get(chave)
        if (
            r is None
            or agora - r.ultima > VALE
            or (r.n < MESMA_PERGUNTA and agora - r.desde > VALE)
        ):
            onde.pop(chave, None)
            if len(onde) >= teto:
                del onde[next(iter(onde))]
            r = onde[chave] = _Repeticao(agora, agora, rota=rota)
        r.ultima = agora
        return r

    def _repetidos(self, q: _Quem) -> list[str]:
        agora = time.time()
        erros = [
            f"{rota} deu erro {status} {r.n} vezes seguidas: repetir igual não resolve, leia o "
            "motivo em detail"
            for (rota, status, _), r in q.erros.items()
            if r.n >= MESMO_ERRO and agora - r.ultima <= VALE
        ]
        perguntas = [r for r in q.perguntas.values() if r.n >= MESMA_PERGUNTA]
        for r in sorted((r for r in perguntas if agora - r.ultima <= VALE), key=lambda r: -r.n):
            erros.append(
                f"{r.rota} foi pedida {r.n} vezes no mesmo endereço, e a resposta não mudou: "
                "guarde a resposta, e pergunte só o que mudou em /v1/eventos"
            )
        return erros[:3]

    # --- O que se mostra -------------------------------------------------------------------------

    def avisos(self, conta: str) -> list[str]:
        """O que dizer a quem chama. Vazio para quase todos."""
        q = self._quem.get(conta)
        if q is None:
            return []
        lento = self._lento(q)
        return [*([lento] if lento else []), *self._repetidos(q)]

    def lento(self, conta: str) -> bool:
        q = self._quem.get(conta)
        return q is not None and self._lento(q) is not None

    def a_ver(self) -> list[dict[str, Any]]:
        """Quem passa do limite sempre, ou repete a mesma chamada à toa: vale uma conversa."""
        saida = []
        for conta, q in self._quem.items():
            motivos = self._repetidos(q)
            if self._reincide(q) and (lento := self._lento(q)):
                motivos.insert(0, lento)
            if motivos:
                saida.append({"conta": conta, "quem": q.rotulo, "motivos": motivos})
        return saida

    def listar(self) -> list[dict[str, Any]]:
        return [
            {
                "conta": conta,
                "quem": q.rotulo,
                "situacao": "lento" if self._lento(q) else "normal",
                "chamadas": q.n,
                "pico_minuto": q.pico,
                "atrasadas": q.atrasadas,
                "recusadas": q.recusadas,
                "avisos": self.avisos(conta),
            }
            for conta, q in sorted(self._quem.items(), key=lambda kv: -kv[1].n)
        ]
