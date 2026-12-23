import asyncio
import json
import time

from datalake import plantao, radar

from .conftest import Cliente
from .test_esteira import HTML_NOVO, SCRIPT_NOVO
from .test_mcp import _ferramenta, _rpc


def boletim(fim):
    alerta = {
        "fonte": "pje",
        "tipo": "capa",
        "script": "novo",
        "motivo": "pendencias",
        "anterior": {"total": 100, "falhas": 0, "percentual": 0},
        "atual": {"total": 100, "falhas": 55, "percentual": 55},
    }
    return {
        "fim": fim,
        "falhas_recentes": [{"id": 7, "fonte": "pje", "tipo": "capa", "script": "novo"}],
        "alertas": [dict(alerta, script=None), alerta],
    }


def test_plantao_mcp(cliente: Cliente, monkeypatch) -> None:
    fim = int(time.time()) // 86400 * 86400

    async def diario(db, agora):
        return boletim(fim)

    monkeypatch.setattr(radar, "diario", diario)
    assert "Sem permissão" in _ferramenta(cliente, "supervisor", "abrir_plantao")
    for papel in ["robo", "leitor_a"]:
        assert cliente.get("/v1/operacao/plantao", papel).status_code == 403
    cliente.post("/v1/sinais", "leitor_a", json={"categoria": "sugestao", "texto": "texto privado"})
    assert json.loads(_ferramenta(cliente, "ia", "abrir_plantao"))["criados"] == 1
    assert json.loads(_ferramenta(cliente, "ia", "abrir_plantao"))["repetido"]

    def resumo():
        texto = _ferramenta(cliente, "supervisor", "ver_operacao", visao="plantao")
        assert "texto privado" not in texto and HTML_NOVO not in texto
        return json.loads(texto)

    r = resumo()
    assert r["alta"] == 1 and r["abertos"] == 2
    caso = r["fila"][0]
    assert caso["acao"] == "preparar_reparo" and caso["radar"]["impacto"] == 55
    assert caso["radar"]["indicios"][1]["ids"] == [7]
    sid = caso["sinal_id"]
    _ferramenta(cliente, "ia", "registrar_diagnostico", sinal_id=sid, nota="layout mudou")
    fim += 86400
    assert json.loads(_ferramenta(cliente, "ia", "abrir_plantao"))["atualizados"] == 1
    assert resumo()["fila"][0]["fase"] == "diagnosticado"
    p = _ferramenta(
        cliente,
        "ia",
        "propor_script",
        nome="novo",
        codigo=SCRIPT_NOVO,
        exemplos=[{"entrada": HTML_NOVO}],
        sinal_id=sid,
    )
    assert "APROVÁVEL" in p, p
    r = resumo()
    pid = r["fila"][0]["proposta_id"]
    assert r["decisoes"]["parsers"] == {"total": 1, "ids": [pid]}
    assert r["fila"][0]["acao"] == "revisao_curador"
    detalhe = json.loads(_ferramenta(cliente, "supervisor", "propostas_de_script", proposta_id=pid))
    assert (
        detalhe["avaliacao"]["isolamento"] == "seccomp-v1"
        and "_entradas" not in detalhe["avaliacao"]
    )
    assert cliente.post(f"/v1/propostas/{pid}/aprovar", "ia").status_code == 403
    assert cliente.post(f"/v1/propostas/{pid}/aprovar").status_code == 200
    assert resumo()["fila"][0]["acao"] == "validar_correcao"
    assert resumo()["decisoes"]["parsers"]["total"] == 0
    assert cliente.get(f"/v1/sinais/{sid}", "leitor_a").status_code == 404
    prompt = _rpc(cliente, "ia", "prompts/get", {"name": "plantao_operacional"}).json()
    assert "sinal_id" in prompt["result"]["messages"][0]["content"]["text"]


def test_concorrencia_e_vinculo_atomico(cliente: Cliente) -> None:
    async def executar():
        return await asyncio.gather(
            *(plantao.executar(cliente.servicos.db, boletim(86400), "ia") for _ in range(2))
        )

    assert sum(r["criados"] for r in cliente.http.portal.call(executar)) == 1
    p = {
        "nome": "novo",
        "codigo": SCRIPT_NOVO,
        "exemplos": [{"entrada": HTML_NOVO}],
        "sinal_id": 9999,
    }
    assert cliente.post("/v1/propostas", "ia", json=p).status_code == 404
    assert not cliente.get("/v1/propostas").json()["propostas"]


def test_agendamento_e_reinicio(cliente: Cliente, monkeypatch) -> None:
    db = cliente.servicos.db

    async def rodada():
        parar = asyncio.Event()

        async def diario(db, agora):
            parar.set()
            return boletim(86400)

        monkeypatch.setattr(radar, "diario", diario)
        await radar.agendar(db, parar)

    resumo = "/v1/operacao/plantao"
    cliente.http.portal.call(rodada)
    assert cliente.get(resumo).json()["abertos"] == 0
    monkeypatch.setattr(db.settings, "plantao_diario", True)
    cliente.http.portal.call(rodada)
    sid = cliente.get(resumo).json()["fila"][0]["sinal_id"]
    assert (
        cliente.post(f"/v1/sinais/{sid}/resolver", json={"resolucao": "validado"}).status_code
        == 200
    )
    cliente.http.portal.call(rodada)
    assert cliente.get(resumo).json()["abertos"] == 0
