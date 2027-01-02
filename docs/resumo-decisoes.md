# O que vale hoje

As decisões do projeto por assunto, só com a regra atual. O motivo e a história de cada uma estão em [decisoes.md](decisoes.md):
procure pelo número. **Vai mudar um comportamento? Leia aqui primeiro, depois a decisão citada.** Se a mudança a contraria, escreva um
item novo lá, e troque a linha daqui no mesmo PR. Um teste confere que toda decisão aparece nesta página.

## Princípios

- O serviço entrega ficha consolidada e confiável de processos. Quem captura, lê PDF ou usa IA fica do lado de fora (D-12, D-121, D-152, D-160).
- Ambiguidade é falha, e o que não se sabe é dito. Nada é escolhido ou inventado em silêncio (D-17, D-137).
- A ficha é uma só para todos os clientes. A etiqueta diz quem vê o processo, e não que parte dele (D-64, D-71, D-234).
- A IA propõe e organiza; quem decide é o curador, salvo a correção que só acrescenta: a de parser, onde ele ligar, e a do fiscal, em três dias sem recusa (D-74, D-88, D-182, D-215, D-326).
- Sugestão recusada fica em [recusadas.md](recusadas.md), com quando rever (D-224).

## Entrada

- A chave é `fonte:entidade:tipo`. O robô faz um POST e esquece; a resposta 202 vem depois de gravar, sem broker (D-01, D-16, D-40).
- Conteúdo igual vira `repetido`. Só se guarda versão nova quando o dado limpo muda (D-04, D-05).
- Entrada imperfeita é aceita: corpo cru, charset errado, texto comprido. Etiqueta pode vir como texto (D-45, D-46).
- CNJ com dígito errado, data mais de dez minutos no futuro e valor implausível não entram na ficha (D-38, D-52, D-193).
- HTML, caractere invisível e texto plantado são limpos antes da validação; o recado claro a uma IA é marcado, sem barrar (D-37, D-54, D-278).
- JSON muito fundo ou grande demais é recusado antes de custar memória (D-101).
- Página de lixo (login, captcha, erro, vazia) é aceita e depois descartada por um parser próprio, com o motivo. Na dúvida, fica como pendência. Do que só tem erro, o programa lista o que recapturar (D-249, D-283).
- Uma captura pode trazer vários fragmentos, e a fonte de cada um é quem trouxe o dado (D-18, D-50).
- A idade da ficha é a data em que o tribunal foi visto, e não a do envio; importar acervo não gera novidade. O filtro de ficha velha usa a mesma data (D-92, D-279, D-329).
- Planilha ou lista entra como vier, e as descobertas se somam. Número achado vira ficha mínima, sem enriquecer sozinho (D-29, D-56, D-114).
- Uma remessa tem código e sai inteira se preciso; um arquivo sai sozinho da ficha, com prévia (D-187, D-276). Dado que não passou por parser leva o nome de quem mandou (D-188).
- Há prévia de tudo antes de gravar: do que o parser tira e de como ficaria a ficha (D-132, D-185).

## Ficha

