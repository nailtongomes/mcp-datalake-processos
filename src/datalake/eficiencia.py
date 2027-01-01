"""O serviço está sendo eficiente? Seis sinais e uma frase (D-113).

Função pura sobre o retrato da telemetria: os mesmos números de ``/v1/telemetria``, reduzidos ao
que alguém lê em dez segundos. Só agregados, como tudo que a telemetria publica (D-41).
"""

from __future__ import annotations

from typing import Any

VERDE, AMARELO, VERMELHO, SEM_DADOS = "verde", "amarelo", "vermelho", "sem_dados"
_ORDEM = (SEM_DADOS, VERDE, AMARELO, VERMELHO)
BOLAS = {VERDE: "🟢", AMARELO: "🟡", VERMELHO: "🔴", SEM_DADOS: "⚪"}
# Com menos que isso, um caso isolado viraria tendência.
MIN_REQUISICOES = 20
MIN_CAPTURAS = 10
MIN_PEDIDOS = 5


def duracao(segundos: float) -> str:
    if segundos < 1:
        return f"{round(segundos * 1000)} ms"
    if segundos < 90:
        return f"{segundos:.0f} s"
    if segundos < 5400:
        return f"{segundos / 60:.0f} min"
    if segundos < 172_800:
        return f"{segundos / 3600:.0f} h"
    return f"{segundos / 86_400:.0f} dias"


def _pct(valor: float) -> str:
    return f"{valor:.1f}".rstrip("0").rstrip(".").replace(".", ",") + "%"


def _menor_melhor(valor: float, verde: float, amarelo: float) -> str:
    return VERDE if valor <= verde else AMARELO if valor <= amarelo else VERMELHO


def _maior_melhor(valor: float, verde: float, amarelo: float) -> str:
    return VERDE if valor >= verde else AMARELO if valor >= amarelo else VERMELHO


def _pior(*situacoes: str) -> str:
    return max(situacoes, key=_ORDEM.index)


def _sinal(
    codigo: str, pergunta: str, meta: str, situacao: str, texto: str | None, **numeros: Any
) -> dict[str, Any]:
    if texto is None:
        situacao, texto = SEM_DADOS, "ainda sem volume para medir"
    return {
        "codigo": codigo,
        "pergunta": pergunta,
        "situacao": situacao,
        "texto": texto,
        "meta": meta,
        "numeros": numeros,
    }


def _api(t: dict[str, Any]) -> dict[str, Any]:
    r = (t.get("http") or {}).get("recentes") or {}
    n = r.get("n", 0)
    situacao, texto = SEM_DADOS, None
    if n >= MIN_REQUISICOES:
        situacao = _pior(_menor_melhor(r["p95_ms"], 500, 2000), _menor_melhor(r["erros_pct"], 0, 1))
        texto = f"95% das respostas em até {duracao(r['p95_ms'] / 1000)}"
        texto += f", {_pct(r['erros_pct'])} com erro interno" if r["erros_pct"] else ", sem erro"
    meta = "95% em até 500 ms e nenhum erro interno"
    return _sinal("api", "A API responde rápido?", meta, situacao, texto, **r)


def _autonomia(t: dict[str, Any]) -> dict[str, Any]:
    pct = t["esteira"]["sem_intervencao_pct"]
    total = sum(m["processados"] for m in t["motores"])
    situacao, texto = SEM_DADOS, None
    if pct is not None and total >= MIN_CAPTURAS:
        situacao = _maior_melhor(pct, 95, 80)
        texto = f"{_pct(pct)} das capturas viraram ficha sem ninguém mexer"
    return _sinal(
        "autonomia",
        "A esteira anda sozinha?",
        "95% das capturas sem intervenção",
        situacao,
        texto,
        sem_intervencao_pct=pct,
        capturas=total,
    )


def _prontidao(t: dict[str, Any]) -> dict[str, Any]:
    e = t["esteira"]
    p95 = e["latencia_p95_seconds"] if e["latencia_de"] >= MIN_CAPTURAS else None
    parado = e["mais_antigo_seconds"] if e["na_fila"] else 0
    situacao, texto = SEM_DADOS, None
    if p95 is not None or parado:
        situacao = _menor_melhor(max(p95 or 0, parado), 60, 600)
        texto = (
            f"95% das capturas prontas em até {duracao(p95)}"
            if p95 is not None
            else "há capturas na fila"
        )
        if parado > 60:
            texto += f"; a mais antiga espera há {duracao(parado)}"
    return _sinal(
        "prontidao",
        "A captura vira ficha logo?",
        "95% em até 1 minuto",
        situacao,
        texto,
        p95_seconds=p95,
        capturas=e["latencia_de"],
        na_fila=e["na_fila"],
        mais_antigo_seconds=parado,
    )


