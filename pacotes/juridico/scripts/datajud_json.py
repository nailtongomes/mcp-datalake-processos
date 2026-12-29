"""Resposta da API pública do DataJud (CNJ): capa e andamentos, sem nome de parte.

Forma: o ``hits`` da resposta (``{"total", "hits": [{"_source": {...}}]}``), a resposta inteira, a
lista de ``hits`` ou um ``_source`` só. Cada ``_source`` é o processo num grau (``G1``, ``G2``,
``JE``, ``TR``...): ``numeroProcesso``, ``tribunal``, ``dataAjuizamento`` (``20261211180330``),
``classe``, ``assuntos``, ``orgaoJulgador``, ``nivelSigilo`` e ``movimentos``.

- A capa é a do grau que andou por último, com os assuntos de todos e a distribuição mais antiga.
  Quando o processo muda de grau, a consolidação guarda a capa anterior como outra instância.
- O andamento junta o nome da tabela do CNJ com os complementos: ``Conclusão para despacho``,
  ``Distribuição (sorteio)``, ``Audiência de Instrução designada``. Nome que só faz sentido dentro
  da árvore do CNJ sai por extenso, pelo código: ``Antecipação de tutela`` é a concessão no 332 e a
  negativa no 785; ``Confirmada`` é a citação no 12288 e a intimação no 12266; ``Conclusão`` no
  15101 é o cancelamento dela. A tabela é a do CNJ (SGT), só com os códigos que enganam sozinhos.
- Código novo costuma vir sem nome: sai pela tabela ou, fora dela, com o número. Nada se perde.
- O ``id`` do andamento sai do texto da origem, e não do corrigido: corrigir um texto não cria
  andamento novo.
- Complemento que devia ser número, data ou nome (``classe_nova``, ``data``) é ignorado: a API
  traduz o número pela tabela errada (``Decurso de Prazo (cancelada)``).
- O ``Z`` das horas é ignorado: o CNJ publica a hora local do tribunal com ele.
- ``nivelSigilo`` maior que zero vira segredo de justiça. Zero não diz nada: a API pública já
  deixa os sigilosos de fora.

A fonte é ``datajud``, declarada complementar no pacote (D-135): preenche o que falta e traz
andamento novo, sem disputar com a captura do tribunal.
"""

import hashlib
import json
import re

TIPO = "captura"
VERSAO = 2
FORMATOS = ("json",)