- A ficha diz em que sistema e instância o processo tramita hoje, com a certeza e o motivo; a vara e a fila seguem isso. O número diz tribunal, UF, ano e onde ele nasceu, que é outra coisa (D-274, D-319).
- Valor vem da fonte de maior prioridade ou do fato mais recente, conforme o campo; conflito aparece (D-20, D-22). Valor exatamente 100 vezes o outro é dito como vírgula perdida, e quem troca é o curador (D-328).
- Listas acumulam por identidade do item. Andamento repetido entre fontes conta uma vez, e tirar repetição não é perda (D-19, D-51, D-102, D-145, D-166).
- Captura parcial não apaga o que já se sabia, e pessoa que não veio nela não saiu do processo (D-90).
- Publicação é reconhecida por data e texto, e o ato tem um nome só para todos os tribunais. A cancelada não vale e fica à parte (D-123, D-306, D-307).
- Comarca e vara escritas de outro jeito são a mesma quando o nome bate inteiro. Os magistrados vêm contados por grau, e à parte quem sentenciou. Autor e réu são os do 1º grau: no recurso, o polo é de quem recorreu (D-146, D-154, D-316, D-343).
- OAB de outra UF é a mesma pessoa. Só CPF, CNPJ ou OAB junta pessoas, nunca o nome. O CPF do advogado leva a OAB dele a outros processos, e não aparece em lugar nenhum (D-57, D-72, D-109, D-315).
- Marcos, indicadores, fase e situação são regras declaradas no pacote, com data e trecho; fase e situação são duas perguntas. Documento só completa o que andamento nenhum diz, e a capa só exige a classe (D-23, D-27, D-242, D-280, D-288, D-330).
- Cada julgamento conta uma vez. O resultado é o da última sentença, com o que o tribunal fez dela à parte. Quem ganhou vem com o porquê e a certeza: lida, deduzida ou a conferir. A classe segue a tabela do CNJ (D-331, D-332, D-334).
- Quem é o cliente vem de fora, em `em_nome_de`, a cada consulta, e nada fica guardado. Daí sai o relatório: o que pede atenção, uma vez cada processo, e o placar, com percentual só a partir de 20 casos. O que esperar compara com os parecidos da base inteira, conta também quem ainda espera e não promete prazo (D-338, D-339, D-341, D-342).
- Indicador lido de texto só vale no trecho que decide. Valor em execução exige contexto de execução. A citação diz se foi realizada, deduzida, ordenada ou frustrada. Marca de gratuidade na capa não é gratuidade concedida, e no Juizado ela é esperada. Dinheiro vai para uma seção só, com a origem, sem somar (D-33, D-124, D-148, D-153, D-314, D-344).
- Dado que a IA classificou fica abaixo do que veio de parser; ela completa o vazio e explica a origem. Tipo inferido tem lista fechada, e o novo entra por regra, com definição e o aval do curador (D-24, D-65, D-152, D-333).
- Anotação não vira fato (D-32). Contato só por chave forte, com fonte e leitura auditada (D-58).
- DataJud completa e não substitui. Fica abaixo de toda outra fonte, listada ou não, e o coletor dele é o último da fila (D-135, D-313).
- Arquivo anexado por usuário só preenche o que nenhuma outra fonte trouxe (D-233).
- A ficha diz se dá para confiar: `em_dia`, `conferir` ou `recapturar`. Em dia exige capa e andamentos vistos há 30 dias, ou 180 se a situação é arquivado (D-110, D-155, D-291).
- O que falta é dito e guardado, e só se pede a peça que pode trazer o dado. Valor da causa zero é falta (D-116, D-201, D-281).
- Cada processo diz onde está a petição inicial, qual documento foi lido como inicial e quais outros entraram no mesmo dia; dá para filtrar pela situação (D-285, D-344).
- Prazo e audiência são o que está escrito. O serviço não calcula vencimento. Audiência só sai da agenda quando o texto fala dela (D-157, D-170, D-282).
- Processos ligados aparecem nos dois sentidos; a correção da equipe vale mais que a fonte. O que falta é pedido por gente (D-159, D-226, D-228).
- O caso inteiro vem numa chamada, até 3 níveis e 50 processos (D-227).
- Dias se contam no horário de Brasília (D-209).

## Quem vê o quê

- O cliente vê a ficha inteira dos processos da carteira dele, ou a base inteira com visão geral (D-10, D-11, D-21, D-64, D-104).
- Compartilhar é uma chamada: cria o acesso, a carteira e o texto para enviar (D-103, D-104).
- Um acesso pode ter etiqueta própria, que marca o que ele manda ou pede (D-234).
- O painel oferece quatro tipos de acesso prontos (D-235).
- Cliente que pede o que a base já tem recebe na hora e ganha a etiqueta. A equipe só aprova o que ocupa robô (D-236).
- Segredo de justiça nunca abre sozinho: passa pelo curador, e contribuição não o põe na carteira (D-233, D-236). Quem já tem o dado estruturado manda no formato padrão, e ele entra na ficha sem parser próprio. Vale menos que o tribunal, e a divergência aparece (D-361).
- O cliente não fica sabendo de processo fora da carteira: nem que existe, nem quando foi capturado. Lê só contas da base, com 20 casos ou mais e sem processo em segredo (D-53, D-67, D-197, D-340).
- Etiqueta que não é das visões do cliente não aparece para ele (D-49, D-78, D-234).
- Mostrar processo a cliente pede confirmação, com quem e quantos, na API, no painel e no MCP. Só o curador tira a etiqueta dele (D-252).
- Etiqueta, visão e descarte se desfazem pela auditoria por 30 dias (D-253, D-275).
- Processo retirado a pedido some, e o número é recusado em toda entrada até o curador liberar (D-276).
- Agente não põe nem tira etiqueta que abre processo a cliente. O acesso dele pode ter uma, posta pelo curador (D-215, D-234).
- Cada agente da equipe tem acesso próprio, com permissões, fontes e limite por dia (D-176, D-188, D-215). O papel supervisor só lê (D-80).
- SQL livre só para quem foi autorizado, dentro da carteira e com teto de memória. A tabela interna não tem nome que alcance (D-75, D-195, D-270).

