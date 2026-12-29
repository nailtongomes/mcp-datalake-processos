"""Uma base com muitos processos, para medir o serviço antes de a de verdade crescer (D-189).

    python -m tests.base_grande PASTA 100000

O serviço recebe algumas dezenas de processos de mentira pela porta de sempre, e as linhas prontas
são copiadas direto no banco, com outro número, outras pessoas e outras datas. Só o jeito de
encher é um atalho: cada linha tem a forma que o serviço gravou.
"""

from __future__ import annotations

import hashlib
import os
import random
import re
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from datalake.compactado import abrir, compactar
from datalake.consolidacao import sem_acento

from .carteira_sintetica import (
    PERFIS,
    Item,
    agravo,
    agravo_de,
    andamentos,
    com_agravo,
    execucao_antiga,
    numero,
)
from .conftest import TOKENS
from .test_esteira import CNJ, HTML

DIA = 86_400
NOMES = ("ANA", "BRUNO", "CARLA", "DIEGO", "ELISA", "FABIO", "GILDA", "HUGO", "IRIS", "JONAS")
SOBRENOMES = ("ALVES", "BARROS", "CAMPOS", "DUARTE", "ESTEVES", "FARIAS", "GOMES", "HORTA", "LIMA")
EMPRESAS = 60  # poucas empresas com muitos processos cada, como na vida real
ADVOGADOS = 3_000
CLIENTES = ("a", "b")
_PESSOAS = ("CLARA MENDES SILVA", "MARIA DE TESTE", "JOÃO DA SILVA SAURO")
_CNJ = re.compile(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}")


def _dv(base: str, pesos: list[int]) -> str:
    resto = sum(int(d) * p for d, p in zip(base, pesos, strict=True)) % 11
    return "0" if resto < 2 else str(11 - resto)


def cpf(i: int) -> str:
    base = f"{i:09d}"
    base += _dv(base, list(range(10, 1, -1)))
    return base + _dv(base, list(range(11, 1, -1)))


def cnpj(i: int) -> str:
    base = f"{i:08d}0001"
    pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    base += _dv(base, pesos[1:])
    return base + _dv(base, pesos)


def volumoso(cnj: str) -> list[Item]:
    """Processo antigo e cheio, como os maiores das amostras: ocupa cerca de 200 KB."""
    itens = execucao_antiga(cnj)
    inicio = date(2018, 2, 1)
    atos = andamentos(450, inicio)
    for a in atos:
        a["descricao"] += " - Processo Eletrônico, evento registrado pela serventia " + a["id"]
    itens += [("pdpj", cnj, "movimentacao", {"movimentos": atos})]
    itens += [("eproc", cnj, "capa", {**itens[0][3], "valor_causa": 27_300.5})]  # discorda
    return itens


def modelos() -> tuple[list[Item], list[dict[str, Any]]]:
    """Os processos que o serviço lê de verdade: os quatro perfis da carteira sintética, processo
    com recurso, página do PJe e processo de que só se sabe o número."""
    prontos: list[Item] = []
    for i in range(16):
        prontos += PERFIS[i % 4](numero(1_000 + i))
    for i in range(4):
        prontos += volumoso(numero(1_050 + i))
    for i in range(3):
        n, a = numero(1_100 + i), agravo_de(1_200 + i)
        prontos += com_agravo(n, a, 3 + 9 * i) + agravo(a, n)
    paginas = [
        {
            "chave": f"tjrn-pje-1g:{numero(1_300 + i, '20')}:capa",
            "conteudo": HTML.replace(CNJ, numero(1_300 + i, "20")),
        }
        for i in range(8)
    ]
    return prontos, paginas


