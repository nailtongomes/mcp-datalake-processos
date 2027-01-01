"""A vigia que termina, a busca única por alvo e o CNPJ procurado pelo nome (D-357 a D-359)."""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from datalake import vigias
from datalake.schema import compartilhamentos
from datalake.schema import vigias as tabela

from .conftest import Cliente, cabecalho
from .test_autonomia import _cnj
from .test_consumo_cliente import emitir, visao
from .test_mcp import _ferramenta
from .test_vigias import CNPJ, A, B, _achar, _envelhecer, _pendentes, _vigiar
from .test_vigilancia import _chegou, _mudar, _pedidos, _vigia

EMPRESA = "EMPRESA EXEMPLO LTDA"


def _cliente(c: Cliente, nome: str) -> dict[str, Any]:
    acesso = emitir(c, nome, pedidos="direto")
    visao(c, nome, f"cliente_{nome}")
    return {**acesso, "cab": {"Authorization": f"Bearer {acesso['token']}"}}


def _do(c: Cliente, acesso: dict[str, Any], alvo: str = EMPRESA, **extra: Any) -> dict[str, Any]:
    r = c.http.put("/v1/vigias", headers=acesso["cab"], json={"alvo": alvo, **extra})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def _revogar(c: Cliente, acesso: dict[str, Any]) -> None:
    r = c.post(f"/v1/compartilhamentos/{acesso['id']}/revogar", "curador")
    assert r.status_code == 200, r.text


def _gravar(c: Cliente, comando: Any) -> None:
    async def fazer() -> None:
        async with c.servicos.db.escrita() as conn:
            await conn.execute(comando)

    c.http.portal.call(fazer)  # type: ignore[union-attr]


def _hoje(c: Cliente, tipo: str, papel: str = "curador") -> dict[str, Any] | None:
    itens = c.get("/v1/curadoria/hoje", papel).json()["itens"]
    return next((i for i in itens if i["tipo"] == tipo), None)


def _ve(c: Cliente, acesso: dict[str, Any], numero: str) -> bool:
    return bool(c.http.get(f"/v1/entidades/{numero}", headers=acesso["cab"]).status_code == 200)


# --- Dois clientes no mesmo alvo ---------------------------------------------------------------


def test_uma_busca_serve_aos_dois_clientes(cliente: Cliente) -> None:
    a, b = _cliente(cliente, "silva"), _cliente(cliente, "souza")
    da_a, da_b = _do(cliente, a)["id"], _do(cliente, b, entrega="chegada", dias=7)["id"]
    [busca] = _pendentes(cliente)["buscas"]
    assert busca["id"] == da_a and busca["tambem"] == [{"id": da_b, "etiqueta": "cliente_souza"}]
    assert "serve também à vigia" in _ferramenta(cliente, "ia", "capturas_pendentes")
    r = _achar(cliente, da_a, A)
    assert r["novos"] == [A] and r["tambem"] == [da_b]
    assert _ve(cliente, a, A) and _ve(cliente, b, A)
    assert _pendentes(cliente)["buscas"] == []
    # Um não sabe do outro: nem na vigia, nem no que chegou.
    visto = cliente.http.get("/v1/vigias", headers=b["cab"]).text
    visto += cliente.http.get("/v1/chegadas", headers=b["cab"]).text
    assert "cliente_silva" not in visto and "tambem" not in visto
    # A frequência mais curta puxa a busca, e ela vale para os dois.
    _envelhecer(cliente, da_a, 2)
    _envelhecer(cliente, da_b, 2)
    [busca] = _pendentes(cliente)["buscas"]
    _achar(cliente, busca["id"], A, B)
    assert _vigia(cliente, da_b)["buscas"]["djen"]["achados"] == 2