## Pedidos e captura

- O pedido mora no banco, vai ao sistema certo e a captura o encerra. O que nasceu no tribunal começa pelo 2º grau (D-31, D-35, D-322).
- Na API, uma chamada lê e pede (`POST /v1/processos`). No MCP, ler não pede (D-115, D-143).
- A situação é uma só: `pronto`, `capturando`, `em_analise`, `nao_pedido`, `nao_deu` ou `invalido` (D-115).
- Quem pediu recebe o evento do fim do pedido (D-108).
- Acima do limite do dia, o pedido espera o curador. O mesmo vale para as vigias do cliente (D-104, D-144).
- Manter atualizado é uma regra por processo ou etiqueta, com a frequência. Só se cobra frescor do que tem regra (D-354). O velho é pedido do mais importante ao menos (D-117, D-292). A vigia acompanha OAB, CPF, CNPJ ou nome, da parte ou do representante, e diz onde pesquisar e o que entregar: só o que chegou, com andamentos ou com a inicial. Só ela pede captura sozinha. “O que chegou” sai da ficha e dos pedidos, na hora (D-136, D-345, D-347, D-349). A vigia do cliente para quando ele fica sem acesso ou no dia combinado, e volta sozinha (D-357). Vários clientes no mesmo alvo: uma busca, o resultado para cada um, e ninguém sabe do outro (D-358). O CNPJ é procurado também pela razão social, e o achado sem o CNPJ na ficha é para conferir (D-359). O acervo traz a lista inteira a cada busca, sem pedir captura, e diz o que mudou (D-362); a situação é só a que a fonte disse (D-363). De uma vez só ou a cada 1 a 365 dias (D-364). `capturar --buscas` esvazia só essa fila (D-365).
- O motivo da falha decide o próximo passo; previsão só com a fila andando. Token vencido para o coletor até alguém renovar, e o teto do dia vale para todas as máquinas (D-177, D-181, D-348).
- O servidor guarda coletores e roteiros e não os executa: uma versão em uso, cinco guardadas (D-121, D-127, D-128). O coletor só captura (D-267). A IA usa o próprio rascunho dizendo a versão; os outros esperam o curador (D-317).
- Quem edita diz de que versão partiu, e cada captura diz que script a trouxe (D-129, D-130).
- O pedido já vem com o comando, com as peças do processo numa consulta só. Na máquina da equipe, um programa só: pasta, captura, parsers e trabalho. Ele registra o enviado e espera quando o serviço pede. Um job roda pela URL, com as fontes escolhidas no ambiente e com ou sem o uv; quem dispara é o dono, não o serviço (D-131, D-134, D-186, D-206, D-207, D-267, D-318, D-323, D-346).
- Uma chamada dá ao agente a próxima tarefa, já reservada (D-178). O fiscal recebe 10 processos por dia para comparar com o original, e tem um caderno que fica no assento (D-324, D-325).

## Contribuição de software

- O software do cliente manda o que baixou e recebe a ficha na hora. Tudo fica guardado, com cota por usuário e por software. Pode ensaiar sem gravar (D-232, D-310).
- As publicações do dia têm rota própria: cada uma volta classificada, com a ficha resumida, e pode pedir a captura junto. A resumida conta cada fato uma vez; em lote, vem a carteira e depois só o que mudou, e a tela mostra a mesma, com lugar para opinar (D-308, D-309, D-310, D-335, D-336, D-337).
- O software sugere a correção, e o curador decide. O que foi respondido sai pronto para treinar um modelo fora daqui (D-311, D-312).
- As fontes do curador, da descoberta e do anexo são reservadas (D-233).

