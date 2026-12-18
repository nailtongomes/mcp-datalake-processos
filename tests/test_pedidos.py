"""Fila de pedidos aos robôs (D-35) e arquivos fora da API (D-36).

Cobre roteamento (pedido explícito, endereço, catálogo, fila aberta), atendimento automático pela
esteira (inclusive captura repetida), respostas do robô, reservas vencidas, validade, cancelamento,
criação em massa sem duplicar e sem pedir o que já existe, espera longa e permissões.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from datalake import pedidos
from datalake.biblioteca import BibliotecaInvalida, Peca, RotaSistema, carregar

from .conftest import PACOTE, Cliente, cabecalho, fixture_texto

PDPJ_TEXTO = fixture_texto("captura_jusbr_json/caso_pdpj.json")
CNJ = "1000004-41.2025.8.19.0001"  # o da captura PDPJ: ano 2025, tribunal 8.19
CNJ_2026 = "1000005-89.2026.8.19.0001"  # ano 2026: catálogo manda ao eproc
CNJ_OUTRO = "1000006-47.2026.8.20.0001"  # tribunal fora do catálogo: fila aberta
ARQUIVOS = json.loads(fixture_texto("arquivo_json/caso_integral_e_documento.json"))

CATALOGO = {
    "8.19": [
        {"sistema": "eproc-tjxx", "desde_ano": 2026},
        {"sistema": "pje-tjxx-1g", "ate_ano": 2025},
        {"sistema": "pje-tjxx-2g"},
    ]
}


def _pdpj(cnj: str) -> Any:
    """A mesma captura PDPJ, para outro processo (o número aparece com e sem máscara)."""
    digitos = CNJ.replace("-", "").replace(".", "")
    novo = cnj.replace("-", "").replace(".", "")
    return json.loads(PDPJ_TEXTO.replace(CNJ, cnj).replace(digitos, novo))


@pytest.fixture(autouse=True)
def catalogo(pacote: Path) -> None:
    """O pacote dos testes ganha um catálogo de sistemas fictício para o tribunal 8.19."""
    config = pacote / "pacote.json"
    dados = json.loads(config.read_text(encoding="utf-8"))
    dados["pedidos"]["tribunais"] = CATALOGO
    config.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")


def _pedir(cliente: Cliente, itens: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    r = cliente.post("/v1/pedidos:lote", "ia", json={"itens": itens, **extra})
    assert r.status_code == 200, r.text
    resultado: dict[str, Any] = r.json()
    return resultado


def _reservar(cliente: Cliente, sistema: str, **extra: Any) -> list[dict[str, Any]]:
    r = cliente.post("/v1/pedidos:reservar", "robo", json={"sistema": sistema, **extra})
    assert r.status_code == 200, r.text
    itens: list[dict[str, Any]] = r.json()["pedidos"]
    return itens


def _responder(cliente: Cliente, pedido_id: int, resultado: str, **extra: Any) -> Any:
    return cliente.post(
        f"/v1/pedidos/{pedido_id}/responder", "robo", json={"resultado": resultado, **extra}
    )


def _pedido(cliente: Cliente, pedido_id: int) -> dict[str, Any]:
    itens = cliente.get(f"/v1/pedidos?depois_de={pedido_id - 1}&limite=1").json()["pedidos"]
    assert itens and itens[0]["id"] == pedido_id
    pedido: dict[str, Any] = itens[0]
    return pedido


# --- Unidades ----------------------------------------------------------------------------


def test_tribunal_e_catalogo() -> None:
    assert pedidos.tribunal_de(CNJ) == ("8.19", 2025, "0001")
    assert pedidos.tribunal_de("contrato-123") == ("", 0, "")
    bib = carregar([PACOTE])
    bib.tribunais = {
        "8.19": [
            RotaSistema("eproc-tjxx", desde_ano=2026),
            RotaSistema("pje-tjxx-1g", ate_ano=2025, origens=("0001",)),
            RotaSistema("pje-tjxx-2g"),
            RotaSistema("pje-tjxx-2g"),  # repetido não duplica o candidato
        ]
    }
    assert pedidos.do_catalogo(bib, CNJ) == ["pje-tjxx-1g", "pje-tjxx-2g"]
    assert pedidos.do_catalogo(bib, "1000004-38.2025.8.19.0002") == ["pje-tjxx-2g"]
    assert pedidos.do_catalogo(bib, CNJ_2026) == ["eproc-tjxx", "pje-tjxx-2g"]
    assert pedidos.do_catalogo(bib, CNJ_OUTRO) == []


def test_rotear() -> None:
    bib = carregar([PACOTE])
    bib.tribunais = {"8.19": [RotaSistema("eproc-tjxx"), RotaSistema("pje-tjxx-1g")]}
    rotear = pedidos.rotear

    # Sistema pedido explicitamente manda; esgotado, não procura em outro.
    assert rotear(bib, CNJ, "sei-x", ["pje-tjxx-1g"], []).sistema == "sei-x"
    r = rotear(bib, CNJ, "sei-x", [], ["sei-x"])
    assert (r.rota, r.estado, r.sistema) == ("pedido", pedidos.NAO_LOCALIZADO, None)
    # Endereço conhecido vem antes do catálogo, na ordem do catálogo.
    r = rotear(bib, CNJ, None, ["pje-tjxx-1g", "eproc-tjxx"], [])
    assert (r.rota, r.sistema, r.candidatos) == (
        "endereco",
        "eproc-tjxx",
        ["eproc-tjxx", "pje-tjxx-1g"],
    )
    # Endereço descartado: volta ao catálogo, pulando o que já disse "não está aqui".
    r = rotear(bib, CNJ, None, ["eproc-tjxx"], ["eproc-tjxx"])
    assert (r.rota, r.sistema) == ("catalogo", "pje-tjxx-1g")
    # Todos os sistemas do tribunal descartados: não localizado.
    r = rotear(bib, CNJ, None, [], ["eproc-tjxx", "pje-tjxx-1g"])
    assert r.estado == pedidos.NAO_LOCALIZADO
    # Tribunal sem catálogo (ou entidade que não é CNJ): fila aberta.
    for entidade in (CNJ_OUTRO, "contrato-123"):
        r = rotear(bib, entidade, None, [], ["qualquer"])
        assert (r.rota, r.sistema, r.estado) == ("aberta", None, pedidos.ABERTO)


def test_casa_peca() -> None:
    bib = carregar([PACOTE])
    arquivo = bib.schemas["arquivo"]
    dados = {"arquivos": [{"id": "doc:d2", "escopo": "documento", "documento": "d2"}]}
    assert pedidos.casa(Peca(("capa",)), "", "capa", {}, None)
    assert not pedidos.casa(Peca(("capa",)), "", "movimentacao", {}, None)
    integral = Peca(("arquivo",), (("escopo", "integral"),))
    assert not pedidos.casa(integral, "", "arquivo", dados, arquivo)
    dados["arquivos"].append({"id": "integral", "escopo": "integral"})
    assert pedidos.casa(integral, "", "arquivo", dados, arquivo)
    documento = Peca(("arquivo",), alvo="documento")
    assert pedidos.casa(documento, "d2", "arquivo", dados, arquivo)
    assert not pedidos.casa(documento, "d3", "arquivo", dados, arquivo)


@pytest.mark.parametrize(
    ("pedidos_cfg", "erro"),
    [
        ({"pecas": {"capa": {"tipos": ["nao-existe"]}}}, "tipo sem schema"),
        ({"pecas": {"Capa": {"tipos": ["capa"]}}}, "nome inválido"),
        ({"pecas": {"capa": {"tipos": []}}}, "tipos"),
        ({"pecas": {"capa": {"tipos": ["capa"], "alvo": "1x"}}}, "tipos"),
        ({"pecas": {"capa": {"tipos": ["capa"], "outro": 1}}}, "tipos"),
        ({"tribunais": {"819": [{"sistema": "x"}]}}, "J.TR"),
        ({"tribunais": {"8.19": [{"sistema": "PJe X"}]}}, "sistema"),
        ({"tribunais": {"8.19": [{"sistema": "x", "desde_ano": "2020"}]}}, "sistema"),
        ({"tribunais": {"8.19": [{"sistema": "x", "origens": ["1"]}]}}, "sistema"),
        ({"fila": {}}, "pecas?"),
        ({"sistemas": {"tjxx-1g-pje": {"login": "javascript:x"}}}, "login"),
        ({"sistemas": {"TJXX 1G": {"login": "https://x"}}}, "login"),
    ],
)
def test_catalogo_invalido_e_recusado(
    tmp_path: Path, pedidos_cfg: dict[str, Any], erro: str
) -> None:
    destino = tmp_path / "juridico"
    shutil.copytree(PACOTE, destino)
    config = destino / "pacote.json"
    dados = json.loads(config.read_text(encoding="utf-8"))
    dados["pedidos"] = pedidos_cfg
    config.write_text(json.dumps(dados), encoding="utf-8")
    with pytest.raises(BibliotecaInvalida, match=erro):
        carregar([destino])


# --- Ponta a ponta ------------------------------------------------------------------------


def test_catalogo_exposto(cliente: Cliente) -> None:
    c = cliente.get("/v1/pedidos/catalogo", "robo").json()
    assert set(c["pecas"]) >= {"capa", "peticao_inicial", "documento", "copia_integral"}
    assert c["pecas"]["documento"]["alvo"] == "documento"
    assert c["pecas"]["copia_integral"]["item"] == {"escopo": "integral"}
    assert c["tribunais"]["8.19"][0] == {"sistema": "eproc-tjxx", "desde_ano": 2026}
    assert c["sistemas"]["tjma-1g-pje"]["login"].startswith("https://")


def test_fluxo_catalogo_reserva_e_atendimento_pela_esteira(cliente: Cliente) -> None:
    r = _pedir(
        cliente,
        [
            {"entidade": CNJ.replace("-", "").replace(".", ""), "peca": "capa"},
            {"entidade": CNJ, "peca": "movimentos", "prioridade": 5},
            {"entidade": CNJ, "peca": "capa", "prioridade": 2},  # repetido no lote
        ],
        lote="cliente-x-2026-12",
    )
    assert (r["criados"], r["repetidos_no_lote"], r["rotas"]) == (2, 1, {"catalogo": 2})
    capa_id, mov_id = r["ids"]
    capa = _pedido(cliente, capa_id)
    # Número sem máscara vira CNJ; ano 2025 -> pje do 1º grau, depois o 2º grau.
    assert (capa["entidade"], capa["sistema"], capa["estado"]) == (CNJ, "pje-tjxx-1g", "aberto")
    assert capa["candidatos"] == ["pje-tjxx-1g", "pje-tjxx-2g"] and capa["prioridade"] == 2

    # Pedir de novo não duplica; a prioridade maior vale.
    r = _pedir(cliente, [{"entidade": CNJ, "peca": "capa", "prioridade": 7}])
    assert (r["criados"], r["ja_abertos"]) == (0, 1)
    assert _pedido(cliente, capa_id)["prioridade"] == 7

    # Worker de outro sistema não vê; o do sistema certo pega por prioridade.
    assert _reservar(cliente, "eproc-tjxx") == []
    reservados = _reservar(cliente, "pje-tjxx-1g", worker="robo-a", n=1)
    assert [p["id"] for p in reservados] == [capa_id]
    assert reservados[0]["peca"] == "capa" and reservados[0]["acessos"] == []
    reservados = _reservar(cliente, "pje-tjxx-1g", worker="robo-a", pecas=["movimentos"])
    assert [p["id"] for p in reservados] == [mov_id]
    assert _reservar(cliente, "pje-tjxx-1g") == []  # tudo reservado
    p = _pedido(cliente, capa_id)
    assert (p["estado"], p["reservado_por"], p["reservado_sistema"]) == (
        "reservado",
        "robo-a",
        "pje-tjxx-1g",
    )

    # O robô só envia a captura: a esteira fecha os dois pedidos.
    cliente.enviar(f"n8n:{CNJ}:captura", _pdpj(CNJ))
    cliente.processar()
    for pid in (capa_id, mov_id):
        p = _pedido(cliente, pid)
        assert p["estado"] == "atendido" and p["atendido_por"] == f"n8n:{CNJ}:captura"
        assert p["atendido_em"] >= p["criado_em"] and p["reservado_ate"] is None

    resumo = cliente.get("/v1/pedidos/resumo", "ia").json()
    assert resumo["por_estado"]["atendido"] == 2 and resumo["filas"] == []
    assert resumo["atendidos"]["total"] == 2 and resumo["atendidos"]["taxa"] == 1.0
    assert resumo["atendidos"]["por_rota"] == {"catalogo": 2}
    assert set(resumo["atendidos"]["por_peca"]) == {"capa", "movimentos"}
    assert resumo["atendidos"]["mediana_seconds"] is not None

    # Já atendido: responder dá conflito; pedido inexistente, 404.
    assert _responder(cliente, capa_id, "erro").status_code == 409
    assert _responder(cliente, 9999, "erro").status_code == 404


def test_nao_encontrado_passa_ao_proximo_e_endereco_corrige_rota(cliente: Cliente) -> None:
    [pid] = _pedir(cliente, [{"entidade": CNJ_2026, "peca": "capa"}])["ids"]
    assert _pedido(cliente, pid)["sistema"] == "eproc-tjxx"
    [p] = _reservar(cliente, "eproc-tjxx")
    r = _responder(cliente, p["id"], "nao_encontrado", motivo="consulta vazia").json()
    assert r == {"id": pid, "estado": "aberto", "sistema": "pje-tjxx-2g"}
    p = _pedido(cliente, pid)
    assert p["descartados"] == ["eproc-tjxx"] and p["resposta"] == "nao_encontrado"
    assert p["motivo"] == "consulta vazia" and p["tentativas"] == 0
    assert _reservar(cliente, "eproc-tjxx") == []

    # Outro pedido do mesmo processo ainda pelo catálogo; o robô descobre o endereço.
    [mov] = _pedir(cliente, [{"entidade": CNJ_2026, "peca": "movimentos"}])["ids"]
    assert _pedido(cliente, mov)["sistema"] == "eproc-tjxx"
    cliente.enviar(
        f"robo-x:{CNJ_2026}:acesso", [{"sistema": "pje-tjxx-2g", "id_interno": "778899"}]
    )
    cliente.processar()
    for pedido_id in (pid, mov):
        p = _pedido(cliente, pedido_id)
        assert (p["rota"], p["sistema"]) == ("endereco", "pje-tjxx-2g")
    # Pedido novo já nasce no endereço, e a reserva traz o id interno para ir direto.
    [peticao] = _pedir(cliente, [{"entidade": CNJ_2026, "peca": "peticao_inicial"}])["ids"]
    assert _pedido(cliente, peticao)["rota"] == "endereco"
    reservados = _reservar(cliente, "pje-tjxx-2g", n=10)
    assert {p["id"] for p in reservados} == {pid, mov, peticao}
    assert reservados[0]["acessos"] == [{"sistema": "pje-tjxx-2g", "id_interno": "778899"}]

    # Nenhum sistema tem: não localizado.
    _responder(cliente, pid, "nao_encontrado")
    p = _pedido(cliente, pid)
    assert p["descartados"] == ["eproc-tjxx", "pje-tjxx-2g"] and p["estado"] == "nao_localizado"
    # Sem acesso e inexistente são finais.
    assert _responder(cliente, mov, "sem_acesso").json()["estado"] == "sem_acesso"
    assert _responder(cliente, peticao, "inexistente").json()["estado"] == "inexistente"
    assert _responder(cliente, peticao, "erro").status_code == 409


def test_sistema_explicito_e_fila_aberta_por_tribunal(cliente: Cliente) -> None:
    ids = _pedir(
        cliente,
        [
            {"entidade": CNJ_OUTRO, "peca": "capa"},
            {"entidade": CNJ_2026, "peca": "capa", "sistema": "sei-tjxx"},
        ],
    )["ids"]
    aberto, explicito = ids
    assert _pedido(cliente, aberto)["rota"] == "aberta"
    assert _pedido(cliente, aberto)["sistema"] is None
    assert _pedido(cliente, explicito)["rota"] == "pedido"

    # Fila aberta: só para quem diz atender o tribunal.
    assert _reservar(cliente, "pje-tjzz") == []
    [p] = _reservar(cliente, "pje-tjzz", tribunais=["8.20"])
    assert p["id"] == aberto and p["rota"] == "aberta"
    r = _responder(cliente, aberto, "nao_encontrado").json()  # sistema vem da reserva
    assert r["estado"] == "aberto" and r["sistema"] is None
    assert _pedido(cliente, aberto)["descartados"] == ["pje-tjzz"]
    assert _reservar(cliente, "pje-tjzz", tribunais=["8.20"]) == []  # já disse que não está
    [p] = _reservar(cliente, "eproc-tjzz", tribunais=["8.20"])
    assert p["id"] == aberto
    assert _responder(cliente, aberto, "nao_encontrado", sistema="eproc-tjzz").status_code == 200

    # Sistema explícito: só ele; "não está aqui" encerra.
    assert _reservar(cliente, "eproc-tjxx") == []
    [p] = _reservar(cliente, "sei-tjxx")
    assert _responder(cliente, p["id"], "nao_encontrado").json()["estado"] == "nao_localizado"

    resumo = cliente.get("/v1/pedidos/resumo", "robo").json()
    assert resumo["filas"] == [
        {
            "sistema": "(aberta)",
            "tribunal": "8.20",
            "aberto": 1,
            "reservado": 0,
            "mais_antigo_seconds": resumo["filas"][0]["mais_antigo_seconds"],
        }
    ]
    abertos = cliente.get("/v1/pedidos?sistema=-&estado=aberto").json()["pedidos"]
    assert [p["id"] for p in abertos] == [aberto]


def test_captura_repetida_atende_e_captura_antiga_nao(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", _pdpj(CNJ))
    cliente.processar()
    # Pedido criado depois da captura: a captura antiga não o atende.
    [pid] = _pedir(cliente, [{"entidade": CNJ, "peca": "capa"}])["ids"]
    cliente.processar()
    assert _pedido(cliente, pid)["estado"] == "aberto"
    # O robô busca de novo e nada mudou: "repetido" já fecha o pedido, sem passar na esteira.
    assert cliente.enviar(f"n8n:{CNJ}:captura", _pdpj(CNJ))["status"] == "repetido"
    p = _pedido(cliente, pid)
    assert p["estado"] == "atendido" and p["atendido_por"] == f"n8n:{CNJ}:captura"
    # Repetido de outra fonte (ainda sem nada publicado) não atende nada.
    [pid2] = _pedir(cliente, [{"entidade": CNJ, "peca": "publicacoes"}])["ids"]
    assert cliente.enviar(f"n8n:{CNJ}:captura", _pdpj(CNJ))["status"] == "repetido"
    assert _pedido(cliente, pid2)["estado"] == "aberto"


def test_nao_pede_o_que_ja_tem_recente(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", _pdpj(CNJ))
    cliente.processar()
    itens = [
        {"entidade": CNJ, "peca": "capa"},
        {"entidade": CNJ, "peca": "documento", "alvo": "d2"},
        {"entidade": CNJ_2026, "peca": "capa"},
    ]
    r = _pedir(cliente, itens, se_mais_velho_que_dias=30)
    # A capa de CNJ chegou agora; o PDF do documento d2 e o outro processo, não.
    assert (r["criados"], r["recentes"]) == (2, 1)
    # Sem o limite, pede tudo (os já abertos não duplicam).
    r = _pedir(cliente, itens)
    assert (r["criados"], r["ja_abertos"]) == (1, 2)
    # O PDF do d2 chega: daí em diante, "já tem".
    cliente.post("/v1/pedidos:cancelar", "ia", json={"ids": r["ids"]})
    cliente.enviar(f"robo-x:{CNJ}:arquivo", ARQUIVOS)
    cliente.processar()
    r = _pedir(
        cliente, [{"entidade": CNJ, "peca": "documento", "alvo": "d2"}], se_mais_velho_que_dias=1
    )
    assert (r["criados"], r["recentes"]) == (0, 1)
    r = _pedir(
        cliente, [{"entidade": CNJ, "peca": "documento", "alvo": "d9"}], se_mais_velho_que_dias=1
    )
    assert r["criados"] == 1


def test_documento_e_copia_integral_com_pdf_fora_da_api(cliente: Cliente) -> None:
    cliente.enviar(f"n8n:{CNJ}:captura", _pdpj(CNJ))
    cliente.processar()
    r = _pedir(
        cliente,
        [
            {"entidade": CNJ, "peca": "documento", "alvo": "d2"},
            {"entidade": CNJ, "peca": "copia_integral", "prioridade": 3},
        ],
    )
    doc_id, integral_id = r["ids"]
    reservados = {p["id"]: p for p in _reservar(cliente, "pje-tjxx-1g", n=5)}
    assert list(reservados) == [integral_id, doc_id]  # prioridade primeiro
    # A reserva traz o que a base sabe do documento-alvo (ids e link estável).
    doc = reservados[doc_id]["documento"]
    assert doc["id"] == "d2" and doc["ids"]["codex"] == "11"
    assert "token" not in json.dumps(doc) and "binario" in doc["links"]
    assert "documento" not in reservados[integral_id]

    # PDF de outro documento: nenhum dos dois é atendido.
    so_d1 = [
        {"escopo": "documento", "documento": "d1", "local": "s3://autos/d1.pdf", "sha256": "c" * 64}
    ]
    cliente.enviar(f"robo-x:{CNJ}:arquivo", so_d1)
    cliente.processar()
    assert _pedido(cliente, doc_id)["estado"] == "reservado"
    assert _pedido(cliente, integral_id)["estado"] == "reservado"
    # Cópia integral + d2: os dois fecham.
    cliente.enviar(f"robo-x:{CNJ}:arquivo", ARQUIVOS)
    cliente.processar()
    assert _pedido(cliente, doc_id)["estado"] == "atendido"
    assert _pedido(cliente, integral_id)["estado"] == "atendido"

    # O texto extraído fica no limpo e fora da visão consolidada; a ficha mostra os arquivos.
    nota = cliente.get(f"/v1/entidades/{CNJ}", "ia").json()
    arquivos = {a["id"]: a for a in nota["consolidado"]["listas"]["arquivos"]}
    assert set(arquivos) == {"doc:d1", "doc:d2", "integral"}
    assert all("texto" not in a for a in arquivos.values())
    assert arquivos["integral"]["paginas"] == 312
    limpo = cliente.get(f"/v1/chaves/robo-x:{CNJ}:arquivo/versoes", "ia").json()
    assert "texto sintético" in json.dumps(limpo, ensure_ascii=False)
    md = cliente.get(f"/v1/entidades/{CNJ}?formato=md").text
    assert "## Arquivos (fora da API)" in md
    assert "| cópia integral | 312 | `s3://autos/2025/1000004-41.2025.8.19.0001.pdf` |" in md
    assert "X-Amz" not in md


def test_arquivo_recusa_local_sem_esquema_aceito(cliente: Cliente) -> None:
    ruim = [{"escopo": "integral", "local": "javascript:alert(1)", "sha256": "d" * 64}]
    cliente.enviar(f"robo-x:{CNJ}:arquivo", ruim)
    cliente.processar()
    grupos = cliente.get("/v1/grupos", "ia").json()["grupos"]
    assert any(g["tipo"] == "arquivo" for g in grupos)
    nota = cliente.get(f"/v1/entidades/{CNJ}", "ia")
    listas = ((nota.json().get("consolidado") or {}) if nota.status_code == 200 else {}).get(
        "listas", {}
    )
    assert "arquivos" not in listas


def test_erros_reserva_vencida_e_validade(cliente: Cliente) -> None:
    settings = cliente.servicos.settings
    [pid] = _pedir(cliente, [{"entidade": CNJ, "peca": "capa"}])["ids"]
    # Erro volta para a fila, até esgotar as tentativas.
    for esperado in ("aberto", "aberto", "falhou"):
        [p] = _reservar(cliente, "pje-tjxx-1g")
        assert _responder(cliente, p["id"], "erro", motivo="timeout").json()["estado"] == esperado
    p = _pedido(cliente, pid)
    assert (p["tentativas"], p["motivo"]) == (3, "timeout")
    assert _reservar(cliente, "pje-tjxx-1g") == []

    # Reserva vencida (robô caiu): volta para a fila e conta tentativa.
    settings.pedidos_reserva_seconds = 0
    [pid] = _pedir(cliente, [{"entidade": CNJ, "peca": "movimentos"}])["ids"]
    assert [p["id"] for p in _reservar(cliente, "pje-tjxx-1g")] == [pid]
    time.sleep(0.01)
    assert [p["id"] for p in _reservar(cliente, "pje-tjxx-1g")] == [pid]
    p = _pedido(cliente, pid)
    assert (p["tentativas"], p["resposta"]) == (1, "expirou")
    time.sleep(0.01)
    cliente.get("/v1/pedidos/resumo", "ia")  # o resumo também varre
    assert _pedido(cliente, pid)["tentativas"] == 2

    # Validade vencida: expira sem ser entregue.
    settings.pedidos_reserva_seconds = 900
    r = _pedir(cliente, [{"entidade": CNJ, "peca": "documentos"}], validade_dias=1e-6)
    [pid] = r["ids"]
    time.sleep(0.15)
    assert _reservar(cliente, "pje-tjxx-1g", pecas=["documentos"]) == []
    assert _pedido(cliente, pid)["estado"] == "expirado"


def test_etiqueta_lote_listagem_e_cancelamento(cliente: Cliente) -> None:
    nomes = [CNJ, CNJ_2026, CNJ_OUTRO]
    cliente.post("/v1/etiquetas", "ia", json={"etiquetas": ["cliente-y"], "entidades": nomes})
    r = cliente.post(
        "/v1/pedidos:lote",
        "ia",
        json={"etiqueta": "cliente-y", "peca": "capa", "lote": "cliente-y-jan", "prioridade": 4},
    ).json()
    assert r["criados"] == 3 and r["rotas"] == {"aberta": 1, "catalogo": 2}

    pagina = cliente.get("/v1/pedidos?lote=cliente-y-jan&limite=2").json()
    assert len(pagina["pedidos"]) == 2 and pagina["proximo"] == pagina["pedidos"][-1]["id"]
    resto = cliente.get(f"/v1/pedidos?lote=cliente-y-jan&depois_de={pagina['proximo']}").json()
    assert len(resto["pedidos"]) == 1 and resto["proximo"] is None
    assert {p["prioridade"] for p in pagina["pedidos"] + resto["pedidos"]} == {4}
    por_entidade = cliente.get(f"/v1/pedidos?entidade={CNJ_2026.replace('-', '')}").json()
    assert [p["entidade"] for p in por_entidade["pedidos"]] == [CNJ_2026]

    _reservar(cliente, "pje-tjxx-1g")
    r = cliente.post("/v1/pedidos:cancelar", "ia", json={"lote": "cliente-y-jan"}).json()
    assert r == {"cancelados": 3}  # reservado também cancela
    assert cliente.post("/v1/pedidos:cancelar", "ia", json={"lote": "cliente-y-jan"}).json() == {
        "cancelados": 0
    }
    assert _reservar(cliente, "pje-tjxx-1g") == []
    auditoria = cliente.get("/v1/auditoria", "curador").json()
    acoes = [a["acao"] for a in auditoria.get("auditoria", auditoria.get("itens", []))]
    assert "pedir" in acoes and "cancelar_pedidos" in acoes


def test_validacoes_e_permissoes(cliente: Cliente) -> None:
    def pedir(item: dict[str, Any], papel: str = "ia") -> int:
        r = cliente.post("/v1/pedidos:lote", papel, json={"itens": [item]})
        return int(r.status_code)

    assert pedir({"entidade": CNJ, "peca": "sentenca"}) == 422  # fora do catálogo
    assert pedir({"entidade": CNJ, "peca": "documento"}) == 422  # sem alvo
    assert pedir({"entidade": CNJ, "peca": "capa", "alvo": "d1"}) == 422  # alvo indevido
    assert pedir({"entidade": CNJ, "peca": "capa", "sistema": "PJe TJ"}) == 422
    assert pedir({"entidade": CNJ, "peca": "capa", "prioridade": 10}) == 422
    assert cliente.post("/v1/pedidos:lote", "ia", json={}).status_code == 422
    assert cliente.post("/v1/pedidos:lote", "ia", json={"etiqueta": "x"}).status_code == 422
    assert cliente.post("/v1/pedidos:cancelar", "ia", json={}).status_code == 422
    assert cliente.get("/v1/pedidos?estado=talvez").status_code == 422
    assert _responder(cliente, 1, "talvez").status_code == 422

    # Papéis: quem pede é a IA, o curador ou o leitor para a carteira dele (D-71; sem visão,
    # não tem carteira); quem reserva e responde é o robô.
    assert pedir({"entidade": CNJ, "peca": "capa"}, "robo") == 403
    assert pedir({"entidade": CNJ, "peca": "capa"}, "leitor_a") == 422
    assert pedir({"entidade": CNJ, "peca": "capa"}, "curador") == 200
    for papel in ("ia", "leitor_a"):
        r = cliente.post("/v1/pedidos:reservar", papel, json={"sistema": "pje-tjxx-1g"})
        assert r.status_code == 403
        assert _responder_como(cliente, papel) == 403
    for url in ("/v1/pedidos", "/v1/pedidos/resumo", "/v1/pedidos/catalogo"):
        assert cliente.get(url, "leitor_a").status_code == 403
        assert cliente.get(url, "robo").status_code == 200
    assert cliente.http.get("/v1/pedidos").status_code == 401
    assert cliente.post("/v1/pedidos:cancelar", "robo", json={"lote": "x"}).status_code == 403


def _responder_como(cliente: Cliente, papel: str) -> int:
    r = cliente.http.post(
        "/v1/pedidos/1/responder", json={"resultado": "erro"}, headers=cabecalho(papel)
    )
    return int(r.status_code)


def test_espera_longa_acorda_com_pedido_novo(cliente: Cliente) -> None:
    inicio = time.monotonic()
    assert _reservar(cliente, "pje-tjxx-1g", espera=0.3) == []
    assert time.monotonic() - inicio >= 0.25

    resultado: dict[str, Any] = {}

    def worker() -> None:
        t0 = time.monotonic()
        resultado["itens"] = _reservar(cliente, "pje-tjxx-1g", espera=20)
        resultado["segundos"] = time.monotonic() - t0

    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.3)
    _pedir(cliente, [{"entidade": CNJ, "peca": "capa"}])
    t.join(timeout=15)
    assert not t.is_alive()
    assert [p["peca"] for p in resultado["itens"]] == ["capa"]
    assert resultado["segundos"] < 10  # acordou pelo aviso, não pelo fim da espera


def test_ficha_do_robo_pje_alimenta_capa_endereco_e_fecha_pedido(cliente: Cliente) -> None:
    """Formato do robô de capa (documento inteiro do banco do robô): a mesma captura vira capa
    (com segredo, gratuidade e prioridade), endereço no sistema e andamentos, e atende o pedido."""
    ficha = json.loads(fixture_texto("robo_pje_capa_json/caso_documento_completo.json"))
    cnj = ficha["dados"]["numero_processo"]
    [pid] = _pedir(cliente, [{"entidade": cnj, "peca": "capa"}])["ids"]
    assert _pedido(cliente, pid)["rota"] == "aberta"  # tribunal 8.10 fora do catálogo de teste
    [p] = _reservar(cliente, "tjxx-1g-pje", tribunais=["8.10"])
    assert p["id"] == pid

    cliente.enviar(f"tjxx-1g-pje:{cnj}:captura", ficha)
    cliente.processar()
    assert _pedido(cliente, pid)["estado"] == "atendido"
    nota = cliente.get(f"/v1/entidades/{cnj}", "ia").json()
    campos = {k: v["valor"] for k, v in nota["consolidado"]["campos"].items()}
    assert campos["classe"] == "PROCEDIMENTO COMUM CÍVEL" and campos["classe_codigo"] == "7"
    assert campos["segredo_justica"] is False and campos["justica_gratuita"] is True
    assert campos["prioridades"] == ["Idoso(a)"] and campos["valor_causa"] == 10000.0
    assert campos["data_autuacao"] == "2026-12-11" and campos["grau"] == "G1"
    listas = nota["consolidado"]["listas"]
    assert [m["descricao"] for m in listas["movimentos"]] == [
        "Distribuído por sorteio",
        "Expedição de citação",
    ]
    # O endereço que veio na ficha: localizar pelo id interno e rotear os próximos pedidos.
    r = cliente.get("/v1/localizar?sistema=tjxx-1g-pje&id_interno=1234567", "robo").json()
    assert r["entidade"] == cnj
    [novo] = _pedir(cliente, [{"entidade": cnj, "peca": "movimentos"}])["ids"]
    p = _pedido(cliente, novo)
    assert (p["rota"], p["sistema"]) == ("endereco", "tjxx-1g-pje")
    [p] = _reservar(cliente, "tjxx-1g-pje")
    assert p["acessos"][0]["id_interno"] == "1234567"
    assert "jsessionid" not in p["acessos"][0]["url"] and "token" not in p["acessos"][0]["url"]


def test_catalogo_montado_do_mapa_do_operador(tmp_path: Path) -> None:
    from datalake import catalogo
    from datalake.cli import main

    sistemas = {"TJXX-1G-PJE": "https://pje.exemplo.jus.br/login.seam", "TRE XX-2G-PJE": "ftp://x"}
    sinonimos = {"8.99": ["TJXX-1G-PJE", "TJXX-2G-PJE", "TJXX-1G-PJE"], "6.99": ["TRE XX-2G-PJE"]}
    atual = {"tribunais": {"8.99": [{"sistema": "tjxx-2g-pje", "desde_ano": 2025}]}}
    novo = catalogo.montar(sistemas, sinonimos, atual)
    # Códigos em minúsculas, sem espaço, sem repetir; a regra escrita à mão continua.
    assert novo["tribunais"] == {
        "6.99": [{"sistema": "tre-xx-2g-pje"}],
        "8.99": [{"sistema": "tjxx-1g-pje"}, {"sistema": "tjxx-2g-pje", "desde_ano": 2025}],
    }
    assert novo["sistemas"] == {"tjxx-1g-pje": {"login": "https://pje.exemplo.jus.br/login.seam"}}
    with pytest.raises(ValueError, match=r"J\.TR"):
        catalogo.montar({}, {"TJXX": ["x"]})

    # O comando grava no pacote, que continua válido, e aceita {"data": ...} como o site.
    destino = tmp_path / "juridico"
    shutil.copytree(PACOTE, destino)
    (tmp_path / "s.json").write_text(json.dumps({"data": sistemas, "status": "success"}))
    (tmp_path / "n.json").write_text(json.dumps({"data": sinonimos}))
    args = ["catalogo", "--sistemas", str(tmp_path / "s.json"), "--sinonimos"]
    assert main([*args, str(tmp_path / "n.json"), "--pacote", str(destino)]) == 0
    bib = carregar([destino])
    assert [r.sistema for r in bib.tribunais["8.99"]] == ["tjxx-1g-pje", "tjxx-2g-pje"]
    assert bib.sistemas["tjxx-1g-pje"]["login"].startswith("https://")
    (tmp_path / "n.json").write_text(json.dumps({"data": {"8.99": ["TJ XX!!"]}}))
    assert main([*args, str(tmp_path / "n.json"), "--pacote", str(destino)]) == 0  # vira tj-xx
    (tmp_path / "n.json").write_text(json.dumps({"data": {"899": ["x"]}}))
    assert main([*args, str(tmp_path / "n.json"), "--pacote", str(destino)]) == 1


def test_catalogo_real_do_pacote() -> None:
    """O catálogo versionado (gerado do mapa do operador) cobre os tribunais em uso."""
    bib = carregar([PACOTE])
    assert [r.sistema for r in bib.tribunais["8.10"]] == ["tjma-1g-pje", "tjma-2g-pje"]
    assert pedidos.do_catalogo(bib, "1000010-63.2026.8.10.0001")[0] == "tjma-1g-pje"
    assert bib.sistemas["tjma-1g-pje"]["login"].startswith("https://pje.tjma.jus.br/")
    assert all(r.sistema == r.sistema.lower() for rotas in bib.tribunais.values() for r in rotas)
