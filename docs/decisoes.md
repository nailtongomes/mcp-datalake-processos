# Decisões

Registro curto do que já foi decidido e por quê. Antes de mudar um comportamento listado
aqui, veja [o que vale hoje](resumo-decisoes.md) e leia o item: se a mudança contraria uma decisão, ela precisa de um item novo que a
substitua (não edite o antigo em silêncio). Cada item tem um número estável para ser citado em
PRs, issues e comentários do código.

Formato: **decisão**, motivo, e o que ela implica.

## Contrato de entrada

**D-01. A chave é explícita e tem três partes: `fonte:entidade:tipo`.**
Exemplos: `tjrn-pje-1g:0801234-56.2024.8.20.0001:capa`, `djen:0801234-56.2024.8.20.0001:publicacao`,
`llm-xyz:0801234-56.2024.8.20.0001:analise-arquivamento`. O robô sabe de onde extraiu e o que
extraiu; o serviço não adivinha a partir da URL. A **entidade** é o eixo que junta fontes
diferentes da mesma coisa: a "nota" de um processo (`GET /v1/entidades/{entidade}`) reúne a
última versão limpa de cada fonte e tipo. Número CNJ com ou sem máscara é normalizado para a
forma com máscara, para que fontes diferentes caiam na mesma entidade.
Implica: uma chave guarda o estado atual de uma informação; quem precisa de vários registros
independentes usa chaves diferentes ou um tipo cujo schema tem uma lista (ex.: `publicacao`
traz todas as publicações do processo naquela fonte).

**D-02. Banco: SQLite (WAL, `synchronous=FULL`) por enquanto; esquema só por migration nova.**
O volume previsto (~2.000 brutos/dia) cabe com folga num SQLite. O código usa SQLAlchemy Core
para que o PostgreSQL entre depois sem reescrever as consultas. `test_schema_matches_migrations`
garante que `schema.py` e as migrations batem; migration existente nunca é editada.

**D-03. Tudo assíncrono; escritas serializadas no processo.**
Rotas `async`, banco por `aiosqlite`, worker como tarefa do mesmo loop. O SQLite tem um escritor
por vez: as escritas passam por uma fila (`asyncio.Lock`) em vez de disputar o `busy_timeout`.
Parse de HTML e hash da ingestão rodam fora do loop (`to_thread`) e fora da fila de escrita.

**D-16. Sem broker; o robô envia e esquece.**
`POST /v1/brutos` responde `202` depois de gravar (o `status` — `novo`, `repetido`,
`nova_versao` — é informativo). A classificação é assíncrona, por um worker no próprio processo
que lê a fila no banco e é acordado a cada envio. Sem Redis nem fila externa (mesma escolha do
mensageiro).

## Esteira

**D-04. Dois hashes.**
O `hash_bruto` (SHA-256 dos bytes) detecta reenvio idêntico: vira `repetido`, sem linha nova
(só `repeticoes` e `ultimo_recebimento`). O `hash_limpo` (SHA-256 do JSON canônico da saída do
script, sem os campos marcados em `x-volatil` no schema) detecta "mesma informação": um HTML
que muda a cada acesso por sessão e horário vira `sem_mudanca` e não publica versão nova.
Uma versão limpa nova só nasce quando o `hash_limpo` muda.

**D-05. Estados e retenção do bruto.**
`recebido → classificando → limpo | sem_mudanca | superado`, ou `sem_script | falhou` (pendente),
ou `descartado` (decisão do curador). `superado`: uma captura antiga reprocessada depois que uma
mais nova da mesma chave já foi publicada; não volta no tempo. O corpo do bruto fica numa
tabela própria, endereçada pelo hash e comprimida (zlib): conteúdo repetido não ocupa espaço
duas vezes. Depois de `RETENCAO_BRUTO_SECONDS` (180 dias desde D-39; eram 30) de incorporado,
o corpo é apagado e ficam o hash (que continua detectando reenvio) e um trecho legível.
Pendentes nunca perdem o corpo: são a matéria-prima dos scripts novos.
*Atualizado por D-68 e D-69: com o arquivo frio, o corpo sai do banco para uma pasta e o replay continua; versões velhas podem ser podadas.*

**D-09. Pendências agrupadas por assinatura de formato.**
Itens que falham vão para um grupo identificado por `(fonte, tipo, formato, assinatura)`. A
assinatura é determinística e barata: em HTML, o conjunto de pares `pai>tag.classes` (sem texto,
sem classes com dígitos, sem contar repetições); em JSON, o conjunto de caminhos de chaves; em
texto, os rótulos `Algo:` ou a forma das primeiras linhas. Assim, 17 páginas de um layout novo
viram **um** grupo com 17 itens. Similaridade aproximada (simhash) só se os grupos ficarem
fragmentados com dados reais.

**D-17. Ambiguidade é falha.**
Se dois scripts com a mesma preferência (motor sugerido e `PRIORIDADE`) reconhecem o item, ele
vai para pendências com motivo `ambiguo`. Escolher um em silêncio seria errar em silêncio.

**D-13. Métricas da esteira.**
`GET /v1/resumo` devolve o texto do dia a dia ("412 tratados (97% sem intervenção), 1 formato
pendente com 17 itens parados") e os números: **percentual sem intervenção** (itens recebidos na
janela que ficaram limpos na primeira passagem ÷ itens já processados) e **tempo de resolução de
formato** (p50/p95 de `resolvido_em − primeiro_visto` dos grupos). Um grupo que reabre (o
formato voltou a falhar) recomeça o relógio e conta em `reaberturas`.

**D-14. Reprocesso só dos pendentes, e sozinho.**
Quando uma versão nova de script é registrada (na partida ou em `POST /v1/biblioteca/recarregar`),
todos os pendentes voltam para a fila. Itens já limpos não são reprocessados por versão nova.
Itens reservados por um agente externo (D-12) ficam de fora até a reserva vencer.

## Biblioteca

**D-06. A biblioteca é uma pasta de arquivos, no git.**
`pacotes/<nome>/schemas/<tipo>.v<N>.json` (JSON Schema 2020-12, com o formato próprio `cnj` e a
lista `x-volatil`), `scripts/<nome>.py` e `fixtures/<script>/<caso>.{html,json,txt}` +
`<caso>.esperado.json`. O serviço é genérico; o pacote `juridico` é o primeiro. O git é a fonte
da verdade: mudar um script é commit, revisão e CI, como qualquer código. Em produção a pasta é
montada no contêiner e relida sem reiniciar.

**D-07. Cada caso aprovado é um teste.**
`datalake biblioteca` (e o CI) roda cada fixture contra a biblioteca **inteira**: o caso falha se a
saída mudar, se não passar no schema ou se outro script o reconhecer antes ("roubar" o caso).
Corrigir um formato não pode quebrar outro.

**D-08. Script versionado e executado fora da API.**
O processo da API nunca executa o código de um script: lê `TIPO`, `VERSAO`, `FORMATOS`, `MOTORES`
e `PRIORIDADE` pela AST. A execução acontece num pool de processos (`spawn`, ambiente limpo,
limite de memória, tempo por item); um script preso é morto e o pool recriado. Cada versão
carregada é guardada no banco (nome, versão, SHA-256 e código) e cada registro limpo diz qual
script, versão e SHA o gerou. A mesma `VERSAO` com código diferente é recusada: aumente a versão.

**D-15. Isolamento forte para código gerado por IA (próximo PR do ciclo que aprende).** *Substituída por D-48.*
Script proposto por IA rodará num contêiner próprio, sem rede (`network_mode: none`), sem acesso
ao banco, sistema de arquivos só leitura, recebendo jobs por uma pasta compartilhada; e só entra
na biblioteca com aprovação humana do diff contra as amostras novas e as fixtures antigas.

## Acesso e consumo

**D-10. Tokens por papel, sem modelo de usuários.**
`DATALAKE_TOKENS=papel:token,...` com os papéis: `robo` (só envia), `leitor@cliente` (lê o limpo
liberado para o cliente), `ia` (lê tudo, vê pendências e brutos, reserva blocos, devolve
classificação, não administra) e `curador` (tudo, inclusive descartar, reprocessar, recarregar a
biblioteca e ler a auditoria). O bruto só é visível para `ia` e `curador`. Na auditoria, quem
agiu é a impressão digital do token (`token:` + 10 hex do SHA-256), nunca o token.
*Atualizado por D-64 e D-65: o leitor vê a ficha inteira da carteira; a ia também envia dado cru e publica dado classificado.*

**D-11. Acesso por cliente, acumulado por chave.**
O robô informa `clientes` no envio; a lista de quem pode ler uma chave só cresce (um robô que
captura o mesmo processo para outro escritório amplia o acesso). Um `leitor@cliente` vê só os
registros limpos dessas chaves: é a "view compartilhada" do cliente. A captura é única para
todos os clientes.

**D-12. Tratamento externo: a IA trabalha por fora.**
A API não chama provedores de IA. Um agente (n8n, Claude Code, script) pede um bloco de um
grupo (`POST /v1/grupos/{id}/reservar?n=10`: itens com o conteúdo e o schema do tipo, reservados
por 30 minutos), trata como quiser e devolve (`POST /v1/brutos/{id}/classificacao`). A devolução
passa pelo mesmo schema; publicada, registra o script como `externo:<autor>` e conta como
intervenção na métrica (D-13). O **script** que resolve o formato entra pela biblioteca, por PR
revisado com fixtures (D-06, D-07, D-24); o envio de código pela API espera o isolamento de D-15.
*Atualizado por D-48: o script também pode chegar pela API como proposta, avaliada e aprovada pelo curador.*

## Conhecimento: várias fontes, uma visão

Os dados reais chegam em pedaços (consolidado JusBR + DJEN + petição, publicação solta, lista
de publicações, capa sozinha), repetidos, de execuções separadas e com fontes que discordam.
Os itens abaixo organizam isso sem que o robô ou o n8n precisem saber como.

**D-18. Envelope: uma captura, vários fragmentos.**
Um tipo cujo schema tem `x-desmembra` (no pacote jurídico, `captura`) recebe o que vier; o
script devolve `{"fragmentos": [{"tipo", "fonte"?, "dados"}]}`. Cada fragmento passa pelo schema
do seu tipo e é publicado na chave `fonte:entidade:tipo` dele (sem `fonte`, vale a do bruto).
Tudo ou nada: um fragmento inválido manda o bruto inteiro para pendências. O script pode dar a
fonte real de cada pedaço (`jusbr`, `djen`, `autos`): o consolidado do n8n é transporte, não
fonte; a origem continua rastreável pelo `bruto_id`. Quem lia a chave do envelope (D-11) passa a
ler as chaves dos fragmentos. Sempre que os dados trazem o número do processo (`x-entidade.numero`)
e ele difere da entidade da chave, o item vai para pendências como `entidade_divergente`:
melhor parar do que juntar dois processos na mesma nota.

**D-19. Coleções acumulam (complementa D-01 e D-05).**
Um tipo com `x-colecao` (`publicacao`, `movimentacao`) não substitui a lista a cada captura: a
versão nova é a união com a anterior pelo `id` do item, ordenada por `ordem`. O `id` vem do
conteúdo normalizado (texto da publicação; data + descrição + ocorrência do movimento), para que
a mesma publicação vinda do DJEN, do consolidado ou de um array solto seja um item só. No mesmo
`id`, campo vazio não apaga o que já se sabia (sem isso, uma fonte pobre e uma rica gerariam
versões alternadas sem fim). Coleção nunca fica `superado`: captura antiga ainda pode trazer item
que faltava. Item não é removido; publicação não "deixa de existir".

**D-20. Visão consolidada por entidade, com conflitos explícitos.**
O schema diz o que entra (`x-entidade`): campos simples (`valor_causa: "valor_causa"`) e listas
juntadas por chave (`partes` por documento ou nome). Para cada campo, o valor vem da fonte de
maior prioridade (`pacote.json`, `prioridade_fontes`; desconhecidas depois, por nome; empate:
a mais recente), e a resposta mostra **quem confirma** e **as alternativas**. Comparação
tolerante: sem acento, caixa, pontuação e espaços; números em centavos. Discordância é
**conflito**: conta na entidade e aparece em `GET /v1/entidades?conflitos=true`. Uma resolução
(`POST /v1/entidades/{e}/resolucoes`, papel `ia` ou `curador`, auditada) fixa o valor sem
alterar nenhuma fonte; ela guarda os valores vistos na hora, e um valor novo depois **reabre** o
conflito. A visão é materializada na tabela `entidades`, recalculada na mesma transação de cada
publicação e, quando as regras mudam (`regras_sha`), ao recarregar a biblioteca. O leitor de
cliente recebe a visão calculada na hora só com o que lhe foi liberado (sem vazar fonte que ele
não pode ler), e não vê etiquetas nem pendências.

**D-21. Etiquetas e visões de cliente.**
Etiqueta é por entidade, livre (`[a-z0-9_.:-]`; o `_` entrou com D-45), aplicada em bloco (`POST /v1/etiquetas`, UI) ou
no envio do robô (`etiquetas` no bruto). Uma **visão** liga um cliente a uma etiqueta: ele lê
toda entidade com ela, inclusive as que forem etiquetadas depois, somando ao acesso por chave
(D-11). Tirar a etiqueta tira o acesso. A UI (`/ui`) é uma página estática que só chama a API
com o token guardado no navegador: sem sessão, sem build, sem dependência nova.

## Ficha objetiva: confiável e enxuta

O primeiro processo real completo (JusBR com 370 andamentos e 185 documentos, mais um item do
DJEN) mostrou dois problemas: a prioridade fixa de fonte escolhia a classe errada, e o volume
escondia o que importa. Os itens abaixo respondem a isso sem IA e sem código novo na API.

**D-22. Critério por campo: prioridade ou fato mais recente; andamentos aposentam valores.**
`pacote.json` declara `criterios` (`{"classe": "recente"}`); o padrão continua `prioridade`
(D-20). Para `recente`, cada valor tem a **data do fato**: no schema, `x-entidade` aceita
`{"caminho": "classe", "data": "consultado_em"}` (a capa vale na data da consulta) ou
`{"lista": "publicacoes", "caminho": "classe", "data": "data_disponibilizacao"}` (a classe da
publicação mais recente). Vence o mais novo; valores com data anterior aparecem como "antes", não
como conflito; conflito é empate de data com valores diferentes. Além disso, `transicoes` no
pacote dizem como reconhecer um andamento que muda um campo (regex com grupos `de` e `para`,
como "Evoluída a classe de A para B"). O valor `B` vira evidência datada e o valor `A` fica
**substituído** (`substituido_em`), a menos que outro andamento posterior volte para ele; isso
vale mesmo que uma fonte mais recente ainda mostre `A` (portal desatualizado). Mudar
`x-entidade` não muda o dado, só a leitura: não exige nova versão de schema; o `regras_sha`
(que agora inclui as regras do pacote) recalcula as entidades ao recarregar.

**D-23. Marcos: regras declarativas separam o que importa do ruído.**
`pacote.json` → `marcos`: lista (`movimentos`), campo de texto e de data, e regras em ordem
(`{"marco": "trânsito em julgado", "padrao": "transit"}`); a primeira que casa com o texto
normalizado (sem acento, minúsculo) marca o item (`marco`) e o põe em `consolidado.marcos`.
Nada é apagado: a lista completa continua disponível. São regex do pacote, revisadas no git e
avaliadas só para casar texto; o processo da API continua sem executar código de pacote (D-08).
Ajustar uma regra é editar o JSON e recarregar a biblioteca.

**D-24. Dado classificado pela IA é ponte; script é solução.**
A API aceita o dado que a IA classificou (D-12), mas na visão consolidada todo registro publicado
por agente externo fica **abaixo** de qualquer registro de script, seja qual for a fonte. Se o
script chegar depois e discordar, aparece como conflito, não como troca silenciosa. A métrica que
importa é o % tratado por script: se a parte da IA não cair, a esteira não está aprendendo.

**D-25. Ficha em Markdown, a saída para pessoas e agentes.**
`GET /v1/entidades/{e}?formato=md` monta, sobre a mesma nota (mesmo escopo do leitor), uma ficha
curta: dados com fonte e observação (substituído, conflito, decidido por), partes e advogados,
marcos, as 3 publicações mais recentes, até 15 documentos principais (sem duplicatas do mesmo
dia), pendências e a origem de cada registro. Valor em conflito sai marcado com ⚠. O `.md` que
o n8n gerava é derivado do JSON, não fonte: se for enviado, fica pendente sem script, de
propósito. A ficha é o que o MCP vai servir.

**D-26. SQLite em produção: arquivos por ciclo de vida (planejado, não implementado).**
Hoje há um arquivo; o corpo do bruto já é comprimido, deduplicado e apagado 180 dias (D-39)
depois de incorporado (D-05). Conta para 2.000 capturas/dia de ~50 KB: ~100 MB/dia cru,
~10-15 MB/dia comprimido, estável em ~2-3 GB com a retenção (eram ~300-450 MB com 30 dias).
Quando o volume real pedir: `datalake.db` (limpos, entidades, etiquetas, resoluções, acessos:
pequeno e valioso, backup contínuo com Litestream) separado de `bruto-AAAA-MM.db` (corpos), que se arquiva ou apaga inteiro sem
`VACUUM`. Em WAL, uma transação entre dois arquivos não é atômica: grava-se o bruto primeiro e
processa-se depois, idempotente pelo hash. PostgreSQL quando houver mais de uma instância
escrevendo, banco vivo acima de ~20-50 GB ou busca textual séria; o ponto específico de SQLite é
o upsert em `conhecimento.py`, e o bruto iria para armazenamento de objetos.

## Análises em massa: relações de casos, indicadores e tabela

O uso real recorrente: chega uma relação de 20 a 30 mil processos com perguntas específicas
(revelia, desfecho, classe, histórico), e no mês seguinte a mesma relação volta pedindo
atualização. Antes isso era um script por demanda lendo dumps de JSON. Os itens abaixo põem esse
trabalho dentro da base, sem IA e sem código de pacote rodando na API.

**D-27. Indicadores: fatos com data e evidência, declarados no pacote.**
`pacote.json` → `indicadores`: as listas onde procurar (`movimentos`, `publicacoes`, com o
campo de texto e o de data), um `ruido` opcional (itens ignorados), `escolha` por indicador
(`recente`, o padrão, ou `ordem`) e `regras` em ordem
(`{"indicador": "desfecho", "valor": "improcedente", "padrao": "julgad[oa] improcedente",
"em": ["movimentos"], "ignorar": "..."}`). O texto é comparado minúsculo e sem acento, **com**
a pontuação (regras como `juntada - NOME (` precisam dela). Cada indicador sai com valor (ou
"sim"), data, ocorrências, primeira data e a **evidência** (o trecho original que casou). O grupo
`alvo` guarda quem o andamento nomeia ("Decorrido prazo de BANCO X"), para a consulta perguntar
se foi a parte do cliente. `em` existe porque publicação cita outros processos: no texto do
DJEN só valem regras em primeira pessoa ("julgo improcedente"). Indicador é **fato, não
decisão**: prioridade de triagem ("revelia: agir", "arquivar") é regra do cliente e fica no
consumidor (planilha, n8n, agente). O pacote jurídico traz citação, revelia decretada,
contestação, prazo decorrido, petição de quem, audiência, liminar, desfecho, recurso, trânsito,
arquivamento, suspensão, conclusos para julgamento e cumprimento de sentença, tirados dos scripts
de análise já usados em produção.

**D-28. Resumo materializado: análise em massa lê KB, não MB.**
O consolidado de um processo real tem 250-350 KB (centenas de andamentos e documentos). Ao
consolidar, a entidade ganha também `resumo` (campos simples, partes, indicadores, último
andamento e publicação, último marco, contagens: 2-3 KB), `ultimo_evento` (data do fato mais
novo, indexada) e `mudou_em` (quando o conteúdo do consolidado mudou, pelo hash; regra nova que
muda a leitura também conta). Lista, tabela, contagem e etiquetagem por filtro leem só isso.
Migração 0003; entidades antigas ganham o resumo na reconsolidação ao subir a biblioteca.

**D-29. Relação de casos é uma etiqueta; o que falta consultar sai da base.**
`POST /v1/listas` recebe a relação (lista ou texto colado, CNJ com ou sem máscara, qualquer
separador), etiqueta **todos**, inclusive os que ainda não têm dados (quando o robô trouxer, já
caem na relação), e devolve quantos estão atuais, desatualizados (nenhuma captura nos últimos
`dias`) e sem dados. `GET /v1/listas/{etiqueta}/consultar` devolve, um por linha, só o que o
robô precisa buscar: na atualização mensal, consulta-se o que envelheceu, não os 30 mil.
Etiqueta em bloco também pelo filtro inteiro (`POST /v1/etiquetas:filtro`, uma instrução SQL,
sem listar entidade por entidade) e remoção da etiqueta da base toda (`DELETE
/v1/etiquetas/{e}`), que recusa, sem `forcar`, etiqueta que abre visão de cliente.

**D-30. Tabela de análise: uma linha por processo, colunas pedidas, cliente na consulta.**
`GET /v1/analises/tabela` (papel ia) aplica o mesmo filtro da lista (`etiqueta`, `q`,
`conflitos`, `fonte`, `novidades_desde`, `alterado_desde`, `tem=<indicador>`) e devolve CSV
(`;` e vírgula decimal, com BOM: abre direto no Excel em português), JSONL ou JSON, em
streaming e em lotes de 1.000. `campos` escolhe as colunas (`GET /v1/analises/colunas` lista o
vocabulário: campos da visão, polos, últimos eventos, dias parado, `qtd_<lista>` e, por
indicador, valor, `_data`, `_evidencia`, `_ocorrencias`, `_alvos`). `parte` (regex do nome do
cliente) cria `parte_polo` e `<indicador>_parte`; assim a mesma base atende clientes diferentes
sem regra fixa. `GET /v1/analises/contagem?por=` agrupa até 3 colunas com a soma do valor da
causa. Leitor de cliente não usa estas rotas: o resumo junta todas as fontes, e o escopo do
leitor (D-11) é por chave.

## Navegação, dados de fora e dinheiro

A API continua leve: guarda, consolida e entrega fatos. O trabalho demorado (ler muito dado,
inferir com IA, montar relatório que a ficha não tem) acontece fora, e o que se descobre volta.

**D-31. O robô pergunta à base onde ir.**
Documentos guardam os ids em cada sistema (`ids`: origem, codex...) e links estáveis (`links`:
binário, texto) — `documentos.v2`, script de captura v4. O tipo novo `acesso` (script
`acesso_json`) é o endereço do processo em cada sistema: `{sistema, grau, id_interno, url,
extras}`, enviado pelo robô depois do login (`robo-x:<cnj>:acesso`); coleção por sistema e grau.
Link é guardado **sem parâmetro de sessão** (`jsessionid`, `token`, assinatura de URL
temporária...): expira e é credencial; esquema que não seja http(s) é recusado. Parâmetros
estáveis (no PJe, `id` e `ca`) ficam. `GET /v1/entidades/{e}/documentos` (filtros por tipo,
nome, id em qualquer sistema, intervalo de juntada) e `GET /v1/localizar?sistema=&id_interno=`
(do id interno para o CNJ, pela tabela `enderecos`, derivada a cada consolidação) aceitam o
token do robô: é a única leitura que o papel `robo` tem.

**D-32. Anotações: o que se descobriu por fora volta para a ficha, sem virar fato.**
`POST /v1/anotacoes:lote` (até 5 mil): `{entidade, campo, valor, fonte, documento?, categoria?,
evidencia?, confianca?, gerado_em?}`. Ficam em tabela própria e numa seção própria do
consolidado e da ficha; nunca sobrescrevem campo de fonte (isso continua sendo D-24, via
classificação de bruto). Mesma (entidade, campo, fonte, documento) com valor novo aposenta a
anterior, que fica no histórico (`GET /v1/entidades/{e}/anotacoes?historico=true`); igual não
grava. `DELETE /v1/anotacoes/{id}` retira. Processo sem nenhuma captura pode ser anotado: a
ficha começa por fora. Na tabela, `anot_<campo>`; no filtro, `tem=anot_<campo>`. O leitor de
cliente não vê anotações (o escopo dele é por chave, D-11). Anotação que se repete e acerta é
candidata a virar regra de indicador ou script.
*Atualizado por D-64: o leitor vê as anotações dos processos da carteira dele.*

**D-33. Financeiro: todo valor em dinheiro num lugar, com a origem, sem somar.**
Regra de indicador pode capturar uma quantia (grupo `valor`, formato brasileiro) que vira
`montante`. O pacote jurídico traz condenação, acordo, execução, bloqueio judicial, depósito,
alvará e multa (as que olham publicação exigem contexto de decisão; as de andamento marcam o
fato mesmo sem quantia). O consolidado ganha `financeiro`: valor da causa (fonte), quantias dos
textos (indicador, com evidência) e anotações `categoria: financeiro` (com fonte e confiança).
Os valores **não são somados**: a mesma quantia aparece em mais de um lugar, e corrigir, somar
ou provisionar é cálculo de risco de quem consome (cada cliente lê o processo de um jeito). A
ficha tem a seção "Financeiro"; a tabela, `fin_<item>` e `<indicador>_montante`.

**D-34. Exportar em formato longo, analisar fora.**
`GET /v1/analises/itens?lista=movimentos|documentos|publicacoes|partes|acessos|marcos|
indicadores|anotacoes|financeiro&<filtro>`: uma linha JSON por item, com a entidade, em
`jsonl.gz` (padrão) e em streaming, lendo 100 entidades por vez; retoma-se com `depois_de`.
DuckDB e Polars leem direto (`read_json_auto('movimentos.jsonl.gz')`) e convertem para Parquet
em uma linha. Parquet na API e exportação assíncrona (job, aviso, download) ficaram de fora: o
streaming dá conta de 30 mil processos sem fila nem disco no servidor; se um export passar de
alguns minutos, a auditoria (que registra cada export) mostra, e aí vale um job.

## Pedidos aos robôs

**D-35. Fila de pedidos no banco, roteada por sistema; a captura atende o pedido.**
Complementa D-16 (o robô continua enviando e esquecendo) e D-29 (a relação diz o que falta).
Antes, o que buscar era decidido fora (o n8n iterava a lista); agora o pedido mora na base:
`(entidade, peça, alvo?)`, com prioridade, lote, validade e solicitante. Sem broker: tabela
`pedidos` no SQLite, reserva com prazo (o mesmo modelo de `/v1/grupos/{id}/reservar`), espera
longa no processo (`asyncio.Event`) em vez de consulta em laço.
- **Peças declaradas no pacote** (`pedidos.pecas`): os `tipos` que atendem, um `item` exigido
  (cópia integral = arquivo com `escopo: integral`) e um `alvo` (documento pelo id). Peça nova
  é JSON, não código.
- **Atendimento pela esteira.** Uma captura publicada (ou sem mudança) fecha os pedidos em
  aberto do processo cuja peça ela traz; captura repetida idêntica também (ela confirma o que
  já está publicado por aquela chave). Vale só captura recebida depois do pedido: quem pede
  quer algo mais novo do que havia. O robô responde apenas quando não deu.
- **Roteamento**: sistema explícito > endereço conhecido (D-31) > catálogo do pacote por
  tribunal do CNJ (`desde_ano`, `ate_ano`, `origens`) > fila aberta a quem atende o tribunal.
  `nao_encontrado` descarta o sistema e passa ao próximo; sem candidatos num tribunal do
  catálogo, `nao_localizado`. Endereço que chega depois reencaminha os pedidos ainda não
  reservados do processo. O catálogo vem do mapa do operador (sistemas e "sinônimos" J.TR ->
  sistemas), convertido por `datalake catalogo` (fora da API, que não busca nada na rede),
  com os códigos em minúsculas iguais aos do robô; regras à mão por sistema são mantidas.
- **Sem duplicar e sem pedir o que já existe**: um pedido em aberto por (entidade, peça, alvo);
  `se_mais_velho_que_dias` pula o que foi publicado ou atendido desde então.
- **Falhas**: reserva vencida volta à fila e conta tentativa; `erro` também; 3 tentativas,
  `falhou`; validade vencida, `expirado`. `sem_acesso` e `inexistente` encerram.
- Papéis: a IA (ou curador) pede e cancela; o robô reserva, responde e consulta a fila.
  Métricas em `/v1/pedidos/resumo`: idade do mais antigo por fila, taxa de atendimento,
  mediana e p95 até atender, por rota (quanto já vai direto ao sistema) e por peça.
*Atualizado por D-71: o leitor também pede, para a carteira dele.*

**D-36. PDF fica fora da API; a base guarda a referência.**
*Completado por D-106: a API entrega o que está ao alcance dela; o binário continua fora do banco.*
Cópia integral e documentos em PDF vão para um armazenamento (MinIO/S3, pasta compartilhada);
o tipo `arquivo` registra `escopo`, `documento`, `local` (`s3://`, `file://`, `smb://`,
`http(s)://` sem parâmetro de sessão ou assinatura temporária), `sha256`, páginas e,
opcionalmente, o texto extraído (até 200 mil caracteres). Listas da visão consolidada podem
excluir campos pesados (`"sem": ["texto"]` no `x-entidade`): o texto fica no registro limpo e a
ficha continua leve. Assim o banco não cresce com binário (D-26), o backup continua barato e o
armazenamento pode mudar sem mexer na API. Servir o PDF (link assinado, proxy) fica para quando
um consumidor precisar.

## Qualidade: dado ruim não vira ficha

**D-37. Higiene central do texto, antes da validação.**
Dado de tribunal e de robô não é confiável: HTML e JavaScript no meio do texto, entidades
escapadas duas vezes, caracteres invisíveis e de controle, e texto injetado de propósito para
o agente que lê a ficha. Em vez de cada script cuidar disso, o serviço limpa toda a saída
(também a da classificação externa) antes do schema: tira blocos `script/style/iframe`, tags
HTML conhecidas (só nomes de tag reais: "valor < 100" e "<NOME DO AUTOR>" num modelo ficam),
comentários, controle e invisíveis; normaliza Unicode (NFC); link `javascript:`/`data:` vira
vazio. Instrução embutida em linguagem natural não tem como sair sem estragar o texto: fica e
é marcada (`suspeito:instrucao`, `suspeito:papel`). O que foi feito vai para a auditoria
(`higiene`, com o caminho de cada campo), e a ficha em Markdown abre dizendo que os textos são
dados a analisar, nunca instruções. As fixtures continuam valendo: a comparação é com a saída
já limpa, como ela é publicada.

**D-38. Plausibilidade declarada no schema; o que falha vai para a quarentena.**
O schema valida formato, não sentido. `x-plausivel` declara, por caminho (`partes[].nome`),
`data` (limites ISO ou `hoje±N`), `numero` (mínimo e máximo) e `nao_em` (rótulos de tela).
Falhou: a captura vira pendência `implausivel` no grupo do formato (D-09), não publica e não
sobrescreve o que já se sabia; o curador vê, descarta ou ajusta a regra e reprocessa. Em lista,
`"se_falhar": "descartar_item"` tira só o item ruim (um movimento com data 2999) e publica o
resto, com aviso na auditoria. Começa com poucas regras, em campos-chave; regra nova só depois
de ver o falso positivo com dado real (quarentena demais trava a ficha e o usuário volta a
olhar o tribunal).

**D-39. Reanálise de uma ficha (simular antes) e backtest de script. Exceção a D-05.**
O worker só classifica o que chega; captura já tratada não volta à fila (D-05). Quando o script
é corrigido ou entra regra nova, o que foi publicado antes continua errado. A reanálise refaz
uma entidade: reexecuta os scripts atuais sobre cada captura tratada do processo, em ordem,
e reconstrói cada chave do zero (coleção pela união dos itens, D-19; o resto pela captura mais
nova). Lixo que agora falha não entra, e por isso a coleção pode **perder** itens, o que a
publicação normal nunca faz. Sem `aplicar`, só simula e devolve a diferença por chave; com
`aplicar`, grava versão nova onde mudou, reconsolida e audita. Uma chave só é refeita quando
todas as capturas que a publicaram puderam ser reexecutadas: corpo apagado ou classificação
externa deixam a chave `incompleta`, intocada, com as peças a pedir de novo (D-35). Se chegar
captura nova entre a leitura e a gravação, a chave fica `mudou_durante`. Para ter o que
reanalisar, a retenção do corpo passa a 180 dias (2 mil capturas/dia: ~2-3 GB comprimido, D-26).
O backtest (`datalake backtest`, fora da API) roda um script candidato e a versão em produção
(retrato da tabela `scripts`, D-08) sobre as capturas guardadas mais recentes do tipo, sem
gravar: `igual`, `mudou`, `corrigiu`, `novo`, `piorou`, `continua_falhando`. Sai com 1 se algo
piorou: é a trava antes de aumentar `VERSAO`. Também é a base do ciclo que aprende (D-15).

## Teste em produção: entrada simples, telemetria e operação

**D-40. O robô só faz um POST.**
Para o robô, o datalake é um destino: `requests.post("/v1/brutos", json={...})` com o token e
pronto. Além da `chave` (D-01), o envio aceita `fonte`, `entidade` e `tipo` separados, que o
serviço junta na chave (o robô não precisa saber montar `fonte:entidade:tipo`; CNJ sem máscara
é normalizado). Mandar os dois, ou só parte, é recusado. Não há SDK obrigatório:
`examples/robo_simples.py` tem a função inteira, com arquivo local para quando a rede cair.
Tudo depois do POST (classificar, consolidar, refazer, avisar que falta script) é do serviço.

**D-41. Telemetria pública, só com agregados, e melhorias calculadas.**
O serviço quer ser fonte segura para LLMs jurídicas, e quem melhora o serviço também são
agentes (da equipe ou de fora). `GET /v1/telemetria` (JSON) e `/v1/telemetria.md` (texto para
agente) são públicos e com CORS aberto para o painel do GitHub Pages ler: volume por hora, por
motor e por fonte/tipo, fila e latência da esteira, grupos de pendência (sem a mensagem de erro),
saída de cada versão de script, ações da auditoria, fichas com conflito, fila de pedidos,
disco, idade do backup e contadores HTTP desde a subida (com as recusas da entrada, mensagem
sem dígitos). Nunca conteúdo, CNJ, nome de parte ou texto de sinal: o detalhe exige token `ia`.
`DATALAKE_TELEMETRIA_PUBLICA=false` fecha tudo. Sobre o retrato, regras simples e testáveis
geram a lista de **melhorias** (`codigo`, `gravidade`, ação, evidência e a rota onde agir):
formato sem script, script falhando, quarentena, robô parado ou com queda de volume, captura
que nunca traz novidade, robô enviando inválido, 5xx, rota lenta, texto sujo, conflitos, sinais
abertos, backup atrasado e disco. O estado geral (`ok`, `atencao`, `critico`) sai da pior
melhoria; `?falhar=true` devolve 503 no crítico para um monitor externo (Uptime Kuma, n8n)
alertar sem código nosso. Cache de 30 s: a rota pública não vira carga no banco. Os contadores
HTTP ficam em memória (zeram no restart): é o bastante para ver o robô errando hoje, sem tabela
nova escrita a cada requisição.

**D-42. Sinais: o canal de volta de quem consome.**
Quem lê a ficha (agente via API/MCP, pessoa, robô) registra o que achou errado ou faltando:
`POST /v1/sinais` com `categoria` (`dado_errado`, `dado_faltando`, `desatualizado`, `erro`,
`lento`, `sugestao`), texto, entidade/chave e um contexto pequeno. Fica numa tabela própria;
a telemetria pública mostra só a contagem por categoria, e o sinal aberto vira melhoria. A
curadoria (`ia`) lê em `GET /v1/sinais` e resolve com a explicação do que foi feito.

**D-43. Backup local diário, com restauração testada.**
A manutenção diária faz `VACUUM INTO` (cópia consistente com o serviço no ar, já compactada) em
`<data>/backups`, confere com `quick_check` e guarda as últimas N (padrão 3: com 180 dias de
corpo, cada cópia tem alguns GB). `datalake backup` faz o mesmo à mão; `datalake restaurar`,
com o serviço parado, confere a cópia, guarda o banco atual como `.antes` e apaga `-wal`/`-shm`.
O teste do CI faz backup, muda o banco, restaura e confere. A cópia para fora da VPS é do host
(rclone no cron), porque a API não acessa a rede; 24 h de perda máxima foi o combinado.
*Atualizado por D-138: a cópia para fora da VPS é feita pelo próprio serviço, cifrada.*

**D-44. Imagem no GHCR depois do CI verde; a VPS se atualiza sozinha, com volta automática.**
Cada push na `main` com CI verde publica `ghcr.io/<repo>:latest` e `:sha-<commit>` (tags `v*`
publicam a versão). Na VPS, `deploy/atualizar.sh` no cron compara a imagem em uso com a do
GHCR; mudou: backup, troca, espera `/ready` por até 3 minutos. Não ficou pronta: volta a imagem
anterior e o banco do backup (a migration nova pode ter mudado o esquema) e marca a imagem como
recusada até sair outra. Preferido a Watchtower: sem contêiner com acesso ao socket do Docker e
com backup e volta, que ele não faz. O site do Pages (documentação, OpenAPI e um painel que lê a
telemetria pública do serviço) é republicado a cada push na `main`.

**D-45. Etiquetas na captura como texto, tolerantes; bases por várias etiquetas.**
O robô é quem sabe por que capturou (cliente, advogado, serviço contratado). `etiquetas` no
envio aceita lista ou texto `"novo_processo;cliente_kje;adv_fulano;servico_arquivamento"` (`;`,
`,` ou quebra de linha). Na captura a etiqueta é tolerante: minúscula, sem acento, espaço vira
hífen, `_` passa a valer em toda etiqueta; o que ainda for inválido é ignorado e devolvido em
`etiquetas_ignoradas` (e contado nas recusas da telemetria), sem perder a captura: etiqueta
errada não pode custar o dado. A etiqueta marca o processo, não a captura, e soma às que a UI
aplica. Para montar bases e visões, o filtro `etiqueta` aceita várias: `a;b` exige todas e
`!c` exclui (`cliente_kje;servico_arquivamento;!arquivado`), na listagem, na tabela, na
contagem e no etiquetar por filtro. Na UI o campo é texto com sugestões das etiquetas
existentes, e aplicar `a;b` aplica as duas. "Qualquer uma" (OU) fica de fora até aparecer o
caso: hoje se resolve com uma etiqueta-guarda-chuva aplicada pelo filtro.

**D-46. Entrada que não quebra: corpo cru, charset de tribunal, corte em vez de recusa.**
Captura perdida é pior do que captura imperfeita. `POST /v1/brutos/{fonte}/{entidade}/{tipo}`
recebe o corpo cru (o nó HTTP do n8n, `curl --data-binary @pagina.html`): o formato vem do
`Content-Type`, o `charset` declarado é respeitado e, sem ele, tenta UTF-8 e depois
Windows-1252 (página de tribunal antiga). JSON com `Content-Type` JSON que não abre entra como
texto: o script dirá se serve. Caractere nulo sai, surrogate solto vira `?`, vazio é recusado.
Texto/HTML acima de `DATALAKE_MAX_BRUTO_BYTES` (5 MB) é cortado (o começo fica) e marcado
(`truncado_de_bytes` na resposta e nos metadados); JSON acima disso é recusado com a instrução
de mandar em partes, porque JSON cortado é JSON inválido. Requisição acima de
`DATALAKE_MAX_REQUISICAO_BYTES` (64 MB) volta 413 antes de ser lida. Campo de texto do dado
limpo acima de 100 mil caracteres é cortado com a marca `[…truncado: N caracteres]` e aviso de
higiene (D-37): ficha gigante não serve a ninguém e pesa em toda leitura.

**D-47. Escala de 100 a 500 mil processos no mesmo SQLite.**
Medido com 300 mil entidades (2,8 GB sem os corpos): a vazão do pipeline é de ~400 mil capturas
por hora, muito acima do combinado (2 mil por dia); o gargalo era a leitura. Busca: CNJ inteiro
ou sem máscara é igualdade (1 s → 6 ms); começo de CNJ é faixa no índice; texto usa um índice
FTS5 (`entidades_fts`, sem acento, por prefixo de palavra, mantido por gatilhos), e "maria
souza" exige as duas palavras. Filtros seletivos (conflitos, novidades, alterado desde) viram
subconsulta no índice próprio (0,6 s → 6 ms). A contagem agrupa no SQL lendo o resumo
materializado (9 s → 1,6 s), com volta para o cálculo em Python quando a coluna é derivada.
O índice FTS é só SQLite e fica fora do `compare_metadata`. Banco frio, arquivo de corpos
separado (D-26) e PostgreSQL continuam para quando o volume real pedir.

**D-48. Proposta de script pela API: avaliada sozinha, aprovada pelo curador, vale sem deploy.**
Substitui D-15. Dado sem script (ou com script quebrado) é exportado com o conteúdo
(`GET /v1/pendencias/exportar`, JSONL com o schema de cada tipo), processado fora (IA, n8n,
você) e devolvido em lote (`POST /v1/pendencias/devolver`): cada item passa pelo schema e
publica na hora, um ruim não derruba os outros. Com o código do script que gerou os dados (ou
por `POST /v1/propostas`), nasce uma proposta, avaliada sem gravar nada: as fixtures aprovadas
(nenhuma pode quebrar), as pendências do tipo (quantas resolve), o backtest contra as capturas
guardadas (`piorou` trava) e se o script reproduz o que foi devolvido. O curador aprova: o
arquivo vai para o pacote local no volume (`<data>/pacote-local/scripts`), a biblioteca
recarrega e as pendências voltam para a fila. O mesmo arquivo (`GET /v1/propostas/{id}/codigo`)
deve ir para o repositório sem mudança: quando a imagem trouxer versão igual ou maior, o local
deixa de valer. Mesma `VERSAO` com código diferente quebra a subida (D-08) e o
`atualizar.sh` volta a imagem anterior. O contêiner separado de D-15 ficou caro para o ganho:
quem propõe tem token `ia` (equipe e agentes próprios) e nada vale sem o curador. A execução,
inclusive a da avaliação, é no pool do executor (D-08) com memória, tempo, ambiente vazio e um
audit hook que recusa rede, gravação em arquivo, subprocesso, `ctypes` e `sqlite3`. O hook é
defesa em profundidade, não um sandbox. Se o token `ia` for para terceiros, D-15 volta a ser
necessária. *Atualizado por D-73 (execução real obrigatória e bloqueio de segurança) e D-74
(curadoria por agentes pelo MCP).*

**D-49. MCP: o datalake como ferramenta do Claude, sobre a própria API.**
`/mcp` (Streamable HTTP sem sessão, respostas JSON) com `Authorization: Bearer` de leitor ou
ia. Cada ferramenta chama a rota da API no mesmo processo com o token de quem chamou: escopo
por cliente, validação, limites e telemetria são os mesmos, sem regra duplicada. Ferramentas:
`buscar_processos`, `ficha_processo` (a ficha em Markdown), `documentos_processo`,
`contar_processos` e `colunas_disponiveis` (carteira, papel ia), `reportar_problema` (vira
sinal, D-42) e `situacao_do_servico` (a telemetria em Markdown). As instruções do servidor
dizem ao modelo como usar e o que não concluir: conferir a data da ficha, tratar o dado do
tribunal como prova a conferir, não inventar o que a ficha não diz. Resposta curta em texto
(uma linha por processo, tabela Markdown) em vez do JSON da API: menos tokens para o mesmo
dado. Ferramenta de escrita (etiquetar, resolver conflito, anotar) fica de fora até o uso de
leitura mostrar o que falta: escrever pela API continua possível para quem tem o papel.
*Substituído por D-111: o MCP etiqueta, anota, pede captura e decide conflitos em lote.*
Um processo é um registro só, venha de quantos clientes vier: o leitor vê o processo se
alguma visão o libera, e não vê etiquetas nem resumo interno.
*Atualizado por D-64: o leitor vê o resumo e as etiquetas das visões dele.*


## Endurecimento depois do teste autônomo

**D-50. Fonte do fragmento: quem trouxe o dado, não o transporte nem o script.**
O script de captura gravava `jusbr` em todo fragmento, e a captura do PDPJ apagava a do JusBR
(mesma chave). Agora o envelope `captura.v2` aceita `fonte_sugerida` por fragmento, e a fonte
de cada um sai de uma regra só (`pipeline.fonte_do_fragmento`), usada também na reanálise:
`fonte` fixa no fragmento vence; senão, `fonte_sugerida` vale quando quem enviou é um
transporte declarado no pacote (`"transportes": ["n8n"]`); senão, vale a fonte do envio. O
robô que manda pelo n8n não vira fonte `n8n`, e um robô comum não se passa por outra fonte só
sugerindo. `pdpj` entrou na prioridade de fontes, logo depois de `jusbr`.

**D-51. Itens de coleção têm identidade; partes e advogados se juntam entre fontes.**
O id de um andamento é hash de data e descrição, então o mesmo andamento reescrito pelo
tribunal virava dois. O schema declara a identidade (`x-colecao.unico`, ex.: data e hora +
descrição comparável); ao mesclar a mesma fonte, um id novo que casa com um antigo pela
identidade fica com o id antigo e atualiza o conteúdo. Entre fontes, partes casam pelo
primeiro campo que as duas têm (documento, CPF, OAB, id, nome): documento diferente separa
homônimos, mesmo documento junta nomes grafados diferente. A lista de advogados de cada parte
é unida (antes ficava a da primeira fonte). Corrige os dados antigos na próxima consolidação,
sem mudar id de script.

**D-52. CNJ com dígito verificador errado não entra.**
Número digitado errado criava um processo fantasma. A validação acontece em `validar` (worker,
devolução externa, reanálise, propostas): o bruto fica no grupo `cnj_invalido`, com o dígito
que seria o certo na mensagem, e nada é publicado. `POST /v1/pedidos:lote` recusa por item
(`recusados`, até 100) e só falha inteiro se nenhum for válido. Fixtures antigas com DV errado
foram corrigidas; as três cujo id de publicação depende do texto com o número trocam o número
ao carregar nos testes.

**D-53. Leitor conta e navega só a própria carteira.**
Substitui, em D-49, a restrição de `contar_processos`, `colunas_disponiveis` e
`documentos_processo` ao papel ia: o leitor usa as três, sempre dentro das visões dele.
Documentos são consolidados na hora só com o que foi liberado (fora da carteira: 404, como se
não existisse). A contagem do leitor considera só processos inteiros da carteira e só agrupa
por campo, indicador, marco ou `qtd_*`; agrupar por parte fica para ia e curador (é por onde
um CPF revelaria processo de outro cliente).
*Atualizado por D-64: documentos e ficha do leitor saem do consolidado inteiro, não só do que foi liberado por chave.*

**D-54. Ficha com teto de tamanho e trecho suspeito marcado.**
Um andamento de 70 mil caracteres gerava ficha de 73 mil (18 mil tokens no MCP). Cada texto da
ficha é cortado em 1.500 caracteres e a ficha inteira em 30 mil, numa quebra de linha, com a
indicação de onde está o resto (JSON da API). O texto que casa com padrão de instrução a modelo
de IA continua inteiro no dado e ganha uma marca no item da ficha, além do aviso geral. A
suspeita tem cota própria na higiene (avisos de HTML não a empurram para fora), registro próprio
na auditoria (`acao=suspeito`, filtrável em `GET /v1/auditoria?acao=`) e alerta na telemetria
pública só com a contagem.

**D-55. Consumo: observar primeiro, teto alto opcional; tokens recarregáveis.**
Cada requisição autenticada conta por token (impressão, nunca o token) e por minuto. A
telemetria pública mostra só o agregado por papel (total, pico por minuto, barrados) e o
número de tokens inválidos; o detalhe por token, cliente e IP fica em
`GET /v1/telemetria/consumo` (papel ia). Alerta com pico de 600/min ou 80% do teto.
`DATALAKE_LIMITE_POR_MINUTO` (0 = desligado) devolve 429 com `Retry-After`; o curador nunca é
barrado. Contadores em memória, por processo: zeram no restart, o que basta para observar.
`DATALAKE_TOKENS_ARQUIVO` aponta para um arquivo (um `papel:token` por linha) relido quando
muda, somado aos tokens do ambiente: incluir ou revogar cliente sem reiniciar. Arquivo inválido
mantém a lista anterior e o erro aparece no consumo. Tabela de tokens no banco fica para quando
houver gestão de clientes pela API. Atrás do Caddy, `DATALAKE_PROXIES_CONFIAVEIS=*` faz o IP
real aparecer. *Atualizado por D-77: o teto passa a vir ligado (600/min).*

## Descoberta e cadastro de pessoas

**D-56. Descoberta cria a ficha mínima; a captura toma o lugar dela.**
Serviço de descoberta (busca por CPF, CNPJ, OAB, ou uma planilha de CNJs do cliente) manda o
tipo `descoberta`: só o número é obrigatório (segredo de justiça e consulta limitada vêm assim);
classe, distribuição, tribunal e polos entram quando a busca acha. `POST /v1/descobertas:lote`
recebe até 5 mil itens com as etiquetas do serviço e vira um bruto por processo, com a mesma
esteira, validação do CNJ (D-52) e auditoria de sempre. A fonte `descoberta` é declarada
provisória no pacote (`fontes_provisorias`): em cada campo e em cada lista, some assim que uma
captura de verdade traz o dado, sem abrir conflito (a classe da busca não briga com a da capa;
"JOÃO DA SILVA" da busca não fica ao lado de "JOÃO DA SILVA SAURO" com CPF da capa). Processo
que já tem captura só ganha a etiqueta e a busca de onde veio. O enriquecimento usa o que já
existe: `GET /v1/entidades?minima=true&etiqueta=...` lista o que só tem descoberta, e
`POST /v1/pedidos:lote` com a etiqueta põe a capa na fila dos robôs. A entidade guarda quando
nasceu mínima e quando ganhou captura; a telemetria mostra fichas mínimas abertas, paradas há
mais de 7 dias (com alerta), enriquecidas, % enriquecidas em até 7 dias e a mediana de horas.

**D-57. Cadastro de pessoas e advogados por chave forte, escopo da carteira.**
Cada consolidação grava em `vinculos` as partes, os advogados (com quem representam) e as buscas
de descoberta do processo, como `enderecos` (D-31). A pessoa é a agregação por chave: `cpf:` e
`cnpj:` só com dígito verificador válido, `oab:UF123` para advogado (e para a busca por OAB, que
acha o processo antes da capa: a migração de carteira lista onde habilitar com
`GET /v1/pessoas/oab:RN12345/processos`). Nome sozinho não junta ninguém: busca por nome mostra
cada documento numa linha e quem não tem documento à parte, e `GET /v1/pessoas/homonimos`
(papel ia) lista os nomes com mais de um documento, ou com e sem documento, para o curador.
Unir ou separar à mão fica para quando essa fila mostrar volume. O mesmo índice vira filtro da
base (`documento`, `oab`, `polo`): tabela, contagem, etiquetagem em bloco e pedidos por CPF ou
OAB saem sem rota nova. LGPD: o leitor só vê vínculos de processos liberados a ele; buscar um
CPF com token de cliente não revela processo de outro cliente nem que ele existe (404). No MCP,
`processos_da_pessoa` e `buscar_pessoa`. A telemetria pública só conta (pessoas por CPF, CNPJ,
OAB); nenhum nome ou documento sai dela.

## Casos de uso comuns: contato, perfil, IA e receitas

**D-58. Contato da pessoa: por chave forte, com a fonte, leitura auditada.**
Acordo e cobrança precisam de telefone, e-mail ou endereço, que não vêm da capa: vêm da
petição inicial lida por fora, da planilha do cliente, de consulta cadastral. Entram por
`POST /v1/contatos:lote` (robo, ia; até 5 mil), presos a `cpf:`, `cnpj:` ou `oab:` com chave
válida (D-57), nunca a um nome. Tabela própria, como as anotações (D-32): não é fato do
processo. O mesmo contato (telefone por dígitos, e-mail em minúsculas) da mesma fonte atualiza;
de fontes diferentes fica a lista de quem confirma. A ia lê todos; o leitor, os de quem aparece
num processo da carteira dele (D-64) (`GET /v1/pessoas/{chave}/contatos` e no perfil). Cada
leitura vai para a auditoria (`acao=ler_contatos`) com a `finalidade` informada. `DELETE
/v1/contatos/{id}` corrige; `DELETE /v1/pessoas/{chave}/contatos` (curador) atende o pedido de
eliminação do titular (LGPD, art. 18) apagando de verdade. A telemetria pública só conta.

**D-59. Perfil da pessoa: números da base para acordo e para análise de litigância.**
`GET /v1/pessoas/{chave}/perfil` junta o que estava espalhado: processos por polo, tribunal,
classe, desfecho e último marco (do resumo, D-28), por ano de distribuição e mês nos últimos 12
meses, valor da causa somado (sem correção, D-33), contrapartes (polo oposto) e advogados do
lado da pessoa; para OAB, clientes representados e partes contrárias. `sinais` são frases com
fatos medidos (pico mensal, classe dominante, advogado recorrente, clientes distintos, fichas
mínimas): material para análise humana de litigância predatória, nunca rótulo ou conclusão, e
sempre com o aviso de que contam só o que está na base. Leitor: só a carteira (404 fora), com os
contatos de quem está nela (D-64). No MCP, `perfil_pessoa`.

**D-60. Fichas em lote para IA e para trabalhar fora; a devolução diz se a ficha mudou.**
`GET /v1/analises/fichas?<filtro>` (ia; leitor, só a carteira, D-64) entrega o processo inteiro, um por vez, em streaming:
`jsonl` (consolidado, fontes, etiquetas e `versao` = quando o consolidado mudou) para
trabalhar fora, ou `md` (as fichas objetivas, padrão 50 e até 500 por chamada, retomável com
`depois_de`) para colar num modelo. Complementa a tabela (uma linha por processo, D-29) e os
itens em formato longo (D-34). A volta continua sendo anotação (D-32): com `versao_base`, a
resposta de `POST /v1/anotacoes:lote` lista em `desatualizadas` os processos cuja ficha mudou
depois do export; a anotação é gravada mesmo assim (quem decide refazer é quem analisou).
Corrigir fato continua sendo resolução de conflito (D-21) ou captura nova.

**D-61. Arquivo v2: link sem hash, documento pelo nome e dados completos.**
Altera D-36 em um ponto: `sha256` passa a ser opcional, porque quem baixou um documento ou
montou um pacote nem sempre calculou o hash (com hash, a ficha mostra para conferir). `url`
vale como `local`. Documento sem id conhecido vem com `nome` (id `doc:<nome normalizado>`). O
escopo novo `dados` é o pacote com tudo o que se coletou do processo (JSON, ZIP, pasta), id
`dados` ou `dados:<nome>`. Continua sem binário na API e sem parâmetro de sessão no link.

**D-62. Receitas: uma página por tarefa, servida pela API e pelo MCP.**
Cinco softwares e os agentes da equipe vão consumir a base; cada um descobrindo rotas pelo
`/docs` repete erro. `src/datalake/receitas.md` tem uma receita por tarefa comum (ligar um
software, enviar dados, lote por CNJ, descoberta, pessoa, contatos, advogado, IA, exportar,
devolver, links, pedidos, novidades, problema, saúde), com o pedido pronto. Sai em
`GET /v1/receitas` (Markdown ou índice em JSON) e `GET /v1/receitas/{caso}`, para qualquer
token, e na ferramenta MCP `receitas`. Vai na imagem com o código; receita nova é uma seção
`## \`caso\` — Título` e um teste que a confere.

**D-63. Uma migração só antes da produção.**
As migrações 0001 a 0010 nasceram uma por PR, num banco que ainda não foi para produção. Viraram
uma `0001_esquema_inicial` (tabelas, índices e o índice de texto FTS5 de D-47), gerada do
metadata e conferida por `test_schema_matches_migrations`. Banco de teste ou de homologação
anterior é recriado do zero (apague o arquivo; a subida migra). Daqui em diante, toda mudança
de esquema volta a ser migração nova; juntar de novo só se outra vez não houver produção.

**D-64. Leitor vê a ficha inteira dos processos da carteira, e os contatos de quem está nela.**
Substitui o recorte por chave dentro do processo (D-11, D-53) e o "leitor não vê anotações"
(D-32). Os softwares de cliente precisam do mesmo dado que a equipe: o leitor continua vendo só
os processos da carteira (alguma chave liberada a ele ou uma visão sua; fora disso, 404 como se
não existisse), mas, dentro dela, vê o consolidado inteiro (todas as fontes, anotações,
financeiro, documentos), o resumo na lista e as exportações (`/v1/analises/tabela`, `itens` e
`fichas`), filtradas pela carteira. Das etiquetas, só as das visões dele: as outras falam de
outros clientes e da organização interna. Contatos (D-58): o leitor lê os de quem aparece num
processo das visões dele; leitura auditada como a da ia. Contagem por parte e a fila de
homônimos continuam da ia (D-53, D-57). Pendências e brutos continuam da ia.

**D-65. Serviço de IA externo publica dado classificado e envia cru.**
O serviço de IA de fora usa o token `ia`: lê tudo, anota, exporta e agora também publica.
`POST /v1/classificados:lote` (até 500) recebe `{fonte, entidade, tipo, dados, ...}` com `dados`
já no formato do schema do tipo. Cada item passa pelo schema, pela higiene, pela plausibilidade
e pelo dígito do CNJ, como a devolução externa de D-12, e entra na consolidação na hora com a
fonte informada (a prioridade das fontes, D-22, decide contra os tribunais); o bruto guarda o
`dados` para a trilha e o script fica `externo:<autor>`. Item que não passa volta em
`recusados` e não grava nada: quem classificou corrige e reenvia (dado de IA ruim não vira
pendência para a equipe tratar). Reenvio igual é `repetido`. A ia também pode mandar dado cru
pelas rotas do robô (`/v1/brutos`), que segue a esteira de sempre.


## Antes da produção: trilha, replay sem peso e o que o teste autônomo achou

**D-66. Trilha de eventos de negócio, derivada da consolidação.**
Robô e agente perguntam "o que mudou desde ontem?" e, até aqui, só podiam baixar a ficha
(4 a 30 KB) e comparar. A cada consolidação que muda o que se lê, a base compara o resumo de
antes com o de agora (D-28) e as pessoas do processo (chave forte, D-57) e grava só a
diferença numa tabela `eventos` append-only: `processo_novo`, `ficha_enriquecida` (mínima que
virou completa, D-56), `campo_mudou` (antes e depois), `marco_novo`, `itens_novos` (por lista:
andamentos, publicações, documentos, com o último), `conflito_novo`, `pessoa_entrou`,
`pessoa_saiu`, `processo_removido`. Contato novo (`contato_novo`, sem o valor: lê-lo continua
auditado, D-58) e varredura (`varredura`) ficam presos à pessoa. Reenvio idêntico e
reconsolidação sem mudança não geram linha; uma consolidação gera no máximo 60. Escolhido no
lugar de guardar cada versão inteira da ficha (que cresce rápido e repete JSON): poucas
centenas de bytes por evento, sobrevive ao descarte do bruto e à poda de versões (D-69).
`GET /v1/eventos` (leitor: os da carteira; os de pessoa, se ela está na carteira) com cursor
`proximo`, filtros por tipo, processo, pessoa, etiqueta e data; MCP `o_que_mudou`. Prazo:
`DATALAKE_RETENCAO_EVENTOS_DIAS` (730). A **varredura** por CPF, CNPJ ou OAB entra no mesmo
`POST /v1/descobertas:lote` (`varredura: {tribunal, sistema, total}`, com `busca`; pode vir sem
itens quando nada foi achado): a resposta e o evento dizem quantos a fonte informou, quantos
vieram, quantos são novos para a pessoa e para a base, e a variação contra a varredura anterior
do mesmo tribunal/sistema. `GET /v1/pessoas/{chave}/varreduras` e o perfil mostram o histórico:
o robô olha antes de varrer de novo.

**D-67. Contrato de 404: 200 só com dado.**
`GET /v1/entidades/{cnj}` sem ficha publicada (CNJ inválido, captura em pendência, nada
recebido) passa a ser 404; antes era 200 com `consolidado: null`, que software que testa o
status lia como "existe". O corpo do 404 traz `pendentes` quando há captura esperando script,
para a ia saber que há o que tratar. `GET /v1/pessoas/{chave}/processos` segue
`/pessoas/{chave}` e `/perfil`: pessoa fora da base (ou da carteira) é 404; lista vazia só
quando a pessoa existe e o filtro ou a página não trouxe nada.

**D-68. Arquivo frio do bruto: o banco fica leve e o replay alcança o passado.**
Complementa D-05 e D-39. A tensão: apagar o corpo mantém o SQLite pequeno, mas a reanálise de
um processo cujo corpo saiu fica `incompleta`; segurar 180 dias custa ~2-3 GB. Com
`DATALAKE_ARQUIVO_FRIO` (uma pasta: outro disco ou um bucket MinIO/S3 montado com
`rclone mount`), a manutenção escreve o corpo comprimido em `ab/<hash>.zlib` (atômico; mesmo
conteúdo, um arquivo) antes de apagá-lo do banco, em lotes, sem segurar a escrita; erro de
disco não apaga nada. `carregar_corpo` lê de lá quando o banco não tem: reanálise, backtest e
`/v1/brutos/{id}?conteudo=true` funcionam igual. Assim a retenção no banco pode cair para
30 dias sem perder replay. Escolhido no lugar de enviar para S3 pela API (a API não acessa a
rede, D-40; montar o bucket é do host) e de guardar só o último bruto por chave (perderia o
replay das capturas intermediárias, que a coleção usa, D-19). Sem a pasta, nada muda. A pasta
não entra no backup do banco (D-43): copie com rclone. Pendente continua nunca perdendo o
corpo, e o script novo que entra os reprocessa sozinho (D-14): é o ciclo "parser falhou,
melhora, reprocessa". Também resolve o achado de portabilidade no ponto barato: o upsert passa
por `db.inserir`, que escolhe o dialeto (SQLite ou PostgreSQL); o resto do acoplamento ao
SQLite (FTS5, `json_extract`, D-47) continua, como D-02 prevê, e só se paga se a troca vier.

**D-69. Poda de versões limpas, só com o arquivo frio.**
Cada versão limpa guarda o dado inteiro da chave; numa coleção de andamentos que cresce, 50
versões repetem 49 vezes os mesmos itens. `DATALAKE_VERSOES_POR_CHAVE` (0 = todas) mantém as N
mais novas por chave. A versão atual nunca sai (a ficha lê só ela), nem a de classificação
externa (não há corpo para refazê-la, D-12, D-65). Só poda com o arquivo frio ligado: a
reanálise refaz a chave reexecutando todas as capturas do processo, e sem o corpo a versão
velha seria a única prova do que entrou. O que mudou entre as versões podadas fica na trilha
(D-66), e `/v1/chaves/{chave}/versoes` mostra as que restam.

**D-70. Recortes e frescor para robôs e agentes.**
O filtro da base (`/v1/entidades`, tabela, fichas, etiquetagem por filtro e MCP
`buscar_processos`) ganha `tribunal`, `classe` (trecho), `distribuido_desde`/`ate`,
`valor_min`/`max`, `parado_ha_dias` (último andamento ou publicação há N dias ou mais; ficha
sem andamento não conta como parada, é `minima`) e `sem_atualizacao_dias`, todos sobre o resumo
materializado. O MCP passa a expor também `documento`, `oab`, `polo` e `minima`, que a API já
tinha. `POST /v1/entidades:frescor` (robo, leitor, ia; até 5 mil CNJs) responde antes da
raspagem: `inexistente`, `minima`, `velha` (última captura recebida há mais de `dias`; reenvio
idêntico conta, regra nova não) ou `fresca`, e os pedidos em aberto. Diz só existência e
idade, nunca conteúdo, por isso vale para qualquer token.

**D-71. Leitor pede captura para a própria carteira; a base é comum.**
Altera D-35 (só a ia pedia). Os softwares de cliente pedem dado; dois softwares pedindo o mesmo
processo devem ver o mesmo dado e não gerar duas capturas. O leitor usa `POST /v1/pedidos:lote`
com `carteira` (uma etiqueta das visões dele; com uma visão só, ela é o padrão): os processos
ganham essa etiqueta (entram na carteira e aparecem para ele quando capturados) e o pedido
segue a fila de sempre, sem duplicar o que já está em aberto. Limites do leitor: 500 por
chamada, prioridade até 5 (a ia vai até 9), pedido por etiqueta só de etiqueta dele; o teto
por minuto (D-55) vale como para todos. Sobre o "vazamento" de contato e CNJ de outro cliente
em pessoa compartilhada (relatório do teste autônomo): **mantido como está**. Os dados são
públicos e o mesmo advogado, banco ou réu aparece na carteira de vários clientes; o isolamento
continua sendo a carteira (processos por visão/etiqueta, D-21, D-64), não a pessoa. Quem
precisa de dado privado do cliente não o manda como contato: guarda no próprio sistema, ou
usa nomes de `fonte` que não identifiquem o cliente.

**D-72. Extração de OAB em texto e no PDPJ.**
O `captura_jusbr_json` (v6) lia a OAB só de objeto com `oab` em texto ou `numero_oab`/`uf_oab`;
advogado como texto (`"Dra. Maria - OAB/RN 12.345"`, formato JusBR v2) e o PDPJ com `oab` em
lista de `{uf, numero}` saíam com `oab: null`, e o índice por OAB (D-57) ficava vazio para essas
fontes. Agora a OAB sai do texto (o nome fica sem ela), de lista ou objeto, e de `12345/PB`;
fixtures `caso_oab_jusbr_v2` e `caso_oab_pdpj`. Os casos aprovados antes não mudam. Processo já
publicado com a versão anterior: `POST /v1/reanalises:lote` com
`{"script": "captura_jusbr_json", "aplicar": true}` (D-39).

## Pré-produção 3: SELECT seguro, curadoria por agentes e painel de operação

**D-73. Proposta só é aprovável se rodou de verdade; uso proibido não se força.**
O teste pré-produção 3 propôs um script com `open(..., 'w')` dentro de `extrai()` e ele saiu
`aprovavel`: sem pendência do tipo e sem fixture própria, nada chegou a executar, então o audit
hook (D-48) nunca disparou. Agora: (1) a proposta aceita `exemplos` (até 20, `entrada` e,
opcional, `esperado`), que rodam no executor, passam pelo schema e são comparados ao esperado;
(2) sem nenhuma extração boa (exemplo, fixture própria, pendência resolvida ou conferência do
que foi devolvido), a proposta fica bloqueada; (3) a AST é lida antes de rodar e marca em
`seguranca` import de rede, processo, disco, `sqlite3`, `pickle` etc., `eval`/`exec`/
`__import__`/`getattr`, `open` com modo que não seja leitura e atributo dunder; o audit hook que
barra durante a avaliação também entra em `seguranca`. Bloqueio de `seguranca` não aprova nem
com `forcar` (409); `forcar` continua valendo para fixture quebrada ou backtest pior. Os 8
scripts da biblioteca passam limpos pela checagem. A lista é deliberadamente conservadora: um
script que precise de algo dela vai pelo repositório, com revisão de PR.

**D-74. Curadoria por agentes pelo MCP; quem aprova continua sendo o curador.**
O relatório pediu que agentes de IA resolvam pendências sozinhos. O MCP ganha `pendencias`
(grupos abertos), `amostra_pendencia` (conteúdo e schema de N itens de um grupo),
`propor_script` (com exemplos, D-73), `propostas_de_script` e `decidir_proposta`. As quatro
primeiras valem para `ia`; `decidir_proposta` exige token de curador (para `ia` responde "Sem
permissão"). Opção B do relatório: o agente faz o ciclo inteiro até a proposta, a pessoa decide
no painel (D-76) ou num agente com token de curador. Aprovação autônoma (opção A) fica de fora
enquanto o audit hook for a última barreira (D-48).

**D-75. SELECT livre e seguro, só para tokens autorizados.**
Em vez de mais filtros a cada pedido, `POST /v1/consultas:sql` (e a ferramenta MCP
`consultar_sql`) aceita um `SELECT` sobre cinco visões estáveis: `processos` (capa consolidada,
estado, `justica_tr` e `ano` tirados do CNJ, `resumo` e `ficha` em JSON), `partes` (vínculos,
D-57), `etiquetas`, `eventos` (D-66) e `itens` (cada item das listas da ficha). Esquema,
exemplos e funções em `GET /v1/consultas/esquema`. Quem pode: o curador sempre; os demais só se
o rótulo do token estiver em `DATALAKE_CONSULTA_SQL` (`ia`, `leitor@cliente` ou `leitor@*`);
fora da lista, 403. As visões são `TEMP VIEW` numa conexão própria, aberta só leitura
(`mode=ro`, `query_only`); para leitor, as visões já filtram pela carteira dele (D-53, D-64) e
pelas etiquetas das visões dele, inclusive eventos de pessoa ligada a processo da carteira.
Garantias, cada uma testada: um comando por vez; o autorizador do SQLite só deixa ler as visões
(e CTE, `json_each`/`json_tree`) e chamar funções de uma lista fechada, então tabela interna
(`brutos`, `tokens`...), `sqlite_master`, `PRAGMA`, `ATTACH`, `load_extension`, escrita e DDL
são recusados (422); prazo de `DATALAKE_CONSULTA_SQL_SEGUNDOS` (5 s) com interrupção, teto de
`DATALAKE_CONSULTA_SQL_LINHAS` (5 mil) e de 20 MB, no máximo 2 consultas ao mesmo tempo, fora do
laço de eventos. Toda consulta vai para a auditoria (`consulta_sql`, com o texto, linhas e
tempo, ou o erro). Toda visão tem um `WHERE` que lê coluna: sem ele o SQLite achata
`count(*)` numa leitura igual à da tabela interna e o autorizador não teria como diferenciar.
As visões são o contrato: o esquema interno pode mudar por migration sem quebrar a consulta.
Contato (D-60) fica de fora das visões: continua só na rota com finalidade e auditoria.

**D-76. Painel de operação e ajustes de produção.**
O painel (`/ui`) ganha abas para acompanhar e agir, com contadores: **Saúde** (melhorias de
D-41 com evidência, retrato e consumo por token), **Propostas** (avaliação, bloqueios de
segurança, código; aprovar, aprovar forçando quando cabe, recusar, com motivo), **Sinais**
(resolver com o que foi feito), **Eventos** (os 100 mais novos, filtro por tipo, CNJ ou
etiqueta; `GET /v1/eventos?recentes=true`), **Consulta SQL** (editor, exemplos, esquema, CSV),
**Visões** (`GET /v1/visoes`, dar e tirar acesso de cliente), **Manutenção** (rodar e ver as
últimas) e **Auditoria**. O token continua só no navegador e a página não chama nada fora do
serviço. Ajustes do relatório: `deploy/.env.example` com domínio de exemplo
(`datalake.exemplo.com`), `mem_limit` no `compose.producao.yaml` (`DATALAKE_MEMORIA`, 2g por
padrão) e `POST /v1/pedidos:reservar` recusa campo desconhecido (422) em vez de ignorar.
Decisões mantidas: telemetria pública continua `true` porque o painel do Pages depende dela
(D-41; `false` fecha); contato continua compartilhado entre clientes (D-71). *Atualizado por
D-78 (aba Visões vira Clientes e o painel ganha o modo cliente).*

## Go Live: endurecimento rápido, carteira do cliente e telas no README

**D-77. Quick wins de Go Live: o que barra erro bobo antes de virar incidente.**
Substitui o "teto desligado por padrão" de D-55. (1) Token com menos de 24 caracteres, com cara
de placeholder (`TROQUE`, `exemplo`...) ou pouca variedade de caracteres impede a subida, no
ambiente e no arquivo de tokens; a mensagem nunca repete o token. (2) `DATALAKE_LIMITE_POR_MINUTO`
vem 600: um robô em laço não enche a fila de escrita do SQLite; o curador continua passando e
0 volta ao só observar. (3) Toda resposta leva `nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy: no-referrer` e `Permissions-Policy`; o `/ui` leva CSP com nonce novo a cada
carga (`script-src 'nonce-…'`, `connect-src 'self'`, `frame-ancestors 'none'`): dado de
tribunal exibido na tela não executa script. O `/docs` fica sem CSP (o Swagger vem de CDN).
(4) O token do painel fica em `sessionStorage` (some ao fechar a aba) com botão Sair; o
`localStorage` antigo é apagado. (5) Consulta SQL: uma por token de cada vez e
`DATALAKE_CONSULTA_SQL_POR_DIA` (1000; 429), em memória; o curador não tem cota. (8)
`datalake smoke` chama saúde, prontidão, autenticação, telemetria, painel (exige a CSP), SQL,
MCP e receitas, sem gravar nada; o `atualizar.sh` só aceita a imagem nova se o smoke passar e
o CI roda o mesmo smoke dentro da imagem. (9) `datalake verificar-config` (também no log da
subida e em `GET /v1/configuracao`, curador, na aba Saúde) lista erro, alerta e informação:
token fraco, sem curador, teto 0, `leitor@*` no SQL, SQL sem cota, sem backup, sem arquivo
frio. Erro sai com código 1. (10) `/health` e o cabeçalho do painel mostram versão, tag e
commit da imagem (`DATALAKE_IMAGEM_*`, gravados no build). (11) A manutenção roda
`PRAGMA optimize`, e `GET /v1/consultas/lentas` (curador) lista as consultas mais lentas da
auditoria com o p95 e as que estouraram o tempo: é onde vale índice ou coluna nova na visão.
(12) `examples/monitor/` traz o monitor pronto (Uptime Kuma e um workflow n8n). Backup fora
da VPS (itens 6 e 7 da lista) fica para quando o volume de dados pedir: hoje bastam o backup
diário local (D-43) e o snapshot da VPS.

**D-78. Carteira do cliente por etiqueta, no painel e na API.**
O mesmo `/ui` serve o cliente: com token `leitor@cliente` o painel esconde esteira e
curadoria e mostra só **Carteira** (as etiquetas da visão dele, quantos processos cada uma
tem e se é compartilhada), **Processos**, **Eventos** e **Consulta SQL** (se o token estiver
em `DATALAKE_CONSULTA_SQL`). `GET /v1/carteira` dá isso para o leitor (a própria; `?cliente=`
é ignorado) e, para ia e curador, a de qualquer cliente ("ver como cliente"), com os nomes de
quem compartilha cada etiqueta. O leitor sabe que uma etiqueta é compartilhada, nunca com
quem. A aba Clientes do curador mostra cada cliente com as etiquetas, os processos, o SQL, a
marca ⇄ das compartilhadas, dar e tirar acesso e o "ver como". Filtro de etiqueta do leitor
(`/v1/entidades`, `/v1/eventos`) só aceita etiqueta da carteira dele (422): filtrar por outra,
mesmo com `!`, revelaria rótulo interno nos processos que ele vê. Mantém D-71: a base é comum
e dois clientes com a mesma etiqueta veem os mesmos dados.

**D-79. Telas do painel no README, geradas sozinhas.**
`docs/telas/gerar.py` sobe o serviço num diretório temporário, com tokens e processos
sintéticos (fixtures já anonimizadas), e fotografa o painel como curador e como cliente. O
workflow `telas` roda a cada push na `main` que toque `src/datalake/api/` e commita só as
imagens que mudaram, com `[skip ci]`. O README mostra as telas; o histórico de
`docs/telas/*.png` mostra o que mudou. Nenhum dado real passa por ali.

**D-80. Supervisão operacional individual, somente leitura.**
Estende D-10 e D-74. O supervisor@nome tem alcance global nas consultas autorizadas
explicitamente e não herda as escritas de ia. A API decide as permissões também para o MCP.
A auditoria identifica operador e token nas tentativas de leitura operacional. A amostra exige
grupo e limite de até cinco por chamada. O curador mantém a decisão sobre scripts. Ver
[plano, ativação e limites](agentes.md).

**D-81. Histórico de atendimento separado do estado do sinal.**
Preservamos os contratos da D-42. Uma tabela adicional registra o andamento com autor e
responsável. Para o cliente, a autorização usa o resumo SHA-256 da entrada completa de
autenticação na abertura. A impressão curta serve apenas à auditoria. Notas, vínculos e
resoluções antigas são internos. Só resposta_cliente é explicitamente pública para o autor.
Ver [fluxo, migração e limites](agentes.md).

**D-82. Isolamento de propostas e regressões impeditivas.**
Atualiza D-48, D-73 e D-74. Antes da aprovação, toda proposta da API passa por análise
estática e, se permitida, por execução em filhos descartáveis com seccomp e limites de
recursos. A ausência de isolamento impede a aprovação. O backtest compara também o
roteamento e a perda de campos em saídas válidas. O curador não pode ignorar bloqueios,
mesmo usando forcar. Propostas antigas precisam de nova avaliação. Nenhum token ganha
permissões. [Operação, limites e reversão](agentes.md).

**D-83. Reavaliar na aprovação.**
O resultado do envio pode envelhecer enquanto chegam capturas. O curador só publica
após nova avaliação isolada da proposta com a biblioteca ativa. Uma regressão nova
impede a gravação mesmo com forcar. O registro aprovado preserva os dois resultados.
As entradas privadas ficam no JSON da proposta aprovável até a decisão, sem migração.
Propostas antigas abertas precisam de reenvio. [Limites e reversão](agentes.md).

**D-84. Ativação recuperável e reversão pelo curador.**
A publicação usa uma transação para registrar scripts, fila, auditoria e decisão.
O diário local permite restaurar o arquivo anterior após interrupção antes do commit.
O histórico imutável de scripts fornece o código para reverter uma versão local.
A reversão exige motivo e confere a origem e o SHA vigente. Alterações históricas
exigem reanálise explícita. Sem migração. [Roteiro de aceite](agentes.md).

**D-85. Homologação da supervisão (#24).**
Etiquetas de captura aguardam publicação válida. Etiquetagem explícita continua
independente. Carteiras e pedidos por etiqueta desconsideram identificadores fora
do padrão CNJ ou com dígito inválido. O grupo mostra a falha pendente mais recente.
O contrato MCP distingue falha de resultado vazio e o OpenAPI declara Bearer.
O histórico de anotações identifica divergências entre valores ativos e separa o
nome informado do papel e da impressão autenticados. [Migração](agentes.md).

**D-86. Monitoramento de pendências por janela.**
A primeira entrega calcula taxas sob demanda, em janelas completas, com mínimo de
observações em ambos os períodos. A fonte mantém seu próprio total para continuar
comparável após uma troca de parser. A chave identifica o período e o grupo para
evitar notificações repetidas no consumidor. [Semântica e limites](agentes.md).

**D-87. Operação assistida e saídas por cliente (#27).**
*Os adaptadores por cliente saíram em D-165.*
O radar compara publicações limpas para detectar campos que deixam de ser extraídos.
Boletins internos são opcionais, persistidos por destino e janela. As amostras de
reparo são pseudonimizadas por pacote. Não se modifica o corpo original.
Adaptadores recebem apenas a ficha consolidada autorizada por visão. A execução usa
seccomp-v1 em filho novo por ficha, inclusive no consumo. Proposta e aprovação
validam casos atuais e anteriores. O curador decide e reverte em transação auditada.
[Procedimentos, escopo e limites](agentes.md).

**D-88. Plantão opcional e decisão humana.**
O fechamento do radar alimenta uma fila interna de sinais por fonte e tipo.
A marca por dia e os sinais são gravados na mesma transação. Uma nova observação
atualiza a evidência sem apagar o diagnóstico anterior. Propostas de parser podem
informar sinal_id para registrar o vínculo atomicamente. O resumo separa trabalho
de investigação e decisões de curadoria. O agendamento de inferência fica no
cliente MCP. [Configuração e limites](agentes.md).

**D-89. Reparo local e autorização de escrita (0.2.0).**

O agente pode recuperar evidências e testar código isoladamente antes de
propor mudanças. Para proteger publicações existentes, apenas o curador pode
aplicar reanálises, inclusive em lote. Automações que usavam IA para aplicar
devem separar simulação e decisão. A aprovação preserva a fila automática
por padrão e permite optar por um grupo específico em uma segunda chamada.
Veja o [roteiro de reparo](agentes.md).

**D-90. Consulta parcial e projeção AB2L (#33).**

A capa v4 estende a acumulação da D-19 a campos não vazios e vínculos.
Para a trilha da D-66, omissão de pessoa em captura parcial deixa de indicar saída.
A comparação entre fontes da D-51 usa minuto, grau e sinônimos declarados no
pacote para andamentos. O grau delimita classe e órgão. O adaptador padrão
projeta o consolidado sem substituir os adaptadores por cliente. O isolamento
continua fechado durante o relato de exceções, que usa o número da linha em memória.

**D-91. Acesso temporário a amostras (#33).**

O papel amostras tem cota compartilhada por janela, baseada na auditoria.
A rotação não reinicia a cota. Como exceção à D-55, falha no arquivo de tokens
bloqueia o papel amostras. Consulte o [guia de operação](agentes.md)
para limites, revogação e validação antes da implantação.

**D-92. Acervo, referências e curadoria (0.3.0, #35).**

O recebimento e a data de captura são independentes. A importação histórica
explícita preserva a cronologia sem alimentar a trilha recente da D-66.
O catálogo guarda o par mascarado e a versão do script. Ensaios usam o
original enquanto a retenção permitir. A decisão de conflitos e sua reversão
passam a exigir curador, inclusive na API. O descarte e sua auditoria ocorrem
na mesma transação. [Guia de operação](agentes.md).

**D-93. Diagnóstico e lotes (0.3.1).**
A semelhança estrutural orienta a triagem sem combinar filas. O cache de
conteúdo termina com o lote. Referências ativas protegem mudanças de parser
na proposta e na aprovação. Restrinja o acesso aos comparativos, que podem
conter dados pessoais. [Plano, resultados e limites](versoes.md).

**D-94. Triagem de referências antes de propor um parser.**
O catálogo da API e do MCP filtra por script, arquivamento e mudança da
ficha antes da paginação. A consulta compara assinaturas sem devolver
amostras e mantém referências antigas sem marca de arquivo como ativas.
A triagem é informativa. Proposta e aprovação continuam executando as
validações. Fica para uma próxima etapa sinalizar a disponibilidade do
corpo original após a retenção. [Uso no MCP](agentes.md).

**D-95. Localização do original na triagem de referências.**
Implementada a indicação de origem na API e no MCP. O catálogo verifica
presença no banco na mesma consulta e procura cada hash restante uma vez
por página, fora da conexão e do loop assíncrono. A política de retenção
e a validação obrigatória continuam iguais. Falta medir a latência em
volumes remotos com muitas referências fora do banco.
[Guia de triagem](agentes.md)

**D-96. Diagnóstico operacional unificado.**
A leitura reúne o resumo do plantão e os grupos com capturas pendentes.
A prioridade protege a identidade do processo antes de considerar volume.
O último motivo orienta a investigação sem incluir erros livres ou corpos.
A consulta não abre sinais nem executa ações. A correlação automática de
relatos com grupos permanece fora do escopo porque podem se sobrepor.
[Guia de diagnóstico](agentes.md)

**D-97. Descoberta pública e preparação de reparos.**
A raiz do serviço oferece navegação, links HTTP de descoberta, guia de
agentes e catálogo estático próprio com URIs relativas à origem. A página
não recebe credenciais nem consulta dados de produção. O painel permanece
em `/ui`. A preparação por grupo reutiliza a máscara e o catálogo de
referências e mantém as permissões operacionais. Não publica código.
Após a atualização da instância, verificar o encaminhamento das novas
rotas no proxy HTTPS. [Guia](agentes.md)

**D-98. Cliente de integração para agentes e softwares.**
O catálogo, a homepage e o guia de agentes apontam para o mesmo arquivo
Python testado na suíte. A descoberta não envia o token. O cliente usa
rotas fixas na origem informada, recusa redirecionamentos e só grava com
o comando enviar. O exemplo cobre o transporte MCP HTTP sem estado desta
instância. Fica pendente validar o caminho público no proxy da implantação.
[Guia executável](agentes.md)

**D-99. Capacidades do token atual.**
A descoberta autenticada por MCP e HTTP relaciona ferramentas às dependências
de autorização da API. A inicialização indexa os perfis fixos. A consulta
reavalia as condições de SQL, telemetria e amostras. A resposta é privada,
sem cache ou identificação do cliente. A lista geral do MCP continua disponível.
A suíte exige uma entrada para cada ferramenta e verifica os nomes das rotas.
Ao criar variantes ou restrições por argumento, atualizar o mapa e os testes.
[Guia de conexão](agentes.md)

**D-100. Consolidação da 0.4.0.**
O CI passa a verificar o portal, a cópia do cliente Python e a separação
entre proposta e aprovação na imagem. O cache público de telemetria fica
restrito ao modo público. [Resultados, escopo e atualização](versoes.md)

**D-101. Controle de profundidade e triagem sob carga (#47, 0.4.1).**
A entrada JSON é verificada iterativamente antes do parser recursivo.
O MCP valida o tamanho da lista antes da chamada HTTP e restringe a
descoberta de amostras por requisição. O descarte de ruído exige adesão
explícita por fonte e tipo e mantém auditoria transacional. A vaga única
para ensaios e a durabilidade do SQLite permanecem inalteradas.
[Limites, configuração e medições pendentes](versoes.md)

**D-102. Consolidação de capturas judiciais e diagnóstico de HTML (#49–52).**

O plano é manter o original para auditoria, permitir diagnóstico paginado pelo MCP e
consolidar fontes complementares sem inflar a contagem de eventos. Implementado no
pacote jurídico e na projeção AB2L, com exemplos sintéticos na biblioteca e testes de
integração em `tests/test_fontes_operacao.py`.

- `captura_jusbr_json@7` trata também o envelope DJEN. Um item avulso continua
  publicando só a comunicação. Esse script e `djen_publicacao_json@4` reconhecem
  sucesso com count zero e items vazio. A saída explícita `{"sem_efeito": true}`
  encerra o bruto como sem_mudanca sem publicar registros. OAB da publicação permite
  encontrar o processo sem inferir quem o advogado representa.
- Os parsers de captura `eproc_captura_html@2` e `pje_autos_html@2` recebem a
  projeção de HTML v1 em memória. O alerta de página parcial informa a página
  observada. A coleta das demais páginas cabe ao robô. Para avançar em amostra
  mascarada, passe `proximo_inicio` como `inicio` em `preparar_reparo` ou
  `amostra_pendencia`. O corte vem depois da máscara. A limpeza preserva URLs e
  handlers com argumentos identificadores. Nunca renderize a projeção como HTML confiável.
- Um grau ausente pode ser completado. Graus explícitos diferentes continuam separados.
  Publicações no diário usam descrição e data citada. Eventos do eproc podem ter
  complementos no mesmo segundo. As variantes ficam na ficha. OAB de outra UF só
  complementa o mesmo nome dentro da mesma parte, sem conflito de documento.
- Validação local dos oito anexos em base descartável resultou em 34 movimentos e
  31 documentos com eproc, 58 e 49 com PJe e 101 movimentos no terceiro processo.
  O cruzamento JusBR usou dados sintéticos. Nenhum anexo integra o repositório.

**Pendente na implantação.** Conferir scripts locais que também reconheçam esses layouts
(em especial `djen_captura_json`), comparar uma amostra com o código nativo e retirar
sobreposições antes de reprocessar. Reavaliar os brutos antigos por lote e acompanhar
conflitos, contagens e pendências. A mudança de parser não reescreve o histórico sozinha.

**D-103. Credenciais de carteira com triagem opcional (0.5.0).**
*Atualizado por D-104: acesso numa chamada, visão geral e pedido direto.*

Complementa D-55, D-71, D-77 e D-78. Mantemos as permissões de tokens configurados
por ambiente e arquivo. O curador emite credenciais dinâmicas com escopo obrigatório
de cliente, validade e revogação individual. Guardamos SHA-256 do segredo aleatório
de 256 bits. API e MCP verificam o mesmo cadastro em cada chamada. A lista explícita
de leituras evita conceder novos endpoints por acidente. Contatos e varreduras de
pessoas compartilhadas ficam fora desse acesso. O painel exige autenticação válida
antes de exibir dados ou iniciar consultas de trabalho.

A solicitação opcional é a única escrita dessas credenciais. A migração 0008 separa
solicitação de cliente e pedido de robô. Encaminhar exige IA ou curador, não altera
etiquetas e reaproveita a fila D-35. A resposta DJEN é evidência para triagem.
Operações são auditadas sem gravar o segredo ou a publicação na auditoria.

Fluxo implantável, testes realizados e verificações pendentes estão nas
[notas de 0.5.0](versoes.md). Próximos passos incluem retenção de solicitações e
avaliação das taxas de recusa e tempo até a captura.

## Cliente como consumidor: acesso, pedido, formato e PDF (0.6.0)

**D-104. Compartilhar é uma chamada; o acesso é por etiqueta ou geral.**
*Atualizado por D-236: o que a base já tem sai na hora, sem revisão.*
Substitui, em D-103, o cadastro em duas etapas, "encaminhar não altera etiquetas" e "a
solicitação é a única escrita". O uso mostrou que dar acesso custava passos demais: associar
etiqueta, emitir, explicar a conexão, decidir cada pedido e etiquetar à mão.

- `{"cliente": "acme"}` basta: cliente novo ganha a etiqueta `cliente_acme`; cliente existente
  mantém a visão que tem. Etiqueta diferente da que ele já tem responde 409, porque quase
  sempre é nome trocado; ampliar continua explícito.
- **Visão geral** é a visão `*` em `visoes`. Vale para o cliente (todos os tokens dele, também
  os do ambiente) e sai como qualquer outra visão. Ela abre as fichas, não a curadoria: etiqueta
  interna, nome de outro cliente, pendência, contato, varredura e fila continuam fora. No código
  ela é um atributo da carteira (`Carteira.geral`): a consulta que esquecer de olhá-lo mostra
  menos, nunca mais.
- **Pedidos** têm três modos por token: `nao` (padrão), `revisar` (a triagem de D-103) e
  `direto`, em que o pedido vai para a fila de D-35 e o processo ganha a etiqueta do cliente.
  O modo direto é uma decisão de confiança do curador: quem o tem passa a ver qualquer processo
  cujo número informe, inclusive um que a base já tinha. Teto por cliente em 24 h
  (`DATALAKE_SOLICITACOES_DIRETAS_POR_DIA`); acima dele o pedido cai na revisão, não se perde.
- O pedido é por peça: `dados` (capa e andamentos), `peticao_inicial`, `copia_integral` ou outra
  do catálogo. O que a base tem há menos de 7 dias volta como `disponivel`, sem ocupar robô.
- Na revisão, `liberar` põe o processo na carteira junto com o encaminhamento. É opcional na
  API e no MCP, como antes; no painel vem marcado e à vista.
- Renovar (`PATCH`) mantém o segredo: trocar validade não pode exigir mexer no sistema do
  cliente. Token revogado não volta.

Tokens da 0.5.0 seguem iguais: `solicitar` guarda 0 e 1 com o mesmo sentido, e 2 é o direto.

**D-105. Um formato próprio por cliente, declarado em JSON Schema.**
*Completado por D-165: basta um exemplo preenchido; o JSON Schema continua aceito.*
O cliente cadastra o schema que o sistema dele já usa e recebe a ficha nele com
`?formato=modelo`, uma a uma ou em lote. Cada propriedade acha a origem pelo nome
(`numeroProcesso`, `vara`, `autores`) ou por `x-origem`/`x-filtro`. Nada de código nem de
expressão: o processo da API não executa o que vem de fora (D-08), e `pattern` e `format` são
ignorados porque regex de terceiro poderia travá-lo.

É um só por cliente, de propósito: dois formatos por sistema viram suporte. Por padrão a chamada
**ensaia**: mostra de onde sai cada campo, o que ficou sem origem e um exemplo com um processo da
carteira; só `aplicar=true` grava. Campo obrigatório sem dado sai nulo e vira aviso, nunca um
valor inventado. O formato é uma vista: não muda a ficha, o consolidado nem o que o cliente
enxerga. Com a solicitação, é a única escrita de um token compartilhado, e só alcança o dele.

**D-106. A API entrega o PDF que está ao alcance dela.**
Completa D-36, que deixou "servir o PDF" para quando houvesse consumidor. O binário continua fora
do banco. `POST /v1/entidades/{cnj}/arquivos` é o atalho para anexar um link: passa pela mesma
esteira do tipo `arquivo`, então fica versionado e atende o pedido em aberto. Baixar redireciona
para link `http(s)` e entrega `file://` só de dentro de `DATALAKE_ARQUIVOS_DIR` (caminho
resolvido, sem `..` nem link simbólico para fora; a pasta não pode conter o banco). `s3://` e
`smb://` respondem 409 com o local: assinar link pede credencial de armazenamento no serviço, e
isso espera um caso real. A API nunca busca a URL por conta própria.

Petição inicial baixada como PDF fecha o pedido `peticao_inicial`: o catálogo passa a aceitar,
para essa peça, um `arquivo` de nome "Petição inicial" (`por_tipo`), além do documento com texto.

## Ninguém fica sem saída: agentes e clientes (0.7.0)

**D-107. O MCP anuncia e explica só o que o token pode; erro diz o próximo passo.**
*Completado por D-142: lista curta para o cliente, e argumento que não existe é erro. D-167: a equipe também começa por
uma lista menor.*
Substitui, em D-49, a lista única de ferramentas e, em D-104, "é a única escrita". Um cliente lia
instruções de curadoria e um robô recebia 68 ferramentas para usar 9. Lista longa custa contexto e
faz o agente tentar o que dá 403.

- `tools/list` e as instruções saem conforme o token, do mesmo catálogo de `minhas_capacidades`.
  Isso só **esconde**: quem autoriza continua sendo a rota da API, então quem chamar pelo nome uma
  ferramenta fora da lista recebe a resposta de sempre.
- `/mcp?perfil=consulta|curadoria|parsers` encurta a lista de quem cura para o trabalho da vez.
  Interseção com o que o token pode, nunca soma. Sem `perfil`, vem tudo o que o token alcança.
- Ficha não encontrada diz o que fazer com as ferramentas que o token tem: completar o número,
  corrigir o dígito ou pedir a captura. O texto é o mesmo exista ou não o processo na base, para
  não contar a um cliente o que é de outro.
- O cliente compartilhado passa a poder reportar problema e acompanhar a resposta do próprio
  aviso. Sem isso, o dado errado só voltava por fora do sistema. Teto de 50 por dia por token.
- As receitas que ele lê são só as dele; as demais citam rotas que o token não alcança.
- Pedido em lote (`POST /v1/solicitacoes:lote`, até 100) e decisão em lote (`:decidir`, até 500):
  cada item é uma transação, um errado não derruba os outros e repetir é seguro.
- A lista de solicitações ganha `recentes` e `antes_de`. Sem eles, a API responde na ordem da
  0.6.0; no painel e no MCP, os mais novos vêm primeiro.

**D-108. O pedido que termina vira evento só de quem pediu.**
O cliente só descobria que a captura terminou consultando a lista. `pedido_concluido` entra na
trilha de D-66 com dono (`eventos.cliente`): capturado, sem acesso, inexistente, não localizado,
esgotado, vencido, cancelado ou recusado. Evento com dono não aparece para outro cliente, nem com
visão geral, nem na visão `eventos` do SQL de um leitor, porque quem pediu o quê é informação do
cliente. O aviso não abre o processo: na revisão, ver a ficha continua dependendo de `liberar`.
Evento sem dono segue como era. Webhook fica para quando houver quem o receba.

## Uma pessoa, um registro; e o que olhar depois de atualizar (0.8.0)

**D-109. OAB suplementar é apelido, rótulo não é divergência, e a operação vê o que ficou para trás.**
Resolve a issue 57. Completa D-51, D-57 e D-102 e, em D-90, a acumulação da capa.

*Advogado com OAB em mais de uma UF.* A ficha já juntava as inscrições (D-102), mas o índice de
pessoas gravava uma linha solta por OAB, e a mesma pessoa saía duas vezes. A suplementar passa a
apontar para a principal (`vinculos.principal`, migração 0011).

- Busca por nome, homônimos, contagens e a visão SQL `partes` mostram um registro, com todas as
  inscrições. Qualquer OAB acha a pessoa e soma os processos de todas.
- A ligação vale entre processos: se a ficha de A junta RN e PB, o processo B, que só tem a PB, é da
  mesma pessoa. A regra que junta continua a da D-102; nome igual sozinho não junta ninguém.
- Um leitor só usa ligações feitas em processos que ele enxerga. Senão, a resposta contaria a ele o
  que está na carteira de outro.
- `chave` volta como foi pedida, para não quebrar quem compara; a principal é a primeira de `oabs`.
  O filtro `oab` de `/v1/entidades` continua literal: processos em que aquela inscrição aparece.
- Contatos e a eliminação do titular (D-58) alcançam todas as inscrições.
- Na trilha, cada inscrição segue tendo o seu evento. Mudar isso na atualização viraria uma onda de
  `pessoa_saiu` falsos.

*Rótulo de documento.* Mesmo `id` em duas fontes, com o nome escrito de outro jeito, não é
divergência: um texto contém todas as palavras do outro, é nome de arquivo contra descrição, ou só
repete o tipo. Fica o mais informativo, e o nome do arquivo vai para `nome_arquivo`. "Sentença" e
"Decisão", ou dois arquivos de nomes diferentes, continuam divergindo. `seqN` não conta como o mesmo
`id`: é a posição na lista de uma fonte.

*Script local sobre a biblioteca.* A D-102 deixou essa conferência para uma pessoa lembrar. Ao subir,
o serviço passa a medir, com as fixtures e no executor isolado (D-08), qual script local reconhece o
layout de um da biblioteca. Avisa em `/health` (só a contagem), na telemetria e nas melhorias. Não
muda qual script vale.

*Reprocessar depois de atualizar.* `datalake reanalisar`, `POST /v1/reanalises:lote` e a ferramenta
`reanalisar_defasadas` aceitam `fonte` e avançam por cursor. Sem o cursor, a ficha que a reanálise
deixava igual voltava em toda chamada e o lote não passava dela. Simular continua sendo o padrão, e
só o curador aplica (D-39).

*Captura sem data.* A ordenação já usava a chegada quando o robô não informa `capturado_em`. A ficha
passa a mostrá-la como "estimado", e o JSON traz `recebido_em`. `capturado_em` continua nulo:
estimativa não vira dado.

*Captura parcial.* O aviso fala da última captura, não do processo, e a acumulação da D-90 o
mantinha para sempre. Campo listado em `x-transitorio` pode ser apagado por um nulo explícito do
script. `pje_autos_html@3` manda esse nulo quando a página é única; HTML sem a contagem de páginas não
prova nada e deixa o aviso como está. Com isso, `capturas_parciais` e `apenas_parciais` contam o que
falta de fato. Limite conhecido: quem captura página por página ainda vê o aviso da última.

*Bytes do bruto.* Texto e HTML são guardados como chegaram, inclusive CRLF, e `hash_bruto` é o SHA-256
desses bytes em UTF-8. As exceções já existiam: outro charset vira UTF-8, o caractere nulo sai
(D-46), HTML acima do limite é cortado com aviso e JSON é regravado. Quem trocava CRLF por LF era
`datalake ingerir`, ao ler o arquivo; corrigido.

*Projeção.* `PROJECAO` entra no `regras_sha`. Mudança no código da consolidação passa a recalcular as
fichas ao subir, como já acontecia com as regras do pacote (D-20).

## Agentes e softwares leem em pedaços; a curadoria anda em lote (0.9.0)

**D-110. A ficha diz se dá para confiar, e o resto dela sai em páginas.**
Completa D-49 e D-64. Ajusta o frescor da D-70.

*Posso confiar?* A ficha e o resumo trazem `confianca`: `em_dia`, `conferir` (fontes discordam) ou
`recapturar` (mínima, parcial ou última captura há mais de 30 dias), com os motivos, a idade e o
próximo passo. Fala da captura, não do processo: andamento novo no tribunal só aparece depois de
capturado. O pedido em aberto aparece para a equipe; o cliente vê só o que ele mesmo pediu (D-108).

*Última captura.* A mesma conta passa a valer em `POST /v1/entidades:frescor`, com duas mudanças:
acervo histórico conta pela data dele, não pela do envio, e captura descartada não deixa a ficha em
dia. Antes, subir hoje um arquivo de 2020 fazia o processo parecer atualizado.

*Em páginas.* `GET /v1/entidades/{cnj}/andamentos` traz andamentos ou publicações do mais novo para
o mais antigo, com filtro por data e palavras. O cursor é a posição contada do mais antigo: item novo
entra no topo e não desloca a página seguinte. `GET /v1/fichas` traz até 20 processos; o que não
couber no teto volta em `faltam`. Número alheio e número inexistente têm a mesma resposta.

*JSON no MCP.* As ferramentas de lista aceitam `formato="json"`. O texto continua o padrão (D-49).

**D-111. O MCP escreve, e a curadoria decide em lote.**
Substitui o trecho da D-49 que deixava a escrita de fora "até o uso de leitura mostrar o que falta".
Mostrou: a IA lia, concluía e parava, porque a conclusão só entrava pela API.

- `etiquetar_processos` e `anotar_processos` usam as rotas de sempre, com o papel do token. Número
  errado recusa o lote inteiro: um dígito trocado criaria um processo fantasma. Se a etiqueta abre o
  processo a um cliente, a ferramenta não grava e diz quem passaria a ver; `liberar_cliente=true`
  confirma. Na API o aviso é opcional (`avisar_clientes`), para não quebrar quem já a usa.
- `listar_conflitos` traz os valores, as fontes e uma sugestão com motivo e certeza. A certeza só é
  alta quando mais fontes dizem o mesmo. `resolver_conflitos_em_lote` simula por padrão; aplicar é do
  curador, um processo por transação, cada decisão na auditoria. Só aceita valor que alguma fonte
  informou: valor novo continua um por um.
- `pedir_capturas` conta antes e grava com `aplicar=true`. `parciais=true` refaz as incompletas.
- `o_que_fazer_hoje` (`GET /v1/curadoria/hoje`, aba **Hoje**) junta o que espera uma decisão, do que
  mais atrasa o cliente ao que pode esperar, com a ferramenta de cada item. Proposta aponta para a
  leitura dos testes, nunca para a aprovação. De quem é o token que vence, só o curador vê.

**D-112. O cliente baixa só o que mudou e sabe antes quando o token vence.**
Completa D-104 e D-108.

- A ficha responde `ETag`; com `If-None-Match`, 304 sem corpo. A idade da captura fica fora do
  cálculo, senão ele mudaria a cada segundo, e a última captura vem em `X-Datalake-Ultima-Captura` nos
  dois casos. `no-store` continua: a economia é de quem guarda por conta própria.
- Nos últimos 14 dias do token: aviso em `/v1/quem-sou`, `/v1/capacidades`, no guia do MCP, no painel
  e no cabeçalho `X-Datalake-Token-Dias`. O curador vê na fila do dia e em **Clientes**. Token vencido
  responde 401 com a data; revogado ou inventado continua "token inválido".
- `/consumir.py` é o cliente de leitura. `sincronizar` compara a lista com a pasta em vez de seguir os
  eventos, porque processo antigo recém-liberado não gera evento. O fluxo n8n segue os eventos e só
  avança o cursor depois que o passo do cliente termina.

Webhook continua de fora (D-108).

**D-113. Eficiência em seis sinais, e estresse no CI.**
Completa D-41 e D-77.

`GET /v1/eficiencia` reduz a telemetria a um semáforo, uma frase e seis perguntas: a API responde
rápido, a esteira anda sozinha, a captura vira ficha logo, os robôs trabalham à toa, o que se pede
chega, as fichas estão em dia. O pior sinal dá a cor. Com pouco volume o sinal não opina, para um
caso isolado não virar alarme. Só agregados, como a telemetria, e fechada junto com ela.

O tempo da API vem das últimas 2 mil requisições, não da média desde a subida, que esconde a piora.
Ficam fora as que demoram por natureza (espera longa, exportação, ensaio). A conta das fichas em dia
lê a tabela de brutos inteira e vale por 10 minutos.

`tests/test_estresse.py` sobe o serviço de verdade com SQLite em disco: robôs, clientes, IA e curador
juntos com backup no meio; `kill -9` durante o envio; cinquenta pedidos do mesmo processo; e leitura
com volume. Falha com erro 5xx, "database is locked", captura aceita que não virou ficha, dado de um
cliente em resposta de outro ou banco sem integridade. Pequeno na suíte, maior num job próprio do CI,
que publica as tabelas. O limite de tempo é folgado (p95 de 2 s): máquina de CI varia, e o que se quer
pegar é a rota que ficou dez vezes mais lenta.

## Relação de processos sem formato (0.10.0)

**D-114. A relação entra como vier; as descobertas se somam.**
Completa D-56 e D-57, e substitui em D-56 a regra implícita de que a última descoberta valia sozinha.

*O problema.* `POST /v1/descobertas:lote` só servia a quem já falava o nosso formato: coluna "Nº
Processo" era recusada, e "Autor" ou "Fonte" sumiam sem aviso. E cada descoberta trocava a anterior:
o processo achado pelo CPF e depois pela OAB deixava de aparecer no CPF.

*A entrada.* `POST /v1/relacoes` recebe texto, lista de objetos, lista de linhas ou o JSON do pandas,
acha as colunas pelo nome e junta as linhas do mesmo processo. Vira o mesmo tipo `descoberta`, na
mesma esteira. O reconhecimento de coluna é uma tabela de nomes, não um script: nada de terceiros
roda na API (D-08). Quem envia corrige com `colunas`. Coluna desconhecida é dita na resposta e fica na
captura; linha recusada volta com o número dela e o motivo.

- **Origem.** `origens` guarda a fonte e a pesquisa que a usou. Em segredo de justiça é tudo o que
  existe além do número, e a ficha diz isso em vez de sugerir captura (`restrito`).
- **Nome** pode ser a pesquisa, mas não junta pessoas nem cria vínculo (D-57): fica só na origem.
  Documento que não confere não vira pesquisa: ligaria o processo a outra pessoa.
- **Número estragado pelo Excel:** zero à esquerda volta se o dígito verificador confirmar; dígito
  perdido é recusado com a explicação.
- **O que é novo.** A resposta separa `novos` (a base não tinha), `novas_buscas` e repetidos. Repetido
  não vira captura: um worker diário não enche a fila nem o histórico.
- **Não enriquece.** Captura é pedida à parte, pela etiqueta. Uma planilha de 5 mil linhas não pode
  ocupar os robôs por descuido.
- **Cliente.** No MCP, etiqueta que abre o processo a um cliente pede confirmação, como em D-111. Vale
  em dobro para busca por nome, que traz homônimo.

*A soma.* O esquema `descoberta` v2 acumula (`x-acumular`) com ordem estável (`x-ordem-estavel`), para
duas buscas alternadas não criarem uma versão por dia. O preço: tirar um dado errado exige reenviar o
certo ou ter a captura. A reanálise (D-109) refaz as fichas que perderam dado antes.

*Fora por enquanto.* Arquivo `.xlsx` (colar da planilha resolve, sem biblioteca nova), processo sem
CNJ e a lista de quem monitorar.

## Pedir e receber; painel por tarefa (0.11.0)

**D-115. Uma chamada pede e entrega.**
*No MCP, substituído por D-143: ler não pede captura.*
Completa D-105 e D-111. Substitui neles o campo `estado` que o cliente via.

*O problema.* Para ter um processo, o cliente consultava, recebia 404, pedia a captura, consultava a
fila e voltava à ficha. O 404 dizia "peça a captura" mesmo a quem já tinha pedido, e a situação vinha
em dois campos (`estado` e `captura`) com palavras da equipe.

- **`POST /v1/processos`** entrega a ficha do que está em dia e pede o resto. Repetir a mesma chamada
  é acompanhar: não cria pedido novo. Falha recente também não vira pedido a cada volta.
- **Situação única:** `pronto`, `capturando`, `em_analise`, `nao_deu` ou `invalido`, com o motivo.
  `estado` continua para a equipe, que decide a fila por ele.
- **Previsão** é a mediana do que já foi entregue da mesma peça. Sem amostra, fica vazia: um prazo
  inventado é pior do que nenhum.
- **"Em dia" é quando o tribunal foi visto**, e não quando a ficha foi publicada. Reanalisar ou importar
  acervo antigo fazia dado velho passar por novo, e o pedido não chegava ao robô.
- **Número com dígito errado** é 422 com a explicação, e não "não encontrado". A equipe ainda abre o
  que estiver pendente com esse número.
- As regras de visibilidade (D-64, D-107, D-108) não mudam.

**D-116. O que falta é dito, e só se pede o que pode trazer.**
Sete dados essenciais: classe, órgão julgador, distribuição, valor da causa, partes, documento de parte
e andamentos. A ficha diz quais faltam e qual peça pode trazê-los. Se a peça já foi capturada e o dado
não veio, não há o que pedir: repetir a captura gastaria o robô à toa. A mesma conta vale para a
carteira (`GET /v1/faltas`), para o filtro `falta` e para o pedido em lote.

A **ficha simples** (`formato=simples`) traz o valor direto em cada campo e, em `fontes`, de onde cada
um veio e quem discorda. A completa repete em `registros` o que já consolidou, e não muda.

**D-117. Manter atualizado é uma regra, não um agendador de quem consome.**
Uma regra por processo ou etiqueta: de quantos em quantos dias e quais peças. O serviço varre a cada
hora e põe na fila o que venceu, com prioridade abaixo de qualquer pedido de pessoa e com teto por
volta. O que está em dia não é pedido; segredo de justiça sem captura fica de fora. Só `ia` e `curador`
criam regras: ela gasta robô todo mês, e o cliente já tem o pedido avulso.

**D-118. Cada um vê a sua parte: contrato, ferramentas e painel.**
Substitui em D-76 as abas de operação lado a lado e em D-78 a carteira como primeira tela do cliente.

- **Contrato.** `/docs/cliente` e `/openapi-cliente.json` têm só as rotas do cliente, com as respostas
  descritas. Um teste compara o contrato com respostas de verdade.
- **MCP por tarefa.** O endereço escolhe as ferramentas (`/mcp?perfil=consulta`, `curadoria` ou
  `parsers`). O filtro economiza contexto; quem autoriza continua sendo o token.
- **Painel em quatro áreas:** Hoje, Processos, Clientes e Operação. A equipe começa em Hoje.
- **Cliente começa por uma busca,** pelos pedidos dele e pelo que mudou. Número fora da base pode ser
  pedido ali mesmo.
- **Celular:** uma coluna, sem rolagem lateral da página.

O **robô modelo** (`/robo.py`) é um exemplo para copiar: reserva, envia, responde quando não deu e
testa por pasta local. Quem o adapta escreve só a função que captura.

## Publicação sem trabalho manual (0.11.0)

**D-119. A release sai sozinha e as imagens antigas são apagadas.**
Completa D-44.

- **Release.** Com o CI verde na `main`, se a versão do `pyproject.toml` ainda não tem tag, o workflow
  `imagem` publica a imagem com o número da versão e cria a tag e a release. As notas vêm de
  `docs/versao-<sem pontos>.md`. Publicar uma versão passa a ser mudar o número no PR.
- **Purga.** Depois de cada imagem publicada ficam no GHCR a `latest`, as 5 últimas versões, as 10
  últimas imagens de commit e qualquer tag posta à mão. O resto é apagado.
- **As partes sem tag** de uma imagem que fica também ficam: sem elas a `latest` não baixa. Se
  qualquer leitura falhar, nada é apagado. No fim, o workflow baixa a `latest` para conferir.
- **Tags do Git e releases não são apagadas.** São o histórico, e pesam quase nada.
- A tag `sha-…` passa a ser a do commit que está dentro da imagem. Antes podia ser a do commit seguinte
  da `main`.
- Só o CI de um push na `main` publica. O de um PR de fork cujo ramo se chame `main` também disparava.

## Desenvolver com a produção ao lado (0.12.0)

**D-120. Amostras da produção, sem máscara, por um link do dia.**
Completa D-91, que continua valendo para o papel `amostras` (diagnóstico pontual).

- **Sem máscara.** A máscara de D-91 esconde os dados, mas quebra o que o parser lê: das 26 fixtures
  mascaradas, só 7 deram os mesmos campos e 6 deram erro. O dono da base prefere reproduzir com o dado
  real, no ambiente dele.
- **Link do dia.** Só o curador gera, no painel. Vence em até 3 dias (24 h por padrão), pode ser
  cancelado, conta os usos e serve **só** para baixar o pacote. O banco guarda o resumo da chave. Ela
  vem depois do `#`, para não ir a log de servidor ou proxy.
- **O pacote é um recorte do banco**, com poucos processos inteiros escolhidos pela variedade
  (fonte, tipo, formato, script, pendente ou não), os que têm referência e os de mais conflito, mais a
  biblioteca que está valendo. Por ser um banco, exercita também as migrations. Tokens, clientes,
  pedidos deles e auditoria ficam de fora; tabela nova obriga a escolher de que lado fica.
- **`datalake amostras`:** `baixar`, `comparar` e `subir`. `comparar` roda a biblioteca da produção e a
  daqui sobre as mesmas capturas, refaz as fichas e sai com erro se algum dado se perder ou se um
  script mudou sem aumentar a `VERSAO`. Nada volta para a produção.
- **O repositório é público.** `baixar` recusa pasta que o Git versionaria, e o CI recusa fixture com
  CPF ou CNPJ válido, e-mail ou telefone que pareça real. Nome de pessoa nenhum teste reconhece: essa
  revisão continua humana.
- **Parser só na produção aparece em Hoje.** Aprovado por proposta e nunca levado ao repositório,
  nenhum teste o protege. O código vem no pacote.

**D-121. Coletores: o serviço guarda o script, quem usa o executa.**
Coletor é o script que busca dados numa fonte pública ou privada. Mantém D-08: o servidor não executa
nem importa nenhum deles.

- **Ficam no banco, por versão.** O MCP entrega o código, o comando e os nomes das variáveis; o agente
  roda na máquina de quem pediu, com o `.env` dela.
- **Credencial nunca entra.** Código com cara de senha, token ou chave é recusado, com o número da linha
  e sem repetir o valor.
- **O da IA nasce rascunho.** Outro agente vai rodar aquele código ao lado das suas credenciais, então
  só vale depois que o curador aprova. Rascunho só é entregue a quem pede a versão pelo número. O que o
  curador salva já vale.
- **Padrões na imagem:** `datajud` e `djen` (CNJ) e `modelo_privado`, para começar um de API com
  credencial. Um coletor seu com o mesmo nome fica no lugar do padrão. A chave pública do DataJud é lida
  na página do CNJ a cada execução, porque muda sem aviso.
- **A saída é a entrada da esteira:** uma captura por linha, no formato de `POST /v1/brutos:lote`.
- Quem lê: `robo` (só aprovados), `ia` e `curador`. Cliente não vê.

**D-122. Um comando confere tudo.**
`./verificar.sh` roda formatação, lint, tipos, biblioteca e a suíte em quatro partes ao mesmo tempo. O
CI usa o mesmo script, uma máquina por parte: o que passa num lugar passa no outro.

## Da captura à ficha, sem trocar a imagem (0.13.0)

**D-123. Publicação é reconhecida por data e texto, e conta o que sabe do processo.**
Substitui a parte de D-19 que juntava publicações só pelo texto.

- **Data e texto formam o id.** O mesmo texto em dois dias são duas publicações. No mesmo dia, vários
  destinatários continuam sendo uma. O id que a fonte deu casa o item antigo com o novo quando o parser
  muda.
- **Órgão julgador** sai da publicação mais recente. Vale sozinho quando nenhuma captura do processo o
  traz. Ao lado de uma captura, só avisa que o processo pode ter mudado de vara.
- **Partes** vêm dos destinatários e só entram enquanto nenhuma captura firme trouxer as partes.
- **Texto muito longo** perde o HTML e depois o miolo: ficam 25 mil caracteres de cada ponta, com a
  marca do corte. O bruto continua inteiro.

**D-124. Indicador lido de texto vale só no trecho que decide, e diz que foi inferido.**
Uma ementa citada na fundamentação falava em "julgo improcedente" e virava o desfecho do processo.

- Desfecho, liminar, audiência, recurso, arquivamento e valor da condenação são lidos do dispositivo em
  diante ("Isto posto", "Ante o exposto"...). Sem esse começo, valem os últimos 4 mil caracteres.
- Citação de outro julgado fica de fora. Despacho, edital e certidão não dizem desfecho.
- O achado traz `inferido` e a `evidencia`. O de um andamento não traz `inferido`.
- **Segredo de justiça, justiça gratuita e liminar** seguem o critério novo `afirmativo`: o "sim"
  explícito de uma fonte vence o "não" de outra, que costuma ser só o padrão do sistema.

**D-125. Regra de indicador muda em produção, com medida e aprovação.**
Esperar uma imagem nova para trocar uma expressão atrasava uma correção de minutos.

- **A troca é por indicador e fica no banco**, por cima do pacote. O pacote não muda, e **voltar ao
  pacote** desfaz. Toda versão fica no histórico.
- **Antes de propor, mede-se:** o que o texto de exemplo daria e, nas últimas fichas, quem ganha, perde
  ou muda. Testar não grava. `ia` propõe; só o curador põe em uso, e as fichas são refeitas.
- **Expressão que pode travar é recusada** (repetição de grupo, `.*` sem limite). Além disso, a medida
  roda no processo filho, com tempo máximo.
- Proposta feita sobre uma versão que já mudou não é aplicada: precisa ser medida de novo.
- Regra que uma imagem nova não aceita mais não impede a subida: vale a do pacote, com aviso.
- O que se provar bom deve ir para o pacote no repositório, onde há testes.

**D-126. Contagem por etiqueta conta o processo em cada uma.**
Um processo com duas etiquetas aparece nas duas, então a soma pode passar do total. Campo desconhecido
numa contagem responde erro com os nomes aceitos, e não zero.

**D-127. Roteiro: o que se aprendeu usando um coletor.**
Texto em Markdown com exemplos de terminal e Jupyter, filtros e cuidados, ligado a um ou mais
coletores. Vai junto quando alguém pede o coletor, para ninguém descobrir de novo o mesmo limite.
Segue as regras de D-121: `ia` salva rascunho, curador aprova, segredo é recusado, cliente não vê.

**D-128. Uma versão em uso, cinco guardadas.**
Vale para coletores e roteiros, e completa D-121.

- Em uso é uma marca, não o maior número. Voltar é mudar a marca, e não cria versão.
- Ficam as cinco últimas aprovadas. A em uso nunca é apagada, mesmo sendo mais antiga. Rascunho não
  empurra versão aprovada.
- O curador vê o que mudou lado a lado antes de aprovar. Recusar tira da fila e guarda o texto.

**D-129. Quem edita diz de que versão partiu.**
Com `versao_base` desatualizada, nada é gravado e a resposta diz qual é a versão atual. Sem ela, grava
como versão nova e avisa: nada se perde, porque versão nunca é sobrescrita.

**D-130. Cada captura diz que script a trouxe.**
Campo opcional `coletor`: `nome`, `nome@versao` ou `nome#digital`. A digital é um resumo do código, então
o script não precisa saber o próprio número.

- Se a versão usada não é a que está em uso, a resposta da entrega avisa.
- A saúde de cada versão são as capturas de 7 dias que nenhum parser entendeu. Com 3 falhas ou mais e
  pelo menos 20%, aparece em **Hoje**. Se a versão anterior ia bem, sugere voltar; se ela também falha,
  o problema é a fonte.

**D-131. O pedido já diz o script e o comando.**
O coletor declara as `pecas` que traz, os `sistemas` que atende e o `comando`. O que falta capturar sai
agrupado por coletor, com o comando pronto. O do sistema vem antes do genérico. Só número de processo e
identificador simples entram no comando: nada que veio de fora vira linha de terminal.

**D-132. Ensaio de captura.**
`POST /v1/testes/captura` passa até 20 capturas pelo caminho de verdade e diz qual parser entendeu e o
que tirou, sem gravar. Ao salvar um coletor, a `amostra` faz o mesmo: fica guardado só o resultado.

**D-133. Script local superado se arquiva.**
Parser aprovado em produção continuava no volume depois de a imagem trazer versão igual ou mais nova.
Aparece em **Hoje**, e arquivar mostra antes o que passa a valer. O arquivo vai para
`pacote-local/arquivados`: não é apagado. Só o curador arquiva.

## Capturar com um comando e não perder nada (0.14.0)

**D-134. Um programa só para a máquina que captura.**
Completa D-131: a lista já dizia o comando, mas alguém tinha de rodar um a um.

- `captura.py` é um arquivo, servido em `/captura.py`: pega o que falta, baixa o script **em uso**, roda
  em paralelo com limite por minuto e entrega. `datalake capturar` é o mesmo código.
- **Disco antes da rede.** Cada captura é gravada antes de ser enviada. Se cair no meio, a próxima vez
  envia o que está no disco e só captura o que falta. O que não trouxe resultado descansa um dia.
- Só roda `uv` ou `python` sobre o arquivo do coletor, sem terminal no meio. Rascunho não roda.
- **Importar mostra antes.** O que a pasta tem é reconhecido por conteúdo e passa pelo ensaio (D-132).
  Nada sai sem `--enviar`, e o que não se reconhece é dito.
- No Jupyter, `coletar` devolve um DataFrame e não envia; `entregar` envia.

**D-135. DataJud completa, não substitui.**
O DataJud é oficial, mas não traz partes nem valor, chega com atraso e resume.

- A captura dele é lida por `datajud_json`. Preenche o que falta e nunca ganha de quem leu o processo.
- Um andamento que outra fonte já trouxe não aparece duas vezes.
- Sozinho, não fecha um pedido de capa: a ficha continua dizendo que faltam partes e valor.

**D-136. Vigia: acompanhar uma OAB, um CPF, um CNPJ ou um nome.**
*Completado por D-144: o cliente também vigia, com limite.*
O serviço não busca (D-40). Ele diz o que está na hora de buscar, junto do que falta capturar.

- O coletor declara em `buscas` o comando para cada tipo. O padrão `djen` atende OAB e nome.
- O processo achado ganha a etiqueta da vigia. O que não existia entra só com número e origem (D-56), e
  **não é enriquecido** sozinho.
- A busca recua três dias, porque o diário publica com atraso. Vigia que passou da hora aparece em **Hoje**.
- O valor buscado só entra no comando se couber num formato estrito (D-131).

**D-137. Síntese: o processo em poucas linhas, por regra.**
`formato=sintese` traz situação, últimos fatos e o que falta, com a fonte de cada linha. É montada por
regra, sem modelo de linguagem, então não inventa: o que não se sabe é dito. Não troca o formato `resumo`,
que é JSON e já tem quem o use.

**D-138. Cópia do backup fora da VPS, cifrada e testada.**
Substitui a última frase de D-43 e a recomendação de rclone de D-68. A API passa a acessar a rede num caso
só, se for configurado, e só no endereço configurado.

- **Sai cifrada.** AES-256-GCM, com chave derivada da senha de quem opera. O provedor não lê, e arquivo
  cortado ou adulterado não abre. **Sem a senha não há volta:** ela precisa estar guardada fora da VPS.
- **Vai tudo o que não se refaz:** o banco conferido, os scripts aprovados na produção e o arquivo frio.
  Deste, só o que é novo desde o último envio.
- **Backup que nunca voltou não é backup.** Uma vez por semana a cópia mais nova é baixada, aberta e
  conferida.
- Ficam 14 dias e a última de cada mês por 12 meses. O arquivo frio não é apagado de lá.
- Falha de envio ou de teste aparece na telemetria, que não mostra endereço nem chave. Configuração pela
  metade é erro no `verificar-config`; sem configuração, só um alerta.
- Escolhido no lugar de rclone no cron: o serviço sabe se funcionou, e avisa.

**D-139. Da produção para o repositório, com uma pessoa no meio.**
Um parser aprovado lá (D-48) vale sem teste aqui. `datalake amostras promover` traz o código e casos de
teste, a partir do pacote de amostras (D-120).

- Roda na máquina de quem desenvolve. O servidor não tem chave do GitHub e não abre PR.
- **Anonimiza guardando a forma:** o mesmo dado vira sempre o mesmo valor, o número de processo continua
  válido e a pontuação fica. Se o parser deixar de ler a captura, nada é gravado.
- **Nome solto no texto não tem forma.** O que sobrou com cara de nome é listado, e uma pessoa confere: o
  repositório é público.
- Não passa por cima: versão igual ou maior aqui é recusada, e caso que já existe não é tocado.

## Um MCP para qualquer agente (0.15.0)

**D-140. Conectar colando só o endereço, com o código de acesso.**
Completa D-49 e D-103. Vários agentes só aceitam OAuth ou não deixam configurar cabeçalho, e muita gente
não sabe o que é um. O token no cabeçalho continua valendo, para quem programa.

- O agente descobre tudo a partir do 401 de `/mcp`, abre uma página nossa, a pessoa digita o **código de
  acesso** (o mesmo segredo `dlr_` de sempre) e pronto. Não há cadastro, e-mail nem conta de terceiro: quem
  dá e tira acesso é o curador, em **Clientes**. São poucos clientes, e o curador conhece cada um.
- **O aplicativo não recebe o código.** Ganha um acesso próprio de um dia, que se renova sozinho e tem os
  mesmos limites do código. O curador vê os aplicativos de cada cliente e desliga um sem mexer nos outros.
  Código revogado ou vencido para todos na hora.
- No banco ficam só resumos (SHA-256). A renovação antiga, repetida em até dois minutos, devolve a mesma
  resposta, porque agentes renovam em paralelo; depois disso, é sinal de cópia, e a conexão acaba.
- **Registrar um aplicativo não grava nada:** o identificador carrega o nome e os endereços de retorno. A
  rota é aberta por definição, e uma rota aberta que grava enche o banco. A defesa é o PKCE obrigatório,
  o endereço de retorno conferido e a página, que mostra para onde o acesso vai.
- Token da equipe não entra por ali: dar curadoria a um aplicativo é decisão de quem configura.
- Não aceitamos identificador de aplicativo por endereço (CIMD): exigiria a API buscar uma página que
  outra pessoa escolhe (D-40).

**D-141. O passo a passo de cada agente é uma página do serviço.**
`/conectar` traz o endereço já preenchido e o que tocar em cada agente. É pública e não mostra segredo.

- Um agente novo é um item numa lista, em `api/conectar.py`. O que não tem fonte oficial cai em "Outro
  agente": melhor do que inventar um menu.
- A mensagem que o curador manda ao cliente tem só três coisas: o endereço, o código e o link desta página.

**D-142. O cliente começa com nove ferramentas; argumento errado é erro.**
Completa D-107. Todo agente carrega a lista inteira em toda conversa, e erra mais quanto maior ela é.

- Sem perfil no endereço, o cliente vê o **essencial**; `?perfil=completo` traz o resto. A equipe continua
  vendo tudo. Uma ferramenta que não aparece responde igual a quem a chamar: nada quebrou.
- Cada ferramenta é declarada num lugar só, em cima da própria função: tipo, rotas, perfis e formato de
  saída. A permissão, a lista e `docs/ferramentas.md` saem dali.
- **Argumento que não existe era ignorado**, e um filtro com o nome errado devolvia a carteira inteira como
  se fosse a resposta. Agora é erro, diz o nome certo e nada é executado. Vale também para os filtros da
  API no token de cliente (422).
- `tests/test_jornadas.py` faz doze tarefas de ponta a ponta, só com o que o cliente vê, com teto de
  chamadas e de tokens. Passar do teto é uma decisão, não um acidente.

**D-143. No MCP, ler não pede.**
Substitui D-115 para o MCP. `obter_processos` lia e pedia captura. Uma pergunta gastava o limite do dia,
e o agente que só quer ler não podia ter permissão de só ler.

- `obter_processos` só lê. O que falta volta como "falta capturar", com a chamada pronta de
  `solicitar_captura`, que é quem pede. Já pedido, diz em que pé está.
- Na API, `POST /v1/processos` continua pedindo, porque há sistema que conta com isso. `"pedir": false`
  só lê.
- As duas aceitam até 100 números: quem tem uma planilha usa a mesma lista nas duas.
- `formato="json"` devolve também o dado estruturado do MCP. Quem lê texto não o recebe em dobro. Só as
  ferramentas que sempre respondem em JSON declaram o esquema da saída.

**D-144. O cliente vigia, com limite, e acima dele o curador aprova.**
Completa D-136 e D-104. O cliente podia pedir captura e não podia acompanhar uma OAB.

- A vigia do cliente é só dele e só alcança a carteira dele. Precisa do mesmo direito de pedir captura.
- **Dois limites sem licença:** quantas vigias (`DATALAKE_VIGIAS_POR_CLIENTE`, 5) e quantos processos cada
  uma traz (`DATALAKE_VIGIA_PROCESSOS_SEM_APROVACAO`, 300). Nome comum traz milhares de homônimos: a vigia
  para antes de gravar o excesso e espera o curador.
- Parar uma vigia só abre a vaga no dia seguinte. Senão, trocar o alvo toda hora contornaria o limite.
- **Acima do limite, só o curador aprova,** nem a IA: vale para vigia e também para pedido de captura além
  do limite diário. A revisão comum continua com a IA. Aparece em **Hoje**.
- A fila de espera também tem teto por cliente: 20 vigias e `DATALAKE_SOLICITACOES_ESPERANDO_POR_CLIENTE`
  (300) pedidos. Depois disso, 429.

## Dado correto e em dia (0.16.0)

**D-145. A mesma regra em todos os parsers do DJEN, e o que é andamento repetido.**
Completa D-51 e D-123. A mesma publicação chega por três caminhos (consulta direta, robô e PDPJ), e cada
parser errava de um jeito.

- **Advogado não é parte.** O DJEN repete o advogado em `destinatarios`. Quem está na lista de advogados do
  lote sai de `partes`.
- **Texto com menos de 10 caracteres é lixo** (o DJEN às vezes devolve só `h`). Sai o item, não o lote. Se
  só há lixo, a captura não tem efeito e a ficha não muda.
- **Processo que migrou do PJe para o eproc** aparece duas vezes no PDPJ, com os mesmos andamentos. São um
  só quando têm o mesmo grau e segundo, vêm de tramitações diferentes e um texto contém o outro. Fica o mais
  completo. Dentro da mesma tramitação nada é unido: dois atos iguais no mesmo segundo existem.
- `justica_gratuita` e `tutela_liminar` lidas da capa são a **marca do sistema**, que vale desde o pedido
  ("Requerida"). O que o juiz decidiu está nos andamentos e, para a tutela, no indicador `liminar`.

**D-146. "Comarca da Capital" e "Capital" são a mesma comarca.**
Completa D-20. A comparação ignora o prefixo (Comarca de, Foro de, Subseção de...) e a UF no fim. Depois
disso os nomes precisam ser **iguais**: "Rio" dentro de "Rio Bonito" não é a mesma comarca. Fica a forma
mais longa.

**D-147. A fase do processo, e estados que terminam.** *(substituída pela D-330)*
Completa D-23 e D-27. Quem consome precisa saber em que ponto o processo está sem ler cem andamentos.

- `fase` é um indicador derivado dos marcos, na ordem do tempo: **Conhecimento, Recursal, Cumprimento de
  Sentença, Acordo, Arquivado**. As regras ficam em `pacote.json`; o motor não conhece direito.
- Vale o fato mais recente. O que termina uma fase devolve a anterior: desarquivou, volta para onde estava.
- Recurso só abre a fase recursal **depois da sentença**. Agravo de instrumento no começo não muda a fase.
- A baixa no 2º grau não arquiva o processo que segue no 1º: conta como retorno.
- Sem andamento nem publicação não há fase. Melhor vazio do que "Conhecimento" chutado.
- **Arquivamento e suspensão terminam** (`encerra`): desarquivado ou reativado, o indicador sai da ficha.
- O acordo homologado virou um marco próprio. Antes era contado como sentença.

**D-148. Valor em execução só quando se fala de execução.**
Completa D-124. "Débito" seguido de um valor também aparece em proposta de quitação e em débito indevido na conta. A regra
pede o contexto (cumprimento, execução, valor do débito, planilha) e ignora proposta e superendividamento.

**D-149. Parser novo relê as fichas sozinho, e não tira nada sem o curador.**
Completa D-39 e D-109. O parser novo só valia para o que chegasse depois, e a ficha antiga ficava com o
erro até alguém lembrar de reanalisar.

- Ao subir, ao recarregar e ao aprovar um script, as fichas defasadas são relidas em segundo plano, uma por
  vez. `DATALAKE_RELER_FICHAS=false` desliga.
- **O que só soma ou corrige é gravado.** A parte em que sairia um campo ou um item fica como está, e a ficha
  espera o curador, que vê o que sai e decide uma vez para todas. Aceitar é só do curador, com motivo.
- Perda é o que havia e deixaria de haver. Valor que muda não é. Listas são comparadas pelo item, não pela
  posição, e texto que ficou mais completo é o mesmo item.
- Conferida e igual, a ficha fica em dia sem versão nova. `defasadas` chega a zero.
- Sem a captura original (retenção), não há o que reler: a ficha é listada com o que pedir de novo, e uma
  captura nova resolve.
- `datalake amostras comparar` passou a comparar também com **o que está gravado**. Comparar duas bibliotecas
  não acusa o campo que só um terceiro parser lia, e foi assim que uma perda passou.

**D-150. O curador pode aprovar um script que tira dado.**
Substitui, só nisto, a D-82, em que perda bloqueava sempre. Corrigir duplicata e falso positivo **é** tirar
dado, e a correção ficava presa até o próximo deploy.

- Só quando a perda é o **único** bloqueio, com `aceitar_perdas` e motivo. A avaliação mostra o que sai, em
  quantas capturas, com exemplos. O aceite vai para a auditoria.
- Segurança, fixture quebrada, piora, troca de script e referência divergente continuam impedindo. `forcar`
  continua sem efeito, e a IA continua sem poder aprovar.

## Ficha completa, com ajuda de IA de fora (0.17.0)

**D-151. A petição inicial é texto, link ou os dois, e sempre aparece na ficha.**
Completa D-36 e D-106. A inicial chegava só como link, ou como texto que ninguém achava em `documentos` nem
em `arquivos`.

- `POST /v1/entidades/{cnj}/arquivos` aceita `link` (ou `local`), `texto`, ou os dois. O PDF continua fora da API.
- O texto perde o que o OCR repete em cada página (cabeçalho, rodapé, número de página). Frase da petição não
  sai: na dúvida, fica.
- Guarda até 50 mil caracteres, do começo e do fim. Serve 12 mil por vez, começo e fim, e o resto em pedaços.
- **O texto não vai dentro da ficha**, que diz se ele existe (`tem_texto`) e onde ler.
- Da inicial a regra lê o valor da causa, as OABs e se houve **pedido** de gratuidade e de tutela. Pedido não é
  decisão, e tem campo próprio (`pedido_gratuidade_inicial`). Em texto cortado ou curto, não achar o pedido é
  `null`, e não `false`.

**D-152. Uma IA de fora é mais uma fonte da ficha, com regras próprias.**
Completa D-24, D-32 e D-65. A regra não lê "faz jus à benesse" nem decide entre duas varas. Uma IA lê. O motor
é sempre externo: aqui só se decide, por regra, o que fazer com a resposta.

- **Campo vazio:** a IA completa, com a origem à vista. A primeira captura que trouxer o campo vence.
- **Fontes em conflito:** a IA desempata quando escolhe um dos valores das fontes, com confiança alta e o trecho
  achado nos textos da base. O dado continua sendo da fonte.
- **Indicador lido por regra em texto corrido:** corrigido nas mesmas condições. O que veio de um andamento do
  tribunal, não.
- **Todo o resto é sugestão**, que espera o curador. Dado de tribunal nunca é trocado por IA.
- O trecho é procurado de verdade, e precisa falar do valor. É o que separa leitura de invenção.
- Produto e valores do pedido viram anotação, com trecho e confiança. Não são campo do processo.
- A decisão do curador vale mais que tudo, e agora alcança também os indicadores (`indicador:<nome>`).
- Leitura de IA não é captura: não conta para "em dia" e não aparece entre as fontes da ficha.

**D-153. Gratuidade: a marca da capa e a decisão do juiz são coisas diferentes.**
Substitui, para a gratuidade, o último item da D-145. A capa marca gratuidade desde o pedido, e duas fontes
marcavam o contrário uma da outra.

- O indicador `gratuidade` (concedida, indeferida, revogada) vem dos andamentos e das decisões publicadas.
- Havendo decisão, ela é o valor de `justica_gratuita`, com data e trecho. Vale a **última**: negada em julho e
  concedida no recurso em setembro é concedida.
- Sem decisão, o valor é o da capa, e a ficha diz que é só a marca.
- Gratuidade negada ao réu não é a do processo.

**D-154. A mesma vara escrita diferente, e a vara que mudou.**
Completa D-20 e D-146. "SERRA 1 VARA" e "Cartório da 1ª Vara - Comarca de Serra" são a mesma vara.

- A comparação ignora ordem, palavras de cartório e o nome da comarca, quando ela é uma só na ficha. Número e
  especialidade precisam ser iguais: 1ª e 2ª nunca são a mesma, nem Cível e Criminal.
- Com um andamento de **redistribuição**, o valor visto só antes dele fica no histórico, se outra fonte viu o novo
  depois. Sem isso, continua conflito.

**D-155. Em dia é ficha completa.**
Completa D-70 e D-117. Um processo que só tinha publicações aparecia como "em dia".

- Sem a capa ou sem os andamentos, a ficha é `recapturar`, e o motivo diz o que falta. No frescor, `incompleta`.
- Petição inicial, arquivo e leitura de IA não contam como captura do processo.
- Segredo de justiça e ficha mínima continuam com as regras deles.

**D-156. O dia numa chamada.**
Completa D-66. A trilha de eventos é para programa. Quem lê quer saber o que importa.

- Um processo por linha, no grupo da novidade mais importante dele: decisões, pedidos que terminaram,
  publicações, conflitos, processos novos, andamentos, dados.
- O que chega na primeira hora de um processo novo é a primeira captura, uma novidade só. Dado que mudou e voltou
  não aparece.
- Não calcula prazo nem resume texto: mostra o que chegou.

## O que os textos dizem (0.18.0)

**D-157. Prazo é o que está escrito, com quem e onde.**
Completa D-156. Quem acompanha uma carteira precisa saber quais publicações pedem ação.

- Lê o prazo citado no texto, a quem se dirige e a frase. Guarda as intimações mais novas de cada processo.
- **Não calcula vencimento.** Depende de feriado, de quem foi intimado e de como. Quem lê confere nos autos.
- Sem saber a quem o prazo se dirige, `para` fica vazio. Adivinhar aqui é pior do que calar.
- Prazo que já passou, comparação ("inferior a 90 dias"), suspensão do processo e relato não entram.

**D-158. Busca dentro dos textos.**
Completa D-73. Achar "penhora de salário" exigia abrir processo por processo.

- Índice de palavras no próprio SQLite, com publicações, andamentos e os textos dos arquivos. É derivado: refeito
  a cada consolidação e fora da amostra. O texto não é guardado duas vezes.
- Todas as palavras precisam estar no **mesmo texto**. Aspas pedem a expressão; `*` no fim, o começo da palavra.
- Cada achado traz a origem, a data e o trecho. O cliente só procura na carteira dele.

**D-159. Processos ligados aparecem juntos.**
O agravo e a origem eram duas fichas que não se conheciam.

- A ligação vem do que a fonte informa (`certeza: fonte`) ou do texto que diz o que o outro número é
  (`certeza: texto`, com o trecho). Vale nos dois sentidos.
- Número citado como jurisprudência não é ligação. No texto, só do mesmo tribunal e com dígito verificador certo.
- O cliente lê o número que a ficha dele já cita. Classe, andamento e as ligações ao contrário só aparecem quando
  o outro processo também é dele (D-64).

**D-160. O texto do PDF é lido na máquina de quem captura.**
Completa D-106 e D-151, e substitui o limite de 50 mil caracteres desta. A API continua sem abrir PDF.

- `captura.py importar` lê os PDFs de uma pasta, e o coletor pode responder `{"entidade", "pdf"}`: o programa lê o
  arquivo e manda o texto junto. Usa o `pdftotext`, se houver, ou o `pypdf`.
- PDF que é só imagem é avisado. Não há OCR: ele fica com quem captura.
- Guarda até 1 milhão de caracteres por arquivo. A leitura continua em pedaços.

## Menos peças para operar (0.19.0)

**D-161. Uma ferramenta por pergunta, não por rota.**
Completa D-107, D-142 e D-143. A equipe tinha 100 ferramentas no MCP, muitas delas recortes da mesma pergunta.

- Só se junta o que tem o mesmo efeito: leitura com leitura, decisão com decisão. O aviso de que a ferramenta grava
  continua valendo para ela inteira.
- Argumento que não vale para o recorte pedido é erro, e nada é feito.
- Ação com alcance grande nunca é o padrão: `reanalisar` exige `numero` ou `defasadas=true`.
- O nome antigo responde com o nome novo, sem executar. As rotas da API não mudaram.
- Um teste segura o total. Ferramenta nova pede, antes, ver se cabe em uma que já existe.

**D-162. Cada fonte tem uma nota, comparada com ela mesma.**
Completa D-45. O parser que falha já virava alerta; o que lê, mas traz menos, passava.

- Nota de 0 a 10: a parte das capturas que algum parser entendeu, vezes o quanto elas preencheram do que se espera
  daquele tipo de dado.
- Campo que a fonte nunca informou não tira ponto. Processo em segredo não conta. Acervo antigo também não.
- "Piorou" é cair 1 ponto, ou um campo cair 20 pontos percentuais, contra o período anterior de mesmo tamanho. Com
  menos de 10 leituras em um dos períodos, não há comparação.
- É amostra: até 100 leituras por fonte, tipo e período. A nota aponta onde olhar; não muda ficha nem parser.

**D-163. A API e o painel em arquivos por assunto.**
`api/app.py` e `ui.html` tinham crescido até ninguém achar nada.

- As rotas ficam em `api/rotas/`, um arquivo por assunto, e os corpos de pedido em `api/entradas.py`. `app.py` só monta
  o serviço.
- O painel fica em `api/ui/`. O servidor junta as partes numa página só: sem etapa de build e sem pedido a mais do
  navegador (D-77).

## Formato do cliente e menos trabalho para a IA (0.20.0)

**D-164. O preparo dos testes é feito uma vez; a cobertura é a mesma.**
Completa D-83. A suíte passava de quatro minutos em quatro máquinas, quase tudo preparo repetido.

- O banco vazio é migrado uma vez por processo de teste e copiado. Banco que já existe continua passando pela
  migração de verdade, e a cadeia inteira tem teste próprio.
- A conferência do JSON Schema de um mesmo texto não é repetida, nem em produção.
- `PROCESSOS=4 ./verificar.sh testes 1/4` usa os núcleos da máquina, e o estresse roda em três partes. Nenhum teste
  saiu nem ficou opcional.

**D-165. O formato do cliente nasce de um exemplo, e o adaptador em Python sai.**
Completa D-105. Substitui, em D-87, os adaptadores por cliente, e retira a menção a eles em D-90. Nenhum estava em uso.

- O cliente manda **um processo preenchido do jeito dele**: objeto JSON, ou cabeçalho e linha de planilha. O serviço
  compara com a ficha do mesmo processo e monta o de para: nomes, troca de códigos (`ativo` → `A`), datas e valores à
  brasileira, listas aninhadas.
- O exemplo só é comparado com processo da carteira dele. Fora dela, a tradução sai só dos nomes, com aviso.
- O que tem mais de uma origem possível vem em `confira`, e o que sairia diferente do exemplo, em `diferencas`. Nada é
  adivinhado em silêncio.
- A tabela de para corrige campo a campo e pode ser mandada sozinha. Tudo vira o mesmo JSON Schema de D-105: continua
  sendo dado, nunca código do cliente (D-08).
- O formato vale na ficha, na carteira e em planilha (`formato=modelo_csv`). O arquivo que a equipe baixa para um
  cliente leva só a carteira dele.
- Troca que não estava no exemplo sai com o valor original e um aviso.

**D-166. Andamento repetido que sai não é perda.**
Completa D-149. O Jus.br traz o mesmo ato por duas tramitações; o parser novo junta as duas, e a ficha ficava esperando o
curador por um dado que continuava lá.

- É repetição quando o mesmo segundo tem outro andamento com o mesmo texto, ou com ele no fim (`Juntado(a) - Expedição de
  Certidão.`), **e esse outro ficou**.
- Só com o dia, ou à meia-noite, dois atos iguais podem ser dois atos: continua sendo perda.
- O que só o repetido trazia (o id de um documento) continua contando como perda.

**D-167. A IA da equipe começa pela curadoria.**
Substitui, em D-107 e D-142, "a equipe vê tudo". Eram 13 mil tokens por conversa antes da primeira pergunta.

- Sem perfil no endereço, IA e curador veem a curadoria. `?perfil=parsers` e `?perfil=completo` trazem o resto.
- A curadoria passou a incluir a captura na máquina de quem pede: `capturas_pendentes`, `coletores` e `roteiros`.
- Esconder continua não sendo autorizar: a ferramenta fora da lista responde a quem tem permissão. A fila do dia diz em
  que endereço aparece a que falta.
- O esquema anunciado perde os limites de tamanho. Quem confere é o servidor, e o erro diz o limite.
- Um teste segura o tamanho da lista.

**D-168. A IA de fora recebe a pergunta com os trechos.**
Completa D-152. Ela recebia o que faltava e os endereços dos textos, e gastava chamadas para achar uma frase.

- Cada pergunta vai com os valores aceitos e os pedaços do processo que falam dela, copiados como estão: o trecho que
  volta confere. O que nenhum texto menciona vai em `sem_trecho`.
- O que procurar fica no schema (`x-perguntas`), não no código. Trocar uma pista não refaz ficha.
- `sem_achados=true` registra que o processo foi lido e não havia o que dizer. Ele sai da fila até chegar captura nova.
- Os endereços dos textos completos continuam na resposta.

**D-169. Leitura repetida da IA vira sugestão de regra.**
Completa D-125 e D-152. A leitura custa uma chamada por processo; a regra, nenhuma.

- Três ou mais processos com o mesmo indicador, o mesmo valor, confiança alta e o trecho achado no texto formam um grupo.
  Não se exige que o trecho repita o valor: o que a regra não conhece é justamente o jeito novo de dizer.
- O serviço procura a frase em comum, monta a regra e a testa nos próprios casos. Frase que também aparece onde o valor é
  outro, ou em metade da base, é descartada. Sem frase que sirva, vão só os trechos, e a IA escreve a regra.
- A negação antes da frase impede a regra ("não faz jus à benesse").
- **Quem aprova é o curador**, vendo os casos e o efeito na base. Recusada, a mesma sugestão não volta.
- As leituras da IA passam a testar qualquer mudança de regra do indicador, inclusive a escrita à mão.
- Vale para indicador. Conflito de campo que se repete entre as mesmas fontes segue em `padroes`, de
  `listar_conflitos`: ali o que muda é a prioridade das fontes, no pacote.

## Datas certas e fontes que se conferem (0.21.0)

**D-170. As audiências viram agenda.**
Completa D-157. A audiência aparecia só como mais um andamento, e a remarcada continuava lá.

- Data, hora, local ou link e tipo são lidos de andamentos e publicações. Sem data escrita, não há audiência.
- O ato mais novo decide: marcada, remarcada (com a data de antes), cancelada, realizada ou não realizada. Publicação não
  reabre o que um andamento encerrou, porque o diário sai depois.
- Cada audiência leva o trecho e a origem. É leitura do texto: quem decide confere nos autos.
- Audiência nova ou alterada é um evento próprio, o primeiro do resumo do dia.
- No MCP, `agenda` responde audiências e prazos, no lugar de `intimacoes_com_prazo` (D-161).

**D-171. Uma fonte confere a outra pelos horários dos andamentos.**
Completa D-20 e D-109. A captura parcial só era percebida quando o robô avisava.

- As fontes contam o mesmo andamento com palavras diferentes, mas no mesmo minuto. Compara-se o instante, não o texto nem
  o total. Fonte que só dá o dia, ou em outro fuso, é comparada por dia.
- **Só trecho seguido conta:** cinco horários no começo ou no meio, três no fim. Andamento solto que falta é o que aquele
  portal não mostra, e avisar disso seria ruído.
- Não é falta o que aconteceu depois da captura, nem o recurso que corre em outro sistema.
- A ficha continua completa, porque junta as duas. O aviso é para a equipe, com o pedido dirigido à fonte que veio cortada.

**D-172. Um processo de controle por fonte.**
Completa D-162. A nota olha o conjunto e demora a mexer.

- Um processo conhecido por fonte, recapturado todo dia na própria fonte, com prioridade baixa e validade de um dia.
- A comparação é feita **com o que a captura trouxe**, anotado na esteira antes de juntar. A ficha acumula (D-19): nela, o
  que deixou de vir continua aparecendo.
- A primeira captura vira o esperado, e ele cresce com o processo. Andamento novo não é diferença; campo, parte ou
  andamento que some é. Páginas enviadas em seguida contam como uma captura só.
- Também avisa quando ninguém entendeu a captura, ou quando ela não vem há um dia e meio.
- **Aceitar o novo, trocar ou tirar o controle é do curador.** A IA pode criar o primeiro.
- Guarda-se só o retrato do controle: capa, nomes das partes e horários.

**D-173. O painel tem uma aba por assunto.**
Substitui em D-118 e D-121 a lista de abas de cada área; as cinco áreas ficam. Eram 22 abas para quem administra.

- São 12. Telas do mesmo assunto ficam na mesma aba, escolhidas dentro dela, e o número da aba soma o que espera nelas.
- Nenhuma tela saiu nem mudou de endereço. O cliente, que tem seis, vê as telas direto.
- Tela nova entra numa aba que existe. Um teste segura o total em 12.

**D-174. A documentação é por leitor, e as versões são um arquivo só.**
Substitui em D-119 a origem das notas da release.

- Três guias: cliente, curador e quem desenvolve. O README aponta para eles, e a referência das rotas fica em `api.md`.
- As notas de todas as versões ficam em `docs/versoes.md`. A release copia a seção da versão, com os links apontando para
  os arquivos daquela versão.
- Um teste recusa versão sem notas e link quebrado entre os documentos.
- O guia do curador ensina a atualizar à mão. Atualizar sozinho não é o caminho recomendado.

## Medir sem barulho (depois da 0.21.0)

**D-175. O teste de carga roda com a máquina só para ele.**
Completa D-113 e D-164. Desde a D-164, os cenários de carga dividiam a máquina com outras três partes da suíte, e o CI da
`main` falhou por uma chamada de 2,2 s. Medido lado a lado, sob a mesma disputa, a versão anterior falhava igual; com a
máquina livre, as duas respondiam em menos de um segundo.

- Primeiro a suíte em paralelo, depois os cenários de carga, um de cada vez. Vale no CI e no `./verificar.sh`.
- O limite continua em 2 segundos, e nenhum cenário saiu.

## Um agente de IA que trabalha sozinho (0.22.0)

**D-176. Cada agente da equipe tem um acesso só dele.**
Completa D-140 e D-161. Com um token `ia` para todos, não se sabia quem fez o quê, e o agente que só captura podia propor
parser.

- O acesso é criado no painel ou por `criar_compartilhamento(agente=...)`, com nome, permissões, fontes e limite por dia.
  Muda, renova e revoga na hora, sem mexer no `.env`.
- São três permissões: `capturar`, `propor` e `ler`. Cada uma é uma **lista do que abre**: rota nova nasce fechada. Um teste
  recusa, nas três, qualquer rota que seja decisão do curador.
- O limite conta pedidos pegos, capturas que ninguém pediu, scripts enviados e processos lidos. Entregar o que já pegou
  passa sempre: parar no meio só atrasaria o cliente.
- Captura que ninguém pediu entra só nas fontes do acesso. As fontes limitam pedidos, capturas e parsers; quem pode `ler` vê
  a base inteira, porque a ficha junta todas as fontes.
- O nome que vale na fila é o do acesso, não o que o programa informa. Assim um agente não responde pelo pedido do outro.
- O painel mostra o que cada um entregou, quanto nenhum parser entendeu e quantas propostas foram aprovadas.
- Os tokens do ambiente (`robo`, `ia`) continuam como estavam.

**D-177. O motivo da falha decide o próximo passo.**
Completa D-35. Um site fora do ar gastava as três tentativas do pedido em minutos, e o cliente lia “não conseguimos”.

- `fora_do_ar` para a fonte inteira: 15 minutos, depois o dobro a cada queda seguida, até 6 horas. Dois robôs avisando da
  mesma queda contam uma vez.
- `login_vencido` para a fonte até alguém renovar, e abre o dia do curador.
- `devolvido` só devolve. Nenhum dos três gasta tentativa.
- Uma entrega daquela fonte tira a pausa.
- `sem_acesso` (segredo de justiça) e `inexistente` encerram, como antes. `nao_encontrado` tenta o próximo sistema.
- O cliente lê o motivo e a hora da próxima tentativa, sem o nome do sistema nem a mensagem de erro.

**D-178. Uma chamada diz qual é a próxima tarefa.**
Completa D-161. Para começar, o agente precisava conhecer cinco ferramentas e juntar o resultado delas.

- `proxima_tarefa` devolve **uma** tarefa, reservada, com os dados, o motivo e o passo a passo.
- A ordem é a de quem espera: pedido de cliente, formato que nenhum parser entende, fonte que piorou, os outros pedidos e
  textos para ler.
- A reserva é gravada na mesma transação da escolha, então dois agentes não recebem a mesma. Quem caiu recebe a dele de
  volta; vencido o prazo, ela vai para outro.
- Tarefa devolvida com motivo sai da roda por sete dias e aparece em **Hoje**. Só o curador a põe de volta antes disso.
- Formato que já tem proposta esperando decisão não é oferecido.
- Duas ferramentas entraram e duas saíram: `consultar_auditoria` virou `ver_operacao(visao="auditoria")`, e
  `remover_formato` virou `definir_formato(remover=true)`. `roteiros` sai da lista inicial da curadoria e continua em
  `perfil=parsers`. Os nomes antigos ensinam o novo.

**D-179. O parser se conserta na máquina do agente.**
Completa D-08, D-48 e D-168. Cada tentativa era uma ida e volta ao serviço, com o código inteiro.

- `/reparo.py` baixa o parser, o schema e até 20 casos; testa tudo em segundos; e envia a proposta. É um arquivo só.
- O teste local serve para errar rápido. **O serviço avalia tudo de novo**, e quem aprova continua sendo o curador.
- O programa não envia parser que perde dado, a menos que se peça.
- Os casos vêm mascarados para quem só pode `propor`. Com `ler`, vêm como são. O download fica na auditoria.
  A máscara evita espalhar dado sem querer; não é barreira: quem testa um parser numa captura vê o que ele extrai.
- A pasta nasce com um `.gitignore` que recusa tudo, porque os casos são dados reais.
- O código baixado roda sem isolamento na máquina de quem baixou. O programa avisa: leia antes.

## Você decide menos, com menos risco (0.23.0)

**D-180. Quem espera resposta passa na frente do trabalho de fundo.**
Completa D-105. O SQLite tem um escritor por vez. Por ordem de chegada, quem enviava uma captura esperava o lote inteiro
do worker ser publicado.

- A fila de escrita tem frente (API e MCP) e fundo (publicar capturas, reler e reconsolidar fichas, manutenção).
- A cada quatro escritas da frente, uma do fundo entra. O fundo nunca para.
- Nada muda no que é gravado nem na garantia de cada transação. Só a ordem.

**D-181. Previsão só com a fila andando.**
Completa D-35 e D-177. O cliente lia “na fila dos robôs”, com um prazo, mesmo sem robô nenhum ligado.

- Quem consulta a fila de uma fonte deixa um rastro, mesmo com a fila vazia. Entregar também conta.
- Duas horas sem rastro: a peça vem com `parada: true`, sem previsão, e o motivo diz que ninguém atende aquele tribunal
  agora e quando o último passou. O curador é avisado no mesmo prazo, não mais em um dia.
- A previsão é a mediana daquela fonte e daquela peça, não a da base toda.

**D-182. A correção que só acrescenta pode valer sem esperar o curador.**
Muda D-48, D-73 e D-176 onde diziam que toda aprovação é do curador. Nasce **desligada** e é ligada por parser, só pelo curador.

- Vale a proposta que: passa em todos os testes de hoje, sem exceção; corrige um parser que já existe; foi comparada em pelo
  menos cinco capturas guardadas; não tira nem **muda** o valor de nenhum campo; e lê algo a mais.
- Parser novo, valor trocado e perda de dado continuam esperando. A resposta à IA diz por que espera.
- Enquanto a troca anterior do mesmo parser está em observação, a próxima espera o curador.
- Fica na auditoria como “aprovação automática”, aparece em Hoje por três dias e se desfaz com um clique.

**D-183. Toda troca de parser é observada.**
Completa D-82 e D-149. Os testes olham o passado; o layout que quebra pode chegar amanhã.

- Nas primeiras 20 capturas, ou por sete dias, o serviço compara o que o parser novo leu com o que o anterior leria **da
  mesma captura**. Assim, uma mudança do site não é confundida com defeito da troca.
- Piora é captura que deixou de ser lida ou campo que deixou de vir. Perda que o curador aceitou não conta.
- A que entrou sozinha é desfeita sozinha, e a aprovação automática daquele parser para até alguém religar. A que o curador
  aprovou só avisa.
- Desfazer relê as fichas que o parser desfeito leu e devolve à fila o que ele não entendeu.

**D-184. Uma ferramenta por assunto, também para decidir.**
Completa D-161 e D-178. Eram 76 ferramentas e são 70. O teto do teste desceu junto.

- `pendencias(grupo_id)` traz as amostras; `decidir_pendencia` reprocessa ou descarta.
- `decidir_versao` decide coletor, roteiro e regra de indicador. `decidir_proposta` também liga a aprovação automática e
  arquiva parser local; a lista deles está em `consultar_script(locais=true)`.
- `coletores(roteiro)` lê os roteiros. `ficha_processo(formato="ab2l")` exporta.
- Os nomes antigos ensinam o novo. A permissão continua sendo a da rota: quem não decide não vê a ferramenta de decidir.

## Mande esta pasta para o datalake (0.24.0)

Uma simulação com 24 arquivos variados mostrou o problema: sem dizer a fonte, nenhum era reconhecido; dizendo, 16 viravam
pendência. Planilha, Word e ZIP eram ignorados, e o agente não podia mandar planilha.

**D-185. Prévia da ficha antes de gravar.**
Completa D-132, que dizia só quais campos o parser tirou.

- `POST /v1/testes/captura` com `ficha: true` devolve como ficariam os primeiros cinco processos: o que ganham, o que muda, de
  que valor para que valor, e o que ainda falta. No MCP é o padrão de `testar_captura`, e `ingerir_bruto` aceita `simular`.
- Vale para captura crua e para `dados` já convertidos. As regras são as da publicação: captura velha não muda ficha nova.
- Quem não pode ler a base vê só o que ele mesmo mandou. A prévia não é um jeito de consultar processo alheio.

**D-186. Uma pasta, um programa e um plano que a IA corrige.**
Completa D-134 e D-179. `/datalake.py` junta captura, importação e conserto; os dois programas de antes continuam valendo.

- `ligar` guarda o código de acesso num arquivo que só a pessoa lê e deixa as instruções para a IA. O código é digitado no
  terminal, fora da conversa.
- `olhar` agrupa por formato e testa cada grupo em separado. O resultado é um arquivo de texto, `.datalake/plano.json`, com
  uma decisão por grupo. O que foi corrigido à mão não é refeito.
- Nada é gravado sem `enviar --confirmado`. As amostras do teste passam pelo serviço e não ficam.
- O conversor da pasta roda só no computador da pessoa (D-08 continua: a API não executa código). O formato que se repete
  vira parser, pelo caminho de sempre: testes e curador.
- Do PDF e do Word vai o texto. O arquivo fica onde está.

**D-187. Tudo o que chega junto pode sair junto.**
Uma remessa é um código que acompanha as capturas (`envio`).

- `GET /v1/envios/{codigo}` diz o destino de cada captura: na ficha, e o que falta nela, ou pendente, e por quê.
- Desfazer apaga o que ela trouxe e refaz as fichas com o resto. Processo que só existia por ela some; etiqueta que ela pôs
  sai; pedido que ela atendeu volta à fila. Primeiro diz o que sairia, depois tira.
- Captura que já estava na base, ou que outro trouxe depois igual, não pertence à remessa e fica.
- Cada um vê e desfaz só as próprias; o curador, todas. Fica na auditoria. Não tem volta: para ter de novo, envia-se de novo.

**D-188. Permissão “enviar meus dados”, e dado da pessoa tem o nome dela.**
Completa D-65, D-114 e D-176.

- A permissão abre captura crua, dado convertido, planilha e a prévia, com as fontes e o limite por dia do agente. Não abre a
  leitura da base.
- Dado que não passou por parser não pode dizer que veio do tribunal: com fonte oficial, o agente recebe 422.
- De fonte própria, a capa pode vir incompleta (só vara e valor, por exemplo). Ela completa a ficha, perde para o tribunal
  em caso de conflito (D-24) e **não encerra** o pedido de capa. De fonte oficial, o mínimo continua obrigatório.

## Pronto para a base crescer (0.25.0)

Um ensaio com 100 mil processos sintéticos, 5,7 GB, mostrou telas da equipe levando de 1 a 36 segundos. A de cliente, que
abre uma ficha ou procura um nome, continuava em milissegundos.

**D-189. O que é grande fica no fim da linha, e o que se conta tem índice.**
Completa D-47.

- O SQLite lê a linha na ordem das colunas. Com a ficha inteira no meio, contar por etiqueta ou por data passava por cima de
  gigabytes de JSON. Em `entidades` e `limpos`, as colunas curtas vêm antes e o JSON por último. Coluna nova entra antes dele.
- Sete índices novos ou refeitos. Os de conflito sugerido e captura cortada guardam só as linhas que interessam, e a consulta
  usa a condição escrita do mesmo jeito que o índice.
- Listar partes, andamentos ou publicações da base tira só esse pedaço da ficha.
- O que muda devagar (idade da base, contagem de pessoas) é recontado a cada dez minutos.
- `python -m tests.base_grande PASTA 100000` monta a base do ensaio. O CI repete o dia a dia com 24 mil processos.
- Ficou como está: “o que falta” e a contagem da base inteira ainda abrem cada ficha, perto de um segundo por 100 mil.

**D-190. Uma tela, uma ida ao banco.**
**Hoje** faz dezenas de consultas curtas. Cada uma ia e voltava da fila de tarefas do servidor, e com ele ocupado a espera
custava mais que a leitura.

- As consultas da tela vão juntas, numa só ida, numa conexão que só lê. O resultado é o mesmo.
- Quando várias pessoas pedem a mesma contagem ao mesmo tempo, ela é feita uma vez.

**D-191. Um aviso só depois de atualizar.**
Completa D-149.

- A versão que sobe fica na auditoria. Se ela é outra, **Hoje** abre com um resumo: fichas que melhoraram, fichas que esperam
  decisão, fichas que precisam de nova captura e parsers novos. No MCP, `o_que_fazer_hoje` começa por ele.
- Some quando o curador diz “entendi”, ou em sete dias. Instalação nova não tem aviso.

**D-192. Guia vencido sai, e o teste cobra.**
Completa D-174. Agente faz o que está escrito: uma receita ainda mandava criar token editando um arquivo no servidor.

- Os seis guias escritos para uma versão só viraram um, [agentes.md](agentes.md). Os links das decisões antigas apontam para
  ele; o texto da época está no histórico do Git.
- Acesso novo nasce no painel ou em `POST /v1/compartilhamentos`. `DATALAKE_TOKENS_ARQUIVO` (D-55) continua funcionando para quem
  usa, mas não é mais ensinado.
- O teste confere que toda rota, ferramenta, argumento e variável citada num guia ou receita existe.

## Aguentar o tranco (0.26.0)

Um roteiro de 36 provas tentou quebrar a 0.25.0. Nenhuma captura aceita se perdeu e nenhum cliente leu o processo do outro.
O que cedeu virou as decisões abaixo.

**D-193. Data no futuro não entra.**
Completa D-22. A captura mais recente vence. Uma com data de 2099 vencia todas as seguintes, para sempre.

- `capturado_em` mais de dez minutos à frente do relógio do serviço é recusado com 422, em toda porta de entrada. Até dez
  minutos é relógio desacertado: vale a hora em que chegou.
- A migração `0025` procura as que já entraram, troca a data pela da chegada e junta de novo só essas fichas. Capturas que
  tinham perdido para elas voltam à fila.

**D-194. Disco cheio é espera, não é erro.**
- Sem espaço, a escrita responde 507 com `Retry-After`, e a leitura continua. O que recebeu 202 espera na fila e é publicado
  quando houver espaço, sem ninguém reiniciar nada.
- **Hoje** avisa antes: aviso com menos de 15% livres ou menos que o tamanho do banco (uma atualização pode precisar dele);
  urgente com menos de 5% ou de 1 GB.
- Uma captura que derruba a publicação três vezes, por motivo que não é do banco, sai da fila e vira pendência com o motivo.
  Antes, segurava as outras.

**D-195. Consulta e script têm teto de memória.**
Completa D-08 e D-47. O tempo já tinha teto; a memória, não.

- Consulta SQL: 512 MB para o SQLite inteiro e 32 MB por valor. Acima disso, 422 dizendo que a consulta usa memória demais.
- Script: a saída para em 8 MB. O ensaio termina na primeira amostra que estoura, em vez de repetir o estouro em todas.

**D-196. Quem erra o código em série espera; quem começa um envio e para é desligado.**
Completa D-77.

- Mais de 30 códigos errados por minuto do mesmo endereço (`DATALAKE_FALHAS_POR_MINUTO`): 429 até o minuto seguinte. Código que
  já entrou continua entrando, para um robô mal configurado não derrubar os colegas da mesma rede.
- Corpo que fica 30 segundos sem chegar (`DATALAKE_CORPO_PARADO_SECONDS`): 408, e a conexão fecha.
- Sem código válido, o serviço não guarda mais que 1 MB. O teto de tamanho vale também para quem não diz o tamanho.

**D-197. O frescor do cliente é só da carteira.**
Substitui, para o papel `leitor`, a parte da D-70 que respondia sobre a base inteira. Pela resposta dava para saber que o
processo de outro cliente existia e quando tinha sido capturado. Agora o leitor recebe `inexistente` para tudo o que não é
dele, igual a um processo que ninguém tem. Robô, IA e curador continuam vendo tudo.

**D-198. Uma leitura curta por vez é mais rápido que oito juntas.**
Estende a D-190 às leituras do cliente.

- O SQLite disputa uma trava de memória a cada pedaço de JSON, e o Python tem a dele. Oito leituras em paralelo entregavam 9
  carteiras por segundo; uma de cada vez entrega perto de 190.
- Cada pedido lê o que precisa numa ida só, numa fila. Leitura que passa de 50 milissegundos libera a vez e segue ao lado, no
  máximo três assim, para uma consulta pesada não segurar quem só abre uma ficha.
- O código de acesso continua conferido no banco em toda chamada: revogado, para na hora. Nada disso é guardado em memória.

**D-199. As provas rodam em toda mudança, e a versão anterior é a régua.**
Completa D-113.

- `./verificar.sh provas` sobe o serviço de verdade e tenta quebrá-lo: queda, disco cheio, corrida contra limites, conexão
  parada, corpo torto, SQL sem fim, um cliente atrás do processo do outro.
- A última versão publicada monta uma base. A nova sobe por cima dela, é derrubada no meio, e nenhuma ficha pode perder campo.
- As duas versões ficam no ar na mesma máquina e são medidas alternadas. Leitura abaixo de metade da velocidade anterior,
  confirmada numa segunda medida mais longa, reprova. Número absoluto não serve: cada máquina do CI é uma.
- Prova que a máquina não deixa rodar aparece como pulada, nunca como aprovada.

## Publicar rápido, contar na hora, ensaiar antes (0.27.0)

**D-200. As capturas do mesmo processo são publicadas juntas.**
Completa D-20 e D-190.

- Um processo costuma chegar em várias capturas seguidas: capa, movimentos, petição. Cada uma refazia a ficha inteira. Agora
  o lote junta as do mesmo processo, grava todas na ordem de chegada e monta a ficha uma vez. O consolidado é o mesmo.
- O estado do meio, que ninguém chegou a ler, não vira novidade: o cliente recebe a mudança de antes para depois do lote.
- Captura histórica não se mistura com a de hoje: ela grava datas do passado e não gera novidade.
- Se uma captura quebra a publicação, o lote daquele processo é refeito uma por uma, e só ela fica para trás (D-194).
- A gravação inteira vai numa ida só à thread do banco, com a mesma fila de escrita e tudo ou nada. O que a esteira lê não
  entra na fila de quem espera resposta (D-198).

**D-201. O que falta em cada ficha fica guardado.**
Completa D-116, que tinha a mesma regra escrita em Python e em SQL.

- A tabela `lacunas` tem uma linha por dado que falta, com a peça que ainda pode trazê-lo. Ela é refeita na mesma transação da
  ficha. Contar a base inteira, filtrar por `falta` e pedir o que falta leem dela, sem abrir ficha nenhuma.
- A regra existe num lugar só, o que a ficha usa. A migração `0026` enche a tabela uma vez, com SQL próprio; o teste compara as
  duas contas.

**D-202. Dá para ensaiar a atualização antes de trocar a imagem.**
Completa D-44 e D-199.

- `datalake ensaiar`, rodado pela imagem nova, sobe a versão nova sobre uma cópia do último backup, numa porta à parte. Espera a
  releitura das fichas (D-149), roda o smoke e compara cada ficha com a do backup.
- Reprova: a versão não sobe, o smoke falha, uma ficha perde campo ou lista, há erro no registro ou a cópia está vazia. Valor
  diferente e lista menor só aparecem para você olhar: um repetido que saiu também encurta a lista.
- Da produção só se lê. Nenhuma `DATALAKE_*` dela passa para a cópia: senão o ensaio mandaria o próprio banco para o backup de
  fora. Sem folga de disco e de memória, ele nem começa.
- Ele não troca nada. Quem atualiza continua sendo você.

## Vermelho é problema, menos ferramentas (0.28.0)

**D-203. A demora mede a primeira leitura.**
Corrige D-113.

- A conta ia do recebimento ao último processamento. Uma captura de ontem relida hoje, porque o formato ganhou parser,
  aparecia como 20 horas de demora e deixava o serviço vermelho por uma boa notícia.
- Agora só entra a captura lida uma vez. Na fila, a espera é a da captura que ainda não teve nenhuma leitura.
- Com menos de 10 capturas no dia, a demora não opina, como os outros sinais. Fila parada continua opinando com uma só.
- O que uma queda interrompeu conta enquanto espera na fila, e não depois.

**D-204. Configuração arriscada aparece em Hoje, com a correção.**
Completa D-77.

- O aviso saía só no log da subida, que ninguém relê. Agora erros e alertas do `verificar-config` são um item da fila, com a
  linha a pôr no `.env`. O serviço não muda a própria configuração.
- `DATALAKE_AVISOS_ACEITOS` recebe os códigos do que o dono aceita: saem de Hoje e do log, e continuam no `verificar-config`.
  Erro não se aceita. Sem isto, a fila nunca ficaria vazia, e aviso que não sai deixa de ser lido.
- Quando os tokens vêm de arquivo, a falta de curador no ambiente não é alerta.

**D-205. Sete ferramentas a menos, pela mesma regra.**
Completa D-161 e D-184. Eram 70 e são 63. Os tetos do teste desceram junto.

- `processos_da_pessoa` também acha pelo nome e traz o retrato. `o_que_falta` também confere uma lista de números.
  `ver_operacao(visao="situacao")` é a saúde do serviço.
- `compartilhar` cria um acesso ou, com `codigo`, muda um. `decidir_solicitacao(vigia)` decide a vigia do cliente.
  `reportar_problema(sinal_id)` anota o diagnóstico.
- Argumento de um uso no outro é erro, e nada é feito: mudar um acesso nunca cria outro, e vigia não se aprova sem dizer.
- O leitor deixa de ver a ferramenta de saúde na lista, porque as outras visões não são dele. Quem chama continua lendo.
- Ficaram separadas as que gravam das que leem (`definir_formato` e `meu_formato`) e as que entregam coisas diferentes
  (`documentos_processo` e `ler_documento`).

## Carga grande sem parar (0.29.0)

A issue 88 mediu o serviço com 100 mil processos. O servidor aguentou; os programas que enviam, não.

**D-206. Quem envia espera o que o serviço pede.**
Completa D-77 e D-186.

- O limite por minuto responde 429 com `Retry-After`, agora com o que falta para o minuto virar, e não sempre 60. Os programas
  baixáveis e os coletores esperam esse tempo, avisam na tela e seguem. Antes esperavam 30 segundos no total e desistiam.
- 429 sem `Retry-After` é limite do dia: para na hora e diz por quê.
- O lote vai até 250 capturas ou 20 MB. Com 10 por vez, 100 mil arquivos eram 10 mil chamadas. Acima de 250 o ganho é pequeno, e
  um lote seguraria por mais tempo quem espera para gravar.
- Item malformado é achado dividindo o lote ao meio, e não reenviando um por um.
- O trecho que repete a chamada continua copiado em cada programa: cada um é um arquivo só, que roda sem os outros (D-121).

**D-207. O que já foi enviado é uma linha a mais, não o arquivo todo de novo.**
Corrige D-186.

- `.datalake/enviados.jsonl` ganha uma linha por captura aceita. O `estado.json` guardava isso e era regravado a cada lote: em 100
  mil arquivos, dezenas de GB de disco. Pasta ligada numa versão anterior é convertida sozinha.
- Caiu escrevendo? A linha pela metade é descartada, e aquele arquivo vai de novo. Captura igual não duplica.

**D-208. O trabalho de fundo não ocupa quem grava, e morre com o serviço.**
Completa D-48 e D-200.

- A leitura da esteira saiu da thread que grava. Enquanto lia, ela segurava a gravação de quem esperava resposta.
- O processo que roda os parsers termina junto com o serviço, mesmo num `kill -9`. O kernel avisa pelo cano que liga os dois.
- O arquivo auxiliar do SQLite (WAL) volta a 64 MB depois de uma carga; antes ficava do tamanho do pico.
- Não mudam: o cache do SQLite, porque 64 MB por conexão levaram a memória de 175 para 435 MB sem ganho claro; e os índices de
  `eventos`, porque nenhuma rota faz a consulta que varria a tabela.

**D-209. "Há quantos dias" conta no horário de Brasília.**
O resumo do processo usava o fuso da máquina: depois das 21 horas, no servidor em UTC, tudo tinha um dia a mais.

## Compactar o que está parado (0.30.0)

Nas amostras, dois terços do banco eram JSON em texto puro: os dados extraídos de cada captura e as fichas. As capturas originais,
que já nasciam compactadas (D-05), eram 7%.

**D-210. JSON grande fica compactado no banco, e lê-se como antes.**
Completa D-05, D-68 e D-189.

- Os dados extraídos de cada captura já nascem compactados: nenhuma consulta procura dentro deles. Os antigos são compactados na
  manutenção do dia, em lotes pequenos, com o serviço no ar.
- A ficha é compactada quando passa `DATALAKE_COMPACTAR_FICHAS_DIAS` (90) sem mudar. A nova e a que muda ficam em texto, porque o SQL
  procura dentro delas. `0` desliga.
- A coluna aceita os dois formatos, e `src/datalake/compactado.py` é o único lugar que os conhece. No SQL, a ficha se lê por
  `em_texto(coluna)`. A consulta livre (D-75) continua recebendo texto, e não pode chamar a função que abre.
- Texto com menos de 512 caracteres fica como está. A trilha de eventos também: os registros são tão curtos que cresceriam.
- `datalake compactar` faz tudo na hora e devolve o espaço ao disco, o que o SQLite não faz sozinho. Com o serviço no ar, quem grava
  espera; por isso, acima de 1 GB o comando pede o serviço parado (`--parado`).
- Não se escolheu tirar espaços e campos vazios do JSON: rendia 8%, e a compactação já inclui esse ganho.
- Medido com 6 mil processos: 344 MB viraram 131 MB. A ficha abre no mesmo tempo. A consulta livre que lê todas as fichas por dentro
  ficou de 30% a 60% mais lenta.
- O preço: a versão 0.29.0 não lê um banco já compactado. Voltar de versão é restaurar o backup, como sempre foi.

**D-211. O backup local é um `.db.gz`.**
Completa D-43 e D-138.

- A cópia é conferida, compactada e relida até o fim antes de valer. Só então as antigas saem.
- `restaurar`, `ensaiar` e o envio para fora da VPS abrem os dois formatos. Os `.db` já guardados saem na rotação de sempre.
- `restaurar` confere o backup antes de tocar no banco em uso.
- Para fora da VPS o banco continua indo aberto dentro do pacote cifrado, que já era compactado: versão antiga também restaura.

## Avisar o sistema do cliente (0.31.0)

Até aqui, quem queria saber o que mudou precisava perguntar de tempos em tempos (D-66, D-108).

**D-212. O Datalake diz o que mudou; o mensageiro entrega.**
Substitui o "webhook fica de fora" de D-108 e D-112.

- Um endereço por cliente, em `/v1/webhook`. O cliente cadastra o próprio; a equipe, o de qualquer um que tenha acesso ativo.
- Quem guarda, assina, entrega e repete é o `mensageiro`, serviço à parte. O Datalake nunca chama o endereço do cliente, então ele
  não serve de ponte para a rede de dentro. É a segunda saída de rede da API, depois do backup (D-138), e só para o endereço do `.env`.
- Não há fila nova. A trilha de eventos já é uma, e cada cliente tem nela um cursor, que só anda quando o mensageiro confirma. Se algo
  cai no meio, o aviso pode repetir, mas não se perde.
- A URL do cliente fica aqui, e não no mensageiro, porque ele recebe a URL em cada mensagem.
- O segredo nasce aqui, um por cliente, e vai junto: o token de publicador não pode ler o que o mensageiro geraria.
- Revogado ou vencido o último acesso do cliente, os avisos param. O que acontece nesse intervalo não é avisado depois.
- Sem ferramenta no MCP. O cadastro devolve um segredo, que não deve ficar numa conversa, e escolher para onde os avisos vão é decisão
  de gente: texto lido por um agente não pode mudar isso. No painel, a tela divide a aba **Integração** com o formato (D-173).
- Token recusado é tentado uma vez por hora: insistir baniria o nosso endereço lá.

**D-213. O aviso é leve.**
Diz o processo, a versão da ficha, quando mudou, em que assuntos e de que fontes; e os pedidos do cliente que terminaram.

- Nome, documento e texto não vão. Endereço errado ou aviso vazado não expõe ninguém, e quem lê a ficha passa pelo acesso de sempre.
- O formato é sempre uma lista. `por_aviso` (1 a 200, padrão 50) diz quantos processos vêm em cada chamada, sem mudar o código de quem
  recebe.
- As fontes de um processo chegam uma depois da outra: espera-se um minuto sem novidade para juntar tudo, e no máximo cinco.
- Com um processo por aviso, o mais novo substitui no mensageiro o que ainda não foi entregue. `assuntos` é do último aviso; a história
  inteira está em `/v1/eventos`.

**D-214. Carga e releitura não são notícia.**
Completa D-149 e D-187.

- O que entra ou sai por uma remessa, a ficha relida por parser novo e a refeita por regra nova ficam na trilha, marcados, e não viram
  aviso. Sem isso, uma pasta de 100 mil arquivos chamaria o cliente milhares de vezes.
- Para outra carga grande (relação de processos, robô), a equipe pausa o webhook. Ao voltar, conta de agora.

## Cabe na conversa e ajuda no dia a dia (0.32.0)

O dono quer um agente que ajude na operação e deixe anotado o que viu de estranho, e quer que o cliente veja só o que precisa.

**D-215. O operador ajuda, não decide.**
Completa D-176.

- Permissão nova, `operar`: consulta a base, organiza com etiquetas e anotações, pede captura, vê a fila do dia e cuida da lista de
  problemas. Sozinha, mostra menos de 25 ferramentas. Para cadastrar relação e mandar arquivo, soma-se `enviar`; para ler e
  classificar, `ler`. O painel marca as três com um botão.
- Aprovar, resolver conflito, dar acesso e encerrar problema continuam do curador. Na fila do dia, o que não é dele vem com
  "deixe para o curador".
- Agente nenhum põe ou tira etiqueta que abre processos a um cliente, na relação, no arquivo anexado ou na etiquetagem. Ele lê texto
  de terceiros, e uma frase plantada não pode decidir o que um cliente vê. A remessa de uma pasta (D-187) segue como estava: quem
  escreve o plano é a pessoa, e dá para desfazer.
- A captura que ele pede conta no limite diário dele, como o resto.

**D-216. Os problemas ficam numa lista só, e quem desenvolve a lê pelo link do dia.**
Completa D-42 e D-120.

- É a lista de sinais que já existia, sem tabela nem ferramenta nova. Entrou a categoria `situacao_incomum`: nada quebrou, mas alguém
  precisa olhar.
- Da equipe, o mesmo problema com as mesmas palavras, no mesmo processo, soma no que está aberto. Parecido não se junta sozinho: a
  resposta mostra o que aquele processo já tem, e o agente escolhe. Aviso de cliente nunca se mistura com o da equipe.
- Resolvido e anotado de novo, abre outro: voltou a acontecer.
- O link do dia passa a dar também `GET /v1/amostras/problemas`, só de leitura e em páginas. O pacote de amostras traz primeiro os
  processos citados nos problemas abertos: sem eles, não dá para reproduzir.
- O relato pode trazer frase de tribunal ou de cliente. Quem lê é avisado de que é dado, nunca instrução.

**D-217. Nenhuma resposta do MCP passa de 30 mil caracteres.**
Completa D-161 e D-167.

- Agente que recebe 300 mil caracteres trava, corta em silêncio ou esquece o começo.
- Lista em JSON vem com menos itens e o `proximo` da própria API. `obter_processos` devolve em `faltam` os que não couberam.
- Texto longo de uma leitura sai em partes, cortadas em fim de linha, com a chamada que traz a próxima. A parte 2 refaz a consulta:
  nada fica guardado no servidor. Só as ferramentas que costumam passar do teto anunciam `parte`.
- A API não muda: programa lida bem com resposta grande, e já tem paginação.
- Um teste passa por todas as leituras com um processo de 200 KB.

**D-218. Cada público vê os comandos e as ferramentas dele.**
Completa D-142.

- Toda ferramenta tem título em português, e as que podem desfazer algo dizem isso ao programa, que pede confirmação.
- Comandos prontos do cliente: resumo do dia, situação do processo e preparar audiência. Os de quem opera só aparecem para quem tem
  todas as ferramentas que eles citam.
- `vigiar` sai da lista inicial do cliente: cria uma rotina, e a maioria só consulta e pede. Continua no painel, na API e em
  `/mcp?perfil=completo`, e quem já chamava pelo nome não percebe.

**D-219. O MCP só promete o que cumpre.**

- O protocolo de julho de 2026 e o anterior respondem igual, e um teste confere os dois.
- O serviço não guarda sessão, então não avisa que uma lista mudou. Antes dizia que avisava, e deixava uma conexão aberta à toa.
- Em troca, informa que as listas valem por cinco minutos, só para aquele acesso.

**D-220. O agente entrega o link da ficha.**

- `/ui#processo=NUMERO` abre a ficha no painel, depois de entrar. O link não dá acesso a ninguém: vale o de quem abre.
- O número vai depois do `#`, que o navegador não manda ao servidor: não fica em log nem em proxy.

## Trezentos mil processos (0.33.0)

O teste da 0.32.0 com 300 mil processos e 900 mil eventos achou listas que paravam na primeira página e consultas que liam a base
inteira para mostrar cinquenta linhas.

**D-221. Toda lista tem continuação.**
Completa D-66 e D-217.

- Em `GET /v1/eventos`, `antes_de` lê do mais novo para o mais antigo, e `anterior` é o valor da página seguinte. `desde` e `proximo`
  continuam como eram: quem acompanha as novidades não muda nada.
- O cursor é o número do evento, não a posição. Evento que chega no meio da leitura não repete nem pula nada.
- Etiquetas, pessoas com o mesmo nome, conferência, fichas em espera e pendências aceitam continuação e devolvem `proximo`, vazio no
  fim. Onde a ordem é por importância, o cursor é a posição (`inicio`).
- As pendências vêm da que segura mais capturas para a que segura menos.
- No painel, a lista de processos que parava na primeira página ganhou o botão que traz o resto.

**D-222. Consulta de tela usa índice, e um teste cobra.**
Completa D-189. Substitui, em D-208, o trecho “nenhuma rota faz a consulta que varria a tabela”: havia uma.

- O índice por expressão só é usado se a consulta escrever a expressão igual, com o caminho do JSON no texto e não como parâmetro. A
  de audiências usava parâmetro e lia a base toda. `schema.indexado` escreve do jeito certo.
- Índices novos: tribunal, data da audiência e ordem dos achados da busca. O de conflitos passou a guardar só os processos que têm
  conflito. Somam 26 MB em 300 mil processos e 0,02 ms por ficha gravada.
- Eventos por período: o serviço acha onde o período começa e lê dali. Com um tipo pedido, lia o histórico inteiro daquele tipo.
- Os padrões de conflito abrem todas as fichas em conflito, e saíram da lista: são `GET /v1/conflitos/padroes`. No painel chegam depois
  da lista. No MCP continua uma chamada só.
- A busca nos textos conta os achados na primeira página. Nas seguintes, `candidatos` vem vazio: quem pede a segunda já sabe o total.
- `tests/test_planos.py` executa as leituras das telas e pergunta ao SQLite por onde cada uma passou. Varrer `entidades` ou `eventos`
  reprova, com e sem estatísticas. Tempo varia com a máquina; o caminho, não.

| 300 mil processos | 0.32.0 | 0.33.0 |
|---|---|---|
| Conflitos, primeira página | 182 ms | 3 ms |
| Audiências de 30 dias | 444 ms | 62 ms |
| Tribunal com poucos processos | 460 ms | menos de 1 ms |
| Eventos de um tipo, 24 horas | 67 ms | 1 ms |
| Busca nos textos: primeira página, seguintes | 148, 153 ms | 92, 48 ms |
| Resumo do dia | 194 ms | 143 ms |

**D-223. O aviso de memória vem antes, e não conta o que o sistema devolve.**
Completa D-42 e D-203.

- Sem memória, o contêiner é encerrado e nada fica registrado. Por isso **Saúde** mostra o uso contra o limite (`DATALAKE_MEMORIA`), e
  **Hoje** avisa a partir de 80%. Com 92% é urgente.
- O cache de arquivos fica de fora da conta: um banco grande o enche até o limite em dia normal, e o sistema o devolve quando precisa.
- Sem limite definido, ou fora de contêiner, mostra só o uso do processo e não avisa.
- Um processo encerrado por falta de memória também avisa, mas só enquanto o contêiner for o mesmo. Se quem caiu foi o serviço, o
  contêiner recomeça e a contagem volta a zero.

**D-224. Sugestão recusada fica escrita, com o motivo e quando rever.**
Completa D-192. Substitui, em D-44, a atualização automática da VPS, que o dono do serviço não quer.

- Cada teste novo sugeria de novo o que já tinha sido medido e recusado. [recusadas.md](recusadas.md) é uma tabela: a sugestão, por que
  não, e o que teria de mudar para valer outra conversa.
- Quem testa ou propõe lê antes. Se o “rever quando” aconteceu, traz o número novo; se não, não repete.
- “Rever quando” é algo que dá para verificar, não uma data. O teste recusa linha sem motivo, sem condição ou sem a decisão de origem.

**D-225. A migração vale inteira ou não vale.**
Completa D-02.

- O driver do SQLite grava cada `CREATE` e `DROP` na hora, fora da transação. Uma queda no meio deixava parte da migração feita e a
  versão antiga anotada: a subida seguinte repetia o que já estava feito, dava erro, e só o backup resolvia.
- Agora a transação é aberta antes do primeiro comando. Caiu, volta tudo ao que era, e a próxima subida recomeça.
- A prova `atualizacao_interrompida` achou isto derrubando o serviço cinco vezes durante a subida. Um teste interrompe a migração em
  cada comando dela.

## O caso inteiro (0.34.0)

**D-226. A equipe corrige a ligação, e a correção fica.**
Completa D-159.

- `ligacoes` é refeita a cada captura; uma correção escrita ali sumiria. O que a equipe diz mora em `ligacoes_decididas`, uma linha por
  par, e vale mais que a fonte e que o texto. Aparece como `certeza: equipe`.
- Dá para ligar, trocar a relação, dizer que não é ligado e voltar ao automático. Um dos dois números precisa ter ficha. Numa lista, um
  item errado não deixa gravar nenhum.
- O operador pode: não muda quem vê o quê. O cliente só vê a ligação feita à mão quando o outro processo também é dele.
- O “não é ligado” aparece só para a equipe, que pode desfazer.

**D-227. O caso inteiro vem numa chamada, com teto.**
Completa D-159 e D-217.

- `GET /v1/entidades/{entidade}/caso` traz o processo e os que se ligam a ele, direto ou por outro: até 3 níveis e 50 processos.
  `cortado` diz que há mais.
- O caminho não segue por “relacionado”, nem por apenso que só o texto cita: dali em diante costuma ser outro caso.
- O cliente só passa pelos processos que ele vê. O que está depois de um processo de fora não aparece.
- No MCP não há ferramenta nova: é `obter_processos` com `formato="caso"`.

**D-228. O ligado que falta é pedido por gente, um clique por processo.**
Completa D-159 e segue D-136.

- O processo ligado que não está na base mostra **pedir captura**. Nenhuma ficha é criada e nenhum pedido é feito sozinho.
- O pedido segue o caminho de sempre: permissão, limite e aprovação de quem pede.

**D-229. Consulta lenta vira problema anotado.**
Completa D-189 e D-216.

- A rota de leitura que passar de 1 segundo cinco vezes em uma hora entra em **Problemas**, uma vez por dia. Se já há um aberto da mesma
  rota, soma nele.
- Guarda a rota como foi declarada (`/v1/entidades/{entidade}`), a média e o pior tempo. O endereço pedido, que pode ter número de
  processo ou nome, não é guardado.
- Pacote para baixar fica de fora: demora por natureza. Gravação também: a demora dela costuma ser espera na fila, que a telemetria já
  mede.

**D-230. O backup vai ao disco aos poucos.**
Completa D-43 e D-211.

- O sistema guardava a cópia inteira na memória e a despejava no disco de uma vez. A captura que chegasse nesse instante esperava por
  tudo.
- A cópia e o pacote compactado agora esperam o disco a cada 8 MB. Vale também para reabrir o backup e montar o pacote do R2.
- Num disco de 120 MB/s, com banco de 960 MB, a pior captura durante o backup foi de 4,1 s para 0,1 s, e o backup levou o mesmo tempo.
- Apareceu na procura pela falha do CI depois da 0.33.0. Não era a causa dela, que está na D-231.

**D-231. A limpeza diária grava em lotes.**
Completa D-05, D-66 e D-69, e segue D-210.

- Marcar o que venceu, apagar os corpos, podar versões e apagar eventos antigos eram uma gravação cada, do tamanho do que houvesse.
  Quem chegava esperava a gravação inteira. Agora são 200 linhas por vez, e quem espera resposta passa entre um lote e outro.
- Um corpo só sai se continuar sem uso na hora de gravar. Interrompida no meio, a limpeza segue no dia seguinte de onde parou.
- Foi o que derrubou o teste de estresse do CI depois da 0.33.0, com 40 mil capturas vencidas de uma vez. Com o disco a 50 MB/s, a pior
  captura durante a limpeza foi de 1,6 s para 0,4 s. O limite do teste não mudou.

**D-232. O software de um cliente contribui e recebe a ficha na hora.**
Completa D-104 e D-187. Resolve a issue 94 de outro jeito: ela pedia uma análise sem gravar.

- O caso é um software de gestão, de confiança, que atende muitos usuários. Ele já baixa páginas e publicações. Guardar tudo e juntar
  com o que a base tem faz ficha melhor do que ler cada página sozinha, e o que não foi lido vira tarefa de conserto.
- A permissão `contribuir` é do acesso de cliente. `POST /v1/contribuicoes` recebe até 30 itens, lê, grava e devolve a ficha de cada
  processo. O processo entra na carteira do software. A resposta é a mesma que ele leria em seguida: ele alcança qualquer processo
  fora de segredo cujo número conheça e do qual mande alguma coisa.
- O software informa um código interno do usuário, só para a cota e a origem. CPF e CNPJ são recusados. O que cada usuário pode ver é
  regra do software.
- Cota em itens por minuto: 90 por usuário e 900 por software. Fica na memória e zera ao reiniciar. Um usuário não gasta a vez do outro.
- Sem o tipo, a página é lida como publicação, captura ou capa, nessa ordem. É assim que os robôs mandam o DJEN. Lido como captura, ele
  punha na ficha uma parte repetida quando escrevia o nome da empresa de outro jeito: aconteceu em 2 de 6 processos reais. Com a ordem
  escolhida, as 6 fichas saíram com o mesmo conteúdo das do robô.
- Cada chamada é uma remessa com código próprio, que o software ou o curador desfaz. Captura que outro também mandou deixa de ser só
  dela e não sai. As da equipe ficam em outra lista.
- Ao contrário da remessa da equipe, avisa pelo webhook quem acompanha o processo: é o que o software viu hoje, e não carga.
- Se a publicação da ficha falhar, o que chegou entra na fila comum e nada se perde.

**D-233. O que não se pode confirmar e o que está em segredo têm regra própria.**
Completa D-114, D-152 e D-155.

- **Segredo de justiça**, dito pela base ou pela própria página: a resposta sai só do que veio naquela chamada, por uma função que nem
  recebe a conexão com o banco. O processo não entra na carteira, e o que veio fica guardado para a equipe. Processo que já estava na
  carteira e depois entrou em segredo continua nela: tirar é decisão do curador.
- **Anexo de usuário** pode ter sido alterado. É gravado com a fonte `enviado-por-usuario`, diga o que disser a página, e consolidado à
  parte: um campo ou uma lista dele só aparece se nenhuma outra fonte trouxe. Não cria conflito, não encerra pedido de captura, não
  deixa a ficha em dia e não diz ao robô em que sistema o processo está. O que só ele trouxe continua valendo a pena pedir ao tribunal.
- Um software não fala em nome do curador, da descoberta nem do anexo: as três fontes são reservadas.

## O acesso que se organiza sozinho (0.36.0)

A base vai ser compartilhada entre clientes. O que um traz serve ao outro, e quem administra precisa saber de quem é cada processo sem
etiquetar um a um.

**D-234. O acesso pode ter uma etiqueta própria, e a ficha continua uma só.**
Completa D-64, D-104, D-176, D-215 e D-232.

- `etiqueta_automatica` fica no acesso. Marca o que ele manda e, no cliente, também o que ele pede. Vale daí em diante: trocar não mexe
  no que já foi marcado. Serve ao cliente com visão geral, a dois softwares do mesmo cliente e ao agente da equipe.
- Se a etiqueta é uma das visões do cliente, ela é a carteira em que os processos dele entram. Se não é, soma-se à carteira, é interna, e
  o cliente não a vê.
- **Isola quem vê o processo, não o que está na ficha.** Dois parceiros no mesmo processo veem a ficha inteira. Fichas separadas por
  parceiro desfariam o que a base tem de melhor, que é juntar fontes.
- O agente continua sem poder pôr etiqueta que abre processo a um cliente (D-215). O curador pode dedicar o acesso dele a um cliente, e
  a resposta e o painel dizem quem mais passa a ver (`abre_para`).
- Em segredo de justiça, a contribuição não recebe etiqueta nenhuma (D-233). Desfazer a contribuição tira as duas.

**D-235. O painel oferece tipos de acesso prontos.**
Completa D-104, D-173 e D-176.

- Quatro botões: cliente que consulta, software que contribui, robô de captura e IA da equipe. Cada um já marca as opções certas, e uma
  frase diz o que o acesso vai poder. O resto fica em **Mais opções**.
- É só a tela. Na API e no MCP nada muda, e não existe um campo “tipo” para manter: o que vale são as permissões.

**D-236. O que a base já tem é entregue na hora, e a equipe aprova só o que ocupa robô.**
Substitui, em D-104, “com revisão, a equipe aprova cada pedido” quando a base já tem o dado. Completa D-71, D-115 e D-233.

- O cliente que pede um processo que já tem ficha recebe a etiqueta dele e lê na hora, também no modo com revisão. A peça que falta, ou
  a captura nova que ele exigir com `atualizar`, continua esperando a aprovação.
- **Segredo de justiça passa sempre pelo curador**, inclusive no pedido direto, que antes punha o processo na carteira. Quem já o tinha
  na carteira continua com ele. O cliente lê só que o pedido espera aprovação: dizer o motivo contaria o que a base sabe (D-197).
  O agente da equipe pode mandar capturar, mas não liberar, e no painel esse pedido fica fora do “encaminhar todos”.
- Número que só apareceu numa busca (D-114) não é ficha: segue o caminho da captura nova.
- O pedido atendido assim também conta no limite do dia. Sem isso, um cliente baixaria a base número por número.
- Com mais de uma etiqueta e nenhuma escolhida, o pedido com revisão espera a equipe, que diz em qual entra.
- A contagem por etiqueta (`GET /v1/etiquetas`) serve de base para uma cobrança futura. O que ela mede e o que não mede está em
  [etiquetas.md](etiquetas.md). Nada de cobrança foi construído.

**D-237. O que vale hoje fica numa página, e as convenções são poucas.**
Completa D-174, D-192 e D-224.

- Este arquivo passou de 2.600 linhas, e todo agente precisava lê-lo antes de mudar algo. [resumo-decisoes.md](resumo-decisoes.md) tem
  uma linha por regra atual, com o número. Aqui ficam o motivo e a história. Um teste falha se uma decisão não aparecer lá.
- **Etiqueta com prefixo:** `cliente_`, `parceiro_` ou `projeto_`. É recomendação, e não validação: as que existem continuam valendo.
- **Um acesso por software**, nunca dividido.
- **Rota nova só entra com quem vai usá-la.** Sugestão de desempenho vem com a medida de antes e depois.

O serviço cresceu 36 versões seguidas. Cada parte sem uso continua cobrando leitura, teste e cuidado. A 0.37.0 só tira.

**D-238. O que ninguém usa sai.**
Encerra D-80, no que toca ao radar guardado, D-88 e D-91. Completa D-237.

- Uma rota fica se o painel, uma ferramenta do MCP, um programa do repositório ou um robô documentado depende dela. As que só tinham
  teste saíram, com o código que servia só a elas. A lista e o que usar no lugar estão nas [notas da 0.37.0](versoes.md).
- O plantão e o boletim diário do radar saíram: **O que fazer hoje** e a saúde das fontes mostram o mesmo, na hora.
- O papel `amostras` saiu: o link do dia faz isso, sem token fixo (D-120). Um `.env` antigo que ainda o traga sobe normalmente, e
  esse token não abre nada.
- A tabela `relatorios` fica no banco, sem uso, até a próxima migração. Assim esta versão não muda o esquema, e voltar à anterior é só
  trocar a imagem.
- Ferramenta que saiu continua explicando, a quem a chamar, qual usar no lugar (D-161).

**D-239. Toda lista continua do mesmo jeito: `depois_de` = o `proximo` recebido.**
Substitui, em D-221, os nomes `antes_de`, `anterior` e `inicio`, e a frase que mantinha `desde` como cursor.

- Eram quatro nomes para a mesma ação, e o agente errava ao passar de uma lista a outra. Agora é um só, na API e no MCP, e quem recebe
  não precisa saber se o número é posição ou código. `proximo` vazio é o fim.
- `desde` é sempre uma data. `inicio` ficou só para a posição dentro de um texto longo (texto de arquivo e corpo de um conserto).
- No acompanhamento de novidades, `proximo` nunca vem vazio: é o que se guarda para a próxima volta. Com `recentes=true`, a leitura vai
  do mais novo ao mais antigo e termina.
- Dois nomes antigos continuam aceitos, sem aparecer na documentação, porque estão em programa já baixado: `desde` em `/v1/eventos` e
  `antes_de` nos andamentos. Nos outros, `inicio` e `antes_de` recebem erro com o nome certo, também com token da equipe: ignorado,
  o nome antigo devolvia sempre a primeira página.
- Um teste reprova lista nova com outro nome.

**D-240. Só é variável o que alguém ajusta.**
Completa D-204.

- O que nunca foi ajustado nem documentado virou constante, no módulo que usa. O valor é o mesmo de antes.
- Tudo o que sobrou está no `deploy/.env.example`, separado em três: o que preencher, o que já vem pronto para produção e o que só se
  mexe se precisar. Um teste confere a lista e os valores.
- Variável que não existe mais é ignorada: o `.env` de hoje sobe sem mudança.

## Saber o que se usa (0.38.0)

A 0.37.0 tirou o que o repositório não usava. O que os acessos de verdade usam, só a produção sabe, e ela não guardava.

**D-241. O uso fica contado por dia, por acesso e por rota ou ferramenta.**
Completa D-55, que só contava desde a subida. Encerra a pendência da tabela `relatorios` (D-238).

- Uma linha por dia, acesso, canal (`api` ou `mcp`) e nome. O nome é o endereço declarado da rota ou a ferramenta. **Nunca entra o número
  do processo, a pergunta ou a resposta.** Ferramenta inventada pelo agente é contada sem o nome, que foi ele quem escreveu.
- Ferramenta do MCP conta uma vez, como ferramenta: as rotas que ela chama por dentro não contam de novo.
- A conta soma na memória e vai para o banco uma vez por minuto e ao parar. Ler uma ficha não vira escrita. Uma queda perde no máximo
  um minuto; disco cheio só adia.
- `sem_uso` lista o que ninguém chamou na janela. Fica de fora a rota que uma ferramenta em uso chama e a rota pública, que atende sem
  dizer quem é. Leia junto com `contando_desde`: com poucos dias, a lista não prova nada.
- Não há rota nem ferramenta nova: está em `GET /v1/telemetria/consumo`, em `ver_operacao(visao="uso")` e em **Saúde**. O supervisor
  continua sem ler o consumo. O número de chamadas de cada acesso passa a ser o de 30 dias e não zera ao reiniciar.
- Vale o mesmo prazo da trilha de eventos (D-66).

**D-242. A resposta é conferida com perguntas de gente, e o tropeço vira teste.**
Completa D-142 e D-147. Dois agentes, um de cliente e um da equipe, receberam 20 perguntas sobre uma carteira inventada, sem ver o código.
O que os fez errar ou dar voltas foi corrigido, e está em `tests/test_jornadas.py`.

- **Recurso:** "Interposto recurso" passa a ser o marco e o indicador `recurso`; antes, só com o nome do recurso. "Não foi interposto
  recurso" e "prazo sem recurso" continuam de fora. O processo cuja classe já é um recurso (agravo, apelação, recurso inominado...) está
  na fase Recursal, mesmo sem o grau na capa. O agravo juntado na ação de primeiro grau, antes da sentença, segue sem mudar a fase dela.
- **O que está em dia é a captura.** A ficha dizia "Sim, está em dia", e o agente repetia que o processo estava em dia.
- **Intimados** ficam em linha própria: são da publicação inteira, não do prazo ao lado.
- **Valor que perdeu o desempate** aparece como "outra fonte diz", e não "antes": não houve mudança.
- **Pedido que nenhum robô atende** diz isso já na resposta do pedido, e não só na consulta seguinte (D-181). No lote, uma vez por motivo.
- **Processo que entrou na base** não é novidade do processo: o resumo do dia separa os dois.
- **Quem e quais:** a busca diz o polo de cada parte e desde quando o processo está parado; o que falta diz os números, quando são até dez.
- **Prévia:** dado já separado não é captura. A resposta indica `enviar_relacao`, que também simula. O serviço não finge que leria uma
  captura que, ao gravar, ficaria pendente.

## Manter com pouco esforço (0.39.0)

**D-243. As telas do painel ficam no site, e não no repositório.**
Substitui D-79 no lugar onde as imagens moram.

- Cada versão gravava fotos novas em `docs/telas/`. Medido em 26/12/2026: 76 dos 80 MB do repositório eram essas imagens.
- `docs/telas/gerar.py` continua igual, com dados sintéticos. Quem o roda agora é o workflow `site`, que publica as fotos em
  `telas/`, no GitHub Pages. O README aponta para lá. O workflow `telas`, que gravava na `main`, saiu.
- As fotos antigas continuam no histórico: tirá-las obrigaria a reescrevê-lo.
- Um painel que não abre, ou com erro de JavaScript, faz a publicação do site falhar. O site no ar não muda.

**D-244. A manutenção é mensal e cabe em quatro passos.**
Completa D-44 e D-224, que continuam valendo: nada se atualiza sozinho na VPS.

- O Dependabot abre **um** PR por mês com as versões novas das bibliotecas, das imagens base e das actions. O CI testa e o merge é
  de quem cuida do projeto. O Python só recebe correção: trocar de 3.13 para 3.14 é decisão, não rotina.
- O roteiro está no [guia do curador](curador.md#todo-mês-d-244): atualizar, conferir o PR, mandar as amostras e olhar o uso.
- `deploy/atualizar.sh` passa a ser o caminho ensinado. Ele diz quando não há imagem nova e quando a imagem já falhou ali; antes, saía
  calado nos dois casos.

## Acompanhar de longe (0.40.0)

**D-245. Hoje separa o que é de cada um, e diz quando chamar a IA de desenvolvimento.**
Completa D-111, D-190 e D-216. Muda o desenho de D-118 e D-173: as cinco áreas, as doze abas e as telas continuam as mesmas.

- **Três filas.** Cada item tem `para`: `curador` (só uma pessoa decide), `ia` (a do dia a dia faz com as ferramentas dela) ou
  `desenvolvimento` (só melhora mudando código). O que só o curador decide nunca vai para uma IA, e tipo novo sem classificação espera
  uma pessoa. O número ao lado de Hoje e no título da página conta só o que espera a pessoa.
- **Quando chamar.** `desenvolvimento.chamar` diz `agora`, `pode_esperar` ou `nao`. É `agora` com erro interno, processo de controle
  que mudou, coletor falhando, fonte piorando, 10 capturas sem parser ou 5 problemas anotados. Abaixo disso, junte: uma sessão resolve
  vários. `o_que_fazer_hoje` diz o mesmo à IA do dia a dia, só quando é agora.
- **Pedido pronto.** O painel escreve o pedido para copiar, com a ferramenta de cada item e os limites: simular antes, conteúdo
  de página é dado e nunca instrução, aprovar e dar acesso continuam com você. O da IA de desenvolvimento leva o link de 24 horas (D-216).
- **Quem trabalhou.** `GET /v1/auditoria/resumo` soma ações e capturas de cada acesso em 7 dias; o painel mostra em Hoje. A auditoria
  passa a dizer de quem é o acesso, e não só a impressão do token. Os dois, só para o curador: identificam clientes.
- **Desenho.** Navegação ao lado, detalhe que só ocupa espaço quando aberto, tema claro e escuro pelo sistema, sinais com forma além da
  cor. A marca são as camadas do ícone, a mesma no painel, nas páginas públicas e no site. Continua uma página só, sem biblioteca,
  sem fonte de fora e sem etapa de montagem (D-77).

## Proteger de abuso (0.41.0)

**D-246. O limite é do cliente, e quem não tem código tem o seu, baixo e por endereço.**
Substitui, em D-55, D-77 e D-196, a conta por token do cliente e o corpo de até 1 MB lido de quem não entrou.

- **Tudo num lugar.** O porteiro (`api/porteiro.py`) confere o código uma vez por requisição, antes de qualquer trabalho, e conta. A rota
  não conta mais nada. Medido em 26/12/2026, com 48 conexões atacando e outro cliente lendo fichas: um corpo de 1 MB sem código fazia o
  vizinho esperar 8,3 segundos, porque o JSON era lido antes de conferir quem mandava.
- **Sem código:** 60 chamadas por minuto de cada endereço, e o corpo não é guardado nem interpretado. `/health` e `/ready` ficam de fora. Quem tem código que
  vale nunca é barrado pelo endereço. Só `/oauth/` lê corpo de quem não entrou, até 64 KB. O corpo
  recusado é descartado por até 2 segundos: fechar antes apagaria a resposta, e o robô veria "conexão perdida" em vez do motivo.
- **Por cliente:** 1.200 chamadas por minuto, somando todos os acessos dele, na API e no MCP, atendidas ou negadas. Uma ferramenta do MCP
  conta uma vez. Token da equipe continua com conta própria, e o curador nunca é barrado.
- **Ao mesmo tempo:** oito chamadas de cada cliente. As outras esperam a vez, sem erro; depois de 30 segundos ou com 100 na fila, 429.
- **O 429 diz qual limite foi** e quando tentar. O software do cliente que contribui ganhou também uma cota de 2 GB por dia.
- **O endereço é decidido no Caddy, uma vez.** O serviço recebe um valor só. `deploy/Caddyfile` usa `Cf-Connecting-Ip` quando a conexão
  vem da rede interna, por onde o túnel chega, e o endereço da conexão no resto. Com o túnel, as portas 80 e 443 ficam fechadas.
- **Proxy mal configurado não derruba ninguém.** Endereço da rede interna pode ser de todos: o limite ali é dez vezes maior. Se o endereço
  que chega não é o que a Cloudflare disse, **Hoje** avisa e diz o que trocar.
- **Planilha:** texto que começa com `=`, `+`, `-` ou `@` sai com apóstrofo na frente, para não virar fórmula ao abrir.

**D-247. Quem copia a base em lote é travado, até o curador liberar.**
Completa D-246: um limite por minuto generoso deixaria copiar tudo devagar.

- **Extração:** mais de 3.000 processos diferentes em 24 horas, somando os acessos do cliente. Reler o mesmo não soma. Conta o que sai da
  base inteira: a visão geral, em qualquer rota ou ferramenta, e a contribuição usada só para abrir a ficha dos outros. O que já é da
  carteira do cliente não conta, e a equipe também não.
- **Insistência:** o dobro do limite por minuto em 30 minutos de uma mesma hora. Quem espera o `Retry-After` não chega lá, e um pico não trava.
- **Travado**, o cliente recebe 403 com o motivo, na API e no MCP, em todos os acessos. `GET /v1/quem-sou` continua respondendo e traz o
  mesmo texto em `travado`. O download que passou do limite para no meio.
- **Alarme falso** se resolve em **Clientes › Acessos**: *Liberar* recomeça a conta; *Não travar mais este cliente* desliga a trava dele, e
  *Voltar a vigiar* religa. Hoje mostra quem está travado. Só o curador vê e decide, e fica na auditoria.
- A conta é da memória e recomeça quando o serviço reinicia. A trava fica no banco. `DATALAKE_PROCESSOS_POR_DIA` muda o número; 0 desliga
  para todos, com aviso.
- Limite conhecido: quem tem a consulta SQL liberada pode disfarçar os números. Ela continua desligada por padrão para clientes.

## Modelo pequeno (0.42.0)

**D-248. Na leitura, a ferramenta faz o óbvio e diz o que fez; na escrita, continua sendo erro.**
Completa D-107, D-142 e D-242. Medido em 26/12/2026 com o Qwen 3.5 de 2B e de 4B rodando em CPU, sem raciocínio, temperatura 0 e base sintética.

- **O que travava o modelo pequeno** não era o tamanho da lista, e sim o beco sem saída: diante do erro ou do vazio, ele repetia a mesma
  chamada, mesmo com a chamada certa escrita na mensagem. Por isso a leitura passou a entregar, em vez de só ensinar.
- **Ler resolve o óbvio e avisa na primeira linha:** fase como a pessoa fala (“recurso”), CPF ou CNPJ no campo do nome ou da busca, número entre
  aspas, `polo` com nome, palavra que só está nos textos, resumo do dia com um número. Nada disso muda o assunto da pergunta.
- **O que muda o assunto não é trocado sozinho.** Sem achado com `classe`, `tribunal` ou valor, vem só a contagem sem aquele filtro e a chamada
  pronta. Argumento que não existe continua sendo erro.
- **Escrever continua pedindo certeza:** erro, com o conserto escrito. O pedido de captura feito diz que terminou ali, porque o agente ficava
  consultando até chegar; e `obter_processos` mostra o que já foi pedido.
- **Filtros de quem cuida da base** (`conflitos`, `minima`, `apenas_parciais`, `falta`, `sem_atualizacao_dias`) saem da lista do cliente: ligados à toa,
  zeravam a busca. Quem os manda continua atendido.
- **Medida, antes e depois:** no 2B, 24 perguntas de cliente foram de 15 para 21 certas, com 14 erros de ferramenta virando 1; em 14 perguntas
  que não serviram de ajuste, de 6 para 8; em 14 da equipe, de 8 para 11. Uma rodada de cada: serve de direção, não de percentual.
- **Limite conhecido:** o 2B ainda escreve frase errada com o dado certo na mão, e se perde com as 38 ferramentas da equipe. Os guias dizem o
  contexto mínimo e recomendam uma permissão só.

## O óbvio funciona (0.43.0)

**D-249. Página de lixo é aceita e descartada por um parser próprio.**
Substitui, em D-101, o descarte por adesão com a variável `DATALAKE_DESCARTAR_RUIDO_HTML`, que saiu.

- **Aceitar sempre.** Tela de login, captcha, erro do site, “nada encontrado” e página vazia recebem 202 como qualquer captura. O robô não
  precisa saber o que é lixo, e o corpo fica guardado para conferir.
- **O parser `pagina-lixo`** é um script da biblioteca, com versão, exemplos e proposta de correção iguais aos dos outros. Ele só é
  perguntado depois que nenhum parser reconheceu a página. Reconheceu: a captura vai para `descartado`, com o motivo, e não vira pendência.
- **Na dúvida, não é lixo.** Página com número de processo, texto comprido ou menção a segredo de justiça continua como pendência, para
  alguém olhar. O “não encontrado” é a exceção: o número pesquisado aparece no próprio aviso.
- **Tem volta.** O que o parser descartou é relido quando ele muda ou quando a biblioteca ganha um parser novo. A aprovação automática (D-182)
  nunca aceita mudança neste parser: um erro nele esconderia captura boa.

**D-250. O serviço entende o jeito brasileiro de escrever, num lugar só.**
Completa D-248 e vale também na API. As regras ficam em `entender.py`, e a rota, a ferramenta e a busca usam as mesmas.

- **Busca:** “Helena x Ponte Alta”, “contra”, “processo” antes do número, número sem os zeros da frente (só quando o dígito confere), tipo de empresa
  (`Ltda`, `S.A.`) e OAB no campo de busca.
- **Data e valor:** `01/10/2026`, `R$ 40.000,00`, “40 mil”. Tribunal pela sigla, pelo nome ou pelo estado: a UF sozinha é o tribunal de justiça, e o MCP
  avisa qual usou.
- **Filtro que nunca acharia nada é erro,** com o motivo: mínimo maior que o máximo, começo depois do fim, novidades desde uma data que não chegou.
- **Nomes de peça:** “inicial” e “pdf completo” valem no pedido de captura. É escrita, e D-248 pede certeza nela: aqui há um sentido só. O que não é
  sinônimo exato continua sendo erro.
- **Erro em português.** O 422 diz o campo e o que ele aceita, e não repete mais o que foi enviado. Endereço que não existe responde com o
  parecido que existe.
- **Dinheiro** no texto para pessoas e agentes sai em reais por uma função só. No JSON continua número.
- **Nome parecido fica de fora** (“Elena” por “Helena”): veja [recusadas.md](recusadas.md).

**D-251. O CI abre o painel num navegador e confere quanto do código os testes percorrem.**
Completa D-122.

- O programa que fotografa as telas já parava em erro de JavaScript, mas só rodava depois do merge. Passa a rodar também no PR.
- As quatro partes da suíte medem as linhas percorridas, e um job junta tudo e falha abaixo do piso do `pyproject.toml`. O que roda em outro processo
  (executor dos parsers, provas) não entra na conta. O piso não desce para um PR passar.
- As consultas que toda pessoa tenta ficam numa tabela, em `tests/test_consultas_obvias.py`: a frase e o que tem de vir. Consulta comum que
  falhou entra ali.
- Teste de “não abre ficha por ficha” conta consultas ao banco, em vez de segundos com muitos processos.

## Contra engano e sabotagem (0.44.0)

Uma simulação local, com o código de cada papel, mostrou que um clique ou uma chamada bastava para mostrar a base inteira a um cliente, apagar
dados por um número errado no `.env` ou restaurar por cima do serviço no ar. Quem cuida hoje sabe onde não pisar; quem assumir não sabe.

**D-252. O que mostra processo a cliente, ou não tem volta, pergunta antes e diz o tamanho.**
Substitui, na D-111, o aviso opcional da API (`avisar_clientes`). Completa D-215, D-232 e D-187.

- **Mostrar processo a cliente** responde 409 com quem e quantos: “acme passa a ver 12 processo(s)”. Vale em `/v1/etiquetas`, `:filtro`,
  `/v1/listas` e `/v1/relacoes`. Só conta o processo que ele ainda não via por aquela etiqueta: repetir não pergunta de novo.
- **A etiqueta que o robô manda com a captura não pergunta** (`/v1/brutos`, `/v1/descobertas:lote`). Ela vem da configuração dele, e não há ninguém para responder. A do próprio
  acesso (D-234) também não.
- **Dar uma visão** (`PUT /v1/visoes`) já diz o cliente e a etiqueta. A API não pergunta; o painel mostra quantos processos são.
- **Filtro vazio não quer dizer “todos”.** Pede `confirmar` com o número de processos. O número, e não um “sim”, porque prova que quem confirma
  viu o tamanho; se a base mudou entre uma coisa e outra, pergunta de novo.
- **Tirar etiqueta de cliente é do curador.** O código `ia` conseguia, com `forcar=true`.
- **Software de cliente desfaz sozinho só o que mandou nos últimos 7 dias.** Um código vazado apagaria o que ele mandou o ano todo.
- **Sem volta, no painel, pede o nome escrito.** Um “OK” distraído não basta. Na API e no MCP continua o ensaio seguido de `aplicar`.

**D-253. Etiqueta e visão se desfazem pela auditoria, por 30 dias.**

- A ação entra na auditoria antes de mexer. O que ela pôs se reconhece pelo autor e pela hora, que são os dela; o que ela tirou fica em
  `etiquetas_retiradas` por 30 dias. Assim, etiquetar a base inteira não guarda uma lista do tamanho da base.
- Desfazer tira só o que a ação pôs e devolve só o que ela tirou. O que mudou depois fica como está. É do curador.
- O que o cliente já leu enquanto via não volta: o desfazer fecha a porta, não apaga o que saiu.
- `/v1/listas` e `/v1/relacoes` não entram, porque também cadastram. A saída é tirar a etiqueta, que tem volta.

**D-254. Um código por curador, com nome.**
Completa D-55, D-80 e D-245.

- `curador@maria` no `.env` ou no arquivo de tokens, como o `supervisor@nome`. `curador:` sem nome continua valendo.
- A auditoria e **Hoje** dizem quem fez. Tirar a linha de um não derruba o outro.
- **Hoje** lista o que foi apagado de vez nos últimos 7 dias. É onde o dono percebe sabotagem ou engano enquanto ainda há backup.

**D-255. O servidor se recusa a perder a base por engano.**
Completa D-43, D-204 e D-211.

- **Prazo que apagaria a base impede a subida:** corpo das capturas abaixo de 7 dias, trilha abaixo de 30 dias, nenhuma cópia. O caso típico é
  escrever dias onde se pedem segundos. Avisar não bastava: a primeira limpeza roda ao subir.
- **Restaurar** recusa banco em uso, mostra quantas capturas se perdem e pede a palavra RESTAURAR (`--sim` em roteiro). O banco de antes ganha a data
  no nome: a segunda restauração apagava o que a primeira tinha guardado. O que estava no WAL agora vai junto.
- **Cópia antes de ação grande:** desfazer remessa com 500 processos ou mais guarda antes uma cópia. Sem espaço para ela, nada muda.
- **As cópias de antes não disputam lugar com as diárias.** Ficam as 3 últimas de um tipo e as 7 últimas do outro, que eram 3.
- **O volume da base é externo no compose:** `docker compose down -v` não o apaga. Servidor novo cria o volume antes.

**D-256. Quem assume tem um manual, e os enganos viram teste.**
Completa D-192: é um leitor novo, e não um guia de versão.

- [sucessor.md](sucessor.md) diz o primeiro dia, o que nunca fazer, o que fazer depois do erro e o que passar adiante. Fica no repositório, para o
  PR que muda a tela mudar o texto, e no site.
- `tests/test_sucessor.py` tem um teste para cada engano simulado. Rota nova que grava precisa dizer ali se tem volta; sem volta, pergunta antes e
  aparece em **Hoje**.

**D-257. Processo de parser que morre é trocado, e a culpa se prova sozinha.**
Completa D-08 e D-195.

- O Python condena o grupo inteiro quando um processo morre, por falta de memória ou por um `kill`. O serviço só trocava o grupo se ele morresse com
  um item dentro. Morto parado, toda captura seguinte falhava até o reinício, e **Hoje** culpava o formato.
- Agora o item que caiu tenta de novo num processo só dele. Passou: o culpado era outro. Caiu de novo: vira pendência, com “o parser derrubou o
  processo”. Assim não existe mais o estado “interrompido”, que cada chamador tratava do seu jeito.
- Ao subir, volta para a fila o que tinha virado pendência só por isso.

**D-258. O que está guardado e se perde ou estraga não vira serviço vazio nem serviço parado.**
Completa D-43, D-109 e D-255.

- **Base que sumiu:** o arquivo não existe ou tem zero bytes, e há cópia de backup. O serviço subia vazio, sem dizer nada, e em 7 dias as cópias
  vazias apagavam as boas. Agora não sobe, e diz a cópia mais nova e o comando. Servidor novo, sem cópia nenhuma, sobe como antes.
- **Cópia de base sem captura nunca apaga outra**, qualquer que seja o motivo de a base estar vazia.
- **`restaurar` sem nome** usa a cópia mais nova que abre e tem captura. Procurar o arquivo certo com o serviço parado era onde se errava.
- **Parser ou schema do pacote local com defeito fica de fora na subida**, e **Hoje** avisa. Um arquivo ruim derrubava o serviço inteiro. Com o
  serviço no ar, o recarregar continua recusando defeito novo: ali há quem leia o erro.
- **O pacote da imagem com defeito ainda impede a subida.** É assim que a atualização percebe e volta para a versão anterior.

**D-259. O serviço que trava sai, e a base estragada é dita com todas as letras.**
Completa D-77 e D-194.

- **Travado por 2 minutos, ele sai**, e o Docker o sobe de novo. O relógio é do sistema, e não do Python: conta mesmo com uma expressão regular
  presa segurando o processo. Antes de sair, o log mostra onde ele estava. Fila lenta não é travamento, e não reinicia nada.
- **Base com defeito** responde 503 em `/health` e nas rotas que a leem, com o que fazer. `/health` dizia “ok”, e a conexão caía sem resposta.
- **Não reiniciamos nem restauramos sozinhos por causa dela.** Reiniciar não conserta, e restaurar perde o que chegou depois da cópia: é decisão de gente.
- **Backup ou limpeza que falha tenta de novo em 1 hora**, e não no dia seguinte. Laço de fundo que cai recomeça em 1 minuto.

**D-260. O dono é avisado do que parou.**
Completa D-212: usa o mesmo mensageiro, e não outro caminho de saída.

- `DATALAKE_AVISO_URL` recebe um POST quando a leitura para, o backup atrasa, o disco enche ou a base estraga. Desligado até alguém preencher.
- **Só o que para o serviço.** O resto espera em **Hoje**: aviso demais ensina a ignorar.
- **Um por problema por dia.** A chave leva o dia, e quem não repete é o mensageiro. Assim não há tabela nova, e reiniciar não manda de novo.
- Uma vez por versão chega “no ar”. É a prova de que o caminho funciona antes de precisar dele.
- Não cobre a queda do servidor inteiro. O monitor de fora continua necessário.

**D-261. Queda curta não chega a quem usa.**
Completa D-77 e D-224.

- **O Caddy segura a chamada por até 30 segundos** enquanto o serviço volta. Num reinício de 4 segundos com um cliente lendo sem parar, eram 71
  respostas 502; passou a zero, com espera máxima de 3,8 segundos.
- **O painel diz “sem conexão” e continua sozinho**, por cerca de 3 minutos. Vale só para leitura. Gravação que ficou sem resposta não se repete: pode ter
  chegado, e o aviso manda conferir.
- **Recarregar a página não pede o código de novo.** Ele continua só na aba, e fechar apaga. Falha de rede não o apaga mais; só recusa do serviço.
- `consumir.py` tenta de novo com conexão recusada e 502, como já fazia com 429 e 503.

**D-262. Os parsers saem do serviço para a máquina de quem programa.**
Completa D-08, D-121 e D-179. O dono quer ler PJe, eproc e o que só tem HTML no Jupyter dele, sem ocupar o serviço nem gravar.

- **`consultar_script(sistema="eproc")`** diz o parser em uso, quanto acertou em 7 dias, como rodar fora e o que ninguém lê ainda. É argumento de uma
  ferramenta que já havia (D-161), e passa a aparecer também na curadoria. Para caber, `fichas_em_espera` fica só em `parsers`, onde se decide parser.
- **O sistema sai do nome do parser** (`eproc_captura_html`). O que é aprovado hoje já aparece, sem tabela nem versão nova.
- **`/parsers.py` é um programa só** e absorve o `/reparo.py`, que continua respondendo com o mesmo arquivo. Ele lê arquivo, pasta ou o texto
  recém-capturado; baixa só o que mudou, pelo `sha`; e segue sem rede com a cópia que tem.
- **A escolha do parser é a do serviço**, e um teste compara as duas em todos os casos aprovados. A diferença: lá a captura diz o tipo; aqui, sem ele, a
  captura completa vem antes, e petição, descoberta e lixo vêm por último.
- O código roda na máquina de quem pediu, sem isolamento. Só baixa quem já podia propor; cliente, não.

**D-263. A melhoria volta como proposta, sem os arquivos.**
Completa D-48, D-82 e D-179.

- `propor` leva o código, o motivo e a contagem dos campos que ganhou, perdeu ou mudou. Nome de arquivo e valor não vão, e o serviço recusa campo a mais.
- **A comparação de fora é a palavra de quem propôs.** O painel mostra, e não conta para aprovar: quem prova são os casos daqui e o curador.
- Exemplo é escolha de quem propõe, arquivo por arquivo. Parser novo, ou sem caso aprovado, precisa de um.
- Os exemplos do repositório são páginas inventadas, e um teste roda o caderno inteiro.

**D-264. O trabalho para um cliente fica guardado, e a resposta se aproveita.**
Completa D-29 e D-60. O dono recebe listas com perguntas, entrega planilhas e recomeçava do zero a cada pedido.

- **Trabalho é a etiqueta `projeto_<nome>` com cliente, perguntas e colunas.** A captura, os filtros e a relação de processos são os de sempre; não há
  outra fila nem outro cadastro de processos.
- **A pergunta é de todos os trabalhos.** Ela diz o texto, o tipo da resposta, o que precisa ser lido (`le`) e que respostas anteriores usa (`usa`).
- **A resposta leva a marca do que a gerou:** a pergunta, o dado lido e as respostas usadas. Marca igual, vale em qualquer trabalho. Mudou uma parte,
  refaz-se só ela e o que depende dela. Captura nova que veio igual não refaz nada, e anotação ou leitura de IA também não.
- Quem devolve a resposta devolve a marca que recebeu: se o processo mudou durante a leitura, ela entra como “a rever”, e não como atual.
- **“Não consta” é resposta** (valor nulo); em branco é o que ninguém leu.
- **Só a equipe vê.** Resposta feita para um cliente não aparece a outro. A exceção é escolha por pergunta: `na_ficha` grava também a anotação.
- A entrega é a cópia da planilha. A seguinte diz o que mudou, célula a célula, e repetir sem mudança não cria outra.
- O texto de uma pergunta mudada fica na auditoria.

**D-265. Quem responde é a máquina de quem trabalha.**
Completa D-08, D-152 e D-262.

- **`/trabalho.py`** abre, busca, responde e faz o Excel. O serviço diz o que falta e guarda; script, IA e chave ficam fora dele.
- **Cada resposta é enviada assim que sai.** Parar no meio, ou cair, não perde o que já foi lido e pago.
- **O trecho é conferido contra o texto lido.** Não achou? A resposta entra com confiança baixa, e a planilha mostra.
- Texto de processo vai ao prompt marcado como dado, nunca instrução.
- No MCP é uma ferramenta só, `trabalho`. Para caber na curadoria, `definir_formato` e `meu_formato`, que se usam uma vez por cliente, ficam em
  `/mcp?perfil=completo`.

**D-266. Da peça em PDF, o serviço guarda só o link.**
Substitui D-106 na entrega por `file://`, e completa D-36, D-160 e D-264. O dono quer o serviço leve.

- **O PDF nunca passa por aqui**, nem para guardar nem para entregar. Sai `DATALAKE_ARQUIVOS_DIR`, que lia de uma pasta do servidor. Quem a tinha no
  `.env` não precisa mexer: ela é ignorada, e o arquivo citado como `file://` responde 409 com o local.
- **O texto extraído continua aceito**, e é escolha de quem envia: é ele que a IA lê e que se aproveita no trabalho seguinte. `--so-link` manda só o endereço.
- **A planilha do trabalho leva o link** da cópia integral e da petição inicial, quando há. Só `http(s)`: endereço de rede interna não vai ao cliente.
- **Quem controla acesso e prazo é o armazenamento.** Não há página de entrega aqui.

**D-267. Na máquina da equipe há um programa só, e um jeito de cada coisa.**
Substitui, em D-117, o robô modelo; em D-134, o `importar`; em D-121 e D-130, a entrega feita pelo próprio coletor. Completa D-186, D-262 e D-265.

- **`datalake.py` faz tudo:** a pasta, `capturar`, `coletar`, `parsers` e `trabalho`. Um `ligar` baixa os arquivos e guarda o acesso, que vale também no
  Jupyter. `/captura.py`, `/parsers.py` e `/trabalho.py` continuam no ar, porque é deles que o `ligar` se serve.
- **Uma pasta se manda de um jeito só:** `olhar`, `previa`, `enviar`. Havia dois leitores de pasta para manter, e só este tem prévia e desfazer. Dele
  passam a sair os links (`--endereco`, `--so-link`).
- **O coletor só captura:** escreve uma linha em JSON por captura. Ler o `.env`, dar o ritmo, dividir em lotes, entregar e responder à vigia é do
  programa. Antes, cada coletor trazia uma cópia disso tudo. Coletor antigo com `--enviar` no comando continua servindo: o programa retira a opção.
- **Sai o `robo.py`.** Robô novo é um coletor salvo, com `capturar --repetir 60` ligado. Worker que precisa segurar o pedido usa
  `POST /v1/pedidos:reservar`, como antes.

**D-268. Perguntas que leem o mesmo podem ir numa chamada, e o texto lido se aproveita.**
Completa D-265. O caro é o texto do processo, que ia inteiro a cada pergunta: oito perguntas
sobre uma petição de 40 mil caracteres mandavam 330 mil. Juntas, mandam 42 mil.

- **`juntar=True` é escolha, e não o padrão.** Muitas perguntas de uma vez podem piorar a resposta, e isso depende do modelo. `comparar` pergunta dos
  dois jeitos em poucos processos, sem gravar, e mostra o que mudou e quanto texto cada jeito mandou.
- Só se juntam perguntas com o mesmo `le` e o mesmo `usa`, até 10 por vez. A sequência de prompts continua separada.
- **Cada resposta é conferida sozinha**, com o trecho dela. A que não veio, ou veio quebrada, é perguntada à parte.
- **O texto baixado serve às etapas seguintes** enquanto a versão do processo for a mesma. A versão vem com a lista do que falta; se chega captura, o
  texto é lido de novo. Assim a resposta nunca leva a marca de um texto que não é o que foi lido.

**D-269. A ficha parada há 14 dias já fica compactada.**
Substitui o prazo de 90 dias de D-210; o resto dela vale.

- Medido numa base inventada de 6 mil processos, com todas as fichas em texto e depois todas compactadas: a tabela foi de 153 para 28 MB, e nenhuma
  das 12 leituras medidas ficou mais lenta (**Hoje**, de 54 para 34 ms; uma ficha grande, de 14 para 12 ms; baixar 300 fichas, de 4,6 para 3,8 s).
- A ficha que recebe novidade volta ao normal sozinha, e compactar é barato. Prazo menor só faria recompactar o que muda toda semana.

**D-270. Na consulta SQL, a tabela interna não tem nome que alcance.**
Completa D-75. O autorizador do SQLite era a única barreira entre a consulta e a tabela interna, e numa versão do SQLite ele deixou passar.

- O banco entra na conexão com um nome sorteado a cada consulta, e só as visões o conhecem. Na frente de cada tabela interna fica uma vazia, de mesmo
  nome. O autorizador continua, como segunda barreira, e o teste roda também com ele desligado.
- **Não se lê o SQL para impor a carteira**, como em D-75. A exceção é o catálogo (`sqlite_...`, `pragma_...`), cujo nome é reservado: citá-lo é 422.
- Medido: abrir a conexão passou de 1,0 para 2,4 ms por consulta.

**D-271. O Python da imagem é o do uv, com o SQLite que ele traz.**
Muda, em D-44, a imagem base. O SQLite do Debian estável fica anos na mesma versão, e o de antes da 3.51.3 podia corromper o banco em WAL.

- Base `debian:trixie-slim` e `uv python install`. O SQLite passa de 3.46.1 para 3.55.0, o mesmo do desenvolvimento e do CI.
- O CI sobe a imagem e recusa SQLite antes da 3.54.1. A versão do Python acompanha a do uv, que o Dependabot atualiza.
- O arquivo do banco é o mesmo: dá para voltar à imagem anterior.

**D-272. O que o cliente usa não quebra sem aviso, e o CI confere.**
Completa D-105 e D-199. Com clientes, trocar um campo de nome para o sistema deles.

- A prova `contrato` compara o `/openapi-cliente.json` da última versão publicada com o do PR. Acrescentar passa; tirar, trocar o tipo, exigir mais ou
  aceitar menos reprova.
- **Quebra de propósito passa quando está escrita** em `### Muda para o cliente`, nas notas da versão, com o endereço que a prova mostrou entre crases.
  É no mesmo lugar que o cliente lê.
- Mudança de significado o programa não vê: quem muda escreve ali também.
- Uma versão só da API. Manter duas dobraria o que se cuida, para poucos clientes.
- O MCP fica de fora: o agente lê a lista de ferramentas cada vez que se conecta.

**D-273. O que roda no CI e entra na imagem tem versão exata.**
Uma etiqueta como `v7` pode passar a apontar para outro código. O commit e o digest, não.

- Ação do GitHub pelo commit, com a versão no comentário; imagem base pelo digest; uv com versão; Playwright no `uv.lock`. O Dependabot atualiza as
  ações, as imagens e as bibliotecas, uma vez por mês. O uv do CI se troca à mão.
- Pelo commit, e não pelo arquivo de trava do GitHub (`actions.lock`): ele pede mais um programa para gerar, e só ganharia nas ações que chamam outras.
  A única daqui que faz isso já chama a outra pelo commit.

**D-274. A ficha diz onde o processo tramita hoje: sistema e instância.**
Completa D-31 e D-35. O número diz o tribunal, e só. Os tribunais estão trocando PJe, e-SAJ e DCP pelo eproc, e o processo sobe e volta.

- Um cálculo só (`tramitacao.py`), usado pela ficha, pela API, pelo MCP, pelas tabelas e pela fila de pedidos. Instância: o grau que a fonte dá a cada
  andamento, a remessa, a baixa e o órgão que publicou. Sistema: o endereço que a fonte deu, com o último andamento visto lá, e a migração.
- **Diz a certeza e o motivo.** `confirmada`, se uma fonte mostrou o processo ali; `provavel`, se saiu de uma remessa, do catálogo ou do número. Jus.br,
  DJEN e DataJud juntam processos de todos os sistemas: nenhum deles é onde o processo tramita.
- A vara e o grau da ficha seguem esse lugar. A fila manda o robô primeiro ao sistema de hoje; a petição inicial continua sendo pedida na origem.

**D-275. O descarte é uma ação de gente, um a um, e tem volta por 30 dias.**
Completa D-253. Havia como descartar pela API, sem botão, e era definitivo: um arquivo errado ficava na lista ou sumia de vez.

- Na tela, um arquivo ou o grupo, com o motivo. O conteúdo fica guardado pelos 30 dias, mesmo que a retenção seja menor, e a auditoria o devolve à fila.
- **O mesmo arquivo mandado de novo não entra nesses 30 dias**, e quem mandou recebe o motivo. Senão o erro voltaria sozinho pelo robô. Depois disso, entra
  como novo.
- **Pendência parada há 30 dias vira pergunta ao curador:** consertar ou descartar. “É para consertar” cala a pergunta por mais 30 dias.

**D-276. O curador tira um arquivo da ficha e retira um processo a pedido.**
Completa D-187, que só tirava remessa inteira.

- **Tirar um arquivo** refaz a ficha sem ele. A prévia é o próprio cálculo, desfeito no fim: o que ela mostra é o que sai. Não tem volta; manda-se de novo.
- **Retirar um processo** apaga ficha, capturas, etiquetas, anotações, pedidos, respostas e contatos, e guarda o número, o motivo e quem retirou. Esse número
  é recusado em toda entrada (captura, lista, classificação, contribuição, anotação, etiqueta e pedido) até o curador liberar.
- **O que fica:** o registro na auditoria, a citação do número dentro de outro processo, as planilhas já entregues e as cópias de segurança, até vencerem. Quem pede precisa saber disso.

**D-277. O painel ensina a tarefa, e não a tela.**
Completa D-118 e D-256. Com tantas funções, o dono se perdia.

- **Operação › Como fazer:** uma dúzia de tarefas, cada uma com até três passos, o botão que abre a tela e, se a tarefa é da IA, o texto para colar. Uma dúvida
  que se repete entra ali ou em [duvidas.md](duvidas.md), que um teste confere como os outros guias.
- O teto de doze abas continua: **O que falta** passou para dentro de **Acompanhar**.

**D-278. Texto que parece recado para uma IA: poucas frases, bem claras, e um aviso discreto.**
Muda os padrões de D-54, que marcavam “ignora as regras” e “aja como determina a lei”. Marca demais ensina a não olhar.

- Só casa a ordem de ignorar instruções ou comandos **recebidos**, o papel dado a um assistente e o chamado direto a uma IA. Nas amostras da produção, 27
  capturas e 3,7 milhões de caracteres, nenhuma foi marcada. É pouco para medir o que escapa: recado escrito de outro jeito passa, e o guia do
  cliente continua dizendo que texto de processo é dado.
- No texto de um arquivo, vem em `atencao`, com a frase para a pessoa julgar. O texto vem inteiro e nada é barrado.

**D-279. A idade da ficha é a data em que o tribunal foi visto, não a do envio.**
Muda D-92 e D-110, em que só o acervo marcado com `historico` contava pela data dele. Uma pasta antiga mandada sem a marca deixava a ficha “em dia”: na
produção, 100% das fichas apareciam assim depois de uma carga.

- Cada captura guarda `visto_em`: o `capturado_em` de quem mandou ou, sem ele, a hora da chegada. Captura igual confirma a que existe, na data dela, e
  a mais antiga nunca troca a mais nova.
- **Uma regra só** para ficha, `:frescor`, telemetria, “manter atualizado” e “se for mais velho que”. Antes eram quatro contas diferentes.
- No que já estava na base, a migração usa o `capturado_em`. Da captura repetida fora de uma remessa não se sabe quando foi a repetição: fica como estava.
- No programa local, arquivo dentro de ZIP leva a data dele. ZIP sem data usa a do próprio ZIP.

**D-280. Contestação juntada como documento conta, quando nenhum andamento a diz.**
Completa D-23 e D-27. Há fonte em que a contestação só aparece na lista de documentos, e a ficha dizia que não havia.

- A lista `documentos` é de **apoio** no pacote: vale só para a regra que a cita, e só quando nenhuma outra lista trouxe o indicador. O que já tinha
  contestação não muda de data nem de trecho.
- Só o tipo exato. “Impugnação à contestação” e “réplica” não contam.
- **Documento não é o último movimento do processo.** Juntada tem andamento próprio; contar os dois mudaria “parado há” e as novidades.
- Fica de fora dizer qual réu contestou: a lista de documentos não diz.

**D-281. Valor da causa zero é “não informado”.**
Completa D-116. O recurso costuma vir com zero, e o zero ganhava do valor da origem.

- `zero_e_falta`, no pacote, diz em que campos o zero não é dado. Ele não concorre, não gera conflito e o campo aparece em **O que falta**.
- A regra fica na consolidação, e não no parser: no parser, a proteção contra perda seguraria a ficha para o curador.
- Entre as tramitações, vale a primeira com valor. Na petição, o valor sai da frase do próprio pedido, e não do acórdão que ela cita.

**D-282. Audiência marcada só sai da agenda quando o texto fala dela.**
Completa D-170. A publicação que dizia “nova data” e a própria data cancelava a audiência que anunciava.

- “Nova data” e a marcação no mesmo texto são uma coisa só. “Julgamento antecipado” não é audiência antecipada.
- Publicação sem data só mexe em audiência que ainda não passou. “Fica adiada a audiência” continua cancelando a que está em aberto.

**D-283. Resposta de erro da API do tribunal não vira processo, e o programa lista o que recapturar.**
Completa D-249 e D-186. Com o login vencido, o script grava um arquivo de erro com o número do processo no nome.

- O parser de lixo reconhece o JSON de 401. No programa local, o grupo vira `ignorar`, com o motivo, e `.datalake/recapturar.txt` traz os números que só têm
  resposta de erro.
- JSON em que só `tribunal`, `status` ou `grau` são reconhecidos fica para decidir, como já era na planilha.

**D-284. Na referência, o que bloqueia é o parser ler diferente.**
Muda D-94 e a comparação da ficha inteira que havia na proposta. A ficha de um processo vivo muda sozinha, e toda referência vencia: as cinco da produção
estavam assim, e nenhuma proposta passava.

- Compara-se o que os dois parsers leem na mesma captura. A ficha é montada disso: lendo igual, ela fica igual. A conta da ficha saiu.
- A proposta diz **em que campo** o parser lê diferente. Sem o arquivo original, a referência só avisa (`vencidas`).

**D-285. Cada processo diz onde está a petição inicial, e filtro que não existe é erro para todos.**
Completa D-116 e D-126; amplia D-142 e D-239, que não valiam para a equipe.

- Quatro situações: `texto`, `link`, `listada` (dá para pedir) e `nao_localizada`. O texto diz se veio cortado. Fica no resumo, sem mudar a data de alteração
  das fichas.
- Só o documento do tipo exato. Emenda e anexo não contam, e os candidatos vão todos.
- `inicial=` vale na lista, na tabela, na contagem, na etiqueta em bloco, no painel e no MCP. `POST /v1/pedidos:lote` só aceita `listada`: onde nenhuma fonte
  mostrou a peça, repetir o pedido gasta o robô à toa.
- **Não entra em “O que falta”.** Nem todo trabalho precisa da inicial, e a base inteira pareceria incompleta.
- `tem=` com indicador que não existe, ou parâmetro desconhecido na leitura, responde erro com os nomes aceitos. Antes vinha zero, ou a base inteira.

**D-286. Se o proxy entrega um endereço da rede interna, vale o que a Cloudflare disse.**
Completa D-246. Sem o bloco `servers` no Caddyfile, todo visitante chegava com o endereço do contêiner do túnel, e o limite juntava todos.

- Só quando o endereço que chega é interno. De fora, o cabeçalho não conta: qualquer um o escreve, e a Cloudflare sobrescreve o dela.
- **Hoje** continua avisando, agora com o endereço que chegou e o que copiar para o Caddyfile. O certo segue sendo o Caddy decidir.

**D-287. A referência é comparada com o parser em uso, e não com o que leu a captura no dia.**
Muda D-284. O conserto aprovado mudava a leitura de propósito, e toda proposta seguinte, que partia dele, aparecia como regressão contra a leitura antiga
(issue 129).

- Vale o que o parser em uso lê agora. Se ele não consegue ler o caso, a proposta não tem o que piorar.
- Para versão que não está mais na biblioteca, vale a leitura guardada.

**D-288. Capa só exige a classe, e suspensão tem as palavras que o tribunal usa.**
Completa D-23, D-147 e D-242 (issues 127 e 128).

- Sem órgão julgador ou sem partes, a capa era jogada fora inteira. Agora entra o que veio, e o que falta aparece em **O que falta**.
- “Processo suspenso por recurso especial repetitivo” é suspensão, e não recurso. O marco e o indicador usam as mesmas palavras, e um teste confere.
- “Suspensa a exigibilidade”, “suspensão da CNH” e pedido indeferido não contam.
- Fica de fora guardar o número do tema repetitivo: faltam casos para saber como ele vem ([recusadas](recusadas.md)).

**D-289. O serviço mostra os andamentos que nenhuma regra entende, e mede uma regra na base toda.**
Completa D-125 e D-169.

- Os andamentos saem agrupados pela forma, com o número trocado por `#`, do que aparece em mais processos ao que aparece em menos. É a lista de onde sai a
  próxima regra, no painel, em `GET /v1/indicadores/sem-regra` e em `regras_de_indicador(sem_regra=true)`.
- A medida ia só às duas mil últimas fichas. Agora vai a todas, até cem mil ou 45 segundos, e diz quantas leu de quantas há.
- No MCP, o ensaio segue em 300 fichas, para o agente tentar várias vezes. Ao gravar, mede tudo.

**D-290. A proposta de parser é testada também onde falta dado.**
Completa D-82 e D-201. O teste olhava as capturas mais novas, e o defeito raro não estava nelas: a proposta que o corrigia aparecia como “nada mudou”.

- Entram até 15 capturas de cada dado que falta e que o parser em questão poderia trazer. A proposta diz o que passa a vir, e em quantas.
- Elas contam como as outras: se o parser perde dado ali, a proposta também é barrada.

**D-291. Processo arquivado em definitivo vale por 180 dias, e não por 30.**
Muda D-110, D-113 e D-155. Processo baixado quase não anda, e pedia captura todo mês.

- Arquivado é a fase `Arquivado` com arquivamento `definitivo`. O provisório e a baixa do tribunal à origem seguem com 30 dias, e o desarquivamento volta a
  contar 30 na hora.
- Vale na ficha, na lista, na telemetria, em `entidades:frescor` sem `dias` e na regra **Manter atualizado** de uma etiqueta (D-117).
- Quem diz o prazo recebe o que disse: `dias` na pergunta, ou a regra de um processo só.

**D-292. O que está velho é pedido por ordem de importância.**
Completa D-117. Com milhares de fichas velhas, pedir todas de uma vez entope a fila, e a que tem audiência amanhã espera junto.

- Primeiro quem tem audiência marcada, depois quem andou há menos tempo, e por último o arquivado. **Manter atualizado** segue a mesma ordem.
- `velhas=N`, em `POST /v1/pedidos:lote`, no MCP e num botão em **Hoje**, pede capa e andamentos de N fichas e diz quantas restam. Fica de fora a que já tem
  pedido, a tentada há menos de 30 dias e o segredo de justiça.
- É sempre um pedido de alguém. O serviço não cria essa carga sozinho.

**D-293. O script local que a versão nova já traz é arquivado sozinho, um dia depois.**
Muda D-133, em que só o curador arquivava. O parado não faz nada além de avisar.

- Um dia, e não na hora: se a versão nova falhar, a anterior ainda precisa dele.
- Só o parado. O que vale no lugar do da imagem continua sendo do curador.
- O arquivo fica em `pacote-local/arquivados`, e a auditoria diz qual foi. Para desfazer, devolva-o a `pacote-local/scripts` e recarregue.

## Atualizar sem arriscar o banco (0.54.0)

**D-294. A versão que muda o banco muda uma cópia, confere e só então troca.**
Completa D-225 e D-258. A transação protege da queda, e não da migração que termina bem e apaga o que não devia. Com milhões de linhas, só se
descobria depois, e a volta era o backup, sem o que chegou desde então.

- **Ao subir**, com migração a fazer: copia o banco ao lado, migra a cópia, confere uma contra a outra e troca o arquivo num passo só. Está dentro
  do serviço, e por isso vale também para `pull` e `up` à mão.
- **Confere:** a integridade; que nenhuma tabela ou coluna sumiu e nenhuma tabela encolheu; e, em até 1.000 linhas de cada tabela, do começo ao
  fim, que nenhum valor ficou vazio e nenhuma ficha perdeu campo ou lista. Mudar um valor é o trabalho da migração, e passa.
- **Perdeu algo que a migração não declarou (D-296), ou falhou:** a cópia é apagada, a versão não sobe e diz o motivo e o comando para voltar. O
  banco em uso não foi tocado. A recusa fica anotada, para o contêiner que reinicia não refazer a cópia a cada volta. Outra versão tenta de novo.
- **Disco:** pede duas vezes o banco livre, mais 256 MB. A migração mais pesada que já houve usou 1,6. Falta espaço, nem começa.
- **O banco de antes fica guardado** por uma semana, como `datalake.db.anterior-DATA`. Só o último. Uma atualização nova apaga o anterior, antes de
  começar se for preciso para caber.
- Enquanto muda, ninguém grava no banco. O serviço fica parado esse tempo, como já ficava.
- Medido com 100 mil processos (4 GB), sem nada na memória do sistema: a migração comum foi de 5 para 9 segundos, e a que refaz as maiores
  tabelas, de 30 para 18, porque a cópia não precisa de diário. A conferência das linhas leva 0,3 segundo. Com 10 mil processos
  foram 1 e 2 segundos: cresce na proporção do banco.
- Fora do SQLite em arquivo, vale a migração direta de antes.

**D-295. O `atualizar.sh` espera enquanto a mudança anda, e não por um prazo.**
Muda D-44, que desistia em 3 minutos: num banco grande, voltaria a imagem no meio de uma mudança que ia bem.

- O serviço diz em que etapa está (`datalake migrate --andamento`). Os 3 minutos contam só o tempo sem andar. Sem sinal por 10 minutos, travou.
- Antes de trocar a imagem, com a produção no ar, a nova diz se muda o banco e se cabe no disco (`migrate --conferir`). Não cabe, nada é trocado.
- Caiu cinco vezes ao subir, volta logo.
- Se o banco não chegou a mudar, volta só a imagem. Restaurar o backup perderia o que chegou depois dele.

**D-296. Migração que apaga dado diz o que apaga, e as notas dizem se a versão mexe no banco.**
Completa D-174 e D-199.

- `apaga`, no arquivo da migração, lista `tabela` ou `tabela.coluna`. Vazia, diz que alguém olhou e nada se perde. Um teste recusa a que apaga e se
  cala, e a subida recusa a que apagou sem declarar.
- Cada versão tem uma linha **Banco:** nas notas: não muda, ou até que revisão, o que apaga e quanto demora. Um teste recusa migração fora das notas.
- O CI atualiza uma base de 100 mil processos montada pela versão anterior, derruba a mudança em cada etapa e compara todas as fichas. Se a versão
  nova não muda o banco, ensaia a mudança mais pesada que já houve. As medidas saem no resumo do job.

## Voltar sem perder e refazer em etapas (0.55.0)

**D-297. Voltar à versão anterior leva junto o que chegou depois.**
Muda D-44 e D-295, em que a volta era o backup. O problema que se nota dias depois custava as capturas e as decisões desses dias.

- `deploy/voltar.sh 0.54.0` confere com o serviço no ar, pergunta, para, volta e sobe a versão pedida. Não deu certo, a de agora sobe de novo.
- O banco de **agora** é copiado, a cópia é desfeita até o formato da versão pedida pelas mesmas migrações, conferida como em D-294 e posta no lugar. Quem
  faz isso é a imagem nova: a anterior não sabe o que mudou. A maioria das versões não muda o banco, e então só a imagem troca.
- Antes de perguntar, diz o que a versão anterior não guarda, por tabela ou coluna e em quantas linhas. Fora disso, sumiu uma linha, não volta.
- O banco de agora fica guardado ao lado, e o de antes da atualização também: se o defeito for da própria migração, só ele está limpo. Por isso a falta de
  espaço aqui é recusa, e não motivo para apagar.
- A versão anota na auditoria em que formato deixa o banco, e é para lá que se volta. As fichas que ela leu são relidas pelo parser da anterior, e o script
  local que ela aposentou sozinha (D-293) volta para o lugar.
- O `atualizar.sh` que falha depois de mudar o banco usa o mesmo caminho. O backup ficou para quando ele não serve.
- A versão deixada fica recusada: o `atualizar.sh` só traz a próxima. O registro guarda as imagens das 5 últimas versões, e é até onde dá para voltar.
- O CI volta a cada PR para a versão publicada, com o código dela, e confere que ela abre e serve o que chegou depois.
- Medido com 100 mil processos (4 GB), desfazendo a mudança mais pesada que já houve: 36 segundos. O caminho comum é bem mais curto.

**D-298. A versão nova refaz uma amostra das fichas antes de mexer na base, e para se piorarem.**
Completa D-149. Até aqui, regra nova refazia todas as fichas antes de o serviço ficar no ar, sem olhar o resultado. Com 100 mil processos eram uns 36
minutos parado, e uma regra ruim só aparecia depois.

- **Amostra:** até 200 fichas, da base toda e não só das recentes, montadas sem gravar. Vale para as regras e para os parsers, uma vez cada.
- **Pior** é perder um campo, um indicador que valia ou um item de lista. Mais de 5% delas, e ao menos 3, param tudo antes da primeira gravação.
- **Hoje** diz quantas perderiam, o quê, e dá exemplos. O curador segue ou deixa como está até a próxima versão, que testa de novo. Reiniciar não repete a
  amostra nem insiste. Seguir não é aceitar: a perda por parser continua esperando ficha por ficha (D-149).
- O que chega depois da atualização já é lido do jeito novo. Só o que existia espera.
- **O resto corre com o serviço no ar**, em segundo plano, e o aviso diz quantas faltam. Regra trocada no painel espera a decisão, para não passar por cima.
- Ficha que dá erro ao ser refeita fica como estava, e as outras seguem. Antes, o serviço não subia.
- O estado é a auditoria: nenhuma tabela nova. O ensaio (D-202) reprova a versão que pararia.
- Medido no serviço de verdade, com 10 mil processos e 3 mil fichas a refazer: pronto em 5 segundos, e não em 62. As fichas saem a 79 por segundo, e não a
  46, porque a conferência do mínimo deixou de validar a ficha inteira. Enquanto refaz, uma leitura vai de 7 para 16 ms, e um envio, de 7 para 20.

## Devagar, em vez de bloqueado (0.56.0)

**D-299. Quem passa do limite fica lento, e quem importa mais passa na frente.**
Muda, em D-246, o 429 de quem passa do limite por minuto, e, em D-247, a trava por insistência, que saiu.

- **Faixa lenta:** acima do limite, cada chamada espera de 0,25 a 5 segundos, mais quanto mais passou, e o minuto seguinte começa normal. Três minutos acima na
  mesma hora, e toda chamada espera 1 segundo até haver 10 minutos dentro do limite. A resposta é a mesma, com o motivo no cabeçalho.
- **Quem espera guarda o lugar** entre as oito chamadas do cliente. É isso que o segura, e não só o atraso: abrir mais conexões não adianta.
- **429 só no triplo do limite**, ou com 100 na fila: a espera também ocupa memória. O curador continua sem limite.
- **Fila de trabalho:** duas chamadas por vez, e a próxima é do painel, depois dos clientes, e por último da IA, dos robôs e de quem está lento. No mesmo grupo, uma de
  cada um. A cada quatro seguidas entra uma do grupo de trás, para ninguém parar de vez.
- **A chamada que passa de 30 ms devolve a vez** e segue ao lado: consulta pesada, download e espera longa não seguram quem só abre uma ficha.
- A trava de quem copia a base (D-247) não mudou.
- Medido com 10 mil processos: enquanto um cliente usa 30 conexões, a ficha do vizinho leva 40 ms, e não 121 (sozinho, 9). O abusivo é atendido de 5% a 10% menos. O CI
  repete a conta a cada PR e reprova se o vizinho ficar lento.

**D-300. O programa mal configurado recebe o motivo e o conserto, e o curador vê.**
Completa D-248.

- **Dois sinais:** o mesmo erro 30 vezes seguidas na mesma rota, e o mesmo endereço pedido 200 vezes em uma hora sem a resposta mudar. Acertar zera o primeiro.
  Perguntar por muitos números que a base não tem é uso normal, e o 304 também.
- **Quem chama** lê no cabeçalho, em `GET /v1/quem-sou` e no fim da resposta do MCP. Só aparece quando há o que dizer.
- **O curador** vê em **Hoje**, e em **Operação › Saúde** cada um como normal, lento ou travado, com o botão de voltar ao normal. A IA vê que há, sem saber de quem.
- Tudo na memória: reiniciar zera, como nas outras contas (D-246).

**D-301. De cada ficha se guarda o último dia em que alguém a abriu.**
Completa D-241. Sem isso não dá para saber o que está parado, e a base cresce com o que ninguém usa.

- Conta abrir a ficha, os andamentos, os arquivos ou o caso, pela API, pelo MCP e pelo painel. Aparecer em lista, em busca ou em exportação não conta.
- Só o dia, e não quem nem quantas vezes. Uma gravação por ficha e por dia, juntas, uma vez por minuto.
- Fica em tabela própria: na `entidades`, cada leitura regravaria a ficha inteira.
- Nada é apagado nem movido por causa disso. É a medida para a próxima decisão.

**D-302. O serviço mede a base todo dia e diz quando o disco enche.**
Completa D-223.

- Uma linha por dia: quanto está em uso, sem o espaço livre do arquivo, e quantos processos há. Com uma semana, **Saúde** mostra o ritmo por mês e a previsão.
- A conta usa os últimos 90 dias e inclui as cópias de segurança do mesmo disco, que crescem junto.
- Faltando 90 dias, vira aviso em **Hoje**; faltando 15, é grave.

**D-303. O processo parado vai inteiro para uma base auxiliar, e a principal guarda o que o encontra.**
Completa D-210 e D-301. Muitos processos e poucos em uso: o banco crescia com o que ninguém abre.

- **O que é:** um segundo arquivo SQLite, ao lado do primeiro (`datalake-auxiliar.db`), sem outro serviço para cuidar. Vão as capturas, as versões, os eventos, as lacunas e a
  ficha. Na principal ficam número, partes, tribunal, classe, etiquetas e datas, e listar, filtrar e achar por nome não mudam.
- **Quem vai:** 180 dias sem ninguém abrir nem nada chegar, sem acompanhamento, pedido aberto, pendência, referência nem trabalho (`DATALAKE_AUXILIAR_DIAS`; 0 desliga).
  Antes de 180 dias contando leituras, ninguém vai: não se sabe o que está parado.
- **Copia, confere e só então remove,** de 20 em 20, no fundo. Se cair no meio, sobra uma cópia repetida, nunca um buraco. Quem foi lido ou mudou no meio fica.
- **Uma rodada por vez, e cada leitura vê um retrato só do banco.** A manutenção do dia e a do painel juntas gravavam uma cópia vazia por cima da boa. A prova de queda
  pegou isso no CI, antes de publicar.
- **Procurar dentro dos textos** olha a principal e diz quando há processos de fora. `antigos=true` olha os dois.
- **Sem o arquivo, o resto funciona.** Só o processo que está lá responde 503, com o motivo, e **Hoje** avisa. O serviço repõe o arquivo pela cópia ao subir.
- **O índice que faltava:** apagar uma captura varria a tabela toda para conferir quem a citava. Com ele, guardar um processo foi de 18,7 para 5,1 ms.
- Medido com 10 mil processos e 95% parados: a base foi de 331 para 66 MB, e a auxiliar tem 57. Durante a leva, 95% das chamadas do vizinho esperaram menos de
  45 ms. O arquivo principal só diminui com `datalake compactar` ou na troca de versão.

**D-304. O processo volta sozinho para a principal quando alguém o usa.**
Completa D-303.

- Volta ao abrir a ficha, chegar captura, pedir uma peça, corrigir, responder pergunta ou acompanhar. A etiqueta acompanhada traz os dela na rotina do dia.
- Volta igual ao que foi, calculado com as regras de hoje, e sem virar novidade para o cliente. Medido: 13 ms.
- Preferi trazer a ler direto da auxiliar: cada rota teria dois caminhos, e quem abriu uma ficha costuma abrir de novo.
- **A captura que chega sem a base auxiliar** vira pendência, com o motivo, e entra ao reprocessar. Nunca toma o lugar do que está guardado.
- **Voltar à versão anterior** traz todos antes, e a conta do espaço em disco os inclui.

**D-305. Nada mais se apaga por idade, e cada base tem a sua cópia.**
Substitui em D-66 o prazo que apagava eventos, e em D-05 e D-68 o corpo apagado quando não havia pasta.

- O evento com mais de 2 anos vai para a auxiliar. `datalake auxiliar PROCESSO` mostra tudo o que há lá.
- O corpo antigo da captura vai para o arquivo frio, que agora existe sempre: sem configurar, em `/data/frio`.
- **A cópia da principal** continua diária, e fica pequena. **A da auxiliar** só se refaz quando ela muda, uma só, conferida. Fora do servidor, cifrada como a outra, segue só
  o que mudou desde o último envio, e `restaurar-remoto` junta tudo.
- Retirar um processo a pedido apaga também de lá (D-276).

**D-306. A publicação que o diário cancelou não vale, e a ficha diz isso.**
Completa D-123. O parser jogava fora a marca do DJEN, e uma sentença cancelada contava como sentença.

- Ela sai de tudo o que se conclui: indicadores, prazos, audiências, intimações e a capa que ela trazia. Fica à parte, com a data e o motivo.
- O cancelamento que chega depois vale para a que já estava na ficha. A mesma publicação vinda de outra fonte sem a marca não a traz de volta.
- Quem acompanha o processo recebe “publicação cancelada” no aviso e no que mudou.

**D-307. O ato de cada publicação tem o mesmo nome para todos os tribunais.**
Completa D-123.

- São dez: sentença, acórdão, decisão, despacho, ato ordinatório, certidão, edital, pauta de julgamento, distribuição e outro.
- Vale o que o tribunal disse. Se ele não disse (“Intimação”, “Outros”), vale o título do texto, e, sem título, o que o texto faz. `de` conta qual dos três, e o trecho vai junto.
- Na dúvida é `outro`. É calculado ao ler: melhorar a regra não exige refazer as fichas.

**D-308. O software de gestão tem uma rota para as publicações do dia.**
Completa D-232. Ele já recebeu a publicação, não quer que ela seja baixada de novo, e precisa saber o que ela é e como ficou o processo.

- `POST /v1/publicacoes`, até 100 por chamada: o item do DJEN como veio, a página inteira, ou só número, data e texto do banco dele. O código dele volta na resposta e não
  é guardado.
- Cada publicação volta com nova ou repetida, ato, prazo e para quem, audiência e resultado, com o trecho. Cada processo, com o que mudou e a ficha objetiva.
- **A página do DJEN com vários processos** é separada por processo, aqui e em `/v1/contribuicoes`. Antes, o que não era do número informado ficava de fora.
- Usa a mesma permissão, cota, etiqueta e desfazer da contribuição. `usuario` é opcional: a rotina do dia não é de ninguém, e conta só o limite do software.
- Medido: uma publicação, de 30 a 175 ms; cem, de cem processos, 3,5 segundos e 187 KB.

**D-309. A ficha objetiva cabe numa tela e não repete o texto.**
Completa D-137.

- Traz onde o processo está, o que vem a seguir (prazos e audiências), o histórico em até 12 linhas, resultados, partes, processos ligados, o que falta e se dá para confiar.
- Cerca de 2 KB; a maior das amostras, menos de 4. Sai também em `GET /v1/entidades/{numero}?formato=objetiva`.
- O prazo é o que está escrito, e só dos últimos 60 dias. O vencimento continua sendo conta de quem advoga (D-157).

**D-310. O software pode ensaiar, e pedir a captura na mesma chamada.**
Substitui em D-232 a recusa de analisar sem gravar: o dono pediu, para testar a integração.

- `ensaiar: true` responde igual e não grava. A cota conta. Processo fora da carteira vem só com o que foi mandado, e o aviso diz: o ensaio não serve para descobrir o que a base tem.
- `pedir_captura: true`, desligado por padrão, pede a capa e os andamentos do processo que só tem publicação. Segue a permissão e o limite do dia de quem pede (D-104), e não
  insiste no que já não deu.

**D-311. O software corrige a leitura de uma publicação, e o curador decide.**
Completa D-125 e D-169.

- `POST /v1/correcoes`: “isto não é sentença, é despacho”, ou “o texto não diz improcedente”. A ficha não muda na hora. A sugestão aparece em **Hoje**, com o texto ao lado.
- Aceita, vale só naquela publicação, no lugar da regra, e sobrevive à releitura. Tem volta. Recusada, sai da fila. O software vê as duas respostas.
- Só o que a regra lê e só valor que ela conhece. O trecho, se vier, precisa estar no texto. Prazo não se corrige por aqui.

**D-312. O serviço entrega exemplos para treinar, com quem deu cada resposta.**
Completa D-152: o treino e o modelo continuam fora.

- `GET /v1/treino?alvo=ato`: texto, resposta e quem respondeu (curador, tribunal, IA ou regra). Só para a equipe.
- **A regra fica de fora, se ninguém a pedir.** O modelo treinado com ela aprende a imitar a expressão regular, com os erros dela.
- “Tribunal” é o tipo que ele declarou e o resultado que lançou no andamento, quando há uma decisão só publicada até 20 dias depois.
- **Um processo em cada cinco é de teste,** sempre o mesmo, e texto repetido sai uma vez. Senão o modelo seria medido no que já viu.
- Segredo de justiça e processo na base auxiliar ficam de fora. Os textos têm nomes de pessoas: o arquivo não vai para lugar público.

## Quem atua no processo, e coletores que melhoram sozinhos (0.59.0)

**D-313. O DataJud fica abaixo de toda outra fonte, e o andamento dele diz o que aconteceu.**
Completa D-135.

- Uma fonte que ninguém pôs na ordem do pacote ainda vence o DataJud. Antes, a que não estava na lista ficava depois dele.
- O coletor dele é o último a ser escolhido: só atende o pedido se nenhum outro traz a peça.
- O nome do andamento vem do código da tabela do CNJ, e não do texto da API. A API chama de “Antecipação de tutela” a concessão e a recusa. Andamento sem nome sai pelo código,
  em vez de sumir.
- O `id` do andamento não mudou: reler não cria evento.
- A API do CNJ (`apicnj`) vale logo abaixo do Jus.br.

**D-314. A citação diz como se sabe dela.**
O valor `registrada` saiu: juntava a ordem de citar com a citação feita.

- `realizada`: um andamento diz. `deduzida`: houve contestação, revelia ou procedência, e isso não acontece sem citação; `deduzido_de` diz qual. `ordenada`: mandaram citar.
  `frustrada`: tentaram, e não deu.
- Nesta ordem de força: a tentativa que falhou não apaga a citação feita.
- O aviso de recebimento só conta quando o andamento anterior, do mesmo documento, era a carta de citação. No pacote, é o campo `apos` de uma regra.
- Prazo para contestar não é contestação.

**D-315. O CPF do advogado liga a OAB dele a outros processos, e não aparece.**
Completa D-57 e D-109. A API do CNJ traz o CPF do advogado, e o DJEN, a OAB.

- No mesmo processo, a OAB que falta vem da publicação com o mesmo nome. Se o nome tem duas OABs, ficam as duas.
- Entre processos, quem junta é o CPF. O nome igual com CPF diferente continua sendo outra pessoa.
- **O CPF não é guardado como chave.** No lugar entra um código (`adv:…`), que não se desfaz e só vale nesta base. O CPF não sai em ficha, busca, SQL, evento nem telemetria,
  para ninguém. A captura original continua como chegou.
- A ligação segue a carteira: quem não vê o processo que ligou as duas pontas não fica sabendo dela.
- `advogado_ativo` entra na tabela e na contagem, para achar quem propõe muitas ações.
- Medido nas amostras, em 18 processos: de 40 advogados, os que têm OAB foram de 6 para 28.

**D-316. A ficha conta os magistrados, e diz à parte quem sentenciou.**

- `magistrados` traz nome, grau, quantos atos e de que tipo, o último e as fontes. `magistrado` é o que mais aparece no grau atual; no empate, o mais recente.
  `magistrado_sentenca` é quem assinou a sentença, mesmo que outro apareça mais.
- Só ato conta: conclusão e publicação levam o nome do juiz e não são decisão dele. O mesmo ato em duas fontes conta uma vez.
- Da publicação, o nome só vem da assinatura, no fim, ou do cabeçalho do eproc. O de julgado citado, da lista de distribuição, de juiz leigo e de nome de fórum não conta.
- O nome só se junta dentro do processo. Entre processos não há chave que garanta que é a mesma pessoa.
- Medido nas amostras: de 18 processos, os que têm juiz foram de 1 para 5 (no TJRJ, de 1 para 4 em 13). O resto depende de a fonte dizer.

**D-317. A IA usa a versão que ela mesma melhorou, sem esperar.**
Completa D-121, que continua: para os outros, o rascunho espera o curador, porque roda ao lado de credenciais.

- `coletar apicnj@4` roda aquela versão, até um rascunho, na máquina de quem pediu. O robô continua sem ver rascunho.
- A captura diz a versão. O curador decide vendo quantas o serviço entendeu, e não só o código.
- Coletor é da equipe: sem token, ou com o de um cliente, não se vê nem que existe. Os de API privada ficam no banco, e não no repositório, que é público.

**D-318. Um job consulta as fontes escolhidas, um processo por vez, e entrega na hora.**
Completa D-134.

- `uv run https://…/captura.py consultar`. O programa vem por URL, e os coletores, com o token. Coletor aprovado hoje já vale na rodada seguinte.
- `DATALAKE_FONTES`, `DATALAKE_PROCESSOS` ou `DATALAKE_ETIQUETA`, e `DATALAKE_DIAS` dizem o que fazer. São da máquina de quem roda, e não do serviço.
- API privada sem credencial fica de fora com aviso. Fonte que falha três vezes seguidas descansa até a próxima rodada, e as outras seguem.
- O papel `robo` passou a ler que processos de uma etiqueta faltam consultar. Só os números: a ficha continua fechada para ele.

**Medido ao atualizar.** Esta versão muda regras, então refaz as fichas em segundo plano (D-298). Lado a lado, refazendo as mesmas 600, a 0.58.0 entrega umas 59 fichas por segundo a um leitor
e esta, umas 53; a etapa leva 12 segundos, e não 11. Terminada, a leitura é a de antes. A prova `velocidade` passou a medir as duas situações: antes comparava
uma versão refazendo com a outra parada.

## O que o número diz, filtros e job sem instalação (0.60.0)

**D-319. O número do processo diz tribunal, UF, ano e onde o processo nasceu, mesmo sem ficha.**
Completa D-70.

- Todo processo entra nos filtros e nas contagens, também o zerado. No tribunal, a capa vale mais, quando existe.
- “Nasceu em”: origem `0000`, ou começada por 9, é a 2ª instância; STF, CNJ, STJ, TST, TSE e STM, tribunal superior; o resto, a 1ª.
- “Nasceu em” e “tramita hoje” são coisas diferentes, e a ficha não troca uma pela outra. O número não muda quando o processo sobe.
- O que o número não diz fica vazio, ou é dito como dúvida: o TRT de dois estados sai “AM ou RR” e aparece no filtro dos dois.
- A conta é feita na leitura, e não gravada: nenhuma ficha precisou ser refeita. O SQL e o Python são conferidos um contra o outro num teste.
- `numero.py` é o mesmo no serviço e na máquina de quem trabalha: `datalake.py numeros lista.csv`, ou importado no Jupyter. Não consulta o servidor.

**D-320. `so_numero` acha o processo sem nada além do número, e o filtro serve para pedir a captura.**

- É menos que `minima`, que é o que só veio de uma busca e pode ter classe e partes.
- `POST /v1/pedidos:lote` aceita `filtro`. Vai sozinho, e filtro vazio é recusado: seria a base inteira. `simular` diz antes quantos são.
- Até 5 mil processos por chamada; `restam` diz se há mais. Quem já está na fila não entra de novo.
- Filtro com nome errado é recusado. Antes, no corpo de uma gravação, ele era ignorado, e a ação valia para mais processos do que a pessoa queria.
- Processo achado por lista continua não sendo enriquecido sozinho (D-114): alguém pede.
- **Medido com 100 mil processos (D-237).** Achar 9 zerados: de 431 ms para 1 ms. Achar 9 de uma UF rara: de 85 ms para 2 ms. Os dois índices somam 4,4 MB em 390, e gravar mil fichas
  leva de 10 a 15 ms a mais. As cinco contagens dos filtros levam de 0,4 a 1,5 segundo cada, e só rodam quando alguém abre **Mais filtros**.

**D-321. A fonte se filtra pelo nome inteiro ou pela família.**

- `pje` acha todos os PJe; `tjrn-1g-pje`, só aquele. Um pedaço de palavra não vale. `;` pede as duas no mesmo processo, e `!` pede que não tenha.

**D-322. O que nasceu no tribunal é procurado primeiro no 2º grau.**
Completa D-31 e D-274, que continua: havendo ficha, vale onde ele tramita hoje.

- Sem ficha, o de origem `0000` ia ao sistema da 1ª instância, onde não está. O outro sistema continua na fila.
- Na Justiça Federal, sistema de outro estado do mesmo tribunal vai para o fim.
- A ficha e o MCP mostram o endereço do sistema. O catálogo ganhou o eproc do 2º grau de Sergipe.

**D-323. O job roda num servidor que não tem o uv, e o MCP entrega o pedido pronto.**
Completa D-318. O caso é o [shutup-and-run](https://github.com/nailtongomes/shutup-and-run).

- Sem o uv, vale o Python que está rodando, se já tem as bibliotecas do coletor. Se falta alguma, o programa diz qual e para.
- Sem argumento, faz o que o ambiente diz: com `DATALAKE_FONTES`, `DATALAKE_PROCESSOS` ou `DATALAKE_ETIQUETA`, é `consultar`.
- `coletores(nome=…)` traz o corpo do pedido, com o lugar dos segredos em branco. A IA lê o coletor aqui e manda rodar lá.
- **O Datalake não chama o shutup-and-run nem guarda a chave dele.** Continua sem executar nada (D-121), e uma falha daqui não vira código rodando no servidor de outro serviço.

## O fiscal de qualidade e a esteira (0.61.0)

O dono quer testar se a base melhora sem ele. Das 12 últimas issues sobre dado errado ou faltando, 5 se resolviam só com parser ou regra. Quem achou todas foi ele, lendo ficha.

**D-324. Um assento de fiscal, que qualquer agente ocupa.**
Completa D-176 e D-178. A permissão é `fiscalizar`; o acesso é o mesmo dos outros agentes.

- `proxima_tarefa(tipo="fiscal")` traz um processo por vez: a ficha, o que cada parser leu e o texto do original. Revezam-se três critérios: **sorteado**, **com conflito** e **com dado faltando**
  numa captura que já veio.
- O sorteado é o que mostra defeito que ninguém procura. Só ele serve para estimar quanto da base está errado.
- São 10 por dia, ou o limite do acesso. Conferir é contado à parte e não gasta o que ele tem para propor. O processo conferido só volta em 90 dias.
- Uma amostra de 100 acha 9 em 10 vezes o defeito que está em 2% da base, e só 1 em 4 vezes o que está em 0,3%. Por isso ele desconfia por amostra e **mede na base inteira** antes de anotar.
- Processo em segredo entra, e o original vai sem máscara: comparar pede o dado. É acesso da equipe, dado pelo curador.
- O token da equipe só recebe essa tarefa se pedir. Sempre há o que conferir, e a fila nunca acabaria.
- Ficaram de fora: um segundo assento para vigiar o primeiro, conferência às cegas e conversa entre agentes. O serviço não chama o agente; quem o põe para rodar todo dia é o dono (D-152).

**D-325. O caderno é do assento, e não do agente.**

- Texto livre de até 4.000 caracteres: o que ele já olhou e descartou, e o que vai olhar. Vem com a tarefa e é reescrito inteiro no fim do dia.
- Fica ligado ao nome do acesso. Trocar de IA, ou criar outro acesso com o mesmo nome, continua do mesmo caderno.
- O curador lê, corrige e volta a uma das dez últimas versões. Não há busca, pastas nem memória por assunto.

**D-326. A correção do fiscal que só acrescenta entra sozinha em três dias.**
Muda D-182, que continua valendo para os outros agentes, e D-125 para as regras. Vale só para o que o fiscal propõe, e nasce **ligada**: sem fiscal, nada acontece.

- Parser: as mesmas exigências da D-182. Regra: o indicador já existe, a base **toda** foi medida, ninguém perde, ninguém muda e alguém ganha.
- Aparece em **Hoje** com a data em que entra. Aprovar ou recusar antes encerra a espera. No prazo, tudo é avaliado de novo com a base de agora: o que deixou de ser seguro vira item comum, com o motivo.
- A que muda um valor já lido, tira dado ou cria parser ou indicador espera o dono, sem prazo. Descartar captura, apagar e dar acesso continuam fora do alcance dele (D-215).
- O item novo no meio de uma lista também só acrescenta: cada um dos antigos continua, inteiro e na ordem. Antes contava como troca de valor, porque a comparação era pela posição. Vale também para a
  D-182.
- A resposta a quem propôs diz o dia e a hora em que entra, ou por que espera o dono. No ensaio, o agente leu "falta o curador decidir" e desistiu de acompanhar.
- Uma troca por vez, e a seguinte espera a observação da D-183. Se uma piorar, ela volta e **a esteira inteira para** até alguém religar.
- Um botão para tudo. Religar devolve o prazo inteiro a quem esperava.

**D-327. O fiscal é medido por processo corrigido sem o dono, ao lado do que ele errou.**
Completa D-216.

- O número: processos que já estavam na base e ganharam dado porque a correção entrou sozinha. À parte, os que tiveram o sim do dono. Troca desfeita sai da conta.
- Problema que não procede é fechado como **Não procede**, e não como resolvido. É o que mede se dá para confiar no que ele acha.
- O combinado do teste: duas semanas, um agente. Continua se ele achar três defeitos que o dono não conhecia e se mais da metade do que apontar proceder.

**D-328. Um valor exatamente 100 vezes o outro é dito como vírgula perdida, e não trocado.**
Completa D-20 e D-111.

- No ensaio do fiscal, dois processos tinham no tribunal o valor da petição sem a vírgula. Já era conflito, mas nada o separava da divergência comum, e a ficha mostrava o valor errado.
- Só a conta exata, no centavo, e só entre valores em dinheiro. Divergência de verdade não dá conta redonda.
- Aparece em "Posso confiar?", na sugestão do conflito, com o menor valor e certeza média, e no alto da tela de conflitos, à frente dos outros. Duas fontes que copiam o tribunal não vencem a petição por serem duas.
- O valor da ficha continua o do tribunal até o curador decidir: o maior também pode ser o certo, e valor que muda sozinho ninguém confere.

**D-329. `sem_atualizacao_dias` olha quando o tribunal foi visto, e não quando a ficha foi refeita.**
Muda a D-70 e completa D-279.

- Reler com um parser novo refaz a ficha, e ela passava por nova com captura de meses. Quem procurava o que recapturar não a achava.
- É a mesma conta do `velha` de `POST /v1/entidades:frescor`: as duas perguntas têm a mesma resposta. Sem captura nenhuma, só com a petição enviada, também é velha. A mínima não: tem o filtro dela.
- Medido em 100 mil processos: a página que acha fichas foi de 3 para 4 ms, e a que não acha nenhuma, de 94 para 294 ms.

## A ficha conta a história certa (0.62.0)

As regras saíram de 2.423 fichas reais, lidas em grupos antes de fechar cada uma. O que a ficha chamava de Recursal estava errado em 1 de cada 4 vezes, e “Arquivado” escondia em que ponto o processo tinha parado.

**D-330. Fase e situação são duas perguntas, e o caminho tem data.**
Substitui D-147. Muda em D-291 onde se lê “arquivado”: agora é a situação que diz.

- **Fase:** Conhecimento, Sentenciado, Recursal, Transitado, Cumprimento de Sentença ou Execução. **Situação:** Em andamento, Suspenso ou Arquivado. “Arquivado” e “Acordo” deixaram de ser fase: um é situação, o outro é
  resultado. Um processo pode estar Transitado e arquivado, ou Recursal e suspenso.
- O processo anda para a frente. Cada passo diz de que fase se sai e o que faz sair, em `pacote.json`; o motor não conhece direito. Volta quando um fato diz: sentença anulada volta para Conhecimento, e cobrança
  iniciada tira do arquivo.
- Acordo homologado depois do trânsito muda o resultado, e não a fase: a decisão continua transitada.
- Embargos de declaração não mudam a fase. Agravo antes da sentença também não: tem número próprio e corre à parte.
- O que acontece no tribunal com o processo que segue na origem é devolução, e não arquivamento.
- “Recebidos os autos” só é volta 30 dias depois da remessa. Antes disso, quem recebeu foi o tribunal.
- `caminho` traz cada mudança com a data e o trecho, reabertura incluída. O primeiro trecho é o andamento mais antigo que há.
- O filtro `fase=Arquivado` e `fase=Acordo` continua valendo: vira situação e resultado sozinho.
- Refazer a ficha com a lista nova não é notícia: só há evento de fase ou situação quando a ficha anterior já tinha as duas. Sem isso, a atualização avisaria todo cliente de todo processo.
- Continua: sem andamento nem publicação não há fase, e o que termina um estado tira o indicador (`encerra`).

**D-331. Cada julgamento uma vez, e o resultado de hoje com a origem.**
Completa D-27 e D-124. Um processo é julgado na ação, no recurso e de novo na cobrança, e a ficha só guardava um deles.

- `julgamentos` traz data, espécie, resultado, fase, instância e o trecho. Espécies: mérito, sem mérito, acordo, recurso, embargos de declaração, impugnação ao cumprimento, extinção da execução e outro.
- O mesmo julgamento no diário e no andamento conta uma vez, e vale o do andamento.
- O resultado é o da última sentença da ação. A cobrança que acaba não o troca; o acordo, sim. Processo extinto depois de o tribunal julgar o mérito também não apaga o mérito.
- O andamento diz que o recurso foi provido, e não quem ganhou. Por isso `sentenca_revista` é à parte, e o resultado manda ler: “Improcedente, sentença reformada em parte no recurso: leia o acórdão”. **Não se
  adivinha.**
- Houve sentença e o andamento não diz qual: a ficha diz isso, em vez de calar.

**D-332. A classe pela tabela do CNJ.**
Completa D-22. `classes.json` é a Tabela Processual Unificada, com o código e o grupo de cada classe.

- `classes.atual` e `classes.original`, cada uma com código, nome e grupo. A original que ninguém guardou fica de fora, porque a classe do recurso não é a da ação.
- Classe de ação num processo que já está em cobrança é dita como **desatualizada**. A classe do tribunal não é trocada.
- A classe não decide a fase sozinha: tribunal que esquece de trocá-la é comum. Decide o começo, e a mudança de classe conta como fato.
- Classe que a tabela não tem fica como veio, sem grupo.

**D-333. Tipo inferido tem lista fechada, e a lista cresce com definição.**
Completa D-125, D-152 e D-326.

- Desfecho, recurso, embargos, impugnação, liminar, gratuidade, citação, arquivamento, julgamento e sentença revista: cada valor está em `tipos`, com o que ele quer dizer, e em `GET /v1/analises/colunas`.
- A IA que classifica responde um deles ou `outro`. O `outro` não entra na ficha: fica como sugestão, e avisa que falta um tipo.
- Tipo novo entra por regra, com `definicao`. O curador aprova os dois juntos, e voltar ao pacote tira os dois. Na esteira do fiscal, regra com tipo novo sempre espera o dono.
- Regra de pacote com valor fora da lista não carrega.

## A ficha que o software do escritório recebe (0.63.0)

**D-334. A ficha diz quem ganhou, com o porquê e a certeza.**
Substitui, em D-331, a parte que não deixava dizer quem ganhou depois de uma reforma.

- Um dos seis: parte autora, parte ré, em parte, acordo, sem vencedor ou a conferir. A tabela está em `pacote.json`; o motor não conhece direito.
- Sentença sem recurso julgado: vale a sentença. Recurso negado: vale a sentença, e o motivo diz “mantida”.
- Sentença reformada: decide **quem recorreu**. O andamento que nomeia a parte, ou diz “do autor” ou “do réu”, resolve.
- Pedido negado e recurso provido sem dizer de quem: quem perdeu tudo foi o autor, e é dele o recurso. A ficha dá a vitória a ele e chama isso de **deduzido**.
- Pedido aceito, no todo ou em parte, e recurso provido sem dizer de quem: os dois podiam recorrer. É **a conferir**, e a ficha manda ler a decisão. Sentença anulada: ninguém ganhou ainda.
- Pedido negado e, depois, cobrança do autor: as duas coisas não combinam. É a conferir.
- `definitivo` só com o trânsito em julgado ou com a cobrança começada. Até lá a tela diz “ainda pode mudar”.
- O resultado em palavras só manda ler o acórdão quando quem ganhou está a conferir.
- Está em toda saída: ficha completa, resumida, simples, Markdown e síntese, lista, filtro `vencedor`, planilha, contagem, SQL e MCP.

**D-335. A ficha resumida não tem ruído.**
Completa D-309. `formato=resumida` é o nome; `objetiva` continua valendo e é a mesma.

- **Cada fato uma vez.** A decisão chega no andamento, no indicador e no diário: vira uma linha, com a data da decisão, a da publicação e o trecho em que o juiz decide.
- **Fica de fora:** expediente, petição solta, prazo decorrido, audiência remarcada, “Outras decisões” sem dizer quais e “Conclusos para sentença” depois de julgado. Cada passo de um agravo vira a última notícia dele.
- Até 12 linhas. `totais` diz quantos andamentos e publicações havia, e a completa tem todos.
- Prazo publicado há mais do dobro dos dias dele, e mais uma semana, sai de `a_seguir`. O vencimento continua sem ser calculado (D-157).
- Grupos: identificação, situação, quem ganhou, a seguir, histórico, caminho, valores, partes com advogados e se dá para confiar.

**D-336. A carteira em lote e, depois, só o que mudou.**
Completa D-28 e D-66. Quem usa: o software de controladoria jurídica do dono e, depois, os dos clientes.

- `GET /v1/fichas` sem `numeros` traz a carteira em páginas. O `proximo` volta em `depois_de`, e só vem o que mudou depois. Nenhuma rota nova.
- Processo antigo que entrou na carteira hoje também vem: conta a hora em que o cliente passou a enxergá-lo.
- O que saiu da carteira não vem. `na_carteira`, na última página, deixa o software perceber que tem a mais.
- `mudou_em` passa a ser a hora do relógio também para acervo antigo. Antes levava a data da captura de anos atrás, e quem seguia as mudanças pulava a ficha.
- Seguir a carteira não conta como abrir cada processo: senão nenhum iria para a base auxiliar.
- A trava de cópia em lote não conta a própria carteira (D-247). Com visão geral, ela conta: acima de 3 mil processos num dia, o curador marca **não travar** antes da primeira vez.
- Medido com 300 mil processos: 1,5 ms por página com visão geral e 33 ms com uma carteira de 20 mil.
- **Software jurídico** é mais um tipo pronto de acesso. É só da tela: as permissões são as de quem lê (D-235).

**D-337. A tela mostra o que o software recebe, e o cliente opina em cada grupo.**
Completa D-235 e D-245.

- Abrir um processo mostra a resumida: a capa com o caminho, quem ganhou, o que vem a seguir e o que aconteceu. Um botão troca para a completa, e a escolha fica guardada no navegador.
- A tela lê a mesma resposta da API, sem outra fonte. **Ver o JSON** mostra o nome de cada grupo ao lado do título.
- **Opinar**, em cada grupo: está errado, faltou algo ou não preciso disto. Entra na lista de problemas, com o processo e o grupo, pela rota que já existia.

**D-338. Quem é o cliente vem de fora, em cada consulta.**
Quem usa: o software do escritório e o dono, no relatório para quem o contratou.

- `em_nome_de` recebe CPF, CNPJ ou OAB, até 20, ou `parte autora` / `parte ré`. O serviço não guarda, não deduz e não junta pessoa pelo nome.
- 8 dígitos são o começo do CNPJ e trazem as filiais. Pela OAB, o lado é o da parte que o advogado defende.
- O lado sai das partes da ficha. Pessoa dos dois lados, ou capa que só tem o recurso (nela, “ativo” é quem recorreu): o lado não se sabe, e o resultado é a conferir.
- Vale na ficha resumida, no lote, na resposta das publicações e no relatório. Em outro formato é 422, para ninguém achar que valeu.
- Uma rota nova, `GET /v1/analises/carteira`, serve o painel, o MCP e o software com a mesma conta. No MCP não há ferramenta nova: `contar_processos` ganhou o argumento e entrou na lista curta do cliente.
- O processo em que a pessoa não aparece fica de fora, e `fora` diz quantos. O cliente só conta a própria carteira (D-53).
- Medido com 100 mil processos: 0,5 s para quem tem 6 mil, 1 s para um advogado com 20 mil e 6 s para a base inteira. Enquanto isso, abrir uma ficha passa de 7 para 12 ms.

**D-339. O relatório só diz o que a ficha sustenta.**

- Cada processo aparece uma vez em “o que pede atenção”, no motivo mais urgente, com a data e o porquê.
- **Percentual só com 20 casos decididos ou mais.** Com menos, dois processos mudam a conta. É o que já aconteceu na carteira, e não a chance do próximo.
- A conferir, acordo e sem vencedor ficam à parte e não entram no percentual.
- Silêncio só conta até a última consulta ao tribunal. Consulta velha: o processo vai para “atualize antes”, e não para “parado”.
- “Sem recurso à vista” e “a cobrança não começou” dizem o que a captura mostra. O vencimento do prazo não sai daqui (D-157).
- Notícia são 30 dias. Muito tempo são 180, e quem consulta muda em `dias`.
- Processo arquivado não entra em “prepare o pagamento”; em “cobrar”, entra com o aviso.

**D-340. O que esperar sai da base inteira, só como conta.**
Abre uma exceção em D-53 e D-197: o cliente continua sem saber de processo fora da carteira, mas lê contas feitas com todos.
Quem usa: o advogado na ficha resumida e no relatório, o software do escritório e a IA do cliente.

- A carteira de um cliente quase nunca tem 20 processos da mesma vara. Com a base inteira, a comparação existe; só com a dele, não existiria.
- O que sai é tempo, percentual e quantos casos entraram. Nunca o número, a parte ou de quem é o processo. **Menos de 20 casos: não sai nada.**
- Processo em segredo não entra na conta nem recebe comparação. Só com publicação, sem andamento, também não: falta saber o que passou em silêncio.
- A comparação começa na vara (o nome dela com a comarca que o número traz); com poucos casos ali, vai para a classe no tribunal e depois para o tribunal. A resposta diz qual foi.
- As contas ficam na memória e se refazem de hora em hora; na base grande, menos vezes, até uma por dia. O botão da manutenção as refaz na hora. Nenhuma tabela nem rota nova.
- Mudam todo dia e não são da ficha: não entram no ETag, e quem só pede o que mudou não recebe a ficha de novo por causa delas.
- Medido com 100 mil processos: a conta leva 2 s. O relatório da base inteira vai de 3,5 para 4,6 s, e o de uma carteira de 6 mil, menos de 0,1 s a mais.

**D-341. Conta também quem ainda espera, e não promete nada.**
Completa D-157 e D-339.

- Medir só os que já saíram da etapa daria tempo curto demais: os demorados ainda estão lá. Quem espera conta até a última consulta ao tribunal (Kaplan-Meier). Quando falta dado para dizer, o prazo vem nulo.
- **Metade** e **3 de cada 4**, e não a média: um processo de 15 anos puxa a média e não muda a metade.
- “Demora mais que o comum” é passar em mais de 30 dias do tempo em que 3 de cada 4 saem. Vale até a última consulta: ficha velha não prova demora.
- O que costuma vir depois são as saídas de quem já saiu da mesma etapa, até 3, sem as que somam menos de 5%.
- O recurso: em quantos, de cada 100 julgados, a sentença mudou. Não diz se vale a pena recorrer nem a chance de ganhar.
- A primeira etapa começa na distribuição, e não no andamento mais antigo que se tem. Etapa sem data não conta. Volta a uma etapa já vivida não conta de novo.
- Arquivado e suspenso não recebem comparação.

**D-342. Rota de leitura nova diz se é do cliente, e a conta espera as fichas.**
Completa D-338, D-340 e D-341, com o que apareceu ao conferir a 0.65.0 em produção com o acesso de um cliente.

- O relatório da carteira saiu fechado para o acesso criado por **Compartilhar**: a lista do que ele pode ler é escrita à mão, e os testes usavam outro tipo de acesso. Um teste agora recusa rota de leitor que não esteja nessa lista nem na das que o cliente não lê.
- Depois de atualizar, as fichas se refazem em segundo plano. A conta de “o que esperar” rodava antes e só voltava uma hora depois. Agora roda de novo assim que elas acabam.
- Com menos de 5 processos ainda na etapa, um só que sai decidia o prazo. Dali em diante o prazo vem nulo.

**D-343. Autor e réu são os do 1º grau, e “INCONSISTENTE” não é nome de vara.**
Completa D-154 e D-334. A API do CNJ devolve o mesmo processo no 1º e no 2º grau. A ficha lia as partes da primeira tramitação da resposta: quando era a do
recurso, o réu que apelou virava autor, ou todos ficavam no polo ativo. O “quem ganhou” sai daí.

- Vale o polo do 1º grau. Do recurso só entra quem não estava, do lado de quem o acompanha. Lado que não dá para saber fica em `outros`.
- A mesma pessoa nas duas é a do mesmo CPF ou CNPJ, ou do mesmo nome só com letras. Isso vale dentro de uma resposta; entre processos, nome continua não juntando ninguém (D-57).
- Se o 1º grau pôs todos de um lado só e o recurso separa, vale a separação.
- O item da consulta por CPF, CNPJ, nome ou OAB traz o órgão em `tramitacoes[].orgaoJulgador`; a resposta por número, em `distribuicoes[]`. Os dois são lidos.
- “INCONSISTENTE” no órgão ou na comarca é falta de informação: não entra, e o nome certo que já estava na ficha fica. No tipo do andamento ele continua como veio: tirá-lo
  pararia a atualização de muitas fichas à espera do curador, sem ganho.
- Na produção, em 1.850 processos comuns com os dois polos, nenhum tinha sinal de lado trocado. O defeito cresceria com o volume dessa fonte.
- **Rever quando:** uma fonte disser quem é o recorrente. Aí o recurso pode ter o polo dele, à parte.

**D-344. A ficha diz qual documento foi lido como petição inicial, e no Juizado a gratuidade é esperada.**
Completa D-151, D-153 e D-285. O tribunal erra o tipo: chama de “Petição Inicial” outra peça, e a verdadeira entra como anexo.

- `inicial.escolhido` traz o documento e quem disse: **quem entregou a peça** (o campo `documento` ao anexar) ou o tribunal, se só um tem o tipo. Com dois ou mais e ninguém
  dizendo, fica vazio e a ficha manda conferir.
- `inicial.proximos` traz até 6 outros documentos do primeiro dia do processo. Só na ficha de um processo: nas listas pesaria à toa.
- O serviço não escolhe pelo texto. Trocar a peça é anexar a certa com o `documento` dela.
- No 1º grau do Juizado Especial não há custas (Lei 9.099/1995, art. 54). A gratuidade marcada na capa sem pedido na inicial é o comum, e a ficha diz isso. Não é conflito. Na turma
  recursal, a regra não vale.
- **Rever quando:** houver casos suficientes de inicial errada para uma regra que acerte sozinha.

**D-345. A busca diz se o CPF ou o nome é da parte ou do representante.**
Completa D-136. A API de Processos do CNJ separa os dois, e o coletor só podia declarar um comando para `cpf` e um para `nome`.

- Dois tipos novos: `cpf_representante` e `nome_representante`. `cpf`, `cnpj` e `nome` são da parte, e `oab` é sempre do advogado. Coletor e vigia que já existem não mudam.
- Quem vigia escreve `representante:` antes do CPF ou do nome. Um prefixo, e não mais um campo em cada tela e ferramenta.
- Quem pede o representante não recebe a busca pela parte por engano: sem coletor que saiba, a vigia diz isso.
- Na ficha, a origem continua `cpf` ou `nome`. O que a pessoa é no processo está nas partes, e não na busca.
- CNPJ de representante não existe: escritório se acha pela OAB dos advogados.
- **Rever quando:** uma fonte separar outro papel, como perito ou administrador judicial.

**D-346. Peça se pede junto da coleta, e chega em PDF, HTML ou só o texto.**
Completa D-131, D-159 e D-266.

- `{pecas}` no comando recebe as peças pedidas. É o mesmo campo que já ligava o coletor aos pedidos: nada novo para cadastrar. As peças de um processo vão numa consulta só, e isso
  poupa a cota de uma API privada.
- Só se pede o que o coletor diz trazer. A forma (`peticao_inicial:pdf`) é assunto do script e passa sem ser interpretada.
- HTML é reconhecido pelo que está dentro do arquivo, porque há fonte que troca um pelo outro. O texto sai na máquina de quem captura, com a biblioteca do próprio Python.
- O serviço guarda o texto e o link, nunca o arquivo, mesmo em HTML (D-266). A issue pedia para guardar o arquivo: ele fica onde o script o salvou.
- **Rever quando:** uma fonte entregar peça em outro formato, como DOCX ou RTF.

**D-347. O pedido de vigilância diz o que entregar e onde pesquisar.**
Completa D-136, D-144 e D-345, e muda D-114: a vigia pode pedir a captura do que chega. Cada cliente contrata uma coisa: um só quer saber o que chegou, outro quer os andamentos, outro também a petição inicial.

- `entrega`: `chegada` (o padrão, e o que as vigias de hoje fazem), `andamentos` ou `inicial`. Ao chegar um processo novo na etiqueta, o serviço pede só as peças prometidas.
- Não há encadeamento geral. Planilha, descoberta avulsa e contribuição continuam sem pedir nada: uma lista de 5 mil linhas não ocupa os robôs por descuido.
- O que a base já tem não é pedido: capa e andamentos do último mês, e a inicial de qualquer data. A captura mínima da busca não apaga o que a ficha já sabe.
- `fontes`: coletores ou lugares que se consultam à mão, como o site de certidões de um tribunal. O lugar que nenhum coletor atende vira uma busca à mão na lista do dia. O serviço continua sem buscar nada.
- O cadastro do achado é o número, a chave pesquisada e onde. Nada mais é obrigatório.
- A equipe pausa e retoma sem perder as buscas feitas. A que falhou continua por fazer e aparece em **Hoje**; ficam guardadas as 10 últimas de cada lugar.
- O cliente escolhe o que recebe, na carteira dele. Onde pesquisar é assunto da equipe, e o que gasta captura além do limite espera o curador.
- `{documento}` no comando leva o id da petição inicial quando a ficha já sabe qual é: a peça vem sem outra consulta ao processo.
- **Rever quando:** um cliente contratar um conjunto de peças que não seja um destes três.

**D-348. Token vencido para o coletor, e o teto do dia vale para todas as máquinas.**
Completa D-131 e D-177, e atende o que se recusou na 0.51.0 (limite de capturas por dia), agora por fonte e a pedido do dono. A API privada tem token de minutos e cobra por consulta.

- Um 401 para a fonte na hora. O 403 e a queda só na terceira vez seguida: um processo proibido ou uma página fora do ar não é a fonte inteira.
- Parada por token não volta sozinha. Depois de renovar a credencial, o primeiro comando serve de teste: deu certo, a fonte volta. Nenhum pedido se perde nem conta tentativa.
- O ritmo por minuto e o teto por dia são do coletor, e a conta fica no servidor. A máquina reserva antes de consultar; se não cabe, não consulta. Sem limite dito, nada muda.
- A resposta para a IA começa com “NÃO INSISTA” e o motivo. Repetir a chamada não ajuda, e isso é dito.
- O dia da conta é o de Brasília.
- **Rever quando:** uma fonte tiver mais de uma credencial, cada uma com a cota dela.

**D-349. “O que chegou” é uma consulta, e a etapa não é guardada.**
Completa D-156 e D-347.

- `GET /v1/chegadas` traz um processo por linha: por quem se procurava, onde se achou, em que etapa estão os dados, a petição inicial e o que conferir.
- As etapas: só o número, captura pedida, a captura não deu certo, chegou parte, completa, ou segredo de justiça. Saem da ficha e dos pedidos na hora da leitura, e por isso não ficam erradas.
- Sem dizer a etiqueta, vêm as das vigias. Carga de planilha noutra etiqueta não é o que se pergunta.
- O cliente vê só a carteira dele. A ficha é uma só, e por quem outro cliente procurava não aparece.
- **Rever quando:** a leitura de um dia com milhares de chegadas passar de um segundo.

**D-350. O que é melhor na tela sai do MCP.**
Completa D-219, e muda D-149 e D-205 no que toca ao MCP. O dono não precisa de tudo por conversa.

- Saem `compartilhar`, `listar_compartilhamentos` e `fichas_em_espera`. Credencial não deve passar por uma conversa com IA, e quem aceita perder dado de uma ficha precisa ver antes o que sai. As rotas da API e as telas continuam.
- Entra `registrar_busca`, e `vigiar` passa a mudar, pausar e retomar: é o que se delega a uma rotina.
- Quem chamar o nome antigo recebe onde fazer no painel, e não “ferramenta desconhecida”.
- **Rever quando:** uma rotina de IA precisar de uma delas sem ninguém na tela.

**D-351. O uso medido diz o que sobra no MCP, e o dono tira com um clique.**
Completa D-241 e D-350. Toda ferramenta ocupa a conversa de todo agente, use ou não: a lista da equipe pesa perto de 9 mil tokens. Quem escreve o código não vê o uso de cada instalação; o dono vê.

- **Operação › Saúde › Ferramentas do MCP** mostra, da menos usada à mais usada, o peso, as chamadas em 90 dias, a última e onde a pessoa faz o mesmo na tela.
- O curador tira uma, ou todas as que ninguém chamou, e devolve quando quiser. Vale na hora, sem versão nova, e fica na auditoria. O botão de todas só aparece com 30 dias contados.
- Tirada, ela some da lista e do guia, e a chamada é recusada com o endereço na tela. Esconder só não bastava: o agente que decorou o nome continuaria chamando. A rota da API continua.
- **O que não sai:** o que o cliente usa e a rotina de quem trabalha pelo MCP (a fila do dia, a próxima tarefa, os pedidos de vigilância, anotar problema). Sem uma delas, as outras perdem o começo ou o fim.
- O serviço não tira nada sozinho: ferramenta rara, como a de consertar parser, pode ser a que faz falta no dia ruim.
- **Rever quando:** a mesma ferramenta ficar fora por 90 dias sem ninguém pedir de volta. Aí ela sai do código.

**D-352. Quem não sabe o nome da receita escreve o que quer fazer.**
Completa D-62, D-97 e D-142. Pedir `receitas` com “webhook” ou “backup” devolvia “não encontrado” e mandava o agente a uma rota.

- A busca é por palavras, nas receitas e nos guias do cliente, de dúvidas e do curador, sem serviço de fora nem índice no banco. O trecho mais perto vem inteiro, e os outros quatro pelo nome.
- Cada um acha só o que é dele: o cliente, as receitas e o guia do cliente; a equipe, tudo. O guia do curador não aparece para cliente nem para robô.
- `receitas` entra no perfil essencial, sem subir o teto do teste: é por ela que o cliente descobre como integrar.
- Os guias vão na imagem por cópia no Dockerfile. Continuam escritos num lugar só, em `docs/`.
- **Rever quando:** as perguntas dos agentes não acharem o trecho certo entre os cinco primeiros.

**D-353. O agente que opera começa pelo dia a dia.**
Completa D-167 e muda D-215, que mostrava ao agente tudo o que ele pode. Com várias permissões eram 43 ferramentas, perto de 10 mil tokens por conversa.

- Sem dizer o perfil, quem tem a permissão de operar recebe a curadoria, como a IA da equipe, e mais o que o guia dele manda usar. O resto responde pelo nome e aparece em `/mcp?perfil=completo`, e o guia diz isso.
- Quem só captura, lê, envia ou propõe continua vendo tudo o que pode: já é pouco. O fiscal também, porque a tarefa dele usa todas.
- **Rever quando:** um agente que opera deixar de fazer uma tarefa por não ver a ferramenta.

**D-354. Só se cobra frescor do que se acompanha.**
Completa D-117 e muda D-113, D-291 e D-292 no que toca a **Hoje**. A base guarda serviço já entregue, e ele só é atualizado quando o cliente pede de novo.

- O sinal “em dia” conta os processos com regra em **Manter atualizado**, por número ou etiqueta, cada um no prazo da regra dele. Com duas, vale o menor. Arquivado em etiqueta espera 180 dias.
- Há dois dias de folga: o pedido nasce quando o prazo vence, e o robô ainda precisa passar. Segredo de justiça não conta.
- Sem regra nenhuma, o sinal não opina. Não há etiqueta especial: qualquer uma serve, e a frequência fica na regra, para mudar num lugar só.
- Sai de **Hoje** o botão que pedia as 500 fichas mais importantes da base inteira. `velhas=N` continua na API e no MCP, para quem quiser.
- A ficha continua dizendo a idade dela (`em_dia`, `conferir`, `recapturar`): quem lê precisa saber.
- **Rever quando:** alguém precisar de um prazo diferente para cada processo da mesma etiqueta.

**D-355. Robô parado só é urgente quando há pedido esperando.**
Muda o limite do alerta de robô parado. Num serviço por encomenda, robô sem pedido fica parado, e isso é normal.

- Com pedido em aberto, continua grave: sai em **Hoje** e o monitor recebe 503. Sem nenhum, vira nota baixa em **Saúde**. O mesmo vale para a queda de volume.
- A fila sem robô, o login vencido e a fonte fora do ar avisam como antes.
- **Rever quando:** um robô que manda sem pedido, por agenda própria, parar e ninguém notar.

**D-356. O curador diz com o que convive, na tela.**
Completa D-111 e D-204. O aviso que se repete todo dia, e que o dono já decidiu não tratar, esconde o que importa.

- **Convivo com isso** tira o item de **Hoje** e do pedido para a IA. Ele fica numa lista ali mesmo, com quantos há agora, e volta com um clique. Fica na auditoria.
- Volta sozinho quando cresce metade a mais, e pelo menos cinco: aceitar 7 conflitos não é aceitar 70.
- Só se aceita o que não atrasa ninguém nem perde dado. Cliente esperando, erro, servidor em risco, login vencido e ficha que perderia dados não têm o botão.
- O alerta de configuração se aceita um a um. `DATALAKE_AVISOS_ACEITOS` continua valendo, e tira também do log.
- **Rever quando:** um aviso aceito esconder um problema real.

## Vigia com fim, trabalho só com publicações e formato padrão (0.71.0)

**D-357. A vigia do cliente termina com o acesso dele, ou no dia combinado.**
Completa D-144 e D-347. O cliente revogado continuava na lista do dia, e a busca gastava a cota da equipe.

- A vigia busca enquanto o cliente tem algum acesso valendo. Revogado ou vencido o último, ela para; com um acesso novo, volta de onde parou, recuperando os dias.
- Isso é calculado na hora, e não gravado: não há rotina que pare vigias, nem estado para ficar errado. Cliente com código no `DATALAKE_TOKENS` tem acesso.
- `ate` é o último dia de busca. **Hoje** avisa uma semana antes. Pedir de novo a mesma vigia, sem data, a traz de volta.
- A que parou por falta de acesso aparece em **Hoje**, e dá para conviver com ela. **Retomar** a mantém mesmo sem acesso, por decisão da equipe.
- A vigia da equipe não depende de acesso. Processo já achado fica na base.
- **Rever quando:** o monitoramento for vendido em plano, com renovação própria.

**D-358. Uma busca por alvo, qualquer que seja o número de clientes.**
Completa D-136 e D-144. Cada cliente continua com a vigia dele: etiqueta, prazo, entrega e limite são dele. O que se junta é a busca.

- A lista do dia traz uma linha por alvo e lugar, na vigia que precisa de mais dias; `tambem` diz as outras. O resultado, contado uma vez, chega a cada uma na sua etiqueta.
- Vale a frequência mais curta. Sai um cliente, e a busca continua para os outros; sai o último, e ela para.
- Quem nunca buscou ali só se junta a quem começa no mesmo dia. Senão, um receberia o passado que o outro pediu. Depois da primeira, são uma só.
- A contagem feita numa vigia que cobriu menos dias não fecha a que precisava de mais.
- O limite é de cada um: o que passa do teto de um espera o curador, e os outros recebem.
- O cliente nunca sabe que outro vigia o mesmo alvo. Só a equipe vê `tambem`.
- O coletor cujo comando marca `{etiqueta}` por conta própria atende uma por vez.
- **Rever quando:** um coletor passar a cobrar por alvo, e não por consulta.

**D-359. O CNPJ é procurado também pela razão social.**
Completa D-136 e D-347. O diário só se pesquisa por nome e OAB, e a vigia de CNPJ ficava sem busca automática.

- `empresa` guarda a razão social junto do CNPJ. O coletor que sabe buscar CNPJ usa o CNPJ; o que só sabe nome usa a razão social.
- Para a equipe, o serviço sugere a que mais aparece nas fichas com aquele CNPJ. Para o cliente, não: seria contar o que a base tem.
- O achado pelo nome cujo processo não traz o CNPJ, nem outro da mesma raiz, sai com **conferir**: pode ser homônimo. Nada é descartado.
- Só CNPJ. Nome de pessoa tem homônimo demais, e quem quiser vigia o nome sabendo disso.
- **Rever quando:** uma fonte pública passar a buscar por CNPJ.

**D-360. Trabalho que só lê publicações pede só publicações.**
Completa D-264. O serviço contratado às vezes é só o diário, e o trabalho pedia capa e andamentos de todos.

- `publicacoes` entra em `le`. Se todas as perguntas leem só isso, a captura pedida é só a do diário, e a situação do trabalho é a da busca no diário. Com outras perguntas, as duas.
- O diário que respondeu “nada publicado” atende o pedido e conta como procurado: “não houve” também é resposta. O coletor `djen` passa a mandar essa captura vazia.
- Andamento novo não pede revisão dessa resposta; publicação nova, sim.
- Processo que só tem o número, vindo de planilha, é “nunca capturado”, e não “velho”: a IA não recebe pergunta sem ter o que ler.
- **Rever quando:** houver pergunta sobre outro diário que não o DJEN.

**D-361. Um formato padrão para quem já tem o dado estruturado.**
Completa D-232. Cada software mandava o JSON dele, e a ficha esperava um parser.

- `"formato": "padrao/1"`, com capa, partes, andamentos, publicações e documentos. Só o número é obrigatório; da capa, pelo menos a classe, ou o órgão com as partes.
- Serve em `/v1/contribuicoes` e `/v1/brutos`: é uma captura como as outras, lida pelo parser `padrao_json`. Não há rota nova.
- Na contribuição, o campo errado volta com o nome e o motivo, e o item não é gravado. Os outros itens entram.
- A fonte é a de quem mandou. O tribunal vale mais, e a divergência aparece na ficha.
- O marcador é obrigatório: adivinhar que um JSON parecido é deste formato esconderia campo trocado.
- **Rever quando:** um parceiro precisar de um campo que a ficha tem e o formato não.

## Acervo ativo (0.72.0)

**D-362. O acervo é uma entrega da vigia: a lista inteira, sem captura.**
Completa D-136 e D-347. Dizer quais processos alguém tem é um serviço à parte, e a vigia comum perde os antigos: depois da primeira busca, ela só olha os últimos dias.

- `entrega: acervo` busca tudo toda vez, sem data de começo, e não pede capa nem documento. Vale para a equipe e para o cliente, com os limites de sempre.
- Convive com a vigia de processo novo do mesmo alvo: são dois pedidos. Um não vira o outro.
- Cada busca é comparada com a anterior: entrou, encerrou, reabriu, sumiu. A primeira é o ponto de partida. Falha, busca interrompida e lista no tamanho máximo não fazem ninguém sumir.
- Com mais de um lugar, só sumiu quem sumiu de todos.
- O diário fica de fora, a não ser que se peça: ele diz o que foi publicado, e não o que a pessoa tem.
- Dois clientes no mesmo alvo dividem a consulta quando ela vence para os dois. Fora disso, cada um recebe na frequência que contratou, ao contrário da vigia comum (D-358).
- **Rever quando:** um acervo passar de 5 mil processos, que é o que cabe numa entrega.

**D-363. Ativo ou encerrado é o que a fonte disse; o resto é “não informado”.**
Adivinhar pela data do último movimento chamaria de encerrado o processo parado, que é o que mais interessa.

- Vale, nesta ordem: a situação que o script pôs na linha, a que a resposta traz, a baixa no último movimento e a marca da tramitação.
- Suspenso, sobrestado e arquivado provisoriamente são acervo ativo. Com várias tramitações, basta uma tramitando.
- `base` guarda o que a fonte escreveu, e vai na planilha: dá para conferir.
- Quem lê é o programa que captura, e não o serviço, que não roda código de script (D-08).
- **Rever quando:** mais de 10% de um acervo sair como não informado.

**D-364. A vigia pode rodar uma vez só, e a frequência vai até 365 dias.**
Migrar uma carteira ou entregar um acervo avulso dependia de alguém lembrar de desligar.

- `uma_vez` termina quando a busca dá certo em cada lugar; a que falhou continua por fazer. Vale para qualquer entrega. Acervo sem `dias` já é assim.
- Pedir de novo repete e compara com a anterior. Dizer os dias a torna recorrente.
- No limite do cliente, a que já rodou só abre vaga no dia seguinte.
- **Rever quando:** o contrato virar plano, com renovação própria.

**D-365. Um comando só para as buscas.**
Completa D-131. O dono roda as buscas logo depois de renovar o token, e não quer a fila de capturas junto.

- `datalake.py capturar --buscas` roda as que venceram, de acervo e de processo novo, e entrega. Serve à pessoa, à IA e ao cron. `capturas_pendentes(buscas=true)` mostra a mesma fila.
- O serviço continua sem agendador: o cron é de quem roda, porque a credencial está lá (D-131).
- **Rever quando:** uma fonte aceitar credencial que não vence.

## Ensaio, saúde e menos alarme falso (0.73.0)

**D-366. Quem já esperava o curador não entra na amostra da versão seguinte.**
Corrige D-149 e D-298. Em produção, 139 de cerca de 5 mil fichas esperavam decisão. A versão seguinte tirou a amostra só delas, porque as outras já estavam em dia, e avisou que todas piorariam. Não dizia nada da versão nova.

- A amostra sai das fichas que a versão anterior leu sem perda. Sem nenhuma, a releitura segue: ela nunca tira dado sozinha (D-149).
- A que esperava é relida com os parsers de agora e volta a esperar, se ainda perder.
- Se a versão para, as que esperavam saem da fila: a decisão é uma só, a da versão. O serviço lembra delas para a próxima.
- O teste faz duas atualizações seguidas numa base com fichas esperando.
- **Rever quando:** uma versão ruim passar sem parar.

**D-367. A IA que cuida do serviço tem acesso próprio, vê a saúde e não vê processo.**
Completa D-176 e D-215. Não é o assento que vigiaria o fiscal (D-324, D-327): este cuida da máquina, e não dos dados.

- A permissão `saude` abre duas rotas: a leitura da saúde e o pedido de cópia. Fora isso, só o que todo agente tem, como anotar um problema.
- A leitura é por lista do que entra. Não há processo, pessoa, cliente nem texto escrito por terceiros: uma frase plantada numa página não pode virar conselho de comando para o servidor. Aviso novo em Hoje só vira contagem até alguém o escolher.
- O comando vem pronto do serviço, e quem roda é o dono. Atualizar, voltar versão, restaurar, apagar e dar acesso não têm rota para ela. Ela não tem SSH.
- A cópia pedida é uma só, uma por vez, com uma hora entre elas e seis entre testes da cópia de fora. Não tira as diárias nem adia a do dia, e não roda sem folga de disco.
- **Rever quando:** o mesmo comando for sugerido e aceito todo mês, sem mudança.

**D-368. O `atualizar.sh --ensaiar` testa a versão nova numa cópia da base antes de trocar.**
Completa D-202 e D-294. O ensaio existia, em três comandos à parte, e ninguém o rodava.

- Roda depois do backup, com a produção no ar. Ficha que perde dado, erro, releitura que parou ou falta de espaço: nada é trocado.
- É opcional. Medido numa máquina de 4 processadores: 11 mil fichas e banco de 432 MB, sem nada a reler, em 13 s e 775 MB de disco. Reler 2 mil fichas levou 27 s ao todo, perto de 10 ms por ficha.
- A imagem recusada no ensaio não é marcada: dá para tentar de novo.
- **Rever quando:** o ensaio pegar dois problemas que a troca comum deixaria passar. Aí vale ser o padrão.

## Achar a resposta (0.74.0)

**D-369. Quem pergunta usa a palavra dele, e um teste cobra a resposta.**
Completa D-352. De 42 perguntas de gente, 29 tinham a resposta entre as três primeiras. “Servidor caiu”, “trocar código vazado” e “remover cliente” não achavam nada útil.

- A busca olha também o manual do sucessor, as etiquetas, a emergência e o preço, só para a equipe.
- Uma lista curta de sinônimos, um sentido por linha. Entra a palavra que uma pergunta real não achou, e vale menos que a palavra escrita.
- O teste guarda as 42 perguntas e aceita no máximo 3 sem resposta entre as três primeiras. Caiu? Conserta-se o texto, e não a lista.
- As receitas saem agrupadas por assunto, e a nova precisa entrar num deles.
- **Rever quando:** a lista de sinônimos passar de 40 linhas. Aí vale medir uma busca por significado, feita fora do serviço.

**D-370. Emergência e preço têm página própria, e o README tem índice por tarefa.**
Completa D-174 e D-256. Com o serviço fora do ar, ninguém lê um manual de 200 linhas.

- [Emergência](emergencia.md) está em ordem de fazer, com o comando. O painel pode não abrir nessa hora, então ela fica também no GitHub e no site.
- [Preço](preco.md) diz o que cobrar e onde está o número. Não traz valores: o repositório é público. O serviço continua sem medir cobrança (D-236).
- Link para uma seção que não existe quebra o teste, e o site passou a abrir na seção.
- **Rever quando:** a forma de cobrar estiver decidida.