## Parsers e biblioteca

- A biblioteca é uma pasta no git, e cada caso aprovado é um teste (D-06, D-07).
- A API nunca executa código de script: lê por AST e roda em processo à parte, com limites (D-08, D-195). Processo que morre é trocado, e só o
  parser que derruba de novo, sozinho, leva a culpa (D-257).
- Falha vira pendência agrupada por formato; parser novo a devolve à fila, e a parada há 30 dias pergunta ao curador (D-09, D-14, D-85, D-93, D-275).
- Correção pode chegar pela API: testada isolada, comparada com o que há, também onde falta dado, aprovada pelo curador e reavaliada nessa hora (D-48, D-73, D-82, D-83, D-290).
- Perda de dado bloqueia, salvo se for o único bloqueio e o curador aceitar (D-82, D-150).
- Toda troca pode ser desfeita e é observada nas primeiras capturas (D-84, D-183). Se a do fiscal piorar, volta e a esteira dele para (D-326).
- Parser novo relê as fichas sozinho e não tira nada sem o curador. Parser ou regra que piora uma amostra delas para antes de gravar, e o resto corre com o serviço no ar. Quem já esperava decisão não entra na amostra (D-39, D-149, D-298, D-366).
- Reparo e triagem acontecem fora, com casos e referências; nelas, só bloqueia o parser que lê diferente do que está em uso. Aplicar é do curador (D-89, D-94, D-95, D-96, D-179, D-284, D-287).
- Os parsers rodam também na máquina de quem programa, com a mesma escolha do serviço e sem gravar nada. O sistema sai do nome do parser (D-262).
- A melhoria volta como proposta: código, motivo e contagem, nunca os arquivos. O que foi medido fora não conta para aprovar (D-263).
- Parser aprovado na produção vem ao repositório por uma pessoa. O local superado se arquiva sozinho, um dia depois de a versão subir (D-133, D-139, D-293).
- Regra de indicador muda na produção com medida na base toda e aprovação. Leitura repetida da IA e andamento sem regra mostram o que falta (D-125, D-168, D-169, D-289).
- A saúde das fontes tem nota, processo de controle, conferência entre fontes e radar (D-86, D-87, D-162, D-171, D-172).

## Trabalhos para clientes

- A lista, as perguntas, as respostas e as entregas ficam guardadas. A resposta vale em outro trabalho enquanto a pergunta e o que ela leu não mudarem (D-264). Trabalho que só lê publicações pede só publicações, e o diário que respondeu “nada publicado” atende o pedido (D-360).
- Resposta é da equipe; o cliente recebe a planilha. Só a pergunta com `na_ficha` vira anotação (D-264).
- Script e IA respondem na máquina de quem trabalha, com o trecho conferido. O serviço diz o que falta e guarda (D-265).
- Perguntas que leem o mesmo podem ir numa chamada, se a pessoa quiser e tiver comparado. O texto se relê só quando muda (D-268).

## Saídas

- Ficha em Markdown, simples, síntese ou completa. O formato do cliente nasce de um exemplo preenchido (D-25, D-105, D-137, D-165).
- 200 só com dado; o 404 diz o que há a fazer (D-67). A ficha responde `ETag` (D-112).
- Análise em massa lê o resumo, e exporta em tabela, linhas ou fichas (D-28, D-30, D-34, D-60).
- Filtros iguais em toda parte; o que não existe é erro, também para a equipe. Processo com duas etiquetas conta em cada uma. A fonte aceita a família. O filtro também serve para pedir captura, nunca vazio (D-70, D-126, D-285, D-320, D-321).
- Retrato da pessoa: números da base por polo, tribunal e desfecho. Busca de palavras nos textos, no próprio SQLite (D-59, D-158).
- Do PDF ou HTML, só o link: o serviço não o guarda nem o entrega. O texto é lido fora e continua aceito (D-36, D-61, D-106, D-151, D-160, D-266).
- A planilha do trabalho leva o link da cópia integral e da inicial. Acesso e prazo são do armazenamento (D-266).
- A trilha de eventos diz o que mudou, e o resumo do dia, o que importa (D-66, D-156). Toda lista continua com
  `depois_de` = o `proximo` recebido, e `desde` é sempre data (D-221, D-239).