_CNJ = re.compile(r"^(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})$")
_DATA_HORA = re.compile(r"^(\d{4})-?(\d{2})-?(\d{2})(?:[T ]?(\d{2}):?(\d{2}):?(\d{2}))?")
# O que a versão 1 já escrevia por extenso: entra no ``id``, que não pode mudar.
_NOME_DO_ID = {
    "245": "Arquivamento provisório",
    "246": "Arquivamento definitivo",
    "898": "Suspensão do processo por decisão judicial",
}
# Folhas da tabela de movimentos do CNJ cujo nome engana ou não diz nada sozinho, por ramo.
_RAMOS = {
    "{}": {
        "245": "Arquivamento provisório",
        "246": "Arquivamento definitivo",
        # Decisões
        "332": "Concedida a antecipação de tutela",
        "889": "Concedida em parte a antecipação de tutela",
        "785": "Não concedida a antecipação de tutela",
        "347": "Revogada a antecipação de tutela",
        "339": "Concedida a medida liminar",
        "892": "Concedida em parte a medida liminar",
        "792": "Não concedida a medida liminar",
        "348": "Revogada a medida liminar",
        "787": "Concedida a gratuidade da justiça",
        "11024": "Concedida a assistência judiciária gratuita",
        "15103": "Concedida em parte a gratuidade da justiça",
        "334": "Não concedida a gratuidade da justiça",
        "349": "Revogada a gratuidade da justiça",
        "11423": "Concedida a medida protetiva",
        "11424": "Concedida em parte a medida protetiva",
        "11425": "Não concedida a medida protetiva",
        "11426": "Revogada a medida protetiva",
        "15486": "Concedida a medida protetiva da Lei Maria da Penha",
        "15487": "Concedida em parte a medida protetiva da Lei Maria da Penha",
        "15488": "Não concedida a medida protetiva da Lei Maria da Penha",
        "15489": "Revogada a medida protetiva da Lei Maria da Penha",
        "14682": "Concedida a medida cautelar diversa da prisão",
        "14683": "Revogada a medida cautelar diversa da prisão",
        "818": "Concedida a liberdade provisória",
        "12146": "Não concedida a liberdade provisória",
        "12148": "Concedida a prisão domiciliar",
        "128": "Revogada a prisão",
        "353": "Decretada a prisão preventiva",
        "352": "Decretada a prisão temporária",
        "354": "Decretada a prisão civil por alimentos",
        "381": "Concedido efeito suspensivo ao recurso",
        "383": "Concedido efeito suspensivo à impugnação ao cumprimento de sentença",
        "945": "Revogada a decisão anterior",
        "11002": "Revogada a suspensão do processo",
        "12444": "Deferido o pedido",
        "15086": "Deferido em parte o pedido",
        "12455": "Indeferido o pedido",
        "335": "Acolhida a exceção de pré-executividade",
        "15366": "Acolhida em parte a exceção de pré-executividade",
        "788": "Rejeitada a exceção de pré-executividade",
        "371": "Acolhida a exceção de incompetência",
        "374": "Rejeitada a exceção de incompetência",
        "941": "Declarada a incompetência",
        "12150": "Declarado o impedimento",
        "269": "Declarado o impedimento ou a suspeição",
        "12151": "Declarada a suspeição",
        "14232": "Acolhida a impugnação ao cumprimento de sentença",
        "14234": "Acolhida em parte a impugnação ao cumprimento de sentença",
        "14233": "Não acolhida a impugnação ao cumprimento de sentença",
        "14235": "Rejeitada a impugnação ao cumprimento de sentença",
        "377": "Homologado o acordo em execução ou em cumprimento de sentença",
        "944": "Desistência do recurso (homologação)",
        "12467": "Desistência de pedido (homologação)",
        "175": "Prisão em flagrante (homologação)",
        "15589": "Homologação de cálculos",
        "15409": "Não conhecimento de embargos de declaração",
        "15408": "Não conhecimento de embargos de declaração",
        "266": "Convertido o julgamento em diligência",
        "11022": "Convertido o julgamento em diligência",
        # Denúncia e recursos
        "391": "Recebida a denúncia",
        "402": "Rejeitada a denúncia",
        "388": "Recebido o aditamento da denúncia",
        "393": "Recebida a queixa",
        "404": "Rejeitada a queixa",
        "12261": "Recebida a emenda à inicial",
        "12262": "Recebida a emenda à inicial",
        "1060": "Recebido o recurso interposto",
        "394": "Recebido o recurso interposto (com efeito suspensivo)",
        "1059": "Recebido o recurso interposto (sem efeito suspensivo)",
        "804": "Não recebido o recurso",
        "429": "Admitido o recurso extraordinário",
        "430": "Admitido o recurso especial",
        "431": "Admitido o recurso de revista",
        "432": "Não admitido o recurso extraordinário",
        "433": "Não admitido o recurso especial",
        "434": "Não admitido o recurso de revista",
        "12427": "Não admitido o agravo em recurso especial",
        # Determinações: mandar fazer não é ter feito
        "15216": "Determinada a citação",
        "12430": "Determinado o arquivamento",
        "12474": "Determinada a distribuição",
        "12255": "Determinada a redistribuição por prevenção",
        "12472": "Determinada a devolução dos autos à origem",
        "15085": "Determinada a emenda à inicial",
        "12457": "Determinada a expedição de precatório ou RPV",
        "11382": "Determinado o bloqueio, a penhora ou o arresto",
        "12040": "Determinada a indisponibilidade de bens",
        "1015": "Determinada a suspensão do processo",
        # Julgamentos
        "442": "Concedida a segurança",
        "450": "Concedida em parte a segurança",
        "446": "Denegada a segurança",
        "443": "Concedido o habeas corpus",
        "451": "Concedido em parte o habeas corpus",
        "447": "Denegado o habeas corpus",
        # Secretaria
        "15417": "Migrada a tramitação do processo (mudança de sistema eletrônico)",
        "15101": "Cancelada a conclusão",
        "12290": "Cancelado o documento expedido",
        "12291": "Cancelada a movimentação processual",
        "12270": "Desentranhado o documento",
        "12271": "Desentranhada a petição",
        "106": "Mandado devolvido",
        "112": "Ofício devolvido",
        "985": "Mandado recebido pelo oficial de justiça",
        "987": "Ofício recebido pelo oficial de justiça",
        "12265": "Expedida/certificada a intimação eletrônica",
        "12266": "Confirmada a intimação eletrônica",
        "12267": "Intimação em audiência",
        "12268": "Intimação em secretaria",
        "15547": "Erro ou falha na intimação eletrônica",
        "12282": "Expedida/certificada a comunicação eletrônica",
        "12283": "Confirmada a comunicação eletrônica",
        "12285": "Citação em secretaria ou por comparecimento espontâneo",
        "12287": "Expedida/certificada a citação eletrônica",
        "12288": "Confirmada a citação eletrônica",
        "15246": "Ausência de confirmação de citação eletrônica",
        "15548": "Citação frustrada (erro ou falha na citação eletrônica)",
        "15727": "Citação frustrada (não realizada)",
        "12115": "Incluído em pauta para julgamento de mérito",
        "12116": "Incluído em pauta de sessão virtual para julgamento de mérito",
        "12311": "Pedido de inclusão em pauta",
        "12313": "Pedido de inclusão em pauta de sessão virtual",
        "12529": "Decisão de juiz leigo",
    },
    "Nomeação de {}": {
        "12301": "advogado voluntário",
        "12302": "curador",
        "12303": "defensor dativo",
        "12304": "intérprete ou tradutor",
        "12305": "outros auxiliares da justiça",
        "12306": "perito",
    },
    "Suspensão do processo: {}": {
        "272": "depende do julgamento de outra causa",
        "960": "conflito de competência",
        "11012": "conflito de competência",
        "270": "convenção das partes",
        "11013": "convenção das partes",
        "277": "acordo para satisfazer a obrigação em execução ou cumprimento de sentença",
        "11014": "convenção das partes para cumprimento voluntário da obrigação",
        "271": "exceção de incompetência, suspeição ou impedimento",
        "11015": "exceção de incompetência, suspeição ou impedimento",
        "276": "execução frustrada",
        "275": "força maior",
        "279": "incidente de insanidade mental",
        "11017": "incidente de insanidade mental",
        "12098": "incidente de resolução de demandas repetitivas",
        "15415": "incidente de resolução de demandas repetitivas do TST",
        "268": "morte ou perda da capacidade",
        "14971": "ação de controle concentrado de constitucionalidade",
        "14970": "controvérsia",
        "12100": "decisão do Presidente do STF (SIRDR)",
        "12099": "decisão do Presidente do STJ (SIRDR)",
        "15247": "expedição de precatório",
        "15248": "expedição de RPV",
        "14969": "grupo de representativos",
        "14968": "incidente de assunção de competência",
        "14973": "tema repetitivo do TST",
        "12259": "prescrição intercorrente (art. 921, § 4º, do CPC)",
        "278": "recebimento de embargos à execução",
        "11018": "recebimento de embargos à execução",
        "11975": "tema repetitivo do STJ",
        "265": "tema de repercussão geral do STF",
        "263": "réu revel citado por edital",
        "15238": "homologação de acordo ou transação",
        "15413": "ação coletiva",
    },
    "Extinção sem resolução do mérito: {}": {
        "458": "abandono da causa",
        "464": "ação intransmissível",
        "461": "ausência das condições da ação",
        "11381": "ausência de citação de sucessores do réu falecido",
        "459": "ausência de pressupostos processuais",
        "14848": "ausência de requerimento administrativo prévio",
        "11376": "ausência do autor à audiência",
        "473": "ausência do reclamante (arquivamento)",
        "472": "sumaríssimo, art. 852-B, § 1º, da CLT (arquivamento)",
        "11380": "autor falecido e sem habilitação de sucessores",
        "12298": "cancelamento de dívida ativa",
        "465": "confusão entre autor e réu",
        "12256": "continência",
        "462": "convenção de arbitragem",
        "463": "desistência",
        "11374": "devedor não encontrado",
        "11377": "inadmissibilidade do procedimento sumaríssimo",
        "11379": "incompetência em razão da pessoa",
        "11378": "incompetência territorial",
        "454": "indeferimento da petição inicial",
        "11375": "inexistência de bens penhoráveis",
        "457": "paralisação por negligência das partes",
        "12325": "perda do objeto",
        "460": "perempção, litispendência ou coisa julgada",
        "12617": "renúncia",
    },
    "Extinção da punibilidade: {}": {
        "1043": "anistia, graça ou indulto",
        "12616": "composição civil dos danos",
        "1050": "cumprimento da pena",
        "11411": "cumprimento da suspensão condicional",
        "12735": "cumprimento do acordo de não persecução penal",
        "12028": "cumprimento de transação penal",
        "11879": "decadência ou perempção",
        "15322": "cumprimento de sursis",
        "1042": "morte do agente",
        "1049": "pagamento integral do débito",
        "1048": "perdão judicial",
        "11878": "prescrição",
        "1045": "prescrição, decadência ou perempção",
        "1046": "renúncia do queixoso ou perdão aceito",
    },
    "Impugnação à execução: {}": {
        "12451": "procedência",
        "12452": "procedência parcial",
        "12453": "improcedência",
    },
    "Precatório: {}": {
        "12167": "enviado ao tribunal",
        "12168": "preparado para envio",
        "12169": "pago",
        "12170": "cancelado",
        "12171": "retificado",
        "12172": "pagamento suspenso",
    },
    "RPV: {}": {
        "12174": "enviada ao tribunal ou ao ente devedor",
        "12175": "preparada para envio",
        "12176": "paga",
        "12177": "cancelada",
        "12178": "retificada",
        "12179": "pagamento suspenso",
    },
    "Conciliação {}": {
        **dict.fromkeys(("12531", "12533", "12535"), "frutífera"),
        **dict.fromkeys(("12532", "12534", "12536"), "infrutífera"),
        **dict.fromkeys(("12608", "12609", "12610"), "parcial"),
    },
    "Mediação {}": {
        "12540": "frutífera",
        "12539": "infrutífera",
        "12537": "não realizada",
        "12611": "parcial",
    },
}
_POR_EXTENSO = _NOME_DO_ID | {
    codigo: modelo.format(texto)
    for modelo, ramo in _RAMOS.items()
    for codigo, texto in ramo.items()
}
# Complementos que são número, data ou nome: o nome que a API põe neles é de outra tabela.
_SEM_TABELA = re.compile(
    r"^(?:data|destino|classe_(?:nova|anterior)|n[uú]mero_.*|nome_da_parte|baixa_definitiva"
    r"|movimento_cancelado)$"
)
_GRAU = re.compile(r"^[A-Z0-9]{1,10}$")


