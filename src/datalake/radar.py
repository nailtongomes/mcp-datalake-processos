"""Radar de campos essenciais, relatório diário e amostras para reparo."""

import asyncio
import contextlib
import hmac
import json
import logging
import re
import secrets
import time
from html.parser import HTMLParser
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados, plantao
from .biblioteca import Biblioteca, fixtures
from .chaves import CNJ_FORMATADO, digito_cnj
from .consultas import monitoramento
from .db import Database, inserir
from .pipeline import NaoEncontrado, carregar_corpo
from .schema import brutos, limpos, relatorios

CAMPOS = ("partes", "movimentos", "movimentacoes", "classe", "assunto", "assuntos", "valor_causa")


def estrutural(s: str) -> bool:
    """Identificadores técnicos, sem documentos, sequências numéricas longas ou contatos."""
    return bool(
        re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9-]{0,79}", s)
        and not re.search(r"\d{4}|^[a-zA-Z]{2}\d{3}", s)
        and not re.fullmatch(r"[A-Z][a-z]{2,}|[A-Z]{3,}", s)
    )


ROTULOS = {
    "Número Processo",
    "Classe Judicial",
    "Assunto",
    "Órgão Julgador",
    "Valor da Causa",
    "Data da Distribuição",
}
SELETORES = {"propertyView", "name", "value", "parte", "advogado", "polo-ativo", "polo-passivo"}


class Sanitizador:
    def __init__(self) -> None:
        self.segredo = secrets.token_bytes(32)

    def texto(self, s: str) -> str:
        if not s.strip():
            return " " if s else ""
        if re.fullmatch(r"\d{2}/\d{2}/\d{4}", s):
            return "01/01/2000" if s != "01/01/2000" else "02/01/2000"
        if s.startswith("R$ "):
            return "R$ " + self._mascarar(s[3:])
        if " - " in s and len(s) < 1000:
            return " - ".join(self.texto(v) for v in s.split(" - "))
        for prefixo in ("CPF: ", "CNPJ: ", "OAB "):
            if s.startswith(prefixo):
                return prefixo + self._mascarar(s[len(prefixo) :])
        if CNJ_FORMATADO.fullmatch(s):
            novo = self._mascarar(s[:7]) + "-00.2000.8.20.0001"
            return novo[:8] + f"{digito_cnj(novo):02d}" + novo[10:]
        return self._mascarar(s)

    def _mascarar(self, s: str) -> str:
        digest = hmac.digest(self.segredo, s.strip().casefold().encode(), "sha256")

        def mascara(i: int, c: str) -> str:
            n = digest[i % 32]
            if c.isdecimal():
                return str((int(c) + 1 + n % 9) % 10)
            if c.isalpha():
                base = 65 if c.isupper() else 97
                return chr(base + (ord(c) - base + 1 + n % 25) % 26)
            return c if c in " .-()/@+_:,;" else "_"

        return "".join(mascara(i, c) for i, c in enumerate(s))

    def objeto(self, x: Any) -> Any:
        if isinstance(x, dict):
            return {k if estrutural(k) else self.texto(k): self.objeto(v) for k, v in x.items()}
        if isinstance(x, list):
            return [self.objeto(v) for v in x]
        if isinstance(x, str):
            return self.texto(x)
        if type(x) in (float, int):
            return (
                int(self._mascarar(str(x)))
                if type(x) is int
                else float(self._mascarar(str(x)))
                if "e" not in str(x)
                else 0.0
            )
        return x

    def entrada(self, s: str) -> str:
        from .limpeza_html import limpar_html

        if len(s) <= 2000000 and s.lstrip().startswith("<"):
            s = limpar_html(s)
            if len(s) <= 400000:
                html = _Html(self)
                html.feed(s)
                html.close()
                return "".join(html.saida)
        if len(s) > 100000:
            return "[amostra grande omitida]"
        try:
            return json.dumps(self.objeto(json.loads(s)), ensure_ascii=False, allow_nan=False)
        except json.JSONDecodeError:
            pass
        html = _Html(self)
        html.feed(s)
        html.close()
        return "".join(html.saida)