def _aproveitamento(t: dict[str, Any]) -> dict[str, Any]:
    total = sum(m["processados"] for m in t["motores"])
    iguais = sum(m["sem_mudanca"] for m in t["motores"])
    situacao, texto, pct = SEM_DADOS, None, None
    if total >= MIN_CAPTURAS:
        pct = round(100 * (total - iguais) / total, 1)
        # Recapturar sem novidade gasta robô, mas não prejudica quem lê: não passa de amarelo.
        situacao = VERDE if pct >= 20 else AMARELO
        texto = f"{_pct(pct)} das capturas trouxeram novidade"
    return _sinal(
        "aproveitamento",
        "Os robôs trabalham à toa?",
        "20% das capturas com novidade",
        situacao,
        texto,
        com_novidade_pct=pct,
        capturas=total,
    )


def _pedidos(t: dict[str, Any]) -> dict[str, Any]:
    p = t["pedidos"]
    a = p.get("atendidos") or {}
    mais_antigo = max((f["mais_antigo_seconds"] for f in p.get("filas", [])), default=0)
    situacao, texto = SEM_DADOS, None
    if a.get("fechados", 0) >= MIN_PEDIDOS:
        situacao = _maior_melhor(100 * a["taxa"], 90, 70)
        texto = f"{_pct(100 * a['taxa'])} dos pedidos atendidos"
        if a["mediana_seconds"] is not None:
            texto += f", metade em até {duracao(a['mediana_seconds'])}"
    if mais_antigo > 86_400:
        situacao = _pior(situacao, AMARELO)
        espera = f"há pedido esperando há {duracao(mais_antigo)}"
        texto = f"{texto}; {espera}" if texto else espera
    return _sinal(
        "pedidos",
        "O que se pede chega?",
        "90% atendidos e nada parado há mais de 1 dia",
        situacao,
        texto,
        taxa=a.get("taxa"),
        fechados=a.get("fechados", 0),
        mediana_seconds=a.get("mediana_seconds"),
        mais_antigo_seconds=mais_antigo,
    )


def _atualidade(t: dict[str, Any]) -> dict[str, Any]:
    a = t["fichas"].get("atualidade") or {}
    total, em_dia = a.get("total", 0), a.get("em_dia", 0)
    situacao, texto, pct = SEM_DADOS, None, None
    if total:
        pct = round(100 * em_dia / total, 1)
        situacao = _maior_melhor(pct, 80, 50)
        quantos = f"{total} processos acompanhados" if total > 1 else "1 processo acompanhado"
        texto = f"{_pct(pct)} em dia, de {quantos}"
    else:  # não falta volume: ninguém pediu para acompanhar nada (D-354)
        texto = "nenhum processo em Manter atualizado"
    return _sinal(
        "atualidade",
        "O que se acompanha está em dia?",
        "80% dos processos de Manter atualizado vistos no prazo da regra de cada um",
        situacao,
        texto,
        em_dia_pct=pct,
        fichas=total,
    )


_FRASES = {
    VERDE: "Serviço eficiente",
    AMARELO: "Serviço funcionando, com ponto a melhorar",
    VERMELHO: "Serviço precisa de atenção",
    SEM_DADOS: "Ainda sem volume para medir a eficiência",
}


def avaliar(t: dict[str, Any]) -> dict[str, Any]:
    """Semáforo do serviço: o pior sinal medido dá a cor; sem volume, o sinal não opina."""
    sinais = [f(t) for f in (_api, _autonomia, _prontidao, _aproveitamento, _pedidos, _atualidade)]
    situacao = _pior(*(s["situacao"] for s in sinais))
    # Com problema, a frase diz qual; sem problema, mostra o que sustenta o verde.
    citados = [s for s in sinais if s["situacao"] == situacao and situacao != SEM_DADOS]
    frase = _FRASES[situacao]
    if citados:
        frase += ": " + "; ".join(s["texto"] for s in citados[:3])
    return {"situacao": situacao, "frase": frase + ".", "sinais": sinais}


def linhas(e: dict[str, Any]) -> list[str]:
    """Em Markdown, para o agente e para o topo da telemetria."""
    saida = [f"**{BOLAS[e['situacao']]} {e['frase']}**", ""]
    saida += [
        f"- {BOLAS[s['situacao']]} {s['pergunta']} {s['texto'][:1].upper()}{s['texto'][1:]}."
        + ("" if s["situacao"] in (VERDE, SEM_DADOS) else f" Meta: {s['meta']}.")
        for s in e["sinais"]
    ]
    return saida