def semear(url: str) -> None:
    prontos, paginas = modelos()
    with httpx.Client(base_url=url, timeout=60) as http:

        def mandar(papel: str, rota: str, corpo: Any) -> Any:
            cab = {"Authorization": f"Bearer {TOKENS[papel]}"}
            r = http.post(rota, json=corpo, headers=cab)
            assert r.status_code == 200, r.text[:500]
            return r.json()

        for i in range(0, len(prontos), 100):
            itens = [
                {"fonte": f, "entidade": n, "tipo": t, "dados": d}
                for f, n, t, d in prontos[i : i + 100]
            ]
            r = mandar("ia", "/v1/classificados:lote", {"itens": itens})
            assert not r["contagem"].get("recusado"), r["recusados"][:3]
        mandar("robo", "/v1/brutos:lote", {"itens": paginas})
        relacao = "Processo;Fonte\n" + "\n".join(
            f"{numero(1_400 + i, '20')};Certidão" for i in range(5)
        )
        mandar("robo", "/v1/relacoes", {"dados": relacao})
        for _ in range(300):
            cab = {"Authorization": f"Bearer {TOKENS['ia']}"}
            if not http.get("/v1/resumo", headers=cab).json()["na_fila"]:
                return
            time.sleep(0.2)
        raise AssertionError("a fila não esvaziou")


def _trocas(antigos: list[str], k: int, sorte: random.Random) -> list[tuple[str, str]]:
    """O que muda de um processo para a sua cópia."""
    trocas = []
    for j, antigo in enumerate(antigos):
        _, uf, origem = antigo[11:15], antigo[18:20], antigo[21:]
        novo = numero(2_000_000 + k * 3 + j, uf, 2015 + k % 10)
        if origem == "0000":  # recurso continua no segundo grau
            novo = agravo_de(2_000_000 + k * 3 + j)
        trocas += [(antigo, novo), (re.sub(r"\D", "", antigo), re.sub(r"\D", "", novo))]
    pessoa = sorte.randrange(4_000_000)
    nome = (
        f"{sorte.choice(NOMES)} {sorte.choice(SOBRENOMES)} {sorte.choice(SOBRENOMES)} {pessoa % 97}"
    )
    empresa = min(int(sorte.expovariate(1 / 12)), EMPRESAS - 1)
    oab = 100_000 + sorte.randrange(ADVOGADOS)
    trocas += [(p, nome) for p in _PESSOAS]
    trocas += [
        ("BANCO EXEMPLO S.A.", f"BANCO EXEMPLO {empresa} S.A."),
        ("00000000000191", cnpj(10_000 + empresa)),
        ("00000000191", cpf(100_000_000 + pessoa)),
        ("RJ123456", f"RJ{oab}"),
        ("123456/RJ", f"{oab}/RJ"),
        ("RUI PRADO", f"ADVOGADO {oab}"),
    ]
    # A coluna de busca guarda tudo em minúsculas e sem pontuação.
    planas = [(_plano(a), _plano(b)) for a, b in trocas]
    return trocas + [x for x in planas if x not in trocas]


def _plano(texto: str) -> str:
    return " ".join(re.findall(r"\w+", sem_acento(texto).lower()))


def _linhas(conn: sqlite3.Connection, sql: str, *args: Any) -> list[dict[str, Any]]:
    cur = conn.execute(sql, args)
    nomes = [c[0] for c in cur.description]
    return [dict(zip(nomes, r, strict=True)) for r in cur.fetchall()]


def _familias(conn: sqlite3.Connection) -> list[list[str]]:
    """Processo e recurso são copiados juntos: a ligação entre eles continua valendo."""
    todos = [r[0] for r in conn.execute("SELECT entidade FROM entidades ORDER BY entidade")]
    pares = conn.execute("SELECT entidade, ligado FROM ligacoes").fetchall()
    ligado = {a: b for a, b in pares if a in todos and b in todos}
    familias, vistos = [], set()
    for n in todos:
        if n not in vistos:
            familia = [n] + ([ligado[n]] if n in ligado else [])
            vistos.update(familia)
            familias.append(familia)
    return familias