def test_sai_um_e_a_busca_continua_para_o_outro(cliente: Cliente) -> None:
    a, b = _cliente(cliente, "silva"), _cliente(cliente, "souza")
    da_a, da_b = _do(cliente, a)["id"], _do(cliente, b)["id"]
    _revogar(cliente, a)
    assert _vigia(cliente, da_a)["estado"] == "sem_acesso"
    [busca] = _pendentes(cliente)["buscas"]
    assert busca["id"] == da_b and busca["tambem"] == []
    # O resultado de um comando pedido antes, com o número da vigia que parou, não se perde.
    r = _achar(cliente, da_a, A)
    assert r["suspensa"] and _ve(cliente, b, A)
    assert _vigia(cliente, da_a)["buscas"] == {}
    _revogar(cliente, b)
    assert _pendentes(cliente)["buscas"] == []
    assert _achar(cliente, da_a, B) == {
        "achados": 0,
        "novos": [],
        "recusados": [],
        "suspensa": "parou de buscar",
    }


def test_com_outro_acesso_valendo_nada_para(cliente: Cliente) -> None:
    a = _cliente(cliente, "silva")
    codigo = _do(cliente, a)["id"]
    outro = emitir(cliente, "silva", pedidos="direto")
    _revogar(cliente, a)
    assert _vigia(cliente, codigo)["estado"] == "ativa"
    _gravar(
        cliente,
        update(compartilhamentos)
        .where(compartilhamentos.c.id == outro["id"])
        .values(expira=int(time.time()) - 60),
    )
    assert _vigia(cliente, codigo)["estado"] == "sem_acesso"  # vencer é como revogar


def test_acesso_novo_retoma_de_onde_parou(cliente: Cliente) -> None:
    a = _cliente(cliente, "silva")
    codigo = _do(cliente, a)["id"]
    _achar(cliente, codigo, A)
    _revogar(cliente, a)
    _envelhecer(cliente, codigo, 10)
    assert _pendentes(cliente)["buscas"] == []
    _cliente(cliente, "silva")
    [busca] = _pendentes(cliente)["buscas"]
    assert busca["desde"] < (date.today() - timedelta(days=9)).isoformat()
    assert _vigia(cliente, codigo)["trazidos"] == 1


def test_quem_comeca_depois_nao_recebe_o_passado_do_outro(cliente: Cliente) -> None:
    a, b = _cliente(cliente, "silva"), _cliente(cliente, "souza")
    antiga = _do(cliente, a, desde="2020-01-01")["id"]
    nova = _do(cliente, b)["id"]
    assert len(_pendentes(cliente)["buscas"]) == 2  # cada uma com o seu começo
    assert _achar(cliente, antiga, A)["tambem"] == []
    assert not _ve(cliente, b, A)
    _achar(cliente, nova, B)
    _envelhecer(cliente, antiga, 2)
    _envelhecer(cliente, nova, 5)
    # Daí em diante é uma só, na que precisa de mais dias; a outra contagem não cobre a lacuna.
    [busca] = _pendentes(cliente)["buscas"]
    assert busca["id"] == nova
    assert _achar(cliente, antiga, _cnj(91))["tambem"] == []
    assert _vigia(cliente, nova)["vencidas"] == ["djen"]


def test_o_limite_de_um_nao_segura_o_outro(cliente: Cliente, settings: Any) -> None:
    a, b = _cliente(cliente, "silva"), _cliente(cliente, "souza")
    da_a, da_b = _do(cliente, a)["id"], _do(cliente, b)["id"]
    _gravar(cliente, update(tabela).where(tabela.c.id == da_a).values(teto=1))
    r = _achar(cliente, da_a, A, B)
    assert "acima dos 1" in r["suspensa"]
    assert _vigia(cliente, da_a)["estado"] == "em_analise" and not _ve(cliente, a, A)
    assert _vigia(cliente, da_b)["trazidos"] == 2 and _ve(cliente, b, A)