class _Html(HTMLParser):
    def __init__(self, mascara: Sanitizador):
        super().__init__()
        self.mascara = mascara
        self.saida: list[str] = []

    def tag(self, t: str) -> str:
        return t if estrutural(t) else "div"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        campos = []
        for k, v in attrs:
            if (
                not v
                or not estrutural(k)
                or (
                    k not in ("class", "id", "name", "value", "role", "type")
                    and not k.startswith(("data-", "aria-"))
                )
            ):
                continue
            seletor = k in ("class", "id", "name", "role", "type") or k in (
                "data-testid",
                "data-field",
            )
            valor = (
                " ".join(
                    x if estrutural(x) or x in SELETORES else self.mascara.texto(x)
                    for x in v.split()
                )
                if seletor and (k == "class" or len(v.split()) == 1)
                else self.mascara.texto(v)
            )
            campos.append(f' {k}="{valor}"')
        self.saida.append(f"<{self.tag(tag)}{''.join(campos)}>")

    def handle_endtag(self, tag: str) -> None:
        self.saida.append(f"</{self.tag(tag)}>")

    def handle_data(self, data: str) -> None:
        self.saida.append(data if data in ROTULOS else self.mascara.texto(data))


def preenchido(v: Any) -> bool:
    return bool(v.strip()) if isinstance(v, str) else v not in (None, [], {})


async def diagnostico(
    conn: AsyncConnection, agora: float, horas: int = 24, minimo: int = 30, queda: int = 5
) -> dict[str, Any]:
    inicio = time.monotonic()
    r = await monitoramento(conn, horas, minimo, queda, agora)
    alertas = [dict(g, motivo="pendencias") for g in r.pop("grupos") if g["situacao"] == "alerta"]
    r["consultado_em"] = agora
    b = brutos.c
    falhas = await conn.execute(
        select(b.fonte, b.tipo, b.script, b.script_versao, b.id, b.estado)
        .where(
            b.historico == 0,
            b.recebido_em >= agora - horas * 3600,
            b.recebido_em < agora,
            b.estado.in_(estados.PENDENTES),
        )
        .order_by(b.recebido_em.desc())
        .limit(50)
    )
    r["falhas_recentes"] = [dict(x) for x in falhas.mappings()]
    limpo = limpos.c
    q = (
        select(
            limpo.fonte,
            limpo.tipo,
            limpo.script,
            limpo.script_versao,
            limpo.publicado_em,
            limpo.dados,
            limpo.bruto_id,
        )
        .join(brutos, b.id == limpo.bruto_id)
        .where(b.historico == 0, limpo.publicado_em >= r["inicio"], limpo.publicado_em < r["fim"])
        .order_by(limpo.publicado_em.desc())
    )
    grupos: dict[tuple[Any, ...], Any] = {}
    volumes: dict[tuple[str, str], list[set[int]]] = {}
    async for linha in await conn.stream(q):
        chave = (linha.fonte, linha.tipo, linha.script)
        j = int(linha.publicado_em >= r["divisao"])
        volumes.setdefault((linha.fonte, linha.script), [set(), set()])[j].add(linha.bruto_id)
        g = grupos.setdefault(
            chave,
            [{"n": 0, "versoes": set(), "campos": {}}, {"n": 0, "versoes": set(), "campos": {}}],
        )[j]
        g.setdefault("ids", set()).add(linha.bruto_id)
        g["n"] += 1
        g["versoes"].add(linha.script_versao)
        for campo in CAMPOS:
            c = g["campos"].setdefault(campo, [0, []])
            if isinstance(linha.dados, dict) and preenchido(linha.dados.get(campo)):
                c[0] += 1
            elif len(c[1]) < 3:
                c[1].append(linha.bruto_id)
    for (fonte, tipo, script), (a, b) in grupos.items():
        antes, depois = volumes[fonte, script]
        x, y = len(a.get("ids", ())), len(b.get("ids", ()))
        if (
            x >= minimo
            and len(depois) >= minimo
            and 100 * (x * len(depois) - y * len(antes)) >= queda * len(antes) * len(depois)
        ):
            faltantes = depois - b.get("ids", set())
            alertas.append(
                dict(
                    fonte=fonte,
                    tipo=tipo,
                    script=script,
                    motivo="cobertura_fragmento",
                    anterior=dict(
                        total=len(antes), presentes=x, percentual=round(100 * x / len(antes), 2)
                    ),
                    atual=dict(
                        total=len(depois), presentes=y, percentual=round(100 * y / len(depois), 2)
                    ),
                    afetados=len(faltantes),
                    amostras=sorted(faltantes, reverse=True)[:3],
                    chave_alerta=[r["fim"], horas, fonte, tipo, script, "fragmento"],
                )
            )
        if min(a["n"], b["n"]) < minimo:
            continue
        for campo in CAMPOS:
            x = a["campos"][campo][0]
            y, ids = b["campos"][campo]
            if 100 * (x * b["n"] - y * a["n"]) >= queda * a["n"] * b["n"]:
                alertas.append(
                    dict(
                        fonte=fonte,
                        tipo=tipo,
                        script=script,
                        motivo="preenchimento",
                        campo=campo,
                        anterior=dict(
                            total=a["n"],
                            percentual=round(100 * x / a["n"], 2),
                            versoes=sorted(a["versoes"]),
                        ),
                        atual=dict(
                            total=b["n"],
                            percentual=round(100 * y / b["n"], 2),
                            versoes=sorted(b["versoes"]),
                        ),
                        afetados=b["n"] - y,
                        amostras=ids,
                        chave_alerta=[r["fim"], horas, fonte, tipo, script, campo],
                    )
                )
    return dict(
        r,
        grupos_avaliados=len(grupos),
        alertas=alertas,
        duracao_ms=round(1000 * (time.monotonic() - inicio)),
    )