# tabela -> como achar as linhas de um processo. ``conteudos`` e os índices de texto vão à parte.
_TABELAS = ("entidades", "vinculos", "enderecos", "eventos", "ligacoes", "lacunas")
_TEMPOS = (
    "quando",
    "recebido_em",
    "ultimo_recebimento",
    "processado_em",
    "publicado_em",
    "referencia_em",
    "atualizado_em",
    "mudou_em",
    "minima_desde",
    "enriquecida_em",
    "criado_em",
    "capturado_em",
)


class _Modelo:
    def __init__(self, conn: sqlite3.Connection, familia: list[str]) -> None:
        marcas = ",".join("?" * len(familia))
        self.familia = familia
        self.brutos = _linhas(conn, f"SELECT * FROM brutos WHERE entidade IN ({marcas})", *familia)
        self.limpos = _linhas(conn, f"SELECT * FROM limpos WHERE entidade IN ({marcas})", *familia)
        self.corpos = {
            b["hash_bruto"]: _linhas(
                conn, "SELECT * FROM conteudos WHERE hash = ?", b["hash_bruto"]
            )
            for b in self.brutos
        }
        # A base também é montada pela versão anterior (D-199), que pode não ter todas.
        tem = {x["name"] for x in _linhas(conn, "SELECT name FROM sqlite_master")}
        self.resto = {
            t: _linhas(conn, f"SELECT * FROM {t} WHERE entidade IN ({marcas})", *familia)
            for t in _TABELAS
            if t in tem
        }


def _mudar(linha: dict[str, Any], trocas: list[tuple[str, str]], atras: float) -> dict[str, Any]:
    nova = {}
    for coluna, v in linha.items():
        if compacto := isinstance(v, bytes) and coluna in ("dados", "consolidado"):
            v = abrir(v)
        if isinstance(v, str):
            for de, para in trocas:
                if de in v:
                    v = v.replace(de, para)
        elif v is not None and coluna in _TEMPOS:
            v -= atras
        nova[coluna] = compactar(v) if compacto else v
    return nova


def _textos(dados: dict[str, Any]) -> tuple[str, str]:
    """As palavras das publicações e dos andamentos, como em ``textos.indexar``."""
    listas = dados.get("listas", {})
    return (
        "\n".join(str(p.get("texto") or "") for p in listas.get("publicacoes", [])),
        "\n".join(str(m.get("descricao") or "") for m in listas.get("movimentos", [])),
    )


class _Gravador:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.pronto: dict[str, str] = {}

    def __call__(self, tabela: str, linhas: list[dict[str, Any]]) -> None:
        if not linhas:
            return
        if tabela not in self.pronto:
            colunas = list(linhas[0])
            self.pronto[tabela] = (
                f"INSERT OR IGNORE INTO {tabela} ({','.join(colunas)}) "
                f"VALUES ({','.join('?' * len(colunas))})"
            )
        self.conn.executemany(self.pronto[tabela], [tuple(x.values()) for x in linhas])