def test_cada_um_recebe_o_que_contratou(cliente: Cliente) -> None:
    a = _cliente(cliente, "silva")
    so_numero = _do(cliente, a)["id"]
    equipe = _vigiar(cliente, EMPRESA, entrega="andamentos").json()["id"]
    assert _achar(cliente, so_numero, A)["capturas_pedidas"] == 2
    assert _pedidos(cliente, so_numero) == set()
    assert {p for _, p in _pedidos(cliente, equipe)} == {"capa", "movimentos"}


def test_a_busca_que_falha_falha_para_todos(cliente: Cliente) -> None:
    a = _cliente(cliente, "silva")
    codigo, equipe = _do(cliente, a)["id"], _vigiar(cliente, EMPRESA).json()["id"]
    corpo = {"coletor": "djen", "erro": "HTTP 503"}
    cliente.post(f"/v1/vigias/{codigo}/achados", "robo", json=corpo)
    assert _vigia(cliente, equipe)["buscas"]["djen"]["erro"] == "HTTP 503"
    assert len(_pendentes(cliente)["buscas"]) == 1


# --- O fim --------------------------------------------------------------------------------------


def test_termina_no_dia_combinado_e_volta_com_um_clique(cliente: Cliente) -> None:
    hoje = date.fromisoformat(vigias.hoje())
    ontem = (hoje - timedelta(days=1)).isoformat()
    assert _vigiar(cliente, ate=ontem).status_code == 422
    v = _vigiar(cliente, ate=hoje.isoformat()).json()
    assert v["estado"] == "ativa" and len(_pendentes(cliente)["buscas"]) == 1  # o dia conta
    aviso = _hoje(cliente, "vigias_terminando")
    assert aviso and aviso["total"] == 1
    _gravar(cliente, update(tabela).values(ate=ontem))
    assert _vigia(cliente, v["id"])["estado"] == "encerrada"
    assert _pendentes(cliente)["buscas"] == [] and not _hoje(cliente, "vigias_terminando")
    assert "TERMINOU" in _ferramenta(cliente, "ia", "vigiar")
    volta = _mudar(cliente, v["id"], pausar=False).json()
    assert volta["estado"] == "ativa" and volta["ate"] is None
    # Calar não muda a data; nulo tira; longe do fim, ninguém avisa.
    longe = (hoje + timedelta(days=60)).isoformat()
    assert _mudar(cliente, v["id"], ate=longe).json()["ate"] == longe
    assert _mudar(cliente, v["id"], dias=3).json()["ate"] == longe
    assert not _hoje(cliente, "vigias_terminando")
    assert _mudar(cliente, v["id"], ate=None).json()["ate"] is None


def test_pedir_de_novo_a_que_terminou_a_traz_de_volta(cliente: Cliente) -> None:
    a = _cliente(cliente, "silva")
    for acesso in (None, a):
        pedir = (lambda: _do(cliente, a)) if acesso else (lambda: _vigiar(cliente, EMPRESA).json())
        codigo = pedir()["id"]
        _gravar(cliente, update(tabela).where(tabela.c.id == codigo).values(ate="2026-01-01"))
        assert _vigia(cliente, codigo)["estado"] == "encerrada"
        v = pedir()
        assert v["id"] == codigo and v["estado"] == "ativa" and v["ate"] is None


def test_a_equipe_ve_o_que_parou_e_pode_manter(cliente: Cliente) -> None:
    a = _cliente(cliente, "silva")
    codigo = _do(cliente, a)["id"]
    _revogar(cliente, a)
    aviso = _hoje(cliente, "vigias_sem_acesso")
    assert aviso and aviso["aceitavel"] and aviso["exemplos"][0]["cliente"] == "silva"
    assert _hoje(cliente, "vigias_sem_acesso", "ia")["exemplos"] == []  # type: ignore[index]
    assert "sem acesso" in _ferramenta(cliente, "ia", "vigiar")
    _ferramenta(cliente, "ia", "vigiar", voltar=codigo)
    assert _vigia(cliente, codigo)["estado"] == "ativa"
    assert len(_pendentes(cliente)["buscas"]) == 1 and not _hoje(cliente, "vigias_sem_acesso")