def _texto(valor):
    return " ".join(str(valor if valor is not None else "").split())


def _processos(d):
    """Os ``_source`` da resposta, em qualquer das formas aceitas."""
    if isinstance(d, dict) and isinstance(d.get("hits"), dict):
        d = d["hits"]
    if isinstance(d, dict) and isinstance(d.get("hits"), list):
        d = d["hits"]
    itens = d if isinstance(d, list) else [d]
    fontes = [i.get("_source", i) if isinstance(i, dict) else None for i in itens]
    return [
        f
        for f in fontes
        if isinstance(f, dict)
        and f.get("numeroProcesso")
        and isinstance(f.get("classe"), dict)
        and ("dataHoraUltimaAtualizacao" in f or "nivelSigilo" in f or "@timestamp" in f)
    ]


def reconhece(item):
    try:
        return bool(_processos(json.loads(item)))
    except ValueError:
        return False


def _cnj(valor):
    m = _CNJ.match(_texto(valor))
    return "{}-{}.{}.{}.{}.{}".format(*m.groups()) if m else None


def _data_hora(valor):
    m = _DATA_HORA.match(_texto(valor))
    if not m:
        return None
    ano, mes, dia, h, mi, s = m.groups()
    return f"{ano}-{mes}-{dia}T{h or '00'}:{mi or '00'}:{s or '00'}"


