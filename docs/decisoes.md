# Decisões

Registro curto do que já foi decidido e por quê. Antes de mudar um comportamento listado
aqui, leia o item: se a mudança contraria uma decisão, ela precisa de um item novo que a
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
duas vezes. Depois de `RETENCAO_BRUTO_SECONDS` (30 dias) de incorporado, o corpo é apagado e
ficam o hash (que continua detectando reenvio) e um trecho legível. Pendentes nunca perdem o
corpo: são a matéria-prima dos scripts novos.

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

**D-15. Isolamento forte para código gerado por IA (PR2).**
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
intervenção na métrica (D-13). Propor um **script** (e não só o dado) é o PR2.
