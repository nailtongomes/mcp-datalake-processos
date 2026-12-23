import json

from datalake import estados, plantao

from .conftest import Cliente
from .test_conhecimento import CNJ_SOLTO, CONSOLIDADO
from .test_esteira import CAPA, CNJ, HTML_NOVO
from .test_mcp import _ferramenta

URL = "/v1/operacao/diagnostico"


def test_acesso_e_limites(cliente: Cliente) -> None:
    for papel in ("robo", "leitor_a"):
        assert cliente.get(URL, papel).status_code == 403
    for n in (0, 51):
        assert cliente.get(f"{URL}?limite={n}", "ia").status_code == 422
    dados = cliente.get(URL, "curador").json()
    assert dados["total_grupos"] == dados["retidos"] == dados["plantao"]["abertos"] == 0
    assert dados["grupos"] == []
    assert set(estados.MOTIVOS) <= set(plantao._ORIENTACOES)


def test_diagnostico_prioriza_identidade(cliente: Cliente) -> None:
    cliente.enviar(CAPA, HTML_NOVO)
    cliente.enviar(CAPA, HTML_NOVO + " ")
    bid = cliente.enviar(f"n8n:{CNJ_SOLTO}:captura", CONSOLIDADO)["id"]
    cliente.processar()
    cliente.post("/v1/sinais", "leitor_a", json={"categoria": "erro", "texto": "texto privado"})
    texto = _ferramenta(cliente, "supervisor", "ver_operacao", visao="diagnostico", limite=1)
    assert all(x not in texto for x in (CNJ, CNJ_SOLTO, "texto privado", "MARIA"))
    d = json.loads(texto)
    assert d["plantao"]["abertos"] == 1
    assert d["total_grupos"] == 2 and d["retidos"] == 3
    [g] = d["grupos"]
    assert g["prioridade"] == "alta" and g["ultimo_motivo"] == "entidade_divergente"
    assert g["causa_provavel"] and g["acao"]
    chamada = g["proxima_chamada"]
    assert chamada["argumentos"] == dict(grupo_id=g["grupo_id"], n=2, sanitizar=True)
    assert chamada["ferramenta"] == "amostra_pendencia"
    assert d == cliente.get(URL + "?limite=1", "ia").json()
    cliente.post(f"/v1/brutos/{bid}/descartar", json={"motivo": "chave incorreta"})
    atual = json.loads(_ferramenta(cliente, "ia", "ver_operacao", visao="diagnostico"))
    [restante] = atual["grupos"]
    assert restante["ultimo_motivo"] == "sem_script" and restante["itens"] == 2
