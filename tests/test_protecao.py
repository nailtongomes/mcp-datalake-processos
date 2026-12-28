import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from datalake.api.app import create_app
from datalake.config import Settings, validar_tokens

from .conftest import Cliente
from .test_mcp import _ferramenta
from .test_qualidade import CHAVE, CNJ, _captura, _script


def test_papel_aposentado_nao_impede_a_subida_nem_abre_nada(settings: Settings) -> None:
    token = "temporario-de-teste-0123456789"
    settings.tokens = [f"amostras@2000000000:{token}"]
    validar_tokens(settings.tokens)
    with TestClient(create_app(settings, tarefas=False)) as http:
        for rota in ("/v1/entidades", "/v1/grupos", "/v1/capacidades"):
            r = http.get(rota, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code in (401, 403), rota


def test_regressao(cliente: Cliente, pacote: Path, tmp_path: Path) -> None:
    _script(pacote, 1, True)
    cliente.post("/v1/biblioteca/recarregar")
    bid = cliente.enviar(CHAVE, _captura(), motor="robo-teste")["id"]
    cliente.processar()
    rid = cliente.post(f"/v1/referencias/{bid}").json()["id"]
    for ok in (True, False):
        codigo = _script(pacote, 2, ok, tmp_path / "candidato.py").read_text()
        r = cliente.post(
            "/v1/propostas", "ia", json=dict(nome="robo_teste_json", codigo=codigo)
        ).json()
        assert r["referencias"]["total"] == 1 and bool(r["referencias"]["falhas"]) != ok, r
        if not ok:
            assert not r["aprovavel"]
    url = f"/v1/referencias/{rid}/arquivar"
    assert cliente.post(url, "ia", json={"motivo": "teste"}).status_code == 403
    assert cliente.post(url, json={"motivo": "substituída"}).status_code == 200
    assert (
        cliente.post(
            "/v1/propostas", "ia", json=dict(nome="robo_teste_json", codigo=codigo)
        ).json()["referencias"]["total"]
        == 0
    )


def test_andamento_novo_nao_vence_a_referencia(
    cliente: Cliente, pacote: Path, tmp_path: Path
) -> None:
    """A ficha andou; o parser continua lendo igual a captura da referência (D-284)."""
    _script(pacote, 1, True)
    cliente.post("/v1/biblioteca/recarregar")
    bid = cliente.enviar(CHAVE, _captura(), motor="robo-teste")["id"]
    cliente.processar()
    rid = cliente.post(f"/v1/referencias/{bid}").json()["id"]
    cliente.enviar(CHAVE, _captura(classe="EXECUÇÃO"), motor="robo-teste")
    cliente.processar()
    assert cliente.get("/v1/referencias?ficha_alterada=true").json()["itens"][0]["id"] == rid
    for ok in (True, False):
        codigo = _script(pacote, 2, ok, tmp_path / "candidato.py").read_text()
        corpo = {"nome": "robo_teste_json", "codigo": codigo}
        r = cliente.post("/v1/propostas", "ia", json=corpo).json()
        ditos = [b for b in r["bloqueios"] if "referência" in b]
        assert bool(ditos) != ok, r
        assert ok or ("lê diferente" in ditos[0] and "classe" in ditos[0]), ditos


def test_sem_o_original_a_referencia_so_avisa(
    cliente: Cliente, pacote: Path, tmp_path: Path
) -> None:
    cliente.servicos.settings.retencao_bruto_seconds = 0
    _script(pacote, 1, True)
    cliente.post("/v1/biblioteca/recarregar")
    bid = cliente.enviar(CHAVE, _captura(), motor="robo-teste")["id"]
    cliente.processar()
    rid = cliente.post(f"/v1/referencias/{bid}").json()["id"]
    assert cliente.post("/v1/manutencao").json()["corpos_apagados"] == 1
    codigo = _script(pacote, 2, True, tmp_path / "candidato.py").read_text()
    corpo = {"nome": "robo_teste_json", "codigo": codigo}
    refs = cliente.post("/v1/propostas", "ia", json=corpo).json()["referencias"]
    assert refs["falhas"] == [] and [v["id"] for v in refs["vencidas"]] == [rid]


def test_impacto_saude(cliente: Cliente, pacote: Path) -> None:
    _script(pacote, 1, False)
    cliente.post("/v1/biblioteca/recarregar")
    cliente.enviar(CHAVE, _captura(), motor="robo-teste")
    cliente.processar()
    _script(pacote, 2, True)
    cliente.post("/v1/biblioteca/recarregar")
    r = cliente.post(f"/v1/entidades/{CNJ}/reanalisar", "ia").json()
    classe = r["alteracoes"]["campos.classe"]
    assert classe["antes"]["valor"] != classe["depois"]["valor"] and not r["aplicado"]
    url = "/v1/operacao/saude-parsers"
    assert cliente.get(url, "leitor_a").status_code == 403
    assert cliente.get(url, "ia").json()["itens"][0]["sucesso_pct"] == 100


@pytest.mark.parametrize("arquivar", [True, False])
def test_triagem_referencias(cliente: Cliente, pacote: Path, arquivar: bool) -> None:
    _script(pacote, 1, True)
    cliente.post("/v1/biblioteca/recarregar")
    bid = cliente.enviar(CHAVE, _captura(), motor="robo-teste")["id"]
    cliente.processar()
    url = "/v1/referencias"
    rid = cliente.post(f"{url}/{bid}").json()["id"]
    assert cliente.get(url, "leitor_a").status_code == 403
    item = cliente.get(url, "supervisor").json()["itens"][0]
    assert item["arquivada"] is False and item["ficha_alterada"] is False
    assert "amostra" not in item and CNJ not in str(item)
    assert not cliente.get(url + "?script=outro").json()["itens"]
    if arquivar:
        cliente.post(f"{url}/{rid}/arquivar", json={"motivo": "substituída"})
    cliente.enviar(CHAVE, _captura(classe="EXECUÇÃO"), motor="robo-teste")
    cliente.processar()
    for estado in (True, False):
        lista = json.loads(
            _ferramenta(
                cliente,
                "ia",
                "listar_referencias",
                script=item["script"],
                arquivada=estado,
                ficha_alterada=True,
            )
        )
        assert [i["id"] for i in lista["itens"]] == ([rid] if estado == arquivar else [])
    assert not cliente.get(url + "?ficha_alterada=false").json()["itens"]
    assert not cliente.get(f"{url}?depois_de={rid}").json()["itens"]
    assert cliente.get(url).json()["itens"] == [dict(item, arquivada=arquivar, ficha_alterada=True)]


@pytest.mark.parametrize("frio", [False, True])
def test_retencao_referencias(cliente: Cliente, pacote: Path, tmp_path: Path, frio: bool) -> None:
    settings = cliente.servicos.settings
    settings.retencao_bruto_seconds = 0
    settings.arquivo_frio = tmp_path / "frio" if frio else None
    _script(pacote, 1, True)
    cliente.post("/v1/biblioteca/recarregar")
    bid = cliente.enviar(CHAVE, _captura(), motor="robo-teste")["id"]
    cliente.processar()
    rid = cliente.post(f"/v1/referencias/{bid}").json()["id"]
    item = cliente.get("/v1/referencias", "supervisor").json()["itens"][0]
    assert item["origem_corpo"] == "banco"
    assert not {"hash_bruto", "no_banco", "amostra"} & item.keys()
    assert cliente.post("/v1/manutencao").json()["corpos_apagados"] == 1
    itens = json.loads(_ferramenta(cliente, "ia", "listar_referencias"))["itens"]
    assert itens == [dict(item, origem_corpo="arquivo_frio" if frio else "ausente")]
    assert cliente.get(f"/v1/referencias/{rid}", "ia").json()["amostra"]["sanitizado"]


def test_arquivo_indisponivel_e_temporario(tmp_path: Path) -> None:
    from datalake import arquivo_frio

    h = "a" * 64
    base = tmp_path / "frio"
    assert arquivo_frio.origens(base, {h}) == {h: "indeterminado"}
    pasta = base / h[:2]
    pasta.mkdir(parents=True)
    (pasta / f"{h}.zlib.tmp").touch()
    assert arquivo_frio.origens(base, {h}) == {h: "ausente"}
    assert arquivo_frio.ler(base, h) is None