- Webhook: um endereço por cliente, aviso leve, entregue pelo mensageiro. Carga e releitura não avisam (D-212, D-213, D-214).
- O que o cliente usa não quebra sem aviso: o CI compara com a última versão publicada (D-272).

## MCP e agentes

- O MCP usa a própria API, com o token de quem chama. Ele lê e escreve (D-49, D-111).
- Cada público vê poucas ferramentas, uma por pergunta, e os tetos do teste não sobem (D-107, D-142, D-161, D-167, D-184, D-205, D-218). O agente que opera começa pela curadoria (D-353). O da saúde cuida do serviço, pede cópia e não vê processo nem texto de terceiros (D-367).
- Nenhuma resposta passa de 30 mil caracteres (D-217). O MCP só promete o que cumpre, e o que é melhor na tela fica no painel, como acesso e ficha em espera; o que ninguém chama o dono tira, e devolve, pela tela (D-219, D-350, D-351).
- Argumento que não existe é erro, com o próximo passo. Na leitura, o óbvio é resolvido e dito; na escrita, continua erro (D-107, D-142, D-248).
- Data, valor, tribunal, número e nome de peça são entendidos como se escreve no Brasil, igual na API e no MCP. Filtro impossível é erro (D-250).
- Conecta-se só com o endereço e um código, e há uma página com o passo a passo de cada agente (D-140, D-141).
- Receitas por tarefa, catálogo público e programa de exemplo são servidos pelo próprio serviço (D-62, D-97, D-98, D-99). A busca por palavras acha também os guias, cada um só os seus; 42 perguntas de gente são cobradas no teste (D-352, D-369).
- O link da ficha não dá acesso a ninguém (D-220).

## Painel

- Cinco áreas e doze abas, uma por assunto; **Como fazer** ensina as tarefas. O cliente vê só a parte dele (D-76, D-78, D-118, D-173, D-277).
- **Hoje** separa o que é seu, da IA do dia a dia e da IA de desenvolvimento, diz quando chamar esta e quem fez o quê (D-245).
- Avisos de configuração e de atualização também ficam em Hoje (D-190, D-191, D-204). O aviso que não atrasa ninguém o curador aceita ali, e ele volta se crescer (D-356).
- Página única, sem nada de fora, em tema claro e escuro. O código fica só na aba: recarregar continua, fechar sai (D-77, D-245, D-261).
- As telas do README são geradas sozinhas e ficam no site, fora do repositório (D-79, D-243).

## Banco e desempenho

- SQLite em WAL, gravações em fila, esquema só por migração inteira, que declara o que apaga (D-02, D-03, D-225, D-296).
- Nada se apaga por idade: o corpo antigo vai para o arquivo frio, o evento de 2 anos e o processo parado há 180 dias, para a base auxiliar, e voltam sozinhos ao uso. Versões velhas podem ser podadas (D-05, D-26, D-68, D-69, D-303, D-304, D-305).
- JSON grande fica compactado, a ficha após 14 dias parada, e no fim da linha; o que se conta tem índice, conferido por teste (D-47, D-189, D-210, D-222, D-269).
- Quem espera resposta passa na frente do trabalho de fundo, que grava em lotes (D-180, D-200, D-208, D-231).
- Leitura pesada vai uma de cada vez (D-190, D-198). Sugestão de desempenho vem com a medida (D-222, D-237).

## Segurança e operação

