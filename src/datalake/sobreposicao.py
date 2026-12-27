"""Script de outro pacote que cobre o que a biblioteca da imagem já cobre (D-109).

Depois de uma atualização, a correção local antiga pode continuar ganhando do parser novo sem
ninguém notar (o "pendente na implantação" da D-102). Aqui só se mede e se avisa: qual script vale
continua sendo a regra de sempre (D-14, D-48). São três situações:

- ``substitui``: mesmo nome e ``VERSAO`` maior que a da imagem. É a correção local em uso;
- ``ignorado``: mesmo nome e ``VERSAO`` igual ou menor. O arquivo local não faz nada;
- ``concorre``: outro nome, mas reconhece um caso aprovado da biblioteca. Medido com as fixtures,
  no executor isolado: o processo da API não roda código de script (D-08).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .biblioteca import DEFEITO, Biblioteca, Candidato, fixtures
from .executor import Executor

log = logging.getLogger(__name__)
ROTULOS = {
    "concorre": "disputa o mesmo layout",
    "substitui": "substitui o da imagem",
    "ignorado": "parado: a imagem já tem versão igual ou maior",
    DEFEITO: "com defeito, fora de uso",
}


async def medir(bib: Biblioteca, executor: Executor) -> list[dict[str, Any]]:
    saida = [dict(x) for x in bib.locais]
    achados: dict[tuple[str, str], dict[str, Any]] = {}
    lentos: set[str] = set()  # um script preso não segura a subida a cada fixture
    if len({s.pacote for s in bib.scripts.values()}) < 2:
        return saida
    for fx in await asyncio.to_thread(fixtures, bib):
        dono = bib.scripts.get(fx.script)
        pacote = fx.caminho.parents[2].name
        if dono is None:
            continue
        outros = [
            s
            for s in bib.scripts.values()
            if s.nome != dono.nome
            and s.pacote != pacote
            and s.tipo == dono.tipo
            and (not s.formatos or fx.formato in s.formatos)
            and (s.nome, dono.nome) not in achados
            and s.nome not in lentos
        ]
        if not outros:
            continue
        texto = await asyncio.to_thread(fx.caminho.read_text, encoding="utf-8")
        for s in outros:
            r = await executor.executar(
                texto, [Candidato(s.nome, s.versao, s.sha, s.codigo, (0, 0))]
            )
            if r["status"] == "timeout":
                lentos.add(s.nome)
            if r.get("script") != s.nome or str(r.get("erro", "")).startswith("reconhece:"):
                continue  # não reconheceu
            motor = dono.motores[0] if dono.motores else None
            fila = [c.nome for c in bib.candidatos(dono.tipo, fx.formato, motor)]
            achados[s.nome, dono.nome] = {
                "script": s.nome,
                "versao": s.versao,
                "situacao": "concorre",
                "com": f"{dono.nome}@{dono.versao}",
                "tentado_primeiro": min((s.nome, dono.nome), key=fila.index),
            }
    return saida + list(achados.values())


async def conferir(bib: Biblioteca, executor: Executor) -> None:
    """Guarda o resultado na biblioteca. Aviso não impede o serviço de subir."""
    try:
        bib.sobreposicoes = await medir(bib, executor)
    except Exception:
        log.exception("não deu para conferir scripts sobrepostos")
        return
    for x in bib.sobreposicoes:
        log.warning("script %s@%s: %s", x["script"], x["versao"], ROTULOS[x["situacao"]])


def resumo(bib: Biblioteca) -> str | None:
    """Uma frase para o ``/health``, sem nome de script; ``None`` se não há o que avisar."""
    contagem = {k: n for k in ROTULOS if (n := sum(x["situacao"] == k for x in bib.sobreposicoes))}
    if not contagem:
        return None
    partes = ", ".join(f"{n} {ROTULOS[k]}" for k, n in contagem.items())
    return f"script local sobre a biblioteca: {partes} (ver /v1/telemetria.md)"