def multiplicar(banco: Path, n: int, avisar: Any = None) -> int:
    """Copia os processos do banco até ele ter ``n``. O serviço precisa estar parado."""
    import json

    conn = sqlite3.connect(banco)
    conn.executescript(
        "PRAGMA journal_mode=WAL; PRAGMA synchronous=OFF; PRAGMA cache_size=-400000;"
        "PRAGMA foreign_keys=OFF;"
    )
    modelos = [_Modelo(conn, f) for f in _familias(conn)]
    proximo = {
        t: conn.execute(f"SELECT coalesce(max(id), 0) + 1 FROM {t}").fetchone()[0]
        for t in ("brutos", "limpos", "vinculos", "eventos", "textos")
    }
    tem = conn.execute("SELECT count(*) FROM entidades").fetchone()[0]
    sorte, gravar, k, agora = random.Random(25), _Gravador(conn), 0, time.time()

    def novo(tabela: str) -> int:
        proximo[tabela] += 1
        return int(proximo[tabela]) - 1

    while tem < n:
        m = modelos[k % len(modelos)]
        trocas = _trocas(m.familia, k, sorte)
        # A maior parte é acervo parado; uma fatia chegou nas últimas horas.
        atras = sorte.uniform(0, 0.9 * DIA) if k % 50 == 0 else sorte.uniform(DIA, 400 * DIA)
        ids_b, ids_l = {}, {}
        brutos, limpos, corpos = [], [], []
        for b in m.brutos:
            ids_b[b["id"]] = novo("brutos")
        for x in m.limpos:
            ids_l[x["id"]] = novo("limpos")
            y = _mudar(x, trocas, atras)
            limpos.append(y | {"id": ids_l[x["id"]], "bruto_id": ids_b.get(x["bruto_id"], 1)})
        for b in m.brutos:
            h = hashlib.sha256(f"{b['hash_bruto']}{k}".encode()).hexdigest()
            corpos += [c | {"hash": h} for c in m.corpos[b["hash_bruto"]]]
            y = _mudar(b, trocas, atras) | {"id": ids_b[b["id"]], "hash_bruto": h}
            brutos.append(y | {"limpo_id": ids_l.get(b["limpo_id"])})
        gravar("conteudos", corpos)
        gravar("brutos", brutos)
        gravar("limpos", limpos)
        for tabela, linhas in m.resto.items():
            novas = [_mudar(x, trocas, atras) for x in linhas]
            if tabela in proximo:
                novas = [x | {"id": novo(tabela)} for x in novas]
            gravar(tabela, novas)
            if tabela != "entidades":
                continue
            for x in novas:
                i = novo("textos")
                pubs, atos = _textos(json.loads(abrir(x["consolidado"])))
                gravar("textos", [{"id": i, "entidade": x["entidade"], "sha": f"{k:x}"}])
                conn.execute(
                    "INSERT INTO textos_fts(rowid, publicacoes, andamentos, arquivos) "
                    "VALUES (?, ?, ?, '')",
                    (i, pubs, atos),
                )
                cliente = CLIENTES[k % 2] if k % 5 < 4 else None  # um quinto é só da equipe
                marcas = [f"cliente_{cliente}"] if cliente else []
                marcas += [f"campanha_{k % 40}"]
                gravar(
                    "etiquetas",
                    [
                        {
                            "entidade": x["entidade"],
                            "etiqueta": e,
                            "autor": "ensaio",
                            "criado_em": agora - atras,
                        }
                        for e in marcas
                    ],
                )
            tem += len(novas)
        k += 1
        if k % 500 == 0:
            conn.commit()
            if avisar:
                avisar(tem)
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    # Com ``synchronous=OFF``, a base inteira ainda está na memória do sistema, e a primeira
    # gravação do serviço esperaria por ela: num disco de 200 MB/s, quase 5 segundos.
    with banco.open("rb+") as arquivo:
        os.fsync(arquivo.fileno())
    return int(tem)


@contextmanager
def montar(
    pasta: Path, n: int, avisar: Any = None, env: dict[str, str] | None = None
) -> Iterator[Any]:
    """O serviço de verdade em cima de uma base com ``n`` processos. ``env``: outra versão dele."""
    from .test_estresse import Servico, _cadastrar_clientes

    pasta.mkdir(parents=True, exist_ok=True)
    s = Servico(pasta)
    s.env |= env or {}
    s.subir()
    try:
        semear(s.url)
        _cadastrar_clientes(s.url)
        s.parar()
        multiplicar(s.banco, n, avisar)
        s.subir()
        yield s
    finally:
        s.parar()


if __name__ == "__main__":
    inicio = time.perf_counter()

    def contar(tem: int) -> None:
        print(f"{tem} processos em {time.perf_counter() - inicio:.0f} s", flush=True)

    with montar(Path(sys.argv[1]), int(sys.argv[2]), contar) as servico:
        print(f"{servico.banco} com {servico.banco.stat().st_size / 1e9:.1f} GB", flush=True)