async def pacote(
    conn: AsyncConnection, bib: Biblioteca, nome: str, ids: list[int], entidade: str | None = None
) -> dict[str, Any]:
    s = bib.scripts.get(nome)
    if not s:
        raise NaoEncontrado("script não encontrado")
    b = brutos.c
    q = select(b.id, b.hash_bruto, b.estado).where(
        (b.script == nome) | ((b.estado == estados.SEM_SCRIPT) & (b.tipo == s.tipo))
    )
    if ids:
        q = q.where(b.id.in_(ids))
    if entidade:
        q = q.where(b.entidade == entidade)
    if not ids and not entidade:
        q = q.where(b.estado.in_(estados.PENDENTES))
    amostras = []
    filtro = Sanitizador()
    for linha in await conn.execute(q.order_by(b.id.desc()).limit(3)):
        texto = await carregar_corpo(conn, linha.hash_bruto)
        if texto:
            try:
                seguro = await asyncio.to_thread(filtro.entrada, texto)
            except (ValueError, RecursionError, AssertionError):
                continue
            amostras.append(dict(id=linha.id, estado=linha.estado, entrada=seguro))
    casos = [
        dict(entrada=f.caminho.read_text(encoding="utf-8"), esperado=f.esperado)
        for f in fixtures(bib)
        if f.script == nome
    ]
    return dict(nome=nome, versao=s.versao, codigo=s.codigo, fixtures=casos, amostras=amostras)


async def diario(db: Database, agora: float) -> dict[str, Any]:
    fim = int(agora) // 86400 * 86400
    t = relatorios.c
    async with db.leitura() as conn:
        salvo = await conn.scalar(select(t.dados).where(t.destino == "operacao", t.fim == fim))
        if salvo:
            return dict(salvo)
        dados = await diagnostico(conn, agora)
    async with db.escrita() as conn:
        await conn.execute(
            inserir(conn, relatorios)
            .values(destino="operacao", fim=fim, dados=dados)
            .on_conflict_do_nothing()
        )
        await conn.execute(
            delete(relatorios).where(t.destino == "operacao", t.fim < fim - 30 * 86400)
        )
    return dados


async def agendar(db: Database, parar: asyncio.Event) -> None:
    processado = None
    while not parar.is_set():
        try:
            boletim = await diario(db, time.time())
            if db.settings.plantao_diario and processado != boletim["fim"]:
                await plantao.executar(db, boletim, plantao.AUTOR)
                processado = boletim["fim"]
        except Exception:
            logging.getLogger(__name__).error("falha ao gerar relatório operacional")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), 300)
