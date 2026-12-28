"""O que roda no CI e entra na imagem tem versão exata (D-273): a etiqueta de uma ação ou de uma
imagem base pode mudar de conteúdo, o commit e o digest não."""

from __future__ import annotations

import re

from .conftest import RAIZ

FLUXOS = sorted((RAIZ / ".github" / "workflows").glob("*.yml"))


def test_acao_do_ci_vai_pelo_commit_com_a_versao_ao_lado() -> None:
    usos = [
        (f.name, linha.strip())
        for f in FLUXOS
        for linha in f.read_text(encoding="utf-8").splitlines()
        if re.match(r"\s*(- )?uses:", linha)
    ]
    assert len(usos) > 20
    certo = re.compile(r"(- )?uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
    assert [u for u in usos if not certo.fullmatch(u[1])] == []


def test_uv_e_navegador_do_ci_com_versao() -> None:
    for f in FLUXOS:
        texto = f.read_text(encoding="utf-8")
        assert texto.count("setup-uv@") == len(
            re.findall(r'^ +version: "\d+\.\d+\.\d+"$', texto, re.M)
        )
        # O Playwright vem do uv.lock, não do que estiver publicado na hora.
        assert "--with " not in texto


def test_imagem_base_vai_pelo_digest() -> None:
    texto = (RAIZ / "Dockerfile").read_text(encoding="utf-8")
    etapas = set(re.findall(r" AS (\w+)", texto))
    bases = [b for b in re.findall(r"^FROM (\S+)", texto, re.M) if b not in etapas]
    assert len(bases) == 2
    assert all(re.fullmatch(r"\S+:[\w.-]+@sha256:[0-9a-f]{64}", b) for b in bases)
