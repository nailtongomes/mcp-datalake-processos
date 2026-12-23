"""Carteira de mentira com a forma da de verdade.

As proporções copiam quatro processos reais vistos nas amostras (quantos andamentos, documentos e
publicações cada um tem, quais fontes falam dele e em que discordam). Nomes, números, órgãos e
textos são inventados. Tudo é determinístico: a mesma carteira sai em toda execução.
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from typing import Any

from .conftest import Cliente

ROTINA = (
    "Conclusos para despacho",
    "Proferido despacho de mero expediente",
    "Expedição de Certidão",
    "Juntada de Petição de petição",
    "Expedida/certificada a intimação eletrônica",
    "Decorrido prazo da parte",
    "Ato ordinatório praticado",
    "Juntada de Certidão",
)
DOCUMENTOS = ("Petição", "Despacho", "Certidão", "Procuração", "Comprovante", "Intimação")


def numero(i: int, uf: str = "19", ano: int = 2024) -> str:
    """CNJ com dígito verificador certo."""
    seq, orgao = f"{i:07d}", "0001"
    dv = 98 - int(f"{seq}{ano}8{uf}{orgao}00") % 97
    return f"{seq}-{dv:02d}.{ano}.8.{uf}.{orgao}"


def _dia(base: date, n: int) -> str:
    return (base + timedelta(days=n)).isoformat()


def andamentos(n: int, inicio: date, extras: dict[int, str] | None = None) -> list[dict[str, Any]]:
    extras = extras or {}
    itens = []
    for i in range(n):
        descricao = extras.get(i) or ("Distribuído por sorteio" if i == 0 else ROTINA[i % 8])
        itens.append(
            {"id": f"m{i}", "data_hora": f"{_dia(inicio, i * 3)}T10:00:00", "descricao": descricao}
        )
    return itens


def publicacoes(textos: list[tuple[str, str]], orgao: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "t" + hashlib.md5(f"{dia}{texto}".encode()).hexdigest()[:16],
            "data_disponibilizacao": dia,
            "orgao": orgao,
            "tipo_comunicacao": "Intimação",
            "texto": texto,
        }
        for dia, texto in textos
    ]


def _capa(cnj: str, orgao: str, **mais: Any) -> dict[str, Any]:
    return {
        "numero": cnj,
        "tribunal": "TJRJ",
        "classe": "Procedimento Comum Cível",
        "orgao_julgador": orgao,
        "data_distribuicao": "2024-01-10",
        "valor_causa": 15940.0,
        "partes": [
            {"polo": "ativo", "nome": "CLARA MENDES SILVA", "documento": "00000000191"},
            {"polo": "passivo", "nome": "BANCO EXEMPLO S.A.", "documento": "00000000000191"},
        ],
        **mais,
    }


def _docs(n: int, inicio: date) -> list[dict[str, Any]]:
    return [
        {
            "id": f"d{i}",
            "data_juntada": f"{_dia(inicio, i)}T09:00:00",
            "tipo": DOCUMENTOS[i % 6],
            "nome": f"{DOCUMENTOS[i % 6]} {i}",
        }
        for i in range(n)
    ]


Item = tuple[str, str, str, dict[str, Any]]  # fonte, número, tipo, dados


def execucao_antiga(cnj: str) -> list[Item]:
    """Muito andamento e documento; as fontes escrevem a mesma vara de três jeitos."""
    comeco = date(2023, 1, 10)
    return [
        ("jusbr", cnj, "capa", _capa(cnj, "VALE VERDE 1 VARA", classe="Cumprimento de Sentença")),
        (
            "pdpj",
            cnj,
            "capa",
            _capa(
                cnj,
                "Comarca de Vale Verde- Cartório da 1ª Vara",
                classe="Cumprimento de Sentença",
                comarca="Comarca de Vale Verde",
            ),
        ),
        (
            "jusbr",
            cnj,
            "movimentacao",
            {"movimentos": andamentos(101, comeco, {60: "Julgado procedente o pedido"})},
        ),
        ("jusbr", cnj, "documentos", {"documentos": _docs(235, comeco)}),
        (
            "djen",
            cnj,
            "publicacao",
            {
                "publicacoes": publicacoes(
                    [(f"2023-0{m}-15", f"Manifeste-se a parte em {m} dias.") for m in range(2, 6)],
                    "1ª Vara da Comarca de Vale Verde",
                )
            },
        ),
    ]


def gratuidade_revista(cnj: str) -> list[Item]:
    """Uma fonte marca gratuidade, outra não. O juiz negou, e o recurso da autora mudou isso."""
    comeco = date(2024, 5, 2)
    return [
        ("eproc", cnj, "capa", _capa(cnj, "Vara Única da Comarca de Serra", justica_gratuita=True)),
        (
            "pdpj",
            cnj,
            "capa",
            _capa(cnj, "Juízo da Vara Única da Comarca de Serra", justica_gratuita=False),
        ),
        (
            "eproc",
            cnj,
            "movimentacao",
            {
                "movimentos": andamentos(
                    37, comeco, {20: "Assistência Judiciária Gratuita não concedida a parte"}
                )
            },
        ),
        ("eproc", cnj, "documentos", {"documentos": _docs(31, comeco)}),
        (
            "djen",
            cnj,
            "publicacao",
            {
                "publicacoes": publicacoes(
                    [
                        (
                            "2024-07-02",
                            "Diante do exposto, INDEFIRO o pedido de gratuidade de justiça, bem "
                            "como o de parcelamento das custas.",
                        ),
                        (
                            "2024-08-20",
                            "Intime-se para comprovar o recolhimento das custas no prazo de 15 "
                            "dias.",
                        ),
                        (
                            "2024-09-28",
                            "A irresignação da autora foi provida. Assim, anote-se nos autos a "
                            "concessão da gratuidade. Cite-se.",
                        ),
                    ],
                    "Vara Única da Comarca de Serra",
                )
            },
        ),
    ]


def juizado_em_recurso(cnj: str) -> list[Item]:
    """A capa marca gratuidade e nada no texto diz que o juiz decidiu."""
    comeco = date(2024, 3, 1)
    orgao = "21º Juizado Especial Cível da Comarca da Capital"
    return [
        ("pdpj", cnj, "capa", _capa(cnj, orgao, justica_gratuita=True)),
        ("pje", cnj, "capa", _capa(cnj, orgao, justica_gratuita=True, segredo_justica=False)),
        (
            "pje",
            cnj,
            "movimentacao",
            {
                "movimentos": andamentos(
                    58, comeco, {30: "Julgado improcedente o pedido", 40: "Interposto recurso"}
                )
            },
        ),
        ("pje", cnj, "documentos", {"documentos": _docs(49, comeco)}),
        (
            "djen",
            cnj,
            "publicacao",
            {
                "publicacoes": publicacoes(
                    [
                        (_dia(comeco, 20 * i), f"Texto {i}: ciência às partes do ato praticado.")
                        for i in range(1, 6)
                    ],
                    orgao,
                )
            },
        ),
    ]


def so_publicacoes(cnj: str) -> list[Item]:
    """Só o diário fala do processo; no meio, ele muda de vara. A gratuidade negada é a dos réus."""
    textos = [
        (f"2023-{1 + i // 2:02d}-{10 + i % 2 * 10}", f"Ato {i}: vista às partes.")
        for i in range(21)
    ]
    textos[8] = (
        textos[8][0],
        "Ante o exposto, indefiro o benefício da justiça gratuita aos demandados.",
    )
    antes = publicacoes(textos[:12], "1ª Vara Cível da Comarca de Porto Claro")
    depois = publicacoes(textos[12:], "3ª Vara Cível da Comarca de Porto Claro")
    return [("djen", cnj, "publicacao", {"publicacoes": antes + depois})]


def com_agravo(cnj: str, agravo: str, dias_atras: int = 3) -> list[Item]:
    """Publicações de um processo com recurso: prazos de todo jeito, o agravo citado no texto e a
    jurisprudência, que cita outros agravos e não é ligação."""
    alheio, de_fora = numero(777, ano=2018)[:-4] + "0000", numero(55, uf="26")[:-4] + "0000"
    hoje = date.today()
    textos = [
        (
            _dia(hoje, -200),
            "Nesse sentido: DECISÃO MANTIDA (AGRAVO DE INSTRUMENTO, "
            f"{_cnj_certo(alheio)}, Des. Fulano de Tal, JULGADO em 19/03/2019). Também o TJSP: "
            f"Agravo de Instrumento {_cnj_certo(de_fora)}. Publique-se.",
        ),
        (
            _dia(hoje, -90),
            "Alega ainda que a obrigação de fazer foi cumprida por força do agravo de instrumento "
            f"- Processo {agravo}. Já decorreram os 15 dias do prazo concedido. Decido.",
        ),
        (
            _dia(hoje, -dias_atras),
            "Intime-se a parte autora para, no prazo de 15 (quinze) dias, manifestar-se sobre a "
            "penhora do salário, na forma do art. 833 do CPC. Após, cite-se o réu para contestar "
            "em 5 dias úteis.",
        ),
    ]
    pubs = publicacoes(textos, "2ª Vara Cível da Comarca de Serra")
    for p in pubs:
        p["destinatarios"] = ["CLARA MENDES SILVA"]
        p["advogados"] = [{"nome": "RUI PRADO", "oab": "RJ123456"}]
    return [
        ("pdpj", cnj, "capa", _capa(cnj, "2ª Vara Cível da Comarca de Serra")),
        ("pdpj", cnj, "movimentacao", {"movimentos": andamentos(12, date(2024, 3, 1))}),
        ("djen", cnj, "publicacao", {"publicacoes": pubs}),
    ]


def _cnj_certo(cnj: str) -> str:
    n, resto = cnj.split("-")
    ano, j, tr, origem = resto[3:].split(".")
    return f"{n}-{98 - int(f'{n}{ano}{j}{tr}{origem}00') % 97:02d}.{ano}.{j}.{tr}.{origem}"


def agravo_de(i: int = 900) -> str:
    return _cnj_certo(numero(i)[:-4] + "0000")


def agravo(cnj: str, origem: str) -> list[Item]:
    """O recurso, no segundo grau, que informa de onde veio."""
    capa = _capa(cnj, "3ª Câmara Cível", classe="Agravo de Instrumento")
    capa["processos_relacionados"] = [
        {"numero": origem, "tipo_relacao": "Originário", "classe": "Procedimento Comum Cível"}
    ]
    return [
        ("eproc", cnj, "capa", capa),
        ("eproc", cnj, "movimentacao", {"movimentos": andamentos(9, date(2024, 6, 1))}),
    ]


PERFIS = (execucao_antiga, gratuidade_revista, juizado_em_recurso, so_publicacoes)


def carteira(n: int = 4) -> dict[str, list[Item]]:
    """``n`` processos, repetindo os quatro perfis."""
    return {cnj: PERFIS[i % 4](cnj) for i in range(n) if (cnj := numero(1000 + i))}


def gravar(cliente: Cliente, itens: list[Item], em: str | None = None) -> None:
    """``em``: quando as capturas foram feitas; vazio, agora."""
    for i in range(0, len(itens), 100):
        corpo = {
            "itens": [
                {"fonte": f, "entidade": cnj, "tipo": tipo, "dados": dados, "capturado_em": em}
                for f, cnj, tipo, dados in itens[i : i + 100]
            ]
        }
        r = cliente.post("/v1/classificados:lote", "ia", json=corpo)
        assert r.status_code == 200, r.text
        assert not r.json()["contagem"].get("recusado"), r.json()["recusados"][:3]


def ficha(cliente: Cliente, cnj: str, papel: str = "curador") -> dict[str, Any]:
    r = cliente.get(f"/v1/entidades/{cnj}?formato=json", papel)
    assert r.status_code == 200, r.text
    nota: dict[str, Any] = r.json()
    return nota
