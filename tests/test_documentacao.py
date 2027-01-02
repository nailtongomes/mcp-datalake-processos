"""Os guias e as notas das versões (D-174)."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path

RAIZ = Path(__file__).parents[1]
_spec = importlib.util.spec_from_file_location("notas", RAIZ / ".github/scripts/notas.py")
assert _spec and _spec.loader
notas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(notas)

VERSOES = (RAIZ / "docs/versoes.md").read_text(encoding="utf-8")


def test_a_versao_atual_tem_notas_e_e_a_primeira() -> None:
    versao = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    achado = notas.notas(VERSOES, versao)
    assert achado and achado[0].startswith(f"v{versao} • ")
    assert "## Atualização" in achado[1] and not re.search(r"^## \d", achado[1], re.M)
    versoes = [tuple(map(int, v.split("."))) for v in re.findall(r"^## (\d[\d.]+)", VERSOES, re.M)]
    assert versoes == sorted(set(versoes), reverse=True) and versoes[0] == tuple(
        map(int, versao.split("."))
    )


def test_notas_de_uma_versao() -> None:
    texto = (
        "# Histórico\n\n## 1.10.0 • Nova\n\n### Um\n\n[guia](cliente.md) [fora](https://x.test) "
        "[exemplo](../examples/a.md)\n\n## 1.1.0\n\nantiga\n"
    )
    titulo, corpo = notas.notas(texto, "1.10.0")
    assert titulo == "v1.10.0 • Nova"
    assert corpo.startswith("## Um\n") and "antiga" not in corpo
    assert "/blob/v1.10.0/docs/cliente.md)" in corpo and "/blob/v1.10.0/examples/a.md)" in corpo
    assert "(https://x.test)" in corpo
    assert notas.notas(texto, "1.1.0") == ("v1.1.0", "antiga\n")
    assert notas.notas(texto, "1.1") is None


def test_nenhum_link_quebrado_entre_os_documentos() -> None:
    documentos = [RAIZ / "README.md", *(RAIZ / "docs").glob("*.md"), *RAIZ.glob("examples/**/*.md")]
    quebrados = [
        f"{p.relative_to(RAIZ)}: {alvo}"
        for p in documentos
        for alvo in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", p.read_text(encoding="utf-8"))
        if not alvo.startswith(("http", "/")) and not (p.parent / alvo).exists()
    ]
    assert quebrados == []


def _ancoras(texto: str) -> set[str]:
    """As do GitHub: minúsculas, sem pontuação, espaço vira hífen."""
    titulos = re.findall(r"^#{1,6} (.+)$", re.sub(r"```.*?```", "", texto, flags=re.S), re.M)
    limpos = (re.sub(r"[^\w\- ]", "", t.lower()).replace(" ", "-") for t in titulos)
    return {*limpos, *re.findall(r'<a id="([^"]+)"', texto)}


def test_nenhuma_ancora_quebrada_nos_guias() -> None:
    """O link que abre o guia no começo, e não na resposta, parece certo e não ajuda."""
    documentos = [RAIZ / "README.md", *(RAIZ / "docs").glob("*.md"), *RAIZ.glob("examples/**/*.md")]
    quebradas = []
    for p in documentos:
        texto = p.read_text(encoding="utf-8")
        for arquivo, ancora in re.findall(r"\]\(([^)#\s:]*\.md)?#([^)\s]+)\)", texto):
            alvo = (p.parent / arquivo) if arquivo else p
            if alvo.suffix == ".md" and ancora not in _ancoras(alvo.read_text(encoding="utf-8")):
                quebradas.append(f"{p.relative_to(RAIZ)}: {arquivo}#{ancora}")
    assert quebradas == []


def test_o_site_so_leva_a_guia_que_existe() -> None:
    paginas = {p.name: p.read_text(encoding="utf-8") for p in (RAIZ / "site").glob("*.html")}
    citados = set(re.findall(r'"(?:docs\.html\?doc=)?(\w+\.md)"', "".join(paginas.values())))
    guias = {"README.md", *(p.name for p in (RAIZ / "docs").glob("*.md"))}
    assert {"README.md", "agentes.md"} <= citados <= guias


def test_as_telas_do_readme_sao_as_que_o_site_publica() -> None:
    """As fotos ficam no site (D-243): nome trocado de um lado só viraria imagem quebrada."""
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    usadas = re.findall(r"github\.io/mcp-datalake-processos/telas/([\w-]+)\.png", readme)
    gerar = (RAIZ / "docs/telas/gerar.py").read_text(encoding="utf-8")
    assert usadas and sorted(usadas) == sorted(re.findall(r'foto\("([\w-]+)"\)', gerar))
    assert "gerar.py _site/telas" in (RAIZ / ".github/workflows/site.yml").read_text(
        encoding="utf-8"
    )
    assert not list((RAIZ / "docs").rglob("*.png"))


def test_cada_documento_tem_dono() -> None:
    """Guia de uma versão só envelhece sem ninguém ver: o texto novo entra num destes (D-192)."""
    assert {p.stem for p in (RAIZ / "docs").glob("*.md")} == {
        *("cliente", "curador", "duvidas", "sucessor", "agentes", "desenvolver"),
        *("api", "ferramentas", "decisoes", "recusadas", "versoes"),
        *("resumo-decisoes", "etiquetas", "emergencia", "preco"),
    }


def test_o_readme_leva_cada_leitor_ao_seu_guia() -> None:
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    for guia in (
        "cliente",
        "curador",
        "duvidas",
        "sucessor",
        "agentes",
        "desenvolver",
        "emergencia",
        "preco",
    ):
        texto = (RAIZ / f"docs/{guia}.md").read_text(encoding="utf-8")
        assert f"(docs/{guia}.md)" in readme and len(texto.split("\n")) <= 200


def test_o_resumo_acompanha_as_decisoes() -> None:
    """Quem muda o projeto lê o resumo primeiro: decisão fora dele não seria vista (D-237)."""
    todas = re.findall(
        r"^\*\*(D-\d+)\. ", (RAIZ / "docs/decisoes.md").read_text(encoding="utf-8"), re.M
    )
    resumo = (RAIZ / "docs/resumo-decisoes.md").read_text(encoding="utf-8")
    citadas = re.findall(r"D-\d+", resumo)
    assert len(todas) == len(set(todas)) >= 237
    assert sorted(set(todas) - set(citadas)) == [], "ponha a decisão nova em resumo-decisoes.md"
    assert sorted(set(citadas) - set(todas)) == [], "o resumo cita decisão que não existe"
    vale, historia = resumo.split("## Não valem mais")
    assert "D-15 " in historia and "D-15)" not in vale
    regras = [linha for linha in vale.splitlines() if linha.startswith("- ")]
    assert not [r for r in regras if not re.search(r"D-\d+|recusadas", r)], "regra sem decisão"
    assert len(resumo.split("\n")) <= 200
    assert "docs/resumo-decisoes.md" in (RAIZ / "CLAUDE.md").read_text(encoding="utf-8")


def test_sugestao_recusada_diz_o_motivo_e_quando_rever() -> None:
    """Sem a condição, a recusa vira para sempre; sem o motivo, volta no próximo teste (D-224)."""
    decisoes = (RAIZ / "docs/decisoes.md").read_text(encoding="utf-8")
    texto = (RAIZ / "docs/recusadas.md").read_text(encoding="utf-8")
    linhas = [
        [c.strip() for c in linha.strip("|").split("|")]
        for linha in texto.splitlines()
        if linha.startswith("|") and not linha.startswith(("|---", "| Sugestão "))
    ]
    assert len(linhas) >= 20
    for linha in linhas:
        assert len(linha) == 4 and all(linha), linha
        citadas = re.findall(r"D-\d+", linha[3])
        assert citadas and all(f"**{d}. " in decisoes for d in citadas), linha
    nomes = [linha[0].casefold() for linha in linhas]
    assert len(nomes) == len(set(nomes))
    assert "docs/recusadas.md" in (RAIZ / "CLAUDE.md").read_text(encoding="utf-8")