def _nome(valor):
    nome = _texto(valor.get("nome")) if isinstance(valor, dict) else ""
    return nome if len(nome) >= 2 else None


def _codigo(valor):
    codigo = _texto(valor.get("codigo")) if isinstance(valor, dict) else ""
    return codigo if re.fullmatch(r"\d{1,8}", codigo) else None


def _achatar(itens):
    """O CNJ às vezes manda a lista de assuntos dentro de outra lista."""
    for i in itens if isinstance(itens, list) else []:
        if isinstance(i, list):
            yield from _achatar(i)
        elif isinstance(i, dict):
            yield i


def _grau(p):
    grau = _texto(p.get("grau")).upper()
    return grau if _GRAU.match(grau) else None


def _montar(m, nome, complementos_da_api):
    """O nome com os complementos. ``complementos_da_api``: inclui os que não têm tabela."""
    complementos, situacao = {}, None
    for c in _achatar(m.get("complementosTabelados")):
        valor, rotulo = _nome(c), _texto(c.get("descricao"))
        if valor is None or rotulo == "dirigida_por":
            continue
        if not complementos_da_api and (_SEM_TABELA.match(rotulo) or valor == "Inválido"):
            continue
        if rotulo == "situacao_da_audiencia":
            situacao = valor
        else:
            complementos[valor] = None
    if situacao:
        nome = f"{nome if 'audi' in nome.lower() else 'Audiência ' + nome} {situacao}"
    for c in complementos:
        nome += f" {c}" if re.match(r"(?:para|em) ", c) else f" ({c})"
    return nome