- Token fraco impede a subida. O curador nunca é barrado por limite (D-55, D-77).
- O limite é por cliente, somando os acessos dele. Passou, fica lento e volta sozinho; o triplo é recusado. O painel vem primeiro, e a equipe por último (D-246, D-299).
- Sem código, o limite é baixo e por endereço, e o corpo é descartado. Código errado em série tem freio (D-196, D-246).
- O Caddy decide o endereço de quem chama. Se chega um interno, vale o que a Cloudflare disse (D-246, D-286).
- Quem copia a base em lote é travado até o curador liberar; a própria carteira não conta. Programa que repete à toa recebe o motivo, e **Hoje** mostra (D-247, D-300).
- Telemetria pública só com agregados; eficiência em seis sinais (D-13, D-41, D-113, D-203). Robô parado só é urgente com pedido esperando (D-355).
- As respostas são conferidas com perguntas de gente; o que faz um agente errar vira jornada nos testes (D-142, D-242).
- O uso é contado por dia, acesso e rota ou ferramenta, sem conteúdo. É o que diz o que sai na próxima limpeza. De cada ficha, só o último dia em que foi aberta (D-241, D-301).
- Problemas ficam numa lista só, que a IA de desenvolvimento lê pelo link do dia. Consulta lenta entra sozinha. O fiscal é medido por processo corrigido sem o dono e pelo que não procedia (D-42, D-81, D-216, D-229, D-327).
- Disco cheio é espera; memória e disco avisam antes de acabar (D-194, D-223, D-302).
- Cada curador tem o nome no código, e **Hoje** mostra o que foi apagado de vez (D-254).
- Prazo que apagaria a base impede a subida. Restaurar exige o serviço parado, mostra o que se perde e guarda o banco de antes (D-255).
- Base que sumiu com cópia guardada impede a subida, e cópia vazia não apaga as boas. `restaurar` sem nome escolhe a última boa (D-258).
- Parser guardado aqui com defeito fica de fora, e **Hoje** avisa. O da imagem impede a subida (D-258).
- Serviço travado por 2 minutos sai e volta. Base com defeito responde 503, com o motivo. Backup que falhou tenta em 1 hora (D-259).
- O dono é avisado pelo mensageiro do que parou, uma vez por dia cada, se der o endereço (D-260).
- Queda curta não vira erro: o Caddy segura a chamada, o painel e o programa do cliente tentam de novo. Gravação nunca se repete sozinha (D-261).
- Ação grande sem volta guarda antes uma cópia do banco, à parte das diárias (D-255).
- Backup diário conferido, em `.db.gz`, gravado aos poucos, com cópia cifrada fora da VPS se configurada. A da base auxiliar só se refaz quando ela muda (D-43, D-138, D-211, D-230, D-305).
- A imagem sai depois do CI verde, com release automática. **A VPS é atualizada à mão** (D-44, D-119, D-224).
- Versão que muda o banco muda uma cópia, confere e troca. Perdeu dado, não sobe, e o banco fica como estava. O script espera enquanto anda. Voltar leva junto o que chegou depois (D-294, D-295, D-297).
- O Python e o SQLite da imagem são os do uv, conferidos no CI (D-271). `atualizar.sh --ensaiar` testa a troca antes, numa cópia da base (D-202, D-368).
- A manutenção é mensal: atualizar a VPS, um PR de bibliotecas, amostras e uso (D-244).

## Desenvolvimento

- `./verificar.sh` é o que o CI roda. Provas comparam com a última versão, e a carga roda sozinha (D-122, D-164, D-175, D-199).
- O PR abre o painel num navegador, e a cobertura dos testes tem piso. Consulta comum que falhou entra na tabela de consultas óbvias (D-251).
- Amostras da produção vêm sem máscara, por um link do dia, e não saem da máquina (D-120).
- Ação do CI pelo commit, imagem base pelo digest, bibliotecas pelo `uv.lock` (D-273).
- Rotas e telas em arquivos por assunto (D-163).
- Um guia por leitor, e guia vencido sai (D-174, D-192). Quem assume tem o dele, em [sucessor.md](sucessor.md) (D-256). Emergência e preço têm página própria, e o README, índice por tarefa (D-370).
- Rota nova que grava diz, no teste, se tem volta; a de leitura diz se é do cliente (D-256, D-342).
- Etiqueta com prefixo, um acesso por software, rota nova só com quem vai usar, e o que ninguém usa sai (D-237, D-238).
- Só é variável de ambiente o que alguém ajusta; todas estão no `.env.example` (D-240).

## Não valem mais

Ficam em [decisoes.md](decisoes.md) só como história: D-15 (trocada pela D-48), D-63 (a migração única era de antes da produção),
D-88 e D-91 (plantão e papel de amostras, retirados pela D-238), D-100 (fechamento da 0.4.0) e D-147 (a fase, trocada pela D-330).
