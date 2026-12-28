"""O arquivo que não devia ter vindo: descartar, voltar atrás, tirar da ficha e retirar o processo
(D-275, D-276)."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from datalake import manutencao
from datalake.schema import auditoria, brutos, conteudos, eventos, grupos, retirados
from datalake.volta import PRAZO

from .conftest import Cliente, fixture_texto

N = "0801234-12.2024.8.20.0001"
OUTRO = "1000004-41.2025.8.19.0001"
PDPJ = fixture_texto("captura_jusbr_json/caso_pdpj.json")
ERRADO = "<html><body><h1>Lista de compras</h1><p>arroz, café</p></body></html>"


def _parado(cliente: Cliente, *numeros: str, texto: str = ERRADO) -> int:
    """Manda páginas que nenhum parser lê, uma por processo, e devolve o grupo."""
    for n in numeros:
        cliente.enviar(f"tjxx:{n}:capa", texto.replace("arroz", f"arroz de {n}"))
    cliente.processar()
    [g] = cliente.get("/v1/grupos").json()["grupos"]
    assert g["itens"] == len(numeros)
    return int(g["id"])


def _itens(cliente: Cliente, grupo: int, **p: Any) -> dict[str, Any]:
    r = cliente.get(f"/v1/grupos/{grupo}/itens", params=p)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _hoje(cliente: Cliente) -> dict[str, dict[str, Any]]:
    return {i["tipo"]: i for i in cliente.get("/v1/curadoria/hoje").json()["itens"]}


def _acao(cliente: Cliente, acao: str) -> dict[str, Any]:
    return dict(cliente.get(f"/v1/auditoria?acao={acao}").json()["itens"][0])


def _gravar(cliente: Cliente, comando: Any) -> None:
    async def ir() -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(comando)

    cliente.http.portal.call(ir)  # type: ignore[union-attr]


def _contar(cliente: Cliente, tabela: Any, *onde: Any) -> int:
    async def ir() -> int:
        async with cliente.servicos.db.leitura() as conn:
            return len((await conn.execute(select(tabela).where(*onde))).all())

    return int(cliente.http.portal.call(ir))  # type: ignore[union-attr]


# --- Descartar ----------------------------------------------------------------------------------


def test_so_o_errado_sai_do_grupo_e_volta_pela_auditoria(cliente: Cliente) -> None:
    grupo = _parado(cliente, N, OUTRO, "0000001-13.2024.8.20.0001")
    pagina = _itens(cliente, grupo, limite=2)
    assert [x["entidade"] for x in pagina["itens"]] == [N, OUTRO]
    assert not any(x["reservado"] for x in pagina["itens"])
    resto = _itens(cliente, grupo, limite=2, depois_de=pagina["proximo"])
    assert len(resto["itens"]) == 1 and resto["proximo"] is None

    alvo = pagina["itens"][1]["id"]
    motivo = {"motivo": "arquivo errado"}
    assert cliente.post(f"/v1/brutos/{alvo}/descartar", "ia", json=motivo).status_code == 403
    assert cliente.post(f"/v1/brutos/{alvo}/descartar", json=motivo).status_code == 200
    assert [x["entidade"] for x in _itens(cliente, grupo)["itens"]] != [N, OUTRO]
    assert cliente.get("/v1/grupos").json()["grupos"][0]["itens"] == 2

    # O mesmo arquivo de novo: não volta sozinho, e quem mandou fica sabendo por quê.
    r = cliente.enviar(f"tjxx:{OUTRO}:capa", ERRADO.replace("arroz", f"arroz de {OUTRO}"))
    assert r["status"] == "repetido" and "descartado: arquivo errado" in r["aviso"]
    assert "Auditoria" in r["aviso"]

    feita = _acao(cliente, "descartar")
    assert feita["tem_volta"]
    desfazer = f"/v1/auditoria/{feita['id']}/desfazer"
    assert cliente.post(desfazer).json()["devolvidas"] == 1
    cliente.processar()
    assert cliente.get("/v1/grupos").json()["grupos"][0]["itens"] == 3
    assert not _acao(cliente, "descartar")["tem_volta"]
    assert cliente.post(desfazer).status_code == 409


def test_grupo_inteiro_sai_e_volta_lido_por_parser_novo_ou_como_pendencia(cliente: Cliente) -> None:
    grupo = _parado(cliente, N, OUTRO)
    assert "formatos" in _hoje(cliente)
    r = cliente.post(f"/v1/grupos/{grupo}/descartar", json={"motivo": "não é processo"})
    assert r.json() == {"descartados": 2}
    assert cliente.get("/v1/grupos").json()["grupos"] == [] and "formatos" not in _hoje(cliente)
    cliente.post(f"/v1/auditoria/{_acao(cliente, 'descartar')['id']}/desfazer")
    cliente.processar()
    assert cliente.get("/v1/grupos").json()["grupos"][0]["itens"] == 2


def test_o_conteudo_do_descartado_espera_os_30_dias(cliente: Cliente) -> None:
    """Com a retenção mais curta que o prazo de voltar atrás, o descarte segura o conteúdo."""
    cliente.servicos.settings.retencao_bruto_seconds = 7 * 86_400
    grupo = _parado(cliente, N)
    cliente.post(f"/v1/grupos/{grupo}/descartar", json={"motivo": "arquivo errado"})

    def passar(dias: float) -> int:
        quando = time.time() + dias * 86_400
        db = cliente.servicos.db
        r = cliente.http.portal.call(manutencao.descartar_corpos, db, quando)  # type: ignore[union-attr]
        return int(r["corpos_apagados"])

    assert passar(10) == 0 and _contar(cliente, conteudos) == 1
    assert passar(31) == 1
    # Passou o prazo: não há o que desfazer, e o mesmo arquivo entra como novo.
    velho = time.time() - PRAZO - 60
    _gravar(cliente, update(auditoria).values(quando=velho))
    _gravar(cliente, update(brutos).values(processado_em=velho))
    acao = _acao(cliente, "descartar")
    assert not acao["tem_volta"]
    assert cliente.post(f"/v1/auditoria/{acao['id']}/desfazer").status_code == 409
    r = cliente.enviar(f"tjxx:{N}:capa", ERRADO.replace("arroz", f"arroz de {N}"))
    assert r["status"] == "nova_versao" and "aviso" not in r


def test_parada_ha_um_mes_pergunta_ao_curador(cliente: Cliente) -> None:
    grupo = _parado(cliente, N)
    assert _hoje(cliente)["formatos"]["para"] == "desenvolvimento"
    mes = time.time() - 31 * 86_400
    _gravar(cliente, update(grupos).values(primeiro_visto=mes))
    hoje = _hoje(cliente)
    assert "formatos" not in hoje and hoje["formatos_parados"]["para"] == "curador"
    assert hoje["formatos_parados"]["exemplos"][0]["id"] == grupo
    # "É para consertar": volta para a fila de quem programa e só pergunta de novo daqui a um mês.
    assert cliente.post(f"/v1/grupos/{grupo}/manter", "ia").status_code == 403
    assert cliente.post(f"/v1/grupos/{grupo}/manter").status_code == 200
    hoje = _hoje(cliente)
    assert "formatos" in hoje and "formatos_parados" not in hoje
    _gravar(cliente, update(auditoria).values(quando=mes))
    assert "formatos_parados" in _hoje(cliente)
    cliente.post(f"/v1/grupos/{grupo}/descartar", json={"motivo": "arquivo errado"})
    assert cliente.post(f"/v1/grupos/{grupo}/manter").status_code == 404


# --- Tirar da ficha -----------------------------------------------------------------------------


def _djen(numero: str) -> str:
    texto = "Intimação do BANCO ALFA para ciência da sentença."
    item = {"numero": numero, "data": "2025-11-10", "texto": texto}
    return json.dumps(item, ensure_ascii=False)


def _tirar(cliente: Cliente, bruto: int, aplicar: bool = False) -> dict[str, Any]:
    corpo = {"motivo": "arquivo errado", "aplicar": aplicar}
    r = cliente.post(f"/v1/brutos/{bruto}/tirar", json=corpo)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _capa(cliente: Cliente, fonte: str, **dados: Any) -> int:
    item = {"fonte": fonte, "entidade": N, "tipo": "capa", "dados": {"numero": N, **dados}}
    r = cliente.post("/v1/classificados:lote", "ia", json={"itens": [item], "origem": "teste"})
    assert r.status_code == 200, r.text
    return int(r.json()["itens"][0]["id"])


def test_tira_so_o_arquivo_errado_e_a_ficha_fica_com_o_resto(cliente: Cliente) -> None:
    _capa(cliente, "tjrn-pje", classe="Procedimento Comum", valor_causa=1000.0)
    errado = _capa(
        cliente,
        "jusbr",
        classe="Procedimento Comum",
        orgao_julgador="9ª Vara de Outro Lugar",
        partes=[{"nome": "FULANO ERRADO", "polo": "passivo"}],
    )
    antes = cliente.get(f"/v1/entidades/{N}").json()
    visto = _tirar(cliente, errado)
    assert not visto["aplicado"] and not visto["processo_some"]
    assert visto["sai"]["partes"] == 1 and visto["sai"]["campos"] == 1
    depois_de_ver = cliente.get(f"/v1/entidades/{N}").json()
    assert depois_de_ver["consolidado"] == antes["consolidado"]  # só olhou

    assert _tirar(cliente, errado, aplicar=True)["aplicado"]
    c = cliente.get(f"/v1/entidades/{N}").json()["consolidado"]
    assert "orgao_julgador" not in c["campos"] and c["campos"]["valor_causa"]["valor"] == 1000
    assert "FULANO ERRADO" not in json.dumps(c, ensure_ascii=False)
    feita = _acao(cliente, "tirar_arquivo")
    assert feita["detalhes"]["motivo"] == "arquivo errado" and not feita["tem_volta"]
    sem_volta = cliente.get("/v1/auditoria/resumo").json()["sem_volta"]
    assert "tirar_arquivo" in {x["acao"] for x in sem_volta}
    corpo = {"motivo": "arquivo errado"}
    assert cliente.post(f"/v1/brutos/{errado}/tirar", json=corpo).status_code == 404


def test_o_unico_arquivo_leva_o_processo_e_mandar_de_novo_traz(cliente: Cliente) -> None:
    cliente.enviar(f"jusbr:{OUTRO}:captura", PDPJ)
    cliente.processar()
    antes = cliente.get(f"/v1/entidades/{OUTRO}").json()
    bruto = antes["registros"][0]["bruto"]["id"]
    visto = _tirar(cliente, bruto)
    assert visto["processo_some"] and visto["sai"]["movimentos"] >= 1
    assert (
        cliente.post(f"/v1/brutos/{bruto}/tirar", "ia", json={"motivo": "abc"}).status_code == 403
    )
    _tirar(cliente, bruto, aplicar=True)
    assert cliente.get(f"/v1/entidades/{OUTRO}").status_code == 404
    assert _contar(cliente, conteudos) == 0
    assert cliente.enviar(f"jusbr:{OUTRO}:captura", PDPJ)["status"] == "novo"
    cliente.processar()
    depois = cliente.get(f"/v1/entidades/{OUTRO}").json()
    assert depois["consolidado"]["campos"] == antes["consolidado"]["campos"]


def test_pendencia_nao_se_tira_se_descarta(cliente: Cliente) -> None:
    grupo = _parado(cliente, N)
    [x] = _itens(cliente, grupo)["itens"]
    r = cliente.post(f"/v1/brutos/{x['id']}/tirar", json={"motivo": "arquivo errado"})
    assert r.status_code == 409 and "Pendências" in r.json()["detail"]


# --- Retirar a pedido ---------------------------------------------------------------------------


def _retirar(cliente: Cliente, numero: str, aplicar: bool = False) -> Any:
    corpo = {"motivo": "pedido do titular, protocolo 12", "aplicar": aplicar}
    return cliente.post(f"/v1/entidades/{numero}/retirar", json=corpo)


@pytest.fixture
def retirado(cliente: Cliente) -> str:
    cliente.enviar(f"jusbr:{OUTRO}:captura", PDPJ)
    cliente.enviar(f"tjxx:{OUTRO}:capa", ERRADO)
    cliente.processar()
    cliente.post("/v1/etiquetas", json={"entidades": [OUTRO], "etiquetas": ["projeto_x"]})
    pedido = {"itens": [{"entidade": OUTRO, "peca": "copia_integral"}]}
    cliente.post("/v1/pedidos:lote", "ia", json=pedido)
    solicitado = {"numero": OUTRO}
    assert cliente.post("/v1/solicitacoes", "leitor_a", json=solicitado).is_success
    ligar = {"itens": [{"numero": N, "ligado": OUTRO, "relacao": "apenso"}]}
    assert cliente.post("/v1/ligacoes", json=ligar).is_success
    visto = _retirar(cliente, OUTRO).json()
    assert visto["capturas"] == 2 and visto["etiquetas"] == ["projeto_x"] and visto["sai"]["partes"]
    assert cliente.get(f"/v1/entidades/{OUTRO}").status_code == 200
    assert _retirar(cliente, OUTRO, aplicar=True).status_code == 200
    return OUTRO


def test_processo_retirado_some_de_toda_parte(cliente: Cliente, retirado: str) -> None:
    assert cliente.get(f"/v1/entidades/{retirado}").status_code == 404
    assert cliente.get("/v1/entidades").json()["itens"] == []
    assert cliente.get("/v1/grupos").json()["grupos"] == []

    async def onde_ficou() -> dict[str, int]:
        saida = {}
        async with cliente.servicos.db.leitura() as conn:
            nomes = "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%'"
            for (tabela,) in (await conn.exec_driver_sql(nomes)).all():
                linhas = (await conn.exec_driver_sql(f"SELECT * FROM {tabela}")).all()
                if n := sum(retirado in repr(tuple(x)) for x in linhas):
                    saida[tabela] = n
        return saida

    ficou = cliente.http.portal.call(onde_ficou)  # type: ignore[union-attr]
    # Fica o número, para reconhecê-lo; o que as ações registraram; e a notícia de que saiu.
    assert ficou.pop("retirados") == 1 and ficou.pop("eventos") == 1
    assert set(ficou) == {"auditoria"}
    assert _contar(cliente, eventos, eventos.c.tipo == "processo_removido") == 1
    assert _contar(cliente, conteudos) == 0
    assert _retirar(cliente, retirado).status_code == 409


def test_processo_retirado_nao_volta_por_caminho_nenhum(cliente: Cliente, retirado: str) -> None:
    r = cliente.post(
        "/v1/brutos", "robo", json={"chave": f"jusbr:{retirado}:captura", "conteudo": PDPJ}
    )
    assert r.status_code == 422 and "retirado da base a pedido" in r.json()["detail"]
    itens = [
        {"chave": f"jusbr:{retirado}:captura", "conteudo": PDPJ},
        {"chave": f"tjxx:{N}:capa", "conteudo": ERRADO},
    ]
    r = cliente.post("/v1/brutos:lote", "robo", json={"itens": itens}).json()
    assert r["contagem"] == {"invalido": 1, "novo": 1}  # um não derruba o outro

    relacao = {"dados": [{"numero": retirado}, {"numero": N}], "fonte": "busca", "busca": "oab:RN1"}
    assert cliente.post(
        "/v1/relacoes", "ia", json={**relacao, "etiquetas": ["projeto_y"]}
    ).is_success
    cliente.post("/v1/etiquetas", json={"entidades": [retirado], "etiquetas": ["projeto_y"]})
    nota = {"entidade": retirado, "campo": "acordo", "valor": True, "fonte": "manual"}
    assert cliente.post("/v1/anotacoes:lote", "ia", json={"itens": [nota]}).status_code == 409
    item = {
        "fonte": "jusbr",
        "entidade": retirado,
        "tipo": "capa",
        "dados": {"numero": retirado, "classe": "X"},
    }
    r = cliente.post("/v1/classificados:lote", "ia", json={"itens": [item], "origem": "t"})
    assert "retirado da base a pedido" in r.text

    def pedir(*numeros: str) -> Any:
        itens = [{"entidade": n, "peca": "capa"} for n in numeros]
        return cliente.post("/v1/pedidos:lote", "ia", json={"itens": itens})

    assert pedir(retirado).status_code == 409
    misto = pedir(retirado, N).json()
    assert misto["criados"] == 1 and misto["retirados"] == [retirado]
    cliente.processar()
    achados = [i["entidade"] for i in cliente.get("/v1/entidades").json()["itens"]]
    assert achados == [N] and cliente.get(f"/v1/entidades/{retirado}").status_code == 404


def test_liberar_o_numero_deixa_entrar_de_novo(cliente: Cliente, retirado: str) -> None:
    acao = _acao(cliente, "retirar_processo")
    _gravar(cliente, update(auditoria).values(quando=time.time() - 2 * PRAZO))  # sem prazo
    assert _acao(cliente, "retirar_processo")["tem_volta"]
    r = cliente.post(f"/v1/auditoria/{acao['id']}/desfazer")
    assert r.status_code == 200 and r.json()["liberado"] == 1
    assert cliente.get(f"/v1/entidades/{retirado}").status_code == 404  # o que saiu não volta
    assert cliente.enviar(f"jusbr:{retirado}:captura", PDPJ)["status"] == "novo"
    cliente.processar()
    assert cliente.get(f"/v1/entidades/{retirado}").status_code == 200


def test_numero_que_nunca_entrou_tambem_se_bloqueia(cliente: Cliente) -> None:
    visto = _retirar(cliente, N, aplicar=True).json()
    assert visto["capturas"] == 0 and visto["sai"] == {}
    assert _contar(cliente, retirados) == 1
    _gravar(cliente, insert(retirados).values(entidade=OUTRO, motivo="x", quem="t", quando=1.0))
    assert _retirar(cliente, OUTRO).status_code == 409