def _descricao(m):
    """O texto da ficha e o que entra no ``id``, que é o da origem."""
    nome, codigo = _nome(m), _codigo(m)
    texto = _POR_EXTENSO.get(codigo, nome)
    if texto is None and codigo:
        texto = f"Movimento {codigo} da tabela do CNJ (sem nome na origem)"
    if texto is None:
        return None, None
    da_origem = _montar(m, _NOME_DO_ID.get(codigo, nome), True) if nome else f"código {codigo}"
    return _montar(m, texto, False), da_origem


def _movimentos(p):
    grau, vezes, saida = _grau(p), {}, []
    for m in _achatar(p.get("movimentos")):
        data_hora, (descricao, da_origem) = _data_hora(m.get("dataHora")), _descricao(m)
        if not data_hora or not descricao:
            continue
        base = (data_hora, da_origem.casefold(), grau or "")
        vezes[base] = vezes.get(base, 0) + 1
        texto = "|".join((*base, str(vezes[base])))
        mov = {
            "id": "m" + hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16],
            "data_hora": data_hora,
            "descricao": descricao,
        }
        if grau:
            mov["grau"] = grau
        saida.append(mov)
    return saida


def _limpo(d):
    return {k: v for k, v in d.items() if v not in (None, [], {})}


def extrai(item):
    processos = _processos(json.loads(item))
    if not processos:
        raise ValueError("esperava a resposta do DataJud: hits com _source")
    numeros = {_cnj(p["numeroProcesso"]) for p in processos}
    if len(numeros) != 1 or None in numeros:
        raise ValueError("a resposta precisa ser de um processo só, com número válido")
    numero = numeros.pop()

    lidos = [(p, _movimentos(p)) for p in processos]

    def andou(lido):
        p, movimentos = lido
        ultimo = max((m["data_hora"] for m in movimentos), default="")
        return (ultimo, _data_hora(p.get("dataHoraUltimaAtualizacao")) or "")

    lidos.sort(key=andou, reverse=True)
    atual = lidos[0][0]
    distribuicoes = [d for d in (_data_hora(p.get("dataAjuizamento")) for p, _ in lidos) if d]
    tribunal = re.sub(r"[^A-Z0-9]", "", _texto(atual.get("tribunal")).upper())
    assuntos = dict.fromkeys(
        n for p, _ in lidos for n in (_nome(a) for a in _achatar(p.get("assuntos"))) if n
    )
    capa = _limpo(
        {
            "numero": numero,
            "tribunal": tribunal if 2 <= len(tribunal) <= 10 else None,
            "classe": _nome(atual.get("classe")),
            "classe_codigo": _codigo(atual.get("classe")),
            "orgao_julgador": _nome(atual.get("orgaoJulgador")),
            "assuntos": list(assuntos),
            "grau": _grau(atual),
            "data_distribuicao": min(distribuicoes)[:10] if distribuicoes else None,
            "segredo_justica": any(
                isinstance(p.get("nivelSigilo"), int) and p["nivelSigilo"] > 0 for p, _ in lidos
            )
            or None,
            "consultado_em": _data_hora(atual.get("dataHoraUltimaAtualizacao")),
        }
    )
    fragmentos = []
    if capa.get("classe") or (capa.get("tribunal") and capa.get("assuntos")):
        fragmentos.append({"tipo": "capa", "fonte": "datajud", "dados": capa})
    unicos = {m["id"]: m for _, movimentos in lidos for m in movimentos}
    if unicos:
        ordenados = sorted(unicos.values(), key=lambda m: (m["data_hora"], m["id"]))
        dados = {"numero_processo": numero, "movimentos": ordenados}
        fragmentos.append({"tipo": "movimentacao", "fonte": "datajud", "dados": dados})
    if not fragmentos:
        raise ValueError("nada aproveitável na resposta do DataJud")
    return {"fragmentos": fragmentos}
