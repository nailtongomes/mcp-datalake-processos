"""O assento de fiscal (D-324), o caderno (D-325), a esteira (D-326) e o que ele rende (D-327)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from datalake import esteira, fiscal, regras
from datalake.schema import conferencias, lacunas
from datalake.schema import entidades as fichas

from .conftest import Cliente, cabecalho
from .test_agentes_ia import URL, agente, chamada, devolver, executar, hoje, proxima
from .test_autonomia import _cnj, chamar, citadas, ferramentas, rpc
from .test_compartilhamentos import headers
from .test_esteira import CNJ, HTML
from .test_regras import CONCERTO, RAIZ, REGRA, _desfecho, _novas, _publicar
from .test_trocas import (
    ARMADILHA,
    CAMPO,
    MELHOR,
    NOME,
    capturar,
    codigo,
    valor,
    versao,
    vigiar,
)

TRES_DIAS = esteira.PRAZO + 60


def _fiscal(c: Cliente, nome: str = "fiscal", **extra: Any) -> dict[str, Any]:
    return agente(c, nome, "fiscalizar", **extra)


def pegar(c: Cliente, a: dict[str, Any], **corpo: Any) -> dict[str, Any]:
    r = proxima(c, a, tipo="fiscal", **corpo)
    dados: dict[str, Any] = r.get("dados", r)
    return dados


def andar(c: Cliente, depois: float = TRES_DIAS) -> dict[str, Any] | None:
    """Uma volta da esteira, como se já fosse ``depois``."""

    async def rodar() -> dict[str, Any] | None:
        contexto = c.http.app.state.contexto  # type: ignore[attr-defined]
        return await esteira.andar(
            c.servicos, contexto.aprovar_segura, contexto.trava_publicacao, time.time() + depois
        )

    feito: dict[str, Any] | None = c.http.portal.call(rodar)  # type: ignore[union-attr]
    return feito


def quadro(c: Cliente) -> dict[str, Any]:
    dados: dict[str, Any] = c.get(URL).json()["esteira"]
    return dados


def chave_da_esteira(c: Cliente, ligada: bool) -> dict[str, Any]:
    r = c.http.put("/v1/esteira", headers=cabecalho("curador"), json={"ligada": ligada})
    assert r.status_code == 200, r.text
    dados: dict[str, Any] = r.json()
    return dados


def propor(c: Cliente, a: dict[str, Any], troca: str = MELHOR, n: int = 2) -> dict[str, Any]:
    r = chamada(c, a, "/v1/propostas", nome=NOME, codigo=codigo(c, troca, n))
    assert r.status_code == 201, r.text
    dados: dict[str, Any] = r.json()
    return dados


def propor_regra(c: Cliente, a: dict[str, Any], *extra: dict[str, Any]) -> dict[str, Any]:
    corpo = {**_novas(c, *extra), "motivo": "o TJRN escreve concerto"}
    r = chamada(c, a, f"{RAIZ}/desfecho", **corpo)
    assert r.status_code == 201, r.text
    dados: dict[str, Any] = r.json()
    return dados


# --- O assento --------------------------------------------------------------------------------


def test_o_assento_tem_so_as_ferramentas_dele(cliente: Cliente) -> None:
    a = _fiscal(cliente)
    nomes = ferramentas(cliente, a["token"])
    assert len(nomes) <= 25
    assert {"inspecionar_captura", "propor_script", "propor_regra_de_indicador"} <= nomes
    assert {"reportar_problema", "listar_sinais"} <= nomes
    assert not nomes & {"ingerir_bruto", "decidir_versao", "compartilhar", "etiquetar_processos"}
    guia = json.loads(chamar(cliente, a, "minhas_capacidades"))
    assert guia["permissoes"] == ["fiscalizar"]
    from datalake.api import instrucoes

    assert citadas(instrucoes.guia(agente=["fiscalizar"])) <= nomes


def test_compara_a_ficha_com_o_original_e_encerra(cliente: Cliente) -> None:
    (numero,) = capturar(cliente, 1)
    a = _fiscal(cliente)
    r = proxima(cliente, a, tipo="fiscal")
    t = r["tarefa"]
    assert t["tipo"] == "fiscal" and t["chave"].endswith(numero) and "caderno" in str(r)
    d = pegar(cliente, a)  # pedir de novo não gasta outro: é a mesma, ainda na mão
    texto = json.dumps(d, ensure_ascii=False)
    assert numero in texto and "Valor da Ação" in texto and f"{NOME}@1" in texto
    assert "<td" not in texto  # vai o texto da página, e não as marcas
    fim = devolver(cliente, a, chave=t["chave"], resultado="defeito", motivo="não leu o valor")
    assert fim.status_code == 200 and fim.json()["faltam_hoje"] == 9
    assert executar(cliente, conferencias.select())[0][1:6] == (
        "agente:fiscal",
        numero,
        t["chave"].split(":")[1],
        "defeito",
        "não leu o valor",
    )
    # O mesmo processo só volta em três meses, para ninguém.
    assert proxima(cliente, a, tipo="fiscal")["tarefa"] is None
    executar(cliente, conferencias.update().values(quando=time.time() - 91 * 86_400))
    assert proxima(cliente, a, tipo="fiscal")["tarefa"]["chave"].endswith(numero)


def test_a_meta_do_dia_e_a_parte(cliente: Cliente) -> None:
    capturar(cliente, 5)
    a = _fiscal(cliente, por_dia=2)
    for falta in (1, 0):
        chave = proxima(cliente, a, tipo="fiscal")["tarefa"]["chave"]
        r = devolver(cliente, a, chave=chave, resultado="certo", motivo="tudo confere")
        assert r.json()["faltam_hoje"] == falta
    r = proxima(cliente, a, tipo="fiscal")
    assert r["tarefa"] is None and "meta de hoje" in r["aviso"]
    # Conferir não gasta o que ele tem para corrigir, e o contrário também não.
    assert propor(cliente, a)["estado"] == "avaliada"


def test_quem_nao_e_fiscal_so_recebe_se_pedir(cliente: Cliente) -> None:
    capturar(cliente, 1)
    r = cliente.post("/v1/tarefas:proxima", "ia", json={})
    assert r.json()["tarefa"] is None  # a fila da equipe continua tendo fim
    assert cliente.post("/v1/tarefas:proxima", "ia", json={"tipo": "fiscal"}).json()["tarefa"]
    a = agente(cliente, "le", "ler")
    r = chamada(cliente, a, "/v1/tarefas:proxima", tipo="fiscal")
    assert r.status_code == 403
    r = devolver(cliente, a, caderno="meu")
    assert r.status_code == 403 and "fiscal" in r.json()["detail"]


def test_dois_fiscais_nao_pegam_o_mesmo(cliente: Cliente) -> None:
    capturar(cliente, 2)
    a, b = _fiscal(cliente, "um"), _fiscal(cliente, "dois")
    da, db = (proxima(cliente, x, tipo="fiscal")["tarefa"]["chave"] for x in (a, b))
    assert da.split(":")[2] != db.split(":")[2]
    r = devolver(cliente, b, chave=da, resultado="certo", motivo="confere")
    assert r.status_code == 409


@pytest.mark.parametrize(
    "corpo",
    [
        {"chave": "fonte:pje", "resultado": "certo"},
        {"ids": [1], "resultado": "defeito"},
        {"resultado": "certo"},
        {},
    ],
)
def test_encerrar_errado_diz_como(cliente: Cliente, corpo: dict[str, Any]) -> None:
    assert devolver(cliente, _fiscal(cliente), **corpo).status_code == 422


def test_sorteado_conflito_e_falta_se_revezam(cliente: Cliente) -> None:
    numeros = capturar(cliente, 6)
    executar(cliente, fichas.update().where(fichas.c.entidade == numeros[0]).values(conflitos=1))
    executar(cliente, lacunas.delete())
    executar(cliente, lacunas.insert().values(entidade=numeros[1], codigo="valor_causa"))

    async def escolher(vez: int) -> Any:
        async with cliente.servicos.db.leitura() as conn:
            return await fiscal.escolher(conn, vez, lambda *_: True, set())

    def na_vez(vez: int) -> Any:
        return cliente.http.portal.call(escolher, vez)  # type: ignore[union-attr]

    assert na_vez(0)[0] == "sorteado"
    assert na_vez(1) == ("conflito", numeros[0])
    assert na_vez(2) == ("falta", numeros[1])
    executar(cliente, lacunas.delete())
    assert na_vez(2)[0] == "sorteado"  # acabou um critério: vale o seguinte


def test_respeita_as_fontes_do_assento(cliente: Cliente) -> None:
    capturar(cliente, 2)
    assert (
        proxima(cliente, _fiscal(cliente, "sp", fontes=["tjsp-*"]), tipo="fiscal")["tarefa"] is None
    )
    assert proxima(cliente, _fiscal(cliente, "rn", fontes=["tjrn-*"]), tipo="fiscal")["tarefa"]


def test_tudo_cabe_numa_resposta() -> None:
    texto = 'despacho "de mero" expediente\n' * 5_000
    ficha = {"numero": CNJ, "andamentos": [{"data": "2026-01-01", "texto": "x" * 3_000}] * 200}
    capturas = [{"leu": [ficha], "original": t} for t in (texto, "curto", texto)]
    r = fiscal.caber(ficha, capturas)
    assert len(json.dumps(r, ensure_ascii=False)) <= 28_000
    assert r["capturas"][1]["original"] == "curto" and "cortado" not in r["capturas"][1]
    assert min(len(r["capturas"][i]["original"]) for i in (0, 2)) > 2_000
    assert "de 150000 caracteres" in r["capturas"][0]["cortado"]
    assert fiscal.enxugar({"a": [1, 2, 3], "b": None}, 2, 10) == {"a": [1, 2, "… mais 1"]}


def test_retirar_o_processo_leva_a_conferencia(cliente: Cliente) -> None:
    (numero,) = capturar(cliente, 1)
    a = _fiscal(cliente)
    chave = proxima(cliente, a, tipo="fiscal")["tarefa"]["chave"]
    devolver(cliente, a, chave=chave, resultado="certo", motivo="nome da parte confere")
    r = cliente.post(
        f"/v1/entidades/{numero}/retirar",
        json={"aplicar": True, "motivo": "pedido do titular"},
    )
    assert r.status_code == 200, r.text
    assert executar(cliente, conferencias.select()) == []


# --- O caderno --------------------------------------------------------------------------------


def test_o_caderno_e_do_assento_e_tem_volta(cliente: Cliente) -> None:
    capturar(cliente, 1)
    a = _fiscal(cliente)
    r = devolver(cliente, a, caderno="olhei o valor da causa; está certo")
    assert r.json()["caderno"] == "guardado"
    assert "olhei o valor" in json.dumps(proxima(cliente, a, tipo="fiscal"), ensure_ascii=False)
    caminho = f"{URL}/{a['id']}/caderno"
    assert cliente.http.get(caminho, headers=headers(a)).status_code == 403
    r = cliente.http.put(caminho, headers=cabecalho("curador"), json={"texto": "olhe a citação"})
    v = r.json()["versoes"]
    assert [x["texto"] for x in v] == ["olhe a citação", "olhei o valor da causa; está certo"]
    assert v[1]["quem"] == "agente:fiscal" and v[0]["quem"] != "agente:fiscal"
    # Outra IA no mesmo assento começa do mesmo caderno.
    cliente.post(f"{URL}/{a['id']}/revogar")
    executar_tarefas_livres(cliente)
    b = _fiscal(cliente)
    assert "olhe a citação" in json.dumps(proxima(cliente, b, tipo="fiscal"), ensure_ascii=False)
    # Guarda dez versões, e a mesma duas vezes conta uma.
    for n in (*range(12), 11):
        devolver(cliente, b, caderno=f"dia {n}")
    v = cliente.get(f"{URL}/{b['id']}/caderno").json()["versoes"]
    assert [x["texto"] for x in v] == [f"dia {n}" for n in range(11, 1, -1)]
    assert devolver(cliente, b, caderno="x" * 4_001).status_code == 422
    robo = agente(cliente, "robo", "capturar")
    assert cliente.get(f"{URL}/{robo['id']}/caderno").status_code == 404


def executar_tarefas_livres(c: Cliente) -> None:
    from datalake.schema import tarefas

    executar(c, tarefas.delete())


# --- A esteira: parser ------------------------------------------------------------------------


def test_a_que_so_acrescenta_entra_em_tres_dias(cliente: Cliente) -> None:
    numeros = capturar(cliente, 6)
    a = _fiscal(cliente)
    r = propor(cliente, a)
    assert r["estado"] == "avaliada" and versao(cliente) == 1
    assert r["esteira"]["entra_em"] == pytest.approx(time.time() + esteira.PRAZO, abs=60)
    h = hoje(cliente)
    assert h["esteira"]["quem_decide"] == "curador" and "em 3 dias" in h["esteira"]["titulo"]
    assert h["esteira"]["exemplos"][0]["ganha"] == "capa: valor_causa em 6"
    assert "parsers" not in h  # não conta duas vezes
    assert andar(cliente, 2 * 86_400) is None and versao(cliente) == 1

    assert (andar(cliente) or {})["nome"] == NOME
    assert versao(cliente) == 2
    p = cliente.get(f"/v1/propostas/{r['id']}").json()
    assert p["decidido_por"] == "esteira do fiscal"
    assert "esteira" not in hoje(cliente) and hoje(cliente)["trocas_automaticas"]["total"] == 1
    assert andar(cliente) is None
    # O número: seis processos que já estavam na base ganharam o valor sem ninguém aprovar.
    cliente.processar()
    reler(cliente)
    assert valor(cliente, numeros[0])
    s = quadro(cliente)["semana"]
    assert (s["corrigidos_sem_voce"], s["corrigidos_com_o_seu_sim"]) == (6, 0)
    # E volta com um clique.
    r2 = cliente.post(f"/v1/propostas/{r['id']}/reverter", json={"motivo": "não gostei"})
    assert r2.status_code == 200 and versao(cliente) == 1
    assert quadro(cliente)["semana"]["corrigidos_sem_voce"] == 0


def reler(c: Cliente) -> None:
    c.servicos.settings.reler_fichas = True

    async def esperar() -> None:
        c.servicos.reler()
        if c.servicos._relendo:
            await c.servicos._relendo

    c.http.portal.call(esperar)  # type: ignore[union-attr]


def test_recusada_nao_entra(cliente: Cliente) -> None:
    capturar(cliente, 6)
    r = propor(cliente, _fiscal(cliente))
    cliente.post(f"/v1/propostas/{r['id']}/recusar", json={"motivo": "não"})
    assert andar(cliente) is None and versao(cliente) == 1 and "esteira" not in hoje(cliente)


def test_aprovada_por_voce_conta_como_sua(cliente: Cliente) -> None:
    capturar(cliente, 6)
    r = propor(cliente, _fiscal(cliente))
    assert cliente.post(f"/v1/propostas/{r['id']}/aprovar").status_code == 200
    reler(cliente)
    s = quadro(cliente)["semana"]
    assert (s["corrigidos_sem_voce"], s["corrigidos_com_o_seu_sim"]) == (0, 6)


def test_a_que_muda_um_valor_espera_o_dono(cliente: Cliente) -> None:
    capturar(cliente, 6, HTML)
    muda = CAMPO.replace('_valor(campos.get("Valor da Causa"))', '"1.00"')
    r = propor(cliente, _fiscal(cliente), muda)
    assert "entra_em" not in r["esteira"] and r["esteira"]["espera_voce"]
    assert andar(cliente) is None and versao(cliente) == 1
    assert "esteira" not in hoje(cliente)


def test_so_a_do_fiscal_entra_sozinha(cliente: Cliente) -> None:
    capturar(cliente, 6)
    r = propor(cliente, agente(cliente, "conserta", "propor"))
    assert "esteira" not in r and hoje(cliente)["parsers"]["total"] == 1
    assert andar(cliente) is None and versao(cliente) == 1


def test_o_que_mudou_nos_tres_dias_volta_para_o_dono(cliente: Cliente) -> None:
    capturar(cliente, 6)
    a = _fiscal(cliente)
    primeira, segunda = propor(cliente, a), propor(cliente, a)
    assert (andar(cliente) or {})["id"] == primeira["id"]
    # Enquanto o vigia olha a primeira, a segunda espera.
    assert andar(cliente) is None
    capturar(cliente, 20, inicio=500)
    vigiar(cliente)
    assert andar(cliente) is None  # a versão 2 já existe: não entra, e o dono fica sabendo
    p = cliente.get(f"/v1/propostas/{segunda['id']}").json()
    assert p["estado"] == "avaliada" and p["avaliacao"]["esteira"]["espera_voce"]


def test_parar_e_religar(cliente: Cliente) -> None:
    capturar(cliente, 6)
    propor(cliente, _fiscal(cliente))
    assert chave_da_esteira(cliente, False)["parada"]["por"] == "parada pelo dono"
    assert andar(cliente) is None and versao(cliente) == 1
    assert "parada" in hoje(cliente)["esteira"]["titulo"]
    antes = time.time()
    q = chave_da_esteira(cliente, True)
    assert q["parada"] is None and q["esperando"][0]["entra_em"] >= antes + esteira.PRAZO
    assert (andar(cliente) or {})["nome"] == NOME
    assert cliente.get("/v1/trocas").json()["automaticas"] == []  # a esteira não é um parser
    r = cliente.http.put("/v1/esteira", headers=cabecalho("ia"), json={"ligada": True})
    assert r.status_code == 403


def test_piorou_volta_e_a_esteira_para(cliente: Cliente) -> None:
    capturar(cliente, 6)
    propor(cliente, _fiscal(cliente), ARMADILHA)
    andar(cliente)
    assert versao(cliente) == 2
    capturar(cliente, 5, HTML + "<!-- layout alternativo -->", 500)
    (r,) = vigiar(cliente)
    assert r["situacao"] == "desfeita" and versao(cliente) == 1
    assert "valor_causa" in quadro(cliente)["parada"]["por"]
    assert "parou sozinha" in hoje(cliente)["esteira"]["titulo"]
    propor(cliente, _fiscal(cliente, "outro"), MELHOR, 3)
    assert andar(cliente) is None and versao(cliente) == 1


def test_a_resposta_diz_quando_entra(cliente: Cliente) -> None:
    """No ensaio, o agente leu a resposta e concluiu que tudo dependia do dono."""
    capturar(cliente, 6)
    _publicar(cliente, CNJ, CONCERTO)
    a = _fiscal(cliente)

    def pedir(ferramenta: str, **args: Any) -> str:
        r = rpc(cliente, a, "tools/call", name=ferramenta, arguments=args)
        return str(r.json()["result"]["content"][0]["text"])

    r = pedir("propor_script", nome=NOME, codigo=codigo(cliente, MELHOR))
    assert "entra sozinha em " in r and "se o dono não recusar" in r
    regra = {"indicador": "desfecho", **_novas(cliente, REGRA), "motivo": "concerto"}
    regra = {k: v for k, v in regra.items() if k in ("indicador", "regras", "motivo", "escolha")}
    r = pedir("propor_regra_de_indicador", **regra, gravar=True)
    assert "entra sozinha em " in r and "decidir_versao" not in r
    muda = [{**REGRA, "padrao": r"\bhomologo o concerto"}]
    r = pedir("propor_regra_de_indicador", **{**regra, "regras": muda}, gravar=True)
    assert "entra sozinha" in r or "espera o dono decidir" in r
    r = pedir("o_que_falta", numeros=[CNJ])
    assert "Sem permissão" not in r


# --- A esteira: regra -------------------------------------------------------------------------


def test_regra_que_so_acrescenta_entra_sozinha(cliente: Cliente) -> None:
    _publicar(cliente, CNJ, CONCERTO)
    _publicar(cliente, _cnj(77), "Isto posto, julgo procedente o pedido.")
    r = propor_regra(cliente, _fiscal(cliente), REGRA)
    h = hoje(cliente)
    assert h["esteira"]["exemplos"][0]["tipo"] == "regra" and "regras_de_indicador" not in h
    assert andar(cliente, 0) is None and _desfecho(cliente) is None
    assert (andar(cliente) or {})["id"] == r["id"]
    assert (_desfecho(cliente), _desfecho(cliente, _cnj(77))) == ("acordo", "procedente")
    h = hoje(cliente)
    assert "desfecho" in h["regras_do_fiscal"]["titulo"] and "esteira" not in h
    assert quadro(cliente)["semana"]["corrigidos_sem_voce"] == 1
    assert "aprovar_regra" in {x["acao"] for x in cliente.get("/v1/auditoria").json()["itens"]}
    assert cliente.post(f"{RAIZ}/desfecho/voltar-ao-pacote").status_code == 200
    assert _desfecho(cliente) is None and quadro(cliente)["semana"]["corrigidos_sem_voce"] == 0


def test_a_base_mudou_e_a_regra_ja_nao_e_segura(cliente: Cliente) -> None:
    _publicar(cliente, CNJ, CONCERTO)
    r = propor_regra(cliente, _fiscal(cliente), REGRA)
    # Neste processo a sentença diz procedente, e a regra nova diria acordo.
    _publicar(cliente, _cnj(78), "Isto posto, julgo procedente o pedido e homologo o concerto.")
    antes = _desfecho(cliente, _cnj(78))
    assert andar(cliente) is None and _desfecho(cliente, _cnj(78)) == antes
    (p,) = [
        v for v in cliente.get(f"{RAIZ}/desfecho", "ia").json()["versoes"] if v["id"] == r["id"]
    ]
    assert (
        p["estado"] == regras.RASCUNHO
        and "muda o valor" in p["avaliacao"]["esteira"]["espera_voce"]
    )
    assert hoje(cliente)["regras_de_indicador"]["total"] == 1


@pytest.mark.parametrize(
    ("muda", "existe", "motivo"),
    [
        ({}, True, None),
        ({}, False, "indicador novo"),
        ({"perdem": 1}, True, "perderiam"),
        ({"mudam": 2}, True, "muda o valor"),
        ({"fichas": 5}, True, "só deu tempo"),
        ({"ganham": 0}, True, "não acrescenta"),
    ],
)
def test_o_que_impede_uma_regra(muda: dict[str, int], existe: bool, motivo: str | None) -> None:
    medida = {"fichas": 9, "na_base": 9, "ganham": 3, "perdem": 0, "mudam": 0, **muda}
    achado = esteira.por_que_nao_regra(medida, existe)
    assert achado is None if motivo is None else motivo in (achado or "")


# --- O resultado ------------------------------------------------------------------------------


def test_o_que_ele_acha_e_o_que_nao_procede(cliente: Cliente) -> None:
    numeros = capturar(cliente, 2)
    a = _fiscal(cliente)
    ids = []
    for n, texto in zip(numeros, ("não leu o valor", "leu a vara errada"), strict=True):
        corpo = {"categoria": "dado_errado", "texto": texto, "entidade": n}
        r = chamada(cliente, a, "/v1/sinais", **corpo)
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    cliente.post("/v1/sinais", "ia", json={"categoria": "dado_errado", "texto": "de outra pessoa"})
    # Ele vê o que já está anotado, para não repetir com outras palavras.
    junto = json.dumps(proxima(cliente, a, tipo="fiscal"), ensure_ascii=False)
    assert "leu a vara errada" in junto and "de outra pessoa" in junto
    corpo = {"resolucao": "a vara estava certa", "procede": False}
    assert cliente.post(f"/v1/sinais/{ids[1]}/resolver", json=corpo).status_code == 200
    s = quadro(cliente)["semana"]
    assert (s["achados"], s["nao_procedem"]) == (2, 1)
    fases = [h["fase"] for h in cliente.get(f"/v1/sinais/{ids[1]}").json()["historico"]]
    assert fases[0] == "nao_procede"


def test_o_laco_segue_depois_de_uma_falha(monkeypatch: Any) -> None:
    vezes = []

    async def falha(*_: Any) -> None:
        vezes.append(1)
        parar.set()
        raise RuntimeError("caiu")

    async def rodar() -> None:
        await asyncio.wait_for(esteira.laco(None, falha, asyncio.Lock(), parar), 5)  # type: ignore[arg-type]

    parar = asyncio.Event()
    monkeypatch.setattr(esteira, "andar", falha)
    asyncio.run(rodar())
    assert vezes == [1]
