import json

from sqlalchemy import insert

from datalake.db import make_sync_engine, migrate
from datalake.schema import sinais

from .conftest import Cliente, Settings
from .test_mcp import _ferramenta


def test_acompanhamento(cliente: Cliente) -> None:
    r = cliente.post(
        "/v1/sinais", "leitor_a", json={"categoria": "erro", "texto": "valor incorreto"}
    )
    assert r.status_code == 201
    protocolo = r.json()["id"]
    url = f"/v1/sinais/{protocolo}"
    dados = {"sinal_id": protocolo, "nota": "evidência interna"}
    assert "Sem permissão" in _ferramenta(cliente, "supervisor", "registrar_diagnostico", **dados)
    assert (
        cliente.post(
            url + "/andamentos", "ia", json={"fase": "validacao", "nota": "antes"}
        ).status_code
        == 409
    )
    assert "diagnosticado" in _ferramenta(cliente, "ia", "registrar_diagnostico", **dados)
    assert (
        cliente.post(
            url + "/andamentos", "ia", json={"fase": "validacao", "nota": "conferido"}
        ).status_code
        == 200
    )
    assert (
        cliente.post(
            url + "/resolver",
            json={"resolucao": "nota privada", "resposta_cliente": "Valor corrigido"},
        ).status_code
        == 200
    )
    interno = cliente.get(url, "supervisor").text
    assert "nota privada" in interno and "evidência interna" in interno
    for papel in ("leitor_b", "robo"):
        assert cliente.get(url, papel).status_code == 404
        assert "Não encontrado" in _ferramenta(
            cliente, papel, "acompanhar_sinal", sinal_id=protocolo
        )
    publico = json.loads(_ferramenta(cliente, "leitor_a", "acompanhar_sinal", sinal_id=protocolo))
    assert publico["estado"] == "resolvido"
    assert publico["historico"][0]["resposta"] == "Valor corrigido"
    assert all(set(e) == {"fase", "quando", "resposta"} for e in publico["historico"])
    reabrir = {"fase": "reaberto", "nota": "novo erro"}
    assert cliente.post(url + "/andamentos", "leitor_a", json=reabrir).status_code == 403
    assert cliente.post(url + "/andamentos", json={**reabrir, "grupo_id": 9999}).status_code == 404
    assert cliente.get(url).json()["estado"] == "resolvido"
    assert cliente.post(url + "/andamentos", json=reabrir).status_code == 200
    assert cliente.post(url + "/andamentos", json=reabrir).status_code == 409
    assert cliente.get(url).json()["estado"] == "aberto"
    assert "nota privada" in cliente.get(url).text


def test_upgrade_com_sinal_existente(settings: Settings) -> None:
    migrate(settings, "0002")
    engine = make_sync_engine(settings)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(sinais).values(
                    categoria="erro",
                    texto="original",
                    autor="token:123",
                    papel="leitor",
                    estado="aberto",
                    criado_em=1,
                )
            )
        migrate(settings)
        with engine.connect() as conn:
            assert conn.execute(sinais.select()).one().texto == "original"
    finally:
        engine.dispose()


def test_reabrir_legado_preserva_nota_sem_dar_acesso_por_impressao(cliente: Cliente) -> None:
    from datalake.api.auth import impressao

    from .conftest import TOKENS

    async def legado() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(
                insert(sinais).values(
                    categoria="erro",
                    texto="antigo",
                    autor=impressao(TOKENS["leitor_a"]),
                    papel="leitor",
                    estado="resolvido",
                    criado_em=1,
                    resolvido_em=2,
                    resolucao="resolução interna anterior",
                )
            )

    cliente.http.portal.call(legado)
    url = "/v1/sinais/1"
    assert cliente.get(url, "leitor_a").status_code == 404
    r = cliente.post(
        url + "/andamentos",
        json={"fase": "reaberto", "nota": "reincidência", "responsavel": "plantao"},
    )
    assert r.status_code == 200
    atual, anterior = cliente.get(url).json()["historico"]
    assert atual["responsavel"] == "plantao"
    assert anterior["nota"] == "resolução interna anterior"
    assert anterior["quando"] == 2
    assert cliente.get(url, "leitor_a").status_code == 404