def test_vigia_da_equipe_nao_depende_de_acesso(cliente: Cliente) -> None:
    assert _vigiar(cliente).json()["estado"] == "ativa"
    assert len(_pendentes(cliente)["buscas"]) == 1


# --- O CNPJ pelo nome ---------------------------------------------------------------------------


def test_cnpj_e_procurado_pela_razao_social(cliente: Cliente) -> None:
    v = _vigiar(cliente, CNPJ).json()
    assert "razão social" in v["aviso"] and _pendentes(cliente)["buscas"] == []
    v = _mudar(cliente, v["id"], empresa=EMPRESA).json()
    assert v["coletores"] == ["djen"] and v["empresa"] == EMPRESA
    [busca] = _pendentes(cliente)["buscas"]
    assert f'--parte "{EMPRESA}"' in busca["comando"] and busca["pelo_nome"] == EMPRESA
    _achar(cliente, v["id"], A, B)
    capa = {
        "formato": "padrao/1",
        "numero": A,
        "classe": "Execução Fiscal",
        # A filial tem outro CNPJ, com a mesma raiz: é a mesma empresa.
        "partes": [{"polo": "passivo", "nome": EMPRESA, "documento": "11222333000262"}],
    }
    cliente.enviar(f"parceiro:{A}:captura", capa)
    cliente.processar()
    chegou = {i["numero"]: i for i in _chegou(cliente)["itens"]}
    assert chegou[A]["procurado"] == f"CNPJ {CNPJ}" and chegou[A]["conferir"] == []
    assert "pode ser homônimo" in chegou[B]["conferir"][0]


def test_a_razao_social_sai_das_fichas(cliente: Cliente) -> None:
    partes = [{"polo": "ativo", "nome": EMPRESA, "documento": CNPJ}]
    capa = {"formato": "padrao/1", "numero": A, "classe": "Monitória", "partes": partes}
    cliente.enviar(f"parceiro:{A}:captura", capa)
    cliente.processar()
    v = _vigiar(cliente, CNPJ).json()
    assert v["empresa_sugerida"] == EMPRESA and EMPRESA in v["aviso"]
    # O nome na ficha é da base: o cliente só ouve que pode dizer o dele.
    dele = _do(cliente, _cliente(cliente, "silva"), CNPJ)
    assert "empresa_sugerida" not in dele and EMPRESA not in dele["aviso"]


def test_cnpj_e_nome_do_mesmo_alvo_usam_uma_busca(cliente: Cliente) -> None:
    pelo_nome = _vigiar(cliente, EMPRESA).json()["id"]
    pelo_cnpj = _vigiar(cliente, CNPJ, empresa=EMPRESA).json()["id"]
    assert len(_pendentes(cliente)["buscas"]) == 1
    assert _achar(cliente, pelo_nome, A)["tambem"] == [pelo_cnpj]
    # Trocar a razão social é outra busca, do começo; dizer a mesma não é.
    assert _vigia(cliente, pelo_cnpj)["buscas"]["djen"]["achados"] == 1
    assert _mudar(cliente, pelo_cnpj, empresa=EMPRESA).json()["buscas"]
    assert _mudar(cliente, pelo_cnpj, empresa="OUTRA EMPRESA SA").json()["buscas"] == {}


@pytest.mark.parametrize("alvo", ["RN1234", "529.982.247-25", "Fulano de Tal"])
def test_razao_social_so_com_cnpj(cliente: Cliente, alvo: str) -> None:
    r = _vigiar(cliente, alvo, empresa=EMPRESA)
    assert r.status_code == 422 and "CNPJ" in r.json()["detail"]
    assert (
        cliente.http.put(
            "/v1/vigias",
            headers=cabecalho("ia"),
            json={"alvo": CNPJ, "etiqueta": "cliente_x", "empresa": '"; rm -rf'},
        ).status_code
        == 422
    )
