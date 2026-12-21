import time
from pathlib import Path

import pytest

from datalake.api.auth import Autenticador
from datalake.config import Settings, validar_tokens

from .conftest import Cliente
from .test_qualidade import CHAVE, CNJ, _captura, _script


def test_expira(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "temporario-de-teste-0123456789"
    settings.tokens = [f"amostras@2000000000:{token}"]
    auth = Autenticador(settings)
    monkeypatch.setattr(time, "time", lambda: 1999999999)
    assert auth.identificar(token)
    monkeypatch.setattr(time, "time", lambda: 2000000000)
    assert not auth.identificar(token)
    with pytest.raises(ValueError):
        validar_tokens(["amostras@abc:" + token])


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
