# Ferramentas do MCP

Gerado por `uv run datalake ferramentas > docs/ferramentas.md`. Não edite à mão: cada
ferramenta é declarada em cima da própria função, em `src/datalake/api/`.

O token decide o que se pode usar. O perfil, no endereço, decide o que aparece:

| Endereço | Para |
| --- | --- |
| `/mcp?perfil=essencial` | o dia a dia de quem consome; é o que o cliente recebe sem pedir perfil |
| `/mcp?perfil=consulta` | ler e responder perguntas |
| `/mcp?perfil=curadoria` | clientes, pedidos, conflitos e envio de dados; inclui a consulta |
| `/mcp?perfil=parsers` | pendências, testes e propostas de script |
| `/mcp?perfil=completo` | tudo o que o token pode usar |

Sem perfil, o cliente recebe o essencial e a equipe recebe tudo. Uma ferramenta que não
aparece continua respondendo a quem tem permissão.

| Ferramenta | Faz | Perfis | O que é |
| --- | --- | --- | --- |
| `andamentos_processo` | lê | essencial, consulta, curadoria | Todos os andamentos (ou as publicações, com o texto) de um processo, do mais novo para o mais antigo. |
| `buscar_processos` | lê | essencial, consulta, curadoria, parsers | Acha processos. |
| `documentos_processo` | lê | essencial, consulta, curadoria | Índice de documentos do processo (mais recente primeiro), com ids e links em cada sistema. |
| `intimacoes_com_prazo` | lê | essencial, consulta, curadoria | Publicações dos últimos `dias` que pedem ação, de todos os processos: o prazo como está escrito, para quem é e o trecho. |
| `ler_documento` | lê | essencial, consulta, curadoria | O texto de um arquivo do processo: a petição inicial ou o `id` que veio em documentos_processo. |
| `listar_solicitacoes` | lê | essencial, consulta, curadoria | Protocolos, os mais novos primeiro, com a situação em palavras e onde baixar o que ficou pronto. |
| `o_que_mudou` | lê | essencial, consulta, curadoria | O que mudou na base, sem baixar fichas: processo novo, campo que mudou (antes -> depois), marco, andamentos e publicações novos, conflito, pessoa que entrou ou saiu, busca feita e pedido_concluido (veja listar_solicitacoes). |
| `obter_processos` | lê | essencial, consulta, curadoria | Lê até 100 processos pelo CNJ: comece por aqui quando já tiver o número. |
| `processos_da_pessoa` | lê | essencial, consulta, curadoria | Processos de uma pessoa ou advogado: CPF ou CNPJ (com ou sem máscara) ou OAB com UF (RN12345, 12.345/RN). |
| `solicitar_captura` | grava | essencial, consulta, curadoria | Pede a captura de até 100 processos pelo CNJ (`numeros`; o errado volta como invalido e os outros seguem) ou de uma `publicacao` do DJEN. |
| `vigiar` | grava | essencial, curadoria | Acompanha uma OAB (RN1234), CPF, CNPJ ou nome: a cada `dias` alguém busca, e o processo achado entra na carteira. |
| `abrir_plantao` | grava | parsers | IA ou curador. |
| `acompanhar_lote` | lê | completo | Consulte até 500 IDs retornados pela ingestão. |
| `acompanhar_sinal` | lê | curadoria, parsers | Consulte o histórico pelo protocolo. |
| `alterar_compartilhamento` | decide | curadoria | Curador. |
| `amostra_pendencia` | lê | parsers | Amostras mascaradas e schema. |
| `amostras_recentes` | lê | completo | Somente token amostras. |
| `anexar_arquivo` | grava | curadoria | Robô, IA ou curador. |
| `anotar_processos` | grava | curadoria | (ia ou curador) Devolve à ficha o que você concluiu lendo o processo (risco, valor estimado, próximo ato). |
| `arquivar_script_local` | decide | parsers | (ia vê, curador arquiva) Parsers que só existem nesta instalação. |
| `arquivos_processo` | lê | consulta, curadoria | PDFs anexados à ficha (cópia integral, petição inicial, documentos) e o caminho `baixar` de cada um, para abrir na API com o mesmo token. |
| `buscar_pessoa` | lê | consulta, curadoria | Pessoas e advogados com este nome (aceita omitir S.A. |
| `capturas_pendentes` | lê | parsers | (robô, ia ou curador) O que falta capturar: os pedidos em aberto e as buscas de vigia que venceram, já com o coletor e o comando para rodar na sua máquina. |
| `casos_para_ia` | lê | curadoria | (ia ou curador) Em que processos ler o texto ajuda, onde as regras não chegam: fontes em `conflito`, campo em `falta`, processo que nenhuma IA leu. |
| `classificar_processos` | grava | curadoria | (ia ou curador) Devolve o que você leu no processo para completar a ficha, desempatar um conflito ou corrigir um indicador. |
| `coletores` | lê | parsers | (robô, ia ou curador) Scripts que buscam dados em APIs públicas do CNJ (DataJud, DJEN) e nas privadas do dono, para você rodar na sua máquina: o serviço não os executa. |
| `colunas_disponiveis` | lê | consulta, curadoria | Colunas e indicadores que contar_processos aceita. |
| `conferir_base` | lê | curadoria | (robô, ia ou curador) Antes de pedir captura: dos números informados (até 5 mil), quais a base não tem, só tem o número (minima), tem sem a capa ou os andamentos (incompleta), tem com captura mais velha que `dias` ou tem em dia, e quais já têm pedido em aberto. |
| `consultar_adaptadores` | lê | completo | Lista versões. |
| `consultar_auditoria` | lê | curadoria | Últimos 30 registros de auditoria, opcionalmente filtrados por ação. |
| `consultar_referencia` | lê | parsers | Lê o par mascarado. |
| `consultar_script` | lê | parsers | Sem nome lista a biblioteca. |
| `consultar_sql` | lê | consulta, curadoria | Um SELECT (SQLite) sobre as visões processos, partes, etiquetas, eventos e itens, já limitadas ao que o token enxerga. |
| `contar_processos` | lê | consulta, curadoria | Visão de carteira: quantos processos (e soma do valor da causa) por combinação de até 3 colunas, separadas por vírgula: "tribunal,classe", "citacao", "ultimo_marco". |
| `criar_compartilhamento` | decide | curadoria | Curador. |
| `decidir_adaptador` | decide | completo | Somente curador. |
| `decidir_proposta` | decide | parsers | Curador. |
| `decidir_regra_de_indicador` | decide | parsers | (curador) Decide a proposta `codigo`: aprovar põe em uso e refaz as fichas. |
| `decidir_solicitacao` | decide | curadoria | IA ou curador. |
| `decidir_versao` | decide | parsers | (curador) Põe em uso uma versão de coletor ou roteiro: aprova o rascunho ou volta a uma anterior (as cinco últimas aprovadas ficam guardadas). |
| `decidir_vigia` | decide | curadoria | Só o curador. |
| `definir_formato` | grava | curadoria | O JSON Schema em que o cliente quer receber os processos (um por cliente; gravar substitui o anterior). |
| `descartar_pendencia` | decide | parsers | Curador. |
| `diagnostico_operacional` | lê | parsers | Triagem sem escrita. |
| `enviar_relacao` | grava | curadoria | (robô, ia ou curador) Cadastra vários processos de uma vez, no formato que vier: planilha colada, CSV, lista de objetos ou de linhas. |
| `esquema_sql` | lê | consulta, curadoria | As visões que consultar_sql enxerga (colunas e o que significam), exemplos de consulta e se este token tem permissão. |
| `etiquetar_processos` | grava | curadoria | (ia ou curador) Põe ou tira etiquetas de até 500 processos. |
| `exportar_ab2l` | lê | consulta, curadoria, parsers | Ficha processo-v2 AB2L. |
| `exportar_ficha` | lê | completo | Aplica um adaptador ativo à ficha consolidada da carteira autorizada. |
| `falhas_similares` | lê | parsers | Até 50 formatos pendentes comuns entre fontes. |
| `ficha_processo` | lê | consulta, curadoria, parsers | A ficha completa de um processo em Markdown: capa, partes, indicadores, andamentos, publicações, documentos, conflitos entre fontes e de onde veio cada dado. |
| `fichas_em_espera` | decide | curadoria, parsers | Fichas que o parser novo leria com menos dados do que têm hoje: ele não tira nada sozinho. |
| `fichas_processos` | lê | consulta, curadoria | Até 20 processos numa chamada. |
| `historico_script` | lê | parsers | Lista versões registradas. |
| `ingerir_bruto` | grava | curadoria, parsers | Robô, IA ou curador. |
| `inspecionar_captura` | lê | parsers | Diagnóstico, erros e próximos passos. |
| `listar_compartilhamentos` | lê | curadoria | Curador. |
| `listar_conflitos` | lê | curadoria | (ia ou curador) Conflitos em aberto: os valores, quem disse cada um e uma sugestão com motivo e certeza. |
| `listar_falhas` | lê | parsers | Até 50 grupos por volume de pendências recebidas nas últimas 1 a 720 horas. |
| `listar_referencias` | lê | parsers | Catálogo sem conteúdo. |
| `listar_sinais` | lê | curadoria, parsers | Até 30 relatos de clientes e operadores. |
| `manter_atualizado` | decide | curadoria | (ia ou curador) Recaptura a cada `dias` um processo (`numero`) ou tudo o que tiver a `etiqueta`, inclusive o que a ganhar depois. |
| `meu_formato` | lê | curadoria | O JSON Schema próprio do cliente e de onde sai cada campo. |
| `minhas_capacidades` | lê | consulta, curadoria, parsers | Consulte primeiro. |
| `monitorar_falhas` | lê | parsers | Compara janelas por fonte, tipo e versão. |
| `o_que_falta` | lê | consulta, curadoria | Quantos processos da carteira (ou da `etiqueta`) estão sem classe, valor da causa, partes, andamentos..., e em quantos vale pedir captura. |
| `o_que_fazer_hoje` | lê | curadoria, parsers | Comece o dia por aqui. |
| `pacote_reparo` | lê | parsers | Código, fixtures e até três amostras mascaradas. |
| `pedir_capturas` | grava | curadoria | (ia ou curador) Põe capturas na fila dos robôs, em lote: `numeros`, todos de uma `etiqueta` ou `parciais=true` (fichas em que faltaram páginas) ou `falta` (só o que pode trazer este dado, com o código de o_que_falta; a peça é escolhida sozinha); os dois últimos podem somar `etiqueta`. |
| `pendencias` | lê | parsers | (ia ou supervisor) Capturas pendentes, agrupadas pela forma: id do grupo, tipo, fonte, formato, quantas e o erro de exemplo. |
| `perfil_pessoa` | lê | consulta, curadoria | Retrato de uma pessoa (CPF ou CNPJ) ou advogado (OAB com UF): quantos processos, em que polo, tribunais, classes, desfechos, distribuição por ano e nos últimos 12 meses, contrapartes e advogados (ou clientes da OAB), sinais medidos para análise de litigância e contatos com a fonte (token de cliente: só de quem está na carteira). |
| `preparar_reparo` | lê | parsers | Após diagnostico_operacional, reúna amostras mascaradas, schema, parser ativo quando identificado e referências. |
| `propor_adaptador` | grava | completo | Defina transformar(ficha) em Python. |
| `propor_regra_de_indicador` | grava | parsers | (ia ou curador) Testa e propõe as regras de um indicador. |
| `propor_script` | grava | parsers | (ia) Propõe um script (Python com TIPO, VERSAO, reconhece(item) e extrai(item)). |
| `propostas_de_script` | lê | parsers | Lista por estado. |
| `radar_parsers` | lê | parsers | Alertas de falha e perda silenciosa de preenchimento. |
| `reanalisar_defasadas` | decide | parsers | Refaz as fichas cuja saída veio de versão antiga de um parser, depois de atualizar o serviço. |
| `reanalisar_processo` | decide | parsers | Simula com a biblioteca ativa. |
| `receitas` | lê | consulta, curadoria, parsers | Como fazer cada tarefa comum pela API, com o pedido pronto: sem `caso`, o índice; com `caso` (o nome que vier no índice; para clientes, comece por "cliente"), a receita. |
| `registrar_diagnostico` | grava | curadoria, parsers | (ia ou curador) Registra diagnóstico interno de um sinal aberto. |
| `regras_de_indicador` | lê | parsers | (ia ou curador) As regras que tiram indicadores (desfecho, liminar, acordo...) dos textos. |
| `relatorios_radar` | lê | parsers | Últimos sete boletins diários persistidos quando o agendamento está ligado. |
| `remover_formato` | decide | curadoria | Apaga o formato próprio do cliente; a ficha padrão continua. |
| `reportar_problema` | grava | consulta, curadoria | Registra algo errado, faltando ou desatualizado numa ficha (ou no serviço). |
| `reprocessar_grupo` | decide | parsers | Curador. |
| `resolver_conflito` | decide | curadoria | Curador. |
| `resolver_conflitos_em_lote` | decide | curadoria | Decide até 200 conflitos de uma vez, cada um com `valor` (um dos listados) ou `fonte`. |
| `resumo_operacional` | lê | curadoria, parsers | Resumo da esteira e das pendências globais na janela indicada. |
| `resumo_plantao` | lê | parsers | Prioridades, indícios, próxima ação e decisões humanas pendentes. |
| `reverter_parser` | decide | parsers | Somente curador. |
| `revogar_compartilhamento` | decide | curadoria | Curador. |
| `roteiros` | lê | parsers | (robô, ia ou curador) Como capturar na prática: exemplos para terminal e Jupyter, filtros que funcionam e cuidados de cada fonte. |
| `salvar_coletor` | grava | parsers | (ia ou curador) Guarda um script de obtenção de dados que você testou na sua máquina. |
| `salvar_referencia` | grava | parsers | Curador. |
| `salvar_roteiro` | grava | parsers | (ia ou curador) Guarda em Markdown como usar um ou mais `coletores`: comandos, células de Jupyter, filtros, limites e campos instáveis da fonte. |
| `situacao_do_servico` | lê | curadoria | Saúde do datalake: eficiência em seis sinais, atraso da fila, pendências, robôs parados, falhas recentes e melhorias sugeridas. |
| `testar_adaptador` | lê | completo | IA. |
| `testar_captura` | lê | parsers | (robô, ia ou curador) Algum parser entende esta saída? Passa até 20 capturas pelo mesmo caminho de verdade e diz qual parser leu e o que tirou, sem gravar nada. |
| `testar_script` | lê | parsers | IA. |
