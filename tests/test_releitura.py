"""Parser novo relê as fichas sozinho, sem tirar nada delas; o que sairia espera o curador
(D-149). E o curador pode aprovar um script que tira dado, vendo o que sai (D-150)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datalake import reanalise
from datalake.reanalise import perdas, perdas_da_saida

from .conftest import PACOTE, Cliente
from .test_esteira import HTML
from .test_mcp import _ferramenta
from .test_propostas import CAPA
from .test_qualidade import CHAVE, CNJ, M1, M2, X1, _capa, _captura, _movimentos, _script

LIXO = "2026-01-11 · Menu Início Sair"
OUTRO = "1000040-98.2026.8.10.0001"
ESPERA = "/v1/reanalises/em-espera"


def _reler(cliente: Cliente) -> dict[str, int]:
    """Recarrega a biblioteca, como ao subir uma versão nova, e espera a releitura acabar."""
    cliente.servicos.settings.reler_fichas = True
    assert cliente.post("/v1/biblioteca/recarregar").status_code == 200

    async def fim() -> dict[str, int]:
        assert cliente.servicos._relendo is not None
        return await cliente.servicos._relendo

    feito: dict[str, int] = cliente.http.portal.call(fim)
    return feito


def _duas_fichas(cliente: Cliente, pacote: Path) -> None:
    """Uma com lixo na lista de andamentos, que o parser novo tira; a outra, limpa."""
    _script(pacote, 1, corrigido=False)
    cliente.post("/v1/biblioteca/recarregar")
    cliente.enviar(CHAVE, json.dumps(_captura()), motor="robo-teste")
    limpa = json.dumps(_captura(numero=OUTRO, lixo=[]))
    cliente.enviar(f"robo-teste:{OUTRO}:captura", limpa, motor="robo-teste")
    cliente.processar()


def _total(cliente: Cliente) -> int:
    s = cliente.servicos
    return int(cliente.http.portal.call(reanalise.defasadas, s.db, s.biblioteca)["total"])


def _hoje(cliente: Cliente, tipo: str) -> dict[str, Any] | None:
    itens = cliente.get("/v1/curadoria/hoje").json()["itens"]
    return next((i for i in itens if i["tipo"] == tipo), None)


def test_atualiza_o_que_nao_tira_nada_e_guarda_o_resto(cliente: Cliente, pacote: Path) -> None:
    _duas_fichas(cliente, pacote)
    _script(pacote, 2, corrigido=True)
    assert _reler(cliente) == {"atualizadas": 2, "esperando": 1}
    # A classe errada foi corrigida nas duas; o andamento que sairia continua lá.
    assert _capa(cliente)["classe"] == "PROCEDIMENTO COMUM CÍVEL"
    assert _movimentos(cliente) == [M1, X1, M2]
    assert _total(cliente) == 0

    d = cliente.get(ESPERA, "ia").json()
    assert (d["total"], d["sai"], d["sem_captura"]["total"]) == (1, {"movimentos": 1}, 0)
    esperado = {"entidade": CNJ, "perdas": [f"movimentacao: movimentos[{LIXO}]"], "total": 1}
    assert d["itens"] == [esperado]
    item = _hoje(cliente, "releituras")
    assert item and item["total"] == 1 and "movimentos (1)" in item["titulo"]
    assert item["quem_decide"] == "curador" and item["ferramenta"] == "fichas_em_espera"

    # Subir de novo não refaz nada nem pergunta duas vezes.
    assert _reler(cliente) == {}
    assert cliente.get(ESPERA, "ia").json()["total"] == 1


def test_aceitar_tira_e_deixa_em_dia(cliente: Cliente, pacote: Path) -> None:
    _duas_fichas(cliente, pacote)
    _script(pacote, 2, corrigido=True)
    _reler(cliente)
    aceitar = {"acao": "aceitar", "motivo": "o andamento era lixo de tela"}
    assert cliente.post(ESPERA, "ia", json=aceitar).status_code == 403
    assert cliente.post(ESPERA, json=aceitar | {"motivo": ""}).status_code == 422
    assert cliente.post(ESPERA, json=aceitar | {"entidades": [OUTRO]}).status_code == 404
    r = cliente.post(ESPERA, json=aceitar)
    assert r.json() == {"acao": "aceitar", "fichas": 1, "chaves_gravadas": 1, "restantes": 0}
    assert _movimentos(cliente) == [M1, M2]
    assert cliente.get(ESPERA).json()["total"] == 0 and _total(cliente) == 0
    assert _hoje(cliente, "releituras") is None
    registro = cliente.get("/v1/auditoria", params={"acao": "aceitar_releitura"}).json()["itens"][0]
    assert registro["detalhes"]["motivo"] == aceitar["motivo"]
    assert registro["detalhes"]["entidades"] == [CNJ]


def test_manter_vale_ate_o_parser_mudar_de_novo(cliente: Cliente, pacote: Path) -> None:
    _duas_fichas(cliente, pacote)
    _script(pacote, 2, corrigido=True)
    _reler(cliente)
    r = cliente.post(ESPERA, json={"acao": "manter", "motivo": "quero conferir na fonte"})
    assert r.json()["fichas"] == 1
    assert _movimentos(cliente) == [M1, X1, M2]
    assert _reler(cliente) == {} and cliente.get(ESPERA).json()["total"] == 0
    _script(pacote, 3, corrigido=True)
    assert _reler(cliente) == {"iguais": 2, "esperando": 1}
    assert cliente.get(ESPERA).json()["total"] == 1


def test_sem_a_captura_original_diz_o_que_pedir(cliente: Cliente, pacote: Path) -> None:
    _duas_fichas(cliente, pacote)
    cliente.servicos.settings.retencao_bruto_seconds = 0
    cliente.post("/v1/manutencao")
    _script(pacote, 2, corrigido=True)
    assert _reler(cliente) == {"iguais": 2, "esperando": 0}
    assert _capa(cliente)["classe"] == "1ª Vara Cível"  # intocada
    assert _total(cliente) == 0
    sem = cliente.get(ESPERA).json()["sem_captura"]
    assert sem["entidades"] == [CNJ, OUTRO] and "movimentos" in sem["pecas"]
    item = _hoje(cliente, "sem_captura")
    assert item and item["total"] == 2
    # A captura nova resolve, sem ninguém decidir nada.
    cliente.enviar(CHAVE, json.dumps(_captura(autuacao="2026-01-11")), motor="robo-teste")
    cliente.processar()
    assert cliente.get(ESPERA).json()["sem_captura"]["entidades"] == [OUTRO]


def test_uma_ficha_que_quebra_nao_para_as_outras(
    cliente: Cliente, pacote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    _duas_fichas(cliente, pacote)
    _script(pacote, 2, corrigido=True)
    original = reanalise.reanalisar

    async def falha(db: Any, bib: Any, executor: Any, entidade: str, **k: Any) -> Any:
        if entidade == CNJ:
            raise RuntimeError("ficha estranha")
        return await original(db, bib, executor, entidade, **k)

    monkeypatch.setattr(reanalise, "reanalisar", falha)
    assert _reler(cliente) == {"atualizadas": 1, "esperando": 0, "falharam": 1}
    assert _total(cliente) == 1


def test_desligada_nao_rele(cliente: Cliente, pacote: Path) -> None:
    _duas_fichas(cliente, pacote)
    _script(pacote, 2, corrigido=True)
    cliente.post("/v1/biblioteca/recarregar")
    assert cliente.servicos._relendo is None and _total(cliente) == 2


def test_decidir_pelo_mcp(cliente: Cliente, pacote: Path) -> None:
    _duas_fichas(cliente, pacote)
    _script(pacote, 2, corrigido=True)
    _reler(cliente)

    def usar(papel: str, **args: Any) -> str:
        return _ferramenta(cliente, papel, "fichas_em_espera", **args)

    assert f"{CNJ}: sai movimentacao: movimentos[{LIXO}]" in usar("ia")
    assert "motivo" in usar("curador", acao="aceitar")
    assert _movimentos(cliente) == [M1, X1, M2]
    usar("ia", acao="aceitar", motivo="a IA não decide isto")
    assert _movimentos(cliente) == [M1, X1, M2]
    assert '"fichas": 1' in usar("curador", acao="aceitar", motivo="era lixo").replace(":1", ": 1")
    assert _movimentos(cliente) == [M1, M2]


# --- O que é perda ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("antes", "depois", "sai"),
    [
        ({"a": 1, "b": "x"}, {"a": 2, "b": "x", "c": 3}, []),  # mudar e somar não é perder
        ({"a": 1, "b": "x"}, {"a": 1, "b": None}, ["b"]),
        ({"a": None, "b": []}, {}, []),
        ({"gratuita": True}, {"gratuita": False}, ["gratuita"]),
        ({"gratuita": False}, {"gratuita": True}, []),
        ({"x": ["Dano Moral", "Consumidor"]}, {"x": ["CONSUMIDOR"]}, ["x[Dano Moral]"]),
        # A ordem e um item novo no começo não contam.
        ({"m": [{"id": 1, "t": "a"}]}, {"m": [{"id": 2, "t": "b"}, {"id": 1, "t": "a"}]}, []),
        ({"m": [{"id": 1, "t": "a"}]}, {"m": [{"id": 1}]}, ["m[1].t"]),
        # Homônimos: mesmo nome com outro documento é outra pessoa.
        (
            {"p": [{"nome": "ANA", "documento": "1"}]},
            {"p": [{"nome": "ANA", "documento": "2"}]},
            ["p[ANA]"],
        ),
        ({"p": [{"nome": "Ana"}]}, {"p": [{"nome": "ANA", "documento": "2"}]}, []),
        ({"i": [{"pagina": 1}, {"pagina": 2}]}, {"i": [{"pagina": 1}, {"pagina": 3}]}, []),
        ({"i": [{"pagina": 1}, {"pagina": 2}]}, {"i": [{"pagina": 1}]}, ["i[item]"]),
    ],
)
def test_perdas(antes: Any, depois: Any, sai: list[str]) -> None:
    assert perdas(antes, depois) == sai


def test_id_calculado_de_outro_jeito_nao_e_perda() -> None:
    a = {"m": [{"id": "velho", "data_hora": "2026-01-10T10:00:00", "descricao": "Distribuído"}]}
    b = {"m": [{"id": "novo", "data_hora": "2026-01-10T10:00:00", "descricao": "Distribuido."}]}
    assert perdas(a, b, ("data_hora", "descricao")) == []
    assert perdas(a, b) == ["m[2026-01-10 · Distribuído]"]


def test_andamentos_gemeos_sao_pareados_pelo_que_tem_dentro() -> None:
    comum = {"data_hora": "2026-09-01T11:50", "descricao": "Expedição de documento"}
    antes = {"m": [{"id": "m1", "documento": "304", **comum}]}
    depois = {"m": [{"id": "n1", **comum}, {"id": "n2", "documento": "304", **comum}]}
    assert perdas(antes, depois, ("data_hora", "descricao")) == []
    # O id velho ficou com o gêmeo sem documento: o documento continua na lista.
    depois["m"][0]["id"] = "m1"
    assert perdas(antes, depois, ("data_hora", "descricao")) == []


UNICO = ("data_hora", "descricao")


def _m(i: str, texto: str, hora: str = "2026-08-06T16:53:34", **extra: Any) -> dict[str, Any]:
    return {"id": i, "data_hora": hora, "descricao": texto, **extra}


@pytest.mark.parametrize(
    ("curto", "longo"),
    [
        ("Expedição de Certidão.", "Juntado(a) - Expedição de Certidão."),
        ("Expedição de Ofício.", "Expedição de ofício - Expedição de Ofício."),
        ("Conclusos ao Juiz", "Conclusos para decisão/despacho - Conclusos ao Juiz"),
        ("Distribuído por sorteio", "Distribuído por sorteio."),
    ],
)
def test_andamento_repetido_que_sai_nao_e_perda(curto: str, longo: str) -> None:
    """O Jus.br traz o mesmo ato por duas tramitações, no mesmo segundo (D-166)."""
    for antes in ([_m("a", curto), _m("b", longo)], [_m("b", longo), _m("a", curto)]):
        assert perdas({"m": antes}, {"m": [_m("b", longo)]}, UNICO) == []


def test_repeticao_so_quando_o_par_ficou_e_nada_dele_some() -> None:
    curto, longo = "Expedição de Certidão.", "Juntado(a) - Expedição de Certidão."
    sai = ["m[2026-08-06 · Expedição de Certidão.]"]
    par = _m("b", longo)
    outro_segundo = _m("a", curto, "2026-08-06T16:53:35")
    assert perdas({"m": [outro_segundo, par]}, {"m": [par]}, UNICO) == sai
    # Só com o dia, dois atos iguais podem ser dois atos.
    for hora in ("2026-08-06", "2026-08-06T00:00:00"):
        dois = [_m("a", curto, hora), _m("b", longo, hora)]
        assert perdas({"m": dois}, {"m": dois[1:]}, UNICO) == sai
    # Texto que só termina parecido não é repetição.
    outro = _m("b", "Certidão de não expedição de certidão.")
    assert perdas({"m": [_m("a", curto), outro]}, {"m": [outro]}, UNICO) == sai
    # O que só o repetido trazia continua contando.
    com_documento = _m("a", curto, id_documento="304")
    assert perdas({"m": [com_documento, par]}, {"m": [par]}, UNICO) == [sai[0] + ".id_documento"]
    # Os dois somem: o fato sumiu, e isso é perda.
    assert len(perdas({"m": [_m("a", curto), par]}, {"m": []}, UNICO)) == 2


def test_texto_que_ficou_completo_nao_e_perda() -> None:
    def m(i: str, texto: str) -> dict[str, Any]:
        return {"m": [{"id": i, "data_hora": "2026-08-06T16:53:34", "descricao": texto}]}

    curto, inteiro = m("a", "PROCURAÇÃO"), m("b", "PROCURAÇÃO - BANCO ALFA (RJ000111)")
    unico = ("data_hora", "descricao")
    assert perdas(curto, inteiro, unico) == []
    assert perdas(inteiro, curto, unico) == [
        "m[2026-08-06 · PROCURAÇÃO - BANCO ALFA (RJ000111)]"
    ]  # cortar o texto é


def test_perdas_entre_envelopes() -> None:
    from datalake.biblioteca import carregar

    schemas = carregar([PACOTE]).schemas
    capa = {"tipo": "capa", "dados": {"numero": CNJ, "comarca": "Natal"}}
    pub = {"tipo": "publicacao", "fonte": "djen", "dados": {"publicacoes": [{"id": "t1"}]}}
    antes = {"fragmentos": [capa, pub]}
    assert perdas_da_saida(antes, {"fragmentos": [pub, capa]}, schemas, "captura") == []
    sem_comarca = {"tipo": "capa", "dados": {"numero": CNJ}}
    assert perdas_da_saida(antes, {"fragmentos": [sem_comarca]}, schemas, "captura") == [
        "capa: comarca",
        "publicacao: tudo",
    ]


# --- Aprovar um script que tira dado (D-150) ----------------------------------------------------


def _proposta_que_tira(cliente: Cliente, troca: str = "None") -> dict[str, Any]:
    cliente.enviar(CAPA, HTML + "<!-- layout alternativo -->")
    cliente.processar()
    script = cliente.servicos.biblioteca.scripts["pje_capa_html"]
    codigo = script.codigo.replace("VERSAO = 1", "VERSAO = 2").replace(
        '"valor_causa": _valor(',
        f'"valor_causa": {troca} if "layout alternativo" in item else _valor(',
    )
    r = cliente.post("/v1/propostas", "ia", json={"nome": script.nome, "codigo": codigo})
    proposta: dict[str, Any] = r.json()
    return proposta


def test_curador_aceita_a_perda_vendo_o_que_sai(cliente: Cliente) -> None:
    p = _proposta_que_tira(cliente)
    assert not p["aprovavel"] and p["so_perda"]
    assert p["backtest"]["perde"] == {"capa: valor_causa": 1}
    assert p["backtest"]["exemplos"]["mudou"][0]["perde"] == ["capa: valor_causa"]
    assert "capa: valor_causa em 1" in p["bloqueios"][0]

    url = f"/v1/propostas/{p['id']}/aprovar"
    assert cliente.post(url, json={"forcar": True}).status_code == 409
    assert cliente.post(url, json={"aceitar_perdas": True}).status_code == 422  # sem motivo
    corpo = {"aceitar_perdas": True, "motivo": "o valor deste layout é de outro processo"}
    assert cliente.post(url, "ia", json=corpo).status_code == 403
    r = cliente.post(url, json=corpo)
    assert r.status_code == 200, r.text
    assert cliente.servicos.biblioteca.scripts["pje_capa_html"].versao == 2
    feito = cliente.get("/v1/auditoria", params={"acao": "aprovar_proposta"}).json()["itens"][0]
    assert feito["detalhes"]["perda_aceita"] == {"capa: valor_causa": 1}


def test_aceitar_a_perda_nao_passa_por_cima_do_resto(cliente: Cliente) -> None:
    # Além de perder, o script quebra a leitura: o aceite da perda não vale para isso.
    p = _proposta_que_tira(cliente, '__import__("socket")')
    assert not p["so_perda"] and p["seguranca"]
    corpo = {"aceitar_perdas": True, "motivo": "tanto faz"}
    assert cliente.post(f"/v1/propostas/{p['id']}/aprovar", json=corpo).status_code == 409
