"""Tabelas (SQLAlchemy Core). Mudança aqui exige migration nova (D-02)."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    ColumnClause,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    TextClause,
    UniqueConstraint,
    literal_column,
    text,
)

from . import numero
from .compactado import JSONCompacto

metadata = MetaData()

# Corpo dos brutos, endereçado pelo conteúdo: o mesmo HTML enviado duas vezes ocupa uma linha.
# Fica separado de ``brutos`` para que a tabela consultada pelo worker continue pequena e para
# que a retenção (D-05) apague só o corpo.
conteudos = Table(
    "conteudos",
    metadata,
    Column("hash", String(64), primary_key=True),
    Column("compressao", String(8), nullable=False),  # "zlib"
    Column("tamanho", Integer, nullable=False),  # bytes originais
    Column("corpo", LargeBinary, nullable=False),
    Column("criado_em", Float, nullable=False),
)

brutos = Table(
    "brutos",
    metadata,
    Column("historico", Integer, nullable=False, server_default="0"),
    Column("rotulos_pendentes", JSON),
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave", String(300), nullable=False),
    Column("fonte", String(80), nullable=False),
    Column("entidade", String(200), nullable=False),
    Column("tipo", String(80), nullable=False),
    Column("origem", Text, nullable=True),  # URL ou descrição de onde foi extraído
    Column("motor", String(80), nullable=True),  # sugestão do robô
    Column("formato", String(8), nullable=False),  # html, json, texto
    Column("hash_bruto", String(64), nullable=False),
    Column("assinatura", String(64), nullable=False),  # assinatura de formato (D-09)
    Column("trecho", Text, nullable=False),  # início do conteúdo, para referência
    Column("tamanho", Integer, nullable=False),
    Column("metadados", JSON, nullable=True),
    Column("estado", String(16), nullable=False),
    Column("erro", Text, nullable=True),
    Column("grupo_id", Integer, ForeignKey("grupos.id"), nullable=True),
    Column("limpo_id", Integer, nullable=True),
    Column("script", String(120), nullable=True),
    Column("script_versao", Integer, nullable=True),
    Column("tentativas", Integer, nullable=False, server_default="0"),
    Column("primeira_passagem", Integer, nullable=True),  # 1: limpo sem intervenção (D-13)
    Column("repeticoes", Integer, nullable=False, server_default="0"),
    Column("reservado_ate", Float, nullable=True),
    Column("reservado_por", String(40), nullable=True),
    Column("capturado_em", Float, nullable=True),
    Column("recebido_em", Float, nullable=False),
    Column("ultimo_recebimento", Float, nullable=False),
    Column("visto_em", Float, nullable=True),  # quando o tribunal foi visto assim (D-279)
    Column("processado_em", Float, nullable=True),
    Column("corpo_descartado_em", Float, nullable=True),
    Column("robo", String(40), nullable=True),
    Column("coletor", String(80), nullable=True),  # script que trouxe (D-130)
    Column("coletor_versao", Integer, nullable=True),  # vazio: cópia alterada ou não declarada
    Column("envio", String(16), nullable=True),  # a remessa que a trouxe (D-187)
)
Index("ix_brutos_envio", brutos.c.envio, brutos.c.id, sqlite_where=brutos.c.envio.is_not(None))
Index(
    "ix_brutos_coletor",
    brutos.c.coletor,
    brutos.c.ultimo_recebimento,
    sqlite_where=brutos.c.coletor.is_not(None),
)
Index("ix_brutos_chave", brutos.c.chave, brutos.c.id)
Index("ix_brutos_modo", brutos.c.chave, brutos.c.historico, brutos.c.id)
Index("ix_brutos_estado", brutos.c.estado, brutos.c.id)
Index("ix_brutos_entidade", brutos.c.entidade)
Index("ix_brutos_grupo", brutos.c.grupo_id, brutos.c.estado)
Index("ix_brutos_hash", brutos.c.hash_bruto)
# Janelas da telemetria (últimas 24 h, 7 dias): D-41.
Index("ix_brutos_recebido", brutos.c.recebido_em)
Index("ix_brutos_processado", brutos.c.processado_em, brutos.c.estado)

# Versões limpas publicadas. Uma linha nova só quando o hash do conteúdo limpo muda (D-04).
limpos = Table(
    "limpos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave", String(300), nullable=False),
    Column("fonte", String(80), nullable=False),
    Column("entidade", String(200), nullable=False),
    Column("tipo", String(80), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("schema_versao", Integer, nullable=False),
    Column("hash_limpo", String(64), nullable=False),
    Column("script", String(120), nullable=False),
    Column("script_versao", Integer, nullable=False),
    Column("script_sha", String(64), nullable=True),
    Column("bruto_id", Integer, ForeignKey("brutos.id"), nullable=False),
    Column("referencia_em", Float),
    Column("publicado_em", Float, nullable=False),
    # Por último: é o que ocupa (D-189). Nenhuma consulta procura dentro dele: nasce compactado.
    Column("dados", JSONCompacto(ao_gravar=True), nullable=False),
    UniqueConstraint("chave", "versao", name="uq_limpos_chave_versao"),
)
# Sem ele, apagar uma captura varre a tabela inteira para conferir que nada a cita (D-303).
Index("ix_limpos_bruto", limpos.c.bruto_id)
Index("ix_limpos_publicado", limpos.c.publicado_em, limpos.c.tipo)
Index("ix_limpos_script", limpos.c.script, limpos.c.script_versao)  # o que falta reler
Index("ix_limpos_entidade", limpos.c.entidade, limpos.c.id)
Index("ix_limpos_tipo", limpos.c.tipo, limpos.c.id)

# Quem pode ler cada chave (D-11). Acúmulo: um robô que captura para outro cliente amplia a lista.
acessos = Table(
    "acessos",
    metadata,
    Column("chave", String(300), primary_key=True),
    Column("cliente", String(80), primary_key=True),
    Column("concedido_em", Float, nullable=False),
)
Index("ix_acessos_cliente", acessos.c.cliente, acessos.c.chave)

# Retrato de cada versão de script já carregada: auditoria e reprocesso reproduzível (D-08).
scripts = Table(
    "scripts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("nome", String(120), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("sha", String(64), nullable=False),
    Column("tipo", String(80), nullable=False),
    Column("pacote", String(80), nullable=False),
    Column("codigo", Text, nullable=False),
    Column("registrado_em", Float, nullable=False),
    UniqueConstraint("nome", "versao", name="uq_scripts_nome_versao"),
)

# Pendências agrupadas por formato parecido (D-09).
grupos = Table(
    "grupos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave_grupo", String(64), nullable=False, unique=True),
    Column("tipo", String(80), nullable=False),
    Column("fonte", String(80), nullable=False),
    Column("motor", String(80), nullable=True),
    Column("formato", String(8), nullable=False),
    Column("assinatura", String(64), nullable=False),
    Column("motivo", String(32), nullable=False),  # último motivo: sem_script, schema_invalido...
    Column("ultimo_erro", Text, nullable=True),
    Column("estado", String(16), nullable=False),  # aberto, resolvido
    Column("primeiro_visto", Float, nullable=False),
    Column("ultimo_visto", Float, nullable=False),
    Column("resolvido_em", Float, nullable=True),
    Column("reaberturas", Integer, nullable=False, server_default="0"),
)
Index("ix_grupos_estado", grupos.c.estado)

auditoria = Table(
    "auditoria",
    metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("quando", Float, nullable=False),
    Column("quem", String(40), nullable=False),
    Column("acao", String(40), nullable=False),
    Column("alvo", String(300), nullable=True),
    Column("detalhes", JSON, nullable=True),
)

Index("ix_auditoria_acao", auditoria.c.acao, auditoria.c.id)

# --- Camada de conhecimento (D-20, D-21) -----------------------------------------------------

# Visão consolidada materializada por entidade: lista, busca e fila de conflitos sem recalcular
# tudo a cada leitura. Recalculada a cada publicação da entidade e quando as regras mudam.
entidades = Table(
    "entidades",
    metadata,
    Column("entidade", String(200), primary_key=True),
    # O que é curto vem primeiro, e a ficha inteira por último: quem conta ou filtra não passa
    # por ela (D-189). Coluna nova entra aqui em cima.
    Column("registros", Integer, nullable=False),
    Column("conflitos", Integer, nullable=False),
    Column("regras_sha", String(16), nullable=False),
    Column("consolidado_sha", String(16), nullable=True),
    Column("atualizado_em", Float, nullable=False),
    Column("mudou_em", Float, nullable=True),  # quando o consolidado mudou de conteúdo (D-28)
    Column("ultimo_evento", String(19), nullable=True),  # data do andamento/publicação mais novo
    # D-56: quando nasceu como ficha mínima (só fonte provisória) e quando ganhou captura
    Column("minima_desde", Float, nullable=True),
    Column("enriquecida_em", Float, nullable=True),
    Column("fontes", JSON, nullable=False),
    Column("tipos", JSON, nullable=False),
    Column("resumo", JSON, nullable=True),  # D-28: o que a análise em massa lê
    Column("busca", Text, nullable=False),
    # Ficha parada fica compactada (D-210), e a guardada na base auxiliar deixa uma marca (D-303):
    # no SQL, leia com ``compactado.em_texto``.
    Column("consolidado", JSONCompacto(guardavel=True), nullable=False),
)
Index("ix_entidades_atualizado", entidades.c.atualizado_em)
Index("ix_entidades_ultimo_evento", entidades.c.ultimo_evento)
Index("ix_entidades_mudou_em", entidades.c.mudou_em)
Index("ix_entidades_descoberta", entidades.c.enriquecida_em, entidades.c.minima_desde)
# Poucos processos de cada: uma fonte veio cortada (D-171), a captura avisou que faltam páginas
# (D-109), a IA leu outro valor (D-152). O índice guarda só eles (D-189).
FONTE_INCOMPLETA = "json_type(resumo, '$.conferencia.incompletas[0]') IS NOT NULL"
CAPTURA_PARCIAL = "json_extract(resumo, '$.campos.aviso_captura') IS NOT NULL"
COM_SUGESTAO = "json_array_length(resumo, '$.sugestoes') > 0"
COM_CONFLITO = "conflitos > 0"
# O que as telas filtram dentro do resumo (D-222).
AUDIENCIA = "json_extract(resumo, '$.audiencias[0].data')"  # a mais distante do processo
# O que o número diz sozinho (D-319): ``NNNNNNN-DD.AAAA.J.TR.OOOO``.
_J_TR = "substr(entidade, 17, 4)"


def _caso(valor: str, mapa: dict[str, str]) -> str:
    return f"CASE {valor} {' '.join(f"WHEN '{k}' THEN '{v}'" for k, v in mapa.items())} END"


def _do_numero(expressao: str) -> str:
    """Só número de processo: entidade livre pode ter qualquer coisa nessas posições."""
    numero_cnj = f"entidade GLOB '{'[0-9]' * 7}-*' AND length(entidade) = 25"
    return f"CASE WHEN {numero_cnj} THEN {expressao} END"


# A capa vale mais: o recurso no STJ guarda o número do tribunal de origem.
TRIBUNAL = (
    "coalesce(upper(json_extract(resumo, '$.campos.tribunal')), "
    f"{_do_numero(_caso(_J_TR, numero.TRIBUNAIS))})"
)
UF = _do_numero(
    f"CASE WHEN {_J_TR} GLOB '4.0[1-5]' THEN {_caso('substr(entidade, 22, 2)', numero.SECOES)} "
    f"ELSE {_caso(_J_TR, numero.UFS_DO_TRIBUNAL)} END"
)
ANO = _do_numero("CAST(substr(entidade, 12, 4) AS INTEGER)")
NASCEU_EM = _do_numero(
    f"CASE WHEN {_J_TR} IN ({', '.join(f"'{x}'" for x in sorted(numero.SUPERIORES))}) THEN 3 "
    "WHEN substr(entidade, 22, 4) = '0000' OR substr(entidade, 22, 1) = '9' THEN 2 ELSE 1 END"
)
# Nada além do número: nem parte, nem capa (o tribunal o número já diz), nem andamento (D-320).
SO_NUMERO = (
    "(json_remove(json_extract(resumo, '$.campos'), '$.numero', '$.tribunal') = '{}'"
    " AND json_array_length(resumo, '$.partes') = 0 AND ultimo_evento IS NULL)"
)
# Terminou e saiu da mesa: baixado em definitivo, e ninguém desarquivou. Só a baixa não basta: a
# do tribunal devolve o processo à origem, e o arquivamento provisório volta a andar (D-291). Na
# ficha que a 0.62 ainda não refez, quem diz é a fase (D-330).
ARQUIVADO = (
    "('Arquivado' IN (json_extract(resumo, '$.indicadores.situacao.valor'),"
    " json_extract(resumo, '$.indicadores.fase.valor'))"
    " AND json_extract(resumo, '$.indicadores.arquivamento.valor') IS 'definitivo')"
)
Index("ix_entidades_com_conflito", entidades.c.entidade, sqlite_where=text(COM_CONFLITO))
Index(
    "ix_entidades_audiencia",
    text(AUDIENCIA),
    entidades.c.entidade,
    sqlite_where=text(f"{AUDIENCIA} IS NOT NULL"),
)
Index("ix_entidades_tribunal", text(TRIBUNAL), entidades.c.entidade)
Index("ix_entidades_uf", text(UF), entidades.c.entidade)
Index("ix_entidades_so_numero", entidades.c.entidade, sqlite_where=text(SO_NUMERO))
# Pôr em ordem de novidade os achados de uma busca sem abrir a linha de cada um.
Index("ix_entidades_novidade", entidades.c.entidade, entidades.c.ultimo_evento)
Index("ix_entidades_incompletas", entidades.c.entidade, sqlite_where=text(FONTE_INCOMPLETA))
Index("ix_entidades_parciais", entidades.c.entidade, sqlite_where=text(CAPTURA_PARCIAL))
Index("ix_entidades_sugestoes", entidades.c.entidade, sqlite_where=text(COM_SUGESTAO))


_COLUNA = re.compile(r"\b(resumo|entidade|ultimo_evento)\b")


def de_entidades(expressao: str, tabela: str = "entidades") -> str:
    """A mesma expressão com o nome da tabela, para a consulta que junta outra."""
    return _COLUNA.sub(rf"{tabela}.\1", expressao)


def so_os(condicao: str) -> TextClause:
    """A condição do índice parcial na consulta. Vai como texto, sem parâmetro: é assim que o
    SQLite reconhece que o índice serve."""
    return text(de_entidades(condicao))


def indexado(expressao: str) -> ColumnClause[Any]:
    """A expressão de um índice, para comparar na consulta. ``func.json_extract`` mandaria o
    caminho como parâmetro, e o SQLite leria a tabela inteira sem usar o índice (D-222)."""
    return literal_column(de_entidades(expressao))


# Etiquetas por entidade: agrupamento livre (campanha, cliente, carteira), em bloco pela API/UI
# ou já no envio do robô.
etiquetas = Table(
    "etiquetas",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("etiqueta", String(80), primary_key=True),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
)
Index("ix_etiquetas_etiqueta", etiquetas.c.etiqueta, etiquetas.c.entidade)

# O que uma ação da auditoria tirou, guardado por 30 dias para desfazer (D-253).
etiquetas_retiradas = Table(
    "etiquetas_retiradas",
    metadata,
    Column("acao", Integer, primary_key=True, autoincrement=False),
    Column("entidade", String(200), primary_key=True),
    Column("etiqueta", String(80), primary_key=True),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
)

# Visão de cliente por etiqueta: o cliente lê toda entidade com a etiqueta, inclusive as que
# ganharem a etiqueta depois (complementa o acesso por chave da D-11).
visoes = Table(
    "visoes",
    metadata,
    Column("cliente", String(80), primary_key=True),
    Column("etiqueta", String(80), primary_key=True),
    Column("criado_em", Float, nullable=False),
)
Index("ix_visoes_etiqueta", visoes.c.etiqueta)

# Decisão humana (ou de agente) sobre um campo em conflito.
resolucoes = Table(
    "resolucoes",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("campo", String(80), primary_key=True),
    Column("valor", JSON, nullable=False),
    Column("valores_vistos", JSON, nullable=False),  # formas normalizadas na hora da decisão
    Column("autor", String(40), nullable=False),
    Column("motivo", Text, nullable=True),
    Column("criado_em", Float, nullable=False),
)

# Anotações: o que se descobriu por fora (IA local, planilha do cliente, leitura humana) e se
# devolve para a ficha (D-32). Ficam separadas dos fatos das fontes: nunca sobrescrevem um
# campo de script. Versão nova do mesmo (campo, fonte, documento) aposenta a anterior.
anotacoes = Table(
    "anotacoes",
    metadata,
    Column("autor_nome", String(80)),
    Column("autor_papel", String(20)),
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entidade", String(200), nullable=False),
    Column("campo", String(80), nullable=False),
    Column("valor", JSON, nullable=False),
    Column("fonte", String(80), nullable=False),
    Column("documento", String(100), nullable=False, server_default=""),  # "" = o processo
    Column("categoria", String(40), nullable=True),  # financeiro, risco, prazo...
    Column("evidencia", Text, nullable=True),
    Column("confianca", String(20), nullable=True),
    Column("gerado_em", String(25), nullable=True),  # quando a inferência foi feita
    Column("autor", String(40), nullable=False),  # impressão do token
    Column("criado_em", Float, nullable=False),
    Column("substituida_em", Float, nullable=True),
)
Index("ix_anotacoes_entidade", anotacoes.c.entidade, anotacoes.c.substituida_em)
Index(
    "ix_anotacoes_atual",
    anotacoes.c.entidade,
    anotacoes.c.campo,
    anotacoes.c.fonte,
    anotacoes.c.documento,
    anotacoes.c.substituida_em,
)

# Endereço do processo em cada sistema: do id interno para a entidade (o robô caiu numa tela sem
# o CNJ). Derivado da coleção ``acessos`` a cada consolidação (D-31).
enderecos = Table(
    "enderecos",
    metadata,
    Column("sistema", String(60), primary_key=True),
    Column("id_interno", String(200), primary_key=True),
    Column("entidade", String(200), nullable=False),
)
Index("ix_enderecos_entidade", enderecos.c.entidade)

# Partes, advogados e buscas de cada processo (D-57): o cadastro de pessoas é a agregação por
# ``chave`` (cpf:, cnpj:, oab:), que só existe quando o documento confere. Quem vem só com
# nome fica sem chave: não se junta a ninguém, e homônimos vão para o curador decidir.
# Derivado do consolidado a cada consolidação, como ``enderecos``.
vinculos = Table(
    "vinculos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entidade", String(200), nullable=False),
    Column("papel", String(12), nullable=False),  # parte | advogado | busca
    Column("chave", String(140), nullable=True),
    Column("nome", String(300), nullable=True),
    Column("nome_norm", String(300), nullable=True),
    Column("polo", String(10), nullable=True),
    Column("documento", String(20), nullable=True),  # como veio (só dígitos), mesmo inválido
    Column("representa", String(300), nullable=True),  # advogado: nome da parte
    # OAB suplementar: a chave principal do mesmo advogado neste processo (D-109). A linha só
    # serve para achar por ela; quem conta e lista usa as linhas sem ``principal``.
    Column("principal", String(140), nullable=True),
)
Index("ix_vinculos_chave", vinculos.c.chave, vinculos.c.entidade)
Index("ix_vinculos_nome", vinculos.c.nome_norm)
Index("ix_vinculos_entidade", vinculos.c.entidade)
Index(
    "ix_vinculos_principal",
    vinculos.c.principal,
    sqlite_where=vinculos.c.principal.is_not(None),
)

# D-58: contato de pessoa (telefone, e-mail, endereço) com a origem; só ia e curador leem.
contatos = Table(
    "contatos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave", String(140), nullable=False),  # cpf:..., cnpj:..., oab:UF123
    Column("tipo", String(12), nullable=False),  # telefone | email | endereco | outro
    Column("valor", String(500), nullable=False),
    Column("valor_norm", String(500), nullable=False),  # para não repetir o mesmo contato
    Column("fonte", String(80), nullable=False),
    Column("entidade", String(200), nullable=True),  # processo onde foi achado, se houver
    Column("evidencia", Text, nullable=True),
    Column("confianca", String(20), nullable=True),
    Column("coletado_em", String(25), nullable=True),
    Column("autor", String(40), nullable=False),  # impressão do token
    Column("criado_em", Float, nullable=False),
    Column("atualizado_em", Float, nullable=False),
    UniqueConstraint("chave", "tipo", "valor_norm", "fonte", name="uq_contatos"),
)

# D-66: trilha de eventos de negócio, derivada da consolidação (e de contatos e varreduras).
# Append-only, pequena (o antes e o depois do que mudou, não a ficha) e com retenção própria:
# sobrevive ao descarte do bruto e responde "o que mudou desde ontem" sem baixar a ficha.
eventos = Table(
    "eventos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),  # cursor do feed
    Column("quando", Float, nullable=False),
    Column("tipo", String(30), nullable=False),
    Column("entidade", String(200), nullable=True),  # processo, quando o evento é de um
    Column("pessoa", String(140), nullable=True),  # cpf:, cnpj:, oab:, quando é de uma pessoa
    Column("detalhes", JSON, nullable=False),
    Column("cliente", String(80)),  # evento só deste cliente (D-108); NULL: de quem vê o processo
    Column("silencioso", Integer),  # 1: está na trilha, mas não vira webhook (D-214)
)
Index("ix_eventos_entidade", eventos.c.entidade, eventos.c.id)
Index("ix_eventos_pessoa", eventos.c.pessoa, eventos.c.id)
Index("ix_eventos_tipo", eventos.c.tipo, eventos.c.id)
Index("ix_eventos_quando", eventos.c.quando)

# Fila de pedidos aos robôs (D-35): "processo X, capa". O worker logado num sistema reserva os
# pedidos daquele sistema; a captura que chega pela esteira atende o pedido sozinha.
pedidos = Table(
    "pedidos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entidade", String(200), nullable=False),
    Column("peca", String(40), nullable=False),
    Column("alvo", String(160), nullable=False, server_default=""),  # documento:<id>
    Column("tribunal", String(8), nullable=False, server_default=""),  # J.TR do número CNJ
    Column("sistema", String(60), nullable=True),  # destino atual; NULL: qualquer do tribunal
    Column("candidatos", JSON, nullable=False),  # sistemas ainda a tentar, em ordem
    Column("descartados", JSON, nullable=False),  # sistemas que responderam "não está aqui"
    Column("rota", String(16), nullable=False),  # pedido, endereco, catalogo, aberta
    Column("estado", String(16), nullable=False),
    Column("prioridade", Integer, nullable=False, server_default="0"),
    Column("lote", String(80), nullable=True),
    Column("solicitante", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("validade_ate", Float, nullable=True),
    Column("tentativas", Integer, nullable=False, server_default="0"),
    Column("reservado_por", String(80), nullable=True),
    Column("reservado_sistema", String(60), nullable=True),
    Column("reservado_ate", Float, nullable=True),
    Column("resposta", String(20), nullable=True),  # última resposta do robô
    Column("motivo", Text, nullable=True),
    Column("atendido_em", Float, nullable=True),
    Column("atendido_por", String(300), nullable=True),  # chave da captura que atendeu
    Column("atualizado_em", Float, nullable=False),
)
Index("ix_pedidos_fila", pedidos.c.estado, pedidos.c.sistema, pedidos.c.prioridade)
Index("ix_pedidos_entidade", pedidos.c.entidade, pedidos.c.peca, pedidos.c.estado)
Index("ix_pedidos_lote", pedidos.c.lote)
Index("ix_pedidos_atendido", pedidos.c.atendido_em)  # as últimas entregas, para a previsão
Index("ix_pedidos_quem", pedidos.c.reservado_por, pedidos.c.estado)  # o que cada agente entregou

# Remessa: o que alguém mandou de uma vez, com um código para acompanhar e desfazer (D-187).
envios = Table(
    "envios",
    metadata,
    Column("codigo", String(16), primary_key=True),
    Column("nome", String(120), nullable=False),
    Column("quem", String(40), nullable=False),  # impressão do token
    Column("autor", String(80), nullable=False),  # quem é, para ler na tela
    Column("etiquetas", JSON, nullable=False),  # as que ele pôs: saem junto
    Column("criado_em", Float, nullable=False),
    Column("ultimo_em", Float, nullable=False),
    Column("desfeito_em", Float),
    Column("desfeito_por", String(80)),
)
Index("ix_envios_criado", envios.c.criado_em)

# Para onde avisar cada cliente que algo mudou (D-212). ``cursor``: o último evento já avisado.
webhooks = Table(
    "webhooks",
    metadata,
    Column("cliente", String(80), primary_key=True),
    Column("url", String(2048), nullable=False),
    Column("segredo", String(80), nullable=False),  # assina o aviso; o cliente confere
    Column("por_aviso", Integer, nullable=False),  # processos em cada chamada
    Column("cursor", Integer, nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("pausado_em", Float),
    Column("ultimo_em", Float),  # o último aviso aceito pelo mensageiro
    Column("erro", Text),  # por que o mensageiro recusou os avisos deste cliente
    Column("tenta_em", Float),
)

# O que cada agente gastou do limite do dia (D-176).
agentes_dia = Table(
    "agentes_dia",
    metadata,
    Column("agente_id", Integer, primary_key=True),
    Column("dia", String(10), primary_key=True),  # AAAA-MM-DD, horário de Brasília
    Column("tipo", String(16), primary_key=True),  # ver ``agentes_ia.GASTOS``
    Column("total", Integer, nullable=False),
)

# O limite de cada coletor e o que ele já consultou hoje (D-348).
cotas = Table(
    "cotas",
    metadata,
    Column("coletor", String(80), primary_key=True),
    Column("por_minuto", Integer),
    Column("por_dia", Integer),
    Column("dia", String(10)),  # AAAA-MM-DD, horário de Brasília
    Column("consultas", Integer, nullable=False),
)

# O fiscal de qualidade (D-324): cada processo que ele comparou com o original, e no que deu.
conferencias = Table(
    "conferencias",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("assento", String(80), nullable=False),  # agente:<nome>
    Column("entidade", String(200), nullable=False),
    Column("por", String(12), nullable=False),  # sorteado, conflito, falta
    Column("resultado", String(12), nullable=False),  # certo, defeito
    Column("nota", Text, nullable=False),
    Column("quando", Float, nullable=False),
)
Index("ix_conferencias_entidade", conferencias.c.entidade, conferencias.c.quando)
Index("ix_conferencias_quando", conferencias.c.quando)

# O caderno é do assento, e não do agente (D-325): trocar de IA não o perde. Uma linha por versão.
cadernos = Table(
    "cadernos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("assento", String(80), nullable=False),
    Column("texto", Text, nullable=False),
    Column("quem", String(80), nullable=False),
    Column("quando", Float, nullable=False),
)
Index("ix_cadernos_assento", cadernos.c.assento, cadernos.c.id)

# Fonte que ninguém deve tentar agora (D-177). ``ate`` vazio: até alguém dizer que voltou.
# A última vez que um robô ou agente procurou trabalho em cada fonte (D-181).
atendimentos = Table(
    "atendimentos",
    metadata,
    Column("fonte", String(60), primary_key=True),  # o sistema, ou o padrão do acesso (tjrn-*)
    Column("visto_em", Float, nullable=False),
    Column("quem", String(80), nullable=False),
    Column("tribunais", JSON, nullable=False),  # J.TR que esse robô atende
)
# Parsers cujas correções seguras valem sem esperar o curador (D-182). Vazia: nenhum.
aprovacoes_automaticas = Table(
    "aprovacoes_automaticas",
    metadata,
    Column("script", String(120), primary_key=True),  # "*": a esteira do fiscal (D-326)
    Column("quem", String(40), nullable=False),  # o curador que ligou
    Column("desde", Float, nullable=False),
    Column("parada_em", Float),  # o vigia desfez uma troca e desligou (D-183)
    Column("parada_por", Text),
)
pausas = Table(
    "pausas",
    metadata,
    Column("sistema", String(60), primary_key=True),
    Column("motivo", String(20), nullable=False),  # fora_do_ar, login_vencido
    Column("detalhe", Text),
    Column("falhas", Integer, nullable=False),  # seguidas: a espera cresce com elas
    Column("desde", Float, nullable=False),
    Column("ate", Float),
    Column("quem", String(80), nullable=False),
)

# Trabalho que um agente pegou só para ele, ou devolveu sem solução (D-178).
tarefas = Table(
    "tarefas",
    metadata,
    # grupo:12, fonte:pje, leitura:<CNJ>, fiscal:<critério>:<CNJ>
    Column("chave", String(160), primary_key=True),
    Column("quem", String(80), nullable=False),
    Column("ate", Float, nullable=False),
    Column("devolvida", Integer, nullable=False),  # 1: ninguém pega de novo até ``ate``
    Column("motivo", Text),
    Column("criada_em", Float, nullable=False),
)

# Manter atualizado (D-117): recaptura periódica de um processo ou de uma etiqueta.
acompanhamentos = Table(
    "acompanhamentos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alvo", String(220), nullable=False, unique=True),  # etiqueta:x ou processo:CNJ
    Column("etiqueta", String(80), nullable=True),
    Column("entidade", String(200), nullable=True),
    Column("dias", Integer, nullable=False),
    Column("pecas", JSON, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("ultima_em", Float, nullable=True),
    Column("ultimos_pedidos", Integer, nullable=True),
)

# Um processo conhecido por fonte e o que ela deve trazer dele (D-172).
controles = Table(
    "controles",
    metadata,
    Column("fonte", String(80), primary_key=True),
    Column("entidade", String(200), nullable=False, unique=True),
    Column("esperado", JSON, nullable=False),
    Column("visto", JSON, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("definido_em", Float, nullable=False),
)

# Vigia de OAB, CPF, CNPJ ou nome (D-136): quem acompanhar e quando cada coletor buscou.
vigias = Table(
    "vigias",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alvo", String(140), nullable=False),  # por:valor, para comparar
    Column("cliente", String(80), nullable=False),  # vazio: da equipe (D-144)
    Column("por", String(8), nullable=False),  # oab, cpf, cnpj, nome
    Column("papel", String(16)),  # representante; NULL: da parte (D-345)
    Column("entrega", String(12)),  # andamentos, inicial, acervo; NULL: só o que chegou (D-347)
    Column("fontes", JSON),  # onde pesquisar; NULL: todo coletor que sabe
    Column("valor", String(130), nullable=False),
    Column("etiqueta", String(80), nullable=False),  # vai em todo processo achado
    Column("dias", Integer, nullable=False),
    Column("desde", String(10), nullable=False),  # início da primeira busca, AAAA-MM-DD
    Column("buscas", JSON, nullable=False),  # onde -> {em, achados, novos, erro, historico}
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("estado", String(12), nullable=False),  # ativa, pausada, em_analise, recusada, parada
    Column("motivo", String(200)),  # por que espera o curador
    Column("teto", Integer),  # processos novos sem aprovação; NULL: sem teto
    Column("trazidos", Integer, nullable=False),  # processos novos até aqui
    Column("mudou_em", Float, nullable=False),
    Column("ate", String(10)),  # último dia de busca, AAAA-MM-DD; NULL: sem fim (D-357)
    Column("empresa", String(130)),  # razão social do CNPJ, para buscar onde só há nome (D-359)
    Column("mantida", Integer),  # 1: a equipe manteve, mesmo sem acesso do cliente (D-357)
    Column("unica_em", Float),  # pedida para rodar uma vez, e quando; NULL: repete (D-364)
    UniqueConstraint("cliente", "alvo", name="uq_vigias_cliente_alvo"),
)
# O que cada busca de acervo trouxe (D-362): a situação dita pela fonte, e quando cada um apareceu,
# mudou ou sumiu.
acervo = Table(
    "acervo",
    metadata,
    Column("vigia", Integer, primary_key=True, autoincrement=False),
    Column("onde", String(80), primary_key=True),
    Column("numero", String(200), primary_key=True),
    Column("situacao", String(10)),  # ativo, encerrado; NULL: a fonte não disse
    Column("base", String(160)),  # o que a fonte escreveu
    Column("ultimo_movimento", String(10)),
    Column("entrou_em", Float),  # NULL: já estava na primeira busca
    Column("mudou_em", Float),  # de ativo para encerrado, ou o contrário
    Column("saiu_em", Float),  # a busca completa não o trouxe mais
)

# Sinais de melhoria (D-42): quem consome (agente, pessoa, robô) diz o que está errado ou falta.
# O texto pode citar dados do processo; por isso só as contagens vão para a telemetria pública.
sinais = Table(
    "sinais",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("categoria", String(20), nullable=False),
    Column("texto", Text, nullable=False),
    Column("entidade", String(200), nullable=True),
    Column("chave", String(300), nullable=True),
    Column("contexto", JSON, nullable=True),
    Column("autor", String(40), nullable=False),  # impressão do token
    Column("papel", String(16), nullable=False),
    Column("estado", String(16), nullable=False),  # aberto, resolvido
    Column("criado_em", Float, nullable=False),
    Column("resolvido_em", Float, nullable=True),
    Column("resolucao", Text, nullable=True),
)
Index("ix_sinais_estado", sinais.c.estado, sinais.c.id)

# Propostas de script (D-48): código enviado por quem processou pendências por fora, avaliado
# contra fixtures, pendências e capturas guardadas antes de o curador aprovar.
propostas = Table(
    "propostas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("nome", String(120), nullable=False),
    Column("tipo", String(80), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("sha", String(64), nullable=False),
    Column("codigo", Text, nullable=False),
    Column("grupo_id", Integer, nullable=True),
    Column("autor", String(40), nullable=False),
    Column("estado", String(16), nullable=False),  # avaliada, aprovada, recusada
    Column("avaliacao", JSON, nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("decidido_em", Float, nullable=True),
    Column("decidido_por", String(40), nullable=True),
    Column("motivo", Text, nullable=True),
)
Index("ix_propostas_estado", propostas.c.estado, propostas.c.id)

trilha_sinais = Table(
    "trilha_sinais",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("sinal_id", Integer, ForeignKey("sinais.id"), nullable=False),
    Column("quando", Float, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("fase", String(30), nullable=False),
    Column("nota", Text),
    Column("resposta", Text),
    Column("grupo_id", Integer, ForeignKey("grupos.id")),
    Column("proposta_id", Integer, ForeignKey("propostas.id")),
    Column("responsavel", String(80)),
    Column("dono", String(64)),
)
Index("ix_trilha_sinal", trilha_sinais.c.sinal_id, trilha_sinais.c.id)

# Quantas vezes cada acesso chamou cada rota ou ferramenta, por dia (D-241). Só contagem.
usos = Table(
    "usos",
    metadata,
    Column("dia", String(10), primary_key=True),  # AAAA-MM-DD, horário de Brasília
    Column("token", String(20), primary_key=True),  # a impressão, nunca o token
    Column("canal", String(4), primary_key=True),  # api, mcp
    Column("nome", String(200), primary_key=True),  # GET /v1/entidades/{entidade}, ou a ferramenta
    Column("quem", String(100), nullable=False),
    Column("n", Integer, nullable=False),
    Column("erros", Integer, nullable=False),
)

# Ferramenta que o dono tirou do MCP desta instalação (D-351).
fora_do_mcp = Table(
    "fora_do_mcp",
    metadata,
    Column("nome", String(80), primary_key=True),
    Column("desde", Float, nullable=False),
    Column("por", String(100), nullable=False),
)

# Aviso de Hoje com que o curador aceita conviver (D-356).
aceitos = Table(
    "aceitos",
    metadata,
    Column("tipo", String(100), primary_key=True),  # conflitos, ou configuracao.<código>
    Column("total", Integer, nullable=False),  # quantos havia ao aceitar
    Column("desde", Float, nullable=False),
    Column("por", String(100), nullable=False),
)

# Cliente travado por extração em lote, ou com a trava desligada (D-247).
travas = Table(
    "travas",
    metadata,
    Column("cliente", String(80), primary_key=True),
    Column("desligada", Integer, nullable=False),  # 1: o curador disse que é uso normal
    Column("desde", Float),  # NULL: não está travado
    Column("motivo", String(20)),  # extracao; até a 0.55.0, também insistencia
    Column("detalhes", String(300)),
)

referencias = Table(
    "referencias",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("bruto_id", Integer, nullable=False),
    Column("fonte", String(80), nullable=False),
    Column("tipo", String(80), nullable=False),
    Column("formato", String(8), nullable=False),
    Column("script", String(120), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("amostra", JSON, nullable=False),
)
compartilhamentos = Table(
    "compartilhamentos",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("digest", String(64), nullable=False, unique=True),
    Column("cliente", String(80), nullable=False),
    Column("solicitar", Integer, nullable=False),  # 0 não, 1 com revisão, 2 direto (D-104)
    Column("expira", Integer, nullable=False),
    Column("revogado", Integer, nullable=False),
    Column("nome", String(80)),  # de quem é a chave: "ERP", "Claude da Ana"
    # Acesso de um agente da equipe, e não de cliente (D-176): permissões, fontes e limite.
    Column("agente", JSON),
    Column("contribuir", Integer),  # 1: o software do cliente também manda dados (D-232)
    Column("etiqueta", String(80)),  # marca o que entra por este acesso; NULL: nenhuma (D-234)
)
# Aplicativos conectados por OAuth (D-140). Cada linha pende de um compartilhamento: revogado ou
# vencido ele, nenhuma entra. Só resumos (SHA-256) dos segredos.
conexoes = Table(
    "conexoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("compartilhamento_id", Integer, nullable=False),
    Column("aplicativo", String(80), nullable=False),  # como o aplicativo se apresentou
    Column("destino", String(200), nullable=False),  # para onde o acesso foi entregue
    Column("client_id", String(64), nullable=False),  # resumo
    Column("sal", String(64), nullable=False),  # de onde saem os próximos segredos
    Column("codigo", String(64), unique=True),  # uso único; NULL depois da troca
    Column("desafio", String(128)),  # PKCE S256
    Column("retorno", String(500)),
    Column("codigo_expira", Float),
    Column("acesso", String(64), unique=True),
    Column("acesso_expira", Float),
    Column("renovacao", String(64), unique=True),
    Column("renovacao_anterior", String(64), unique=True),
    Column("criada_em", Float, nullable=False),
    Column("renovada_em", Float),
)
Index("ix_conexoes_compartilhamento", conexoes.c.compartilhamento_id)
solicitacoes = Table(
    "solicitacoes",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("cliente", String(80), nullable=False),
    Column("numero", String(25), nullable=False),
    Column("publicacao", JSON),
    Column("estado", String(20), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("pedido_id", Integer),
    Column("aberta", String(120), unique=True),
    Column("peca", String(40)),  # NULL: pedido da 0.5.0, a peça sai na triagem
    Column("excedente", Integer, nullable=False, server_default="0"),  # 1: só o curador aprova
    Column(
        "etiqueta", String(80)
    ),  # a do acesso que pediu, posta quando o pedido é aprovado (D-234)
)
# O formato de saída de cada cliente (D-105): um JSON Schema por cliente, nunca código.
modelos = Table(
    "modelos",
    metadata,
    Column("cliente", String(80), primary_key=True),
    Column("esquema", JSON, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("atualizado_em", Float, nullable=False),
)

# Coletores: scripts que buscam dados numa fonte e rodam na máquina de quem usa (D-121). O
# serviço guarda, mostra e entrega; nunca executa. Uma linha por versão.
coletores = Table(
    "coletores",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("nome", String(80), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("descricao", Text, nullable=False),
    Column("fonte", String(80), nullable=True),
    Column("acesso", String(8), nullable=False),  # publica, privada
    Column("arquivo", String(100), nullable=False),  # nome do arquivo, com a extensão
    Column("uso", Text, nullable=True),  # linha de comando de exemplo
    Column("variaveis", JSON, nullable=False),  # só os nomes; os valores ficam no .env local
    Column("codigo", Text, nullable=False),
    Column("sha", String(64), nullable=False),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("aprovado_em", Float, nullable=True),
    Column("aprovado_por", String(40), nullable=True),
    Column("arquivado", Integer, nullable=False, server_default="0"),
    # Uma por nome, e é escolha do curador: voltar atrás é só mudar esta marca (D-128).
    Column("em_uso", Integer, nullable=False, server_default="0"),
    Column("digital", String(12), nullable=False, server_default=""),  # quem rodou o quê
    Column("pecas", JSON, nullable=True),  # peças de pedido que ele traz (D-131)
    Column("sistemas", JSON, nullable=True),  # vazio: qualquer sistema
    Column("comando", Text, nullable=True),  # com {numero} ou {numeros}, {pecas} e {alvo}
    Column("teste", JSON, nullable=True),  # resultado da amostra enviada junto, sem o conteúdo
    Column("buscas", JSON, nullable=True),  # oab, cpf, cnpj ou nome -> comando (D-136)
    UniqueConstraint("nome", "versao", name="uq_coletores_nome_versao"),
)

# Roteiros: como usar um ou mais coletores na prática (D-127). Texto, uma linha por versão.
roteiros = Table(
    "roteiros",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("nome", String(80), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("titulo", String(200), nullable=False),
    Column("coletores", JSON, nullable=False),
    Column("fonte", String(80), nullable=True),
    Column("texto", Text, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("aprovado_em", Float, nullable=True),
    Column("aprovado_por", String(40), nullable=True),
    Column("arquivado", Integer, nullable=False, server_default="0"),
    Column("em_uso", Integer, nullable=False, server_default="0"),
    UniqueConstraint("nome", "versao", name="uq_roteiros_nome_versao"),
)

# Regras de indicador trocadas em produção (D-125). Sem linha ativa, vale a do pacote.
regras_indicadores = Table(
    "regras_indicadores",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("indicador", String(80), nullable=False),
    Column("versao", Integer, nullable=False),
    Column("definicao", JSON, nullable=False),  # {"regras": [...], "escolha": ...}
    Column("estado", String(12), nullable=False),  # rascunho, ativa, substituida, recusada
    Column("motivo", Text, nullable=False),
    Column("avaliacao", JSON, nullable=True),  # o que mudaria nas fichas, medido na proposta
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("decidido_em", Float, nullable=True),
    Column("decidido_por", String(40), nullable=True),
    UniqueConstraint("indicador", "versao", name="uq_regras_indicador_versao"),
)

# Link do dia para o ambiente de desenvolvimento baixar amostras (D-120).
links_amostras = Table(
    "links_amostras",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("digest", String(64), nullable=False, unique=True),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("expira", Float, nullable=False),
    Column("revogado", Integer, nullable=False, server_default="0"),
    Column("usos", Integer, nullable=False, server_default="0"),
    Column("ultimo_uso", Float, nullable=True),
)

# Fichas que a releitura com parser novo não atualizou sozinha (D-149). Uma linha por processo,
# da última biblioteca que o leu; some quando a ficha fica em dia.
releituras = Table(
    "releituras",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("leitura", String(64), nullable=False),  # os scripts com que foi lida
    Column("estado", String(12), nullable=False),  # espera, mantida, sem_captura, anterior
    Column("perdas", JSON, nullable=False),  # o que sairia, até MAX_DIFERENCAS
    Column("total", Integer, nullable=False),  # quantas perdas são ao todo
    Column("pecas", JSON, nullable=False),  # o que pedir de novo aos robôs
    Column("criado_em", Float, nullable=False),
)

# Processos ligados (D-159): o que a ficha de ``entidade`` diz de ``ligado``. Refeita a cada
# consolidação; lida nos dois sentidos.
ligacoes = Table(
    "ligacoes",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("ligado", String(200), primary_key=True),
    Column("relacao", String(20), nullable=False),
    Column("tipo", String(120), nullable=True),
    Column("certeza", String(8), nullable=False),  # fonte | texto
    Column("fonte", String(80), nullable=True),
    Column("trecho", Text, nullable=True),
)
Index("ix_ligacoes_ligado", ligacoes.c.ligado)

# O que a equipe disse sobre um par (D-226): vale mais que ``ligacoes`` e não é refeito. Uma linha
# por par, com o menor número em ``entidade``; ``relacao``: o que ``ligado`` é dele, ou "separado".
ligacoes_decididas = Table(
    "ligacoes_decididas",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("ligado", String(200), primary_key=True),
    Column("relacao", String(20), nullable=False),
    Column("motivo", Text, nullable=True),
    Column("autor", String(40), nullable=False),  # impressão do token
    Column("decidido_em", Float, nullable=False),
)
Index("ix_ligacoes_decididas_ligado", ligacoes_decididas.c.ligado)

# O que falta em cada ficha (D-116, D-201), refeito a cada consolidação: contar a base inteira não
# abre ficha nenhuma. ``peca``: a que ainda pode trazer o dado; nula, quem podia já foi consultado.
# ``codigo`` "minima" marca a ficha que só tem a descoberta.
lacunas = Table(
    "lacunas",
    metadata,
    Column("codigo", String(40), primary_key=True),
    Column("entidade", String(200), primary_key=True),
    Column("peca", String(40), nullable=True),
    sqlite_with_rowid=False,
)
Index("ix_lacunas_entidade", lacunas.c.entidade)

# Busca dentro dos textos (D-158): o número da linha no índice ``textos_fts`` (FTS5, migration
# 0018), que guarda só as palavras. O texto continua num lugar só.
textos = Table(
    "textos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entidade", String(200), nullable=False, unique=True),
    Column("sha", String(16), nullable=False),
)

# O trabalho feito para um cliente (D-264): a lista de processos é a etiqueta ``projeto_<nome>``.
trabalhos = Table(
    "trabalhos",
    metadata,
    Column("nome", String(60), primary_key=True),
    Column("cliente", String(120), nullable=True),  # para quem; é só um nome, não dá acesso
    Column("perguntas", JSON, nullable=False),  # nomes, na ordem
    Column("colunas", JSON, nullable=False),  # os dados da ficha que vão na planilha
    Column("titulos", JSON, nullable=False),  # como o cliente chama cada coluna
    Column("dias", Integer, nullable=False),  # captura mais velha que isso: refazer
    Column("encerrado", Boolean, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
)
# A pergunta serve a qualquer trabalho. Mudou o texto? As respostas antigas ficam "a rever".
perguntas = Table(
    "perguntas",
    metadata,
    Column("nome", String(60), primary_key=True),
    Column("dados", JSON, nullable=False),  # texto, tipo, opcoes, le, usa, na_ficha
    Column("autor", String(40), nullable=False),
    Column("mudou_em", Float, nullable=False),
)
# Uma por processo e pergunta. ``marca``: do que ela saiu (pergunta, dado lido, respostas usadas).
respostas = Table(
    "respostas",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("pergunta", String(60), primary_key=True),
    Column("marca", String(16), nullable=False),
    Column("confianca", String(20), nullable=True),
    Column("fonte", String(80), nullable=False),
    Column("trabalho", String(60), nullable=False),  # em qual foi respondida
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("valor", JSON, nullable=True),  # nulo: leu e não consta
    Column("trecho", Text, nullable=True),
)
# Processo que saiu da base a pedido e não entra de novo (D-276): só o número, para reconhecê-lo.
retirados = Table(
    "retirados",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("motivo", Text, nullable=False),
    Column("quem", String(200), nullable=False),
    Column("quando", Float, nullable=False),
)
# O que foi entregue ao cliente, como foi: a planilha inteira.
entregas = Table(
    "entregas",
    metadata,
    Column("trabalho", String(60), primary_key=True),
    Column("numero", Integer, primary_key=True),
    Column("processos", Integer, nullable=False),
    Column("autor", String(40), nullable=False),
    Column("criado_em", Float, nullable=False),
    Column("dados", JSONCompacto(ao_gravar=True), nullable=False),
)
# O último dia em que alguém abriu cada ficha (D-301). Fora de ``entidades``: marcar a leitura lá
# regravaria a ficha inteira. Sem linha: ninguém abriu desde a 0.56.0.
leituras = Table(
    "leituras",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("dia", String(10), nullable=False),  # AAAA-MM-DD, em Brasília
    sqlite_with_rowid=False,
)
# Processos cujas capturas, versões, trilha e ficha estão na base auxiliar, e desde quando (D-303).
guardados = Table(
    "guardados",
    metadata,
    Column("entidade", String(200), primary_key=True),
    Column("desde", Float, nullable=False),
    sqlite_with_rowid=False,
)
# O que um software disse que a leitura de uma publicação tem de errado (D-311). É só a fila: a
# decisão aceita fica em ``resolucoes``, como as outras do curador.
correcoes = Table(
    "correcoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entidade", String(200), nullable=False),
    Column("campo", String(80), nullable=False),  # publicacao:<id>:<ato ou indicador>
    Column("dito", JSON, nullable=True),  # o que a leitura dizia na hora
    Column("certo", JSON, nullable=False),
    Column("trecho", Text, nullable=True),
    Column("cliente", String(80), nullable=False),
    Column("usuario", String(80), nullable=True),
    Column("criado_em", Float, nullable=False),
    Column("estado", String(10), nullable=False),  # aberta | aceita | recusada
    Column("decidido_em", Float, nullable=True),
    Column("decidido_por", String(40), nullable=True),
    Index("ix_correcoes_estado", "estado", "id"),
    Index("uq_correcoes", "entidade", "campo", "cliente", unique=True),
)
# Quanto a base ocupava em cada dia, para prever quando o disco enche (D-302).
tamanhos = Table(
    "tamanhos",
    metadata,
    Column("dia", String(10), primary_key=True),
    Column("banco", Integer, nullable=False),  # bytes em uso, sem o espaço livre do arquivo
    Column("processos", Integer, nullable=False),
)
# O sal do código que fica no lugar do CPF do advogado (D-315). Um por base, criado no primeiro uso.
sais = Table(
    "sais",
    metadata,
    Column("nome", String(20), primary_key=True),
    Column("valor", String(64), nullable=False),
)
