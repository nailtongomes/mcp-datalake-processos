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

Sem perfil, o cliente recebe o essencial, e a IA da equipe, o agente que opera e o
curador, a curadoria. O agente que só captura, lê ou propõe vê tudo o que pode.
Ferramenta que não aparece continua respondendo a quem tem permissão.

| Ferramenta | Faz | Perfis | O que é |
| --- | --- | --- | --- |
| `agenda` | lê | essencial, consulta, curadoria | O que pede ação, em todos os processos. |
| `andamentos_processo` | lê | essencial, consulta, curadoria | Todos os andamentos (ou as publicações, com o texto) de um processo, do mais novo para o mais antigo. |
| `buscar_processos` | lê | essencial, consulta, curadoria, parsers | Acha processos. |
| `contar_processos` | lê | essencial, consulta, curadoria | O que pede atenção na carteira, se o cliente ganha ou perde, e contagens. |
| `documentos_processo` | lê | essencial, consulta, curadoria | Índice de documentos do processo (mais recente primeiro), com ids e links em cada sistema. |
| `ler_documento` | lê | essencial, consulta, curadoria | O texto de um arquivo do processo: a petição inicial ou o `id` que veio em documentos_processo. |
| `listar_solicitacoes` | lê | essencial, consulta, curadoria | Protocolos, os mais novos primeiro, com a situação em palavras e onde baixar o que ficou pronto. |
| `o_que_mudou` | lê | essencial, consulta, curadoria | O que mudou na base, sem baixar fichas: processo novo, campo que mudou (antes -> depois), marco, andamentos e publicações novos, conflito, pessoa que entrou ou saiu, busca feita e pedido_concluido (veja listar_solicitacoes). |
| `obter_processos` | lê | essencial, consulta, curadoria | Lê até 100 processos pelo CNJ: comece por aqui quando já tiver o número. |
| `processos_da_pessoa` | lê | essencial, consulta, curadoria | Processos de pessoa ou advogado, por CPF, CNPJ ou OAB com UF (RN12345). |
| `receitas` | lê | essencial, consulta, curadoria, parsers | Como fazer cada tarefa pela API, e o que dizem os guias. |
| `solicitar_captura` | grava | essencial, consulta, curadoria | Pede a captura de até 100 processos, que entram na carteira, pelo CNJ (`numeros`; o errado volta como invalido e os outros seguem) ou de uma `publicacao` do DJEN. |
| `acompanhar_lote` | grava | completo | O destino do que foi enviado: na ficha (e o que falta nela), pendente e por quê. |
| `anexar_arquivo` | grava | curadoria | Robô, IA ou curador. Liga à ficha um arquivo do processo e atende quem pediu a peça: o `link` do PDF já baixado (https, s3, file ou smb), o `texto` extraído, ou os dois. |
| `anotar_processos` | grava | curadoria | (ia ou curador) Devolve à ficha o que você concluiu lendo o processo (risco, próximo ato), separado do dado do tribunal, com a `fonte` (ex.: ia-triagem) e a evidência. |
| `capturas_pendentes` | lê | curadoria, parsers | (robô, ia ou curador) O que falta capturar: os pedidos em aberto e as buscas de vigia que venceram, já com o coletor e o comando, e as que se fazem à mão. |
| `casos_para_ia` | lê | curadoria | (ia ou curador) Processos em que ler o texto ajuda, onde as regras não chegam: fontes em `conflito`, campo em `falta`, processo que nenhuma IA leu. |
| `classificar_processos` | grava | curadoria | (ia ou curador) Devolve o que você leu no processo para completar a ficha, desempatar um conflito ou corrigir um indicador. |
| `coletores` | lê | curadoria, parsers | (robô, ia ou curador) Scripts que buscam dados em APIs públicas do CNJ (DataJud, DJEN) e nas privadas do dono, para você rodar na sua máquina: o serviço não os executa. |
| `consultar_script` | lê | curadoria, parsers | O script que lê cada sistema, para rodar fora do serviço. |
| `consultar_sql` | lê | consulta, curadoria | Um SELECT (SQLite) sobre as visões processos, partes, etiquetas, eventos e itens, já limitadas ao que o token enxerga. |
| `decidir_pendencia` | decide | parsers | Curador. `reprocessar` devolve à fila os pendentes do `grupo_id` (até `limite`); `descartar` tira da fila um `bruto_id` ou o grupo inteiro, com `motivo`; volta em 30 dias, pela Auditoria. |
| `decidir_proposta` | decide | parsers | Curador. Use id, acao e motivo. |
| `decidir_solicitacao` | decide | curadoria | IA ou curador. Encaminha para os robôs (`peca` vazia: a que o cliente pediu) ou recusa. |
| `decidir_versao` | decide | parsers | (curador) Põe em uso uma versão de coletor, roteiro ou regra de indicador: aprova o rascunho ou a proposta, ou volta a uma versão anterior. |
| `definir_formato` | grava | completo | O formato em que o cliente quer receber os processos (um por cliente). |
| `devolver_tarefa` | grava | curadoria, parsers | O que não deu. |
| `enviar_relacao` | grava | curadoria | (robô, ia ou curador) Cadastra vários processos de uma vez, no formato que vier: planilha colada, CSV, lista de objetos ou de linhas. |
| `etiquetar_processos` | grava | curadoria | (ia ou curador) Põe ou tira etiquetas de até 500 processos. |
| `ficha_processo` | lê | consulta, curadoria, parsers | A ficha de um processo em Markdown: capa, partes, indicadores, andamentos, publicações, documentos, conflitos entre fontes e de onde veio cada dado. |
| `ingerir_bruto` | grava | curadoria, parsers | Robô, IA ou curador. Envia uma captura. |
| `inspecionar_captura` | lê | parsers | Diagnóstico, erros e próximos passos. |
| `listar_conflitos` | lê | curadoria | (ia ou curador) Conflitos em aberto: os valores, quem disse cada um e uma sugestão com motivo e certeza. |
| `listar_referencias` | lê | parsers | Capturas conferidas, que servem de prova contra regressão. |
| `listar_sinais` | lê | curadoria, parsers | Os problemas anotados, resumidos, 20 por vez, com a etapa e quantas vezes se repetiram; `numero`: os de um processo. |
| `manter_atualizado` | decide | curadoria | (ia ou curador) Recaptura a cada `dias` um processo (`numero`) ou tudo o que tiver a `etiqueta`, inclusive o que a ganhar depois. |
| `meu_formato` | lê | completo | O formato próprio do cliente e de onde sai cada campo. |
| `minhas_capacidades` | lê | consulta, curadoria, parsers | Consulte primeiro. |
| `o_que_falta` | lê | consulta, curadoria | Quantos processos da carteira (ou da `etiqueta`) estão sem classe, valor da causa, partes, andamentos..., e em quantos vale pedir captura. |
| `o_que_fazer_hoje` | lê | curadoria, parsers | Comece o dia por aqui. |
| `pedir_capturas` | grava | curadoria | (ia ou curador) Põe capturas na fila dos robôs, em lote: `numeros`, todos de uma `etiqueta`, `filtro` de buscar_processos ({"so_numero": true, "uf": "RN"}), `parciais=true` (faltaram páginas), `falta` (código de o_que_falta), `incompletas` (a fonte cortada, em ver_operacao(visao="conferencia")), `inicial` (a petição está nos documentos, sem texto) ou `velhas` (até quantas). |
| `pendencias` | lê | parsers | (ia ou supervisor) Capturas que nenhum parser entendeu, agrupadas pela forma: id do grupo, tipo, fonte, formato, quantas e o erro. |
| `preparar_reparo` | lê | parsers | O que é preciso para consertar um parser, com amostras mascaradas. |
| `propor_regra_de_indicador` | grava | parsers | (ia ou curador) Testa e propõe as regras de um indicador. |
| `propor_script` | grava | parsers | (ia) Propõe um script (Python com TIPO, VERSAO, reconhece(item) e extrai(item)). |
| `propostas_de_script` | lê | parsers | Lista por estado. |
| `proxima_tarefa` | grava | curadoria, parsers | O trabalho mais útil, reservado para você, com tudo e o `como`: `pedidos`, `parser` quebrado, `fonte` que piorou, `leitura` de textos ou `fiscal`, um processo a conferir. |
| `reanalisar` | decide | parsers | Lê de novo as capturas guardadas, com os parsers em uso. |
| `registrar_busca` | grava | curadoria | Conta o que uma busca de vigia deu, feita à mão num site ou por script: `onde`, como está em capturas_pendentes, e os `numeros` CNJ achados. |
| `regras_de_indicador` | lê | parsers | (ia ou curador) As regras que tiram indicadores (desfecho, liminar, acordo...) dos textos. |
| `reportar_problema` | grava | consulta, curadoria, parsers | Registra algo errado, faltando ou desatualizado numa ficha (ou no serviço), com a `categoria`; `situacao_incomum`: nada quebrou, mas alguém precisa olhar. |
| `resolver_conflitos` | decide | curadoria | Decide até 200 conflitos de uma vez, cada um com `valor` (um dos listados) ou `fonte`. |
| `salvar_coletor` | grava | parsers | (ia ou curador) Guarda um script de obtenção de dados que você testou na sua máquina. |
| `salvar_referencia` | grava | parsers | Curador. Após conferir a ficha, salva captura e consolidado mascarados para regressão. |
| `salvar_roteiro` | grava | parsers | (ia ou curador) Guarda em Markdown como usar um ou mais `coletores`: comandos, células de Jupyter, filtros, limites e campos instáveis da fonte. |
| `saude_do_servico` | grava | completo | Como está o serviço, sem dado de processo: rapidez, máquina, cópias do banco, erros, o que espera decisão e o comando pronto para o dono. |
| `testar_captura` | lê | parsers | (robô, ia ou curador) Prévia, sem gravar nada: passa até 20 capturas pelo mesmo caminho de verdade, diz qual parser leu e o que tirou, e mostra como ficaria a ficha dos cinco primeiros processos: o que ganha, o que muda e o que falta. |
| `testar_script` | lê | parsers | IA. Testa código em isolamento sem proposta. |
| `trabalho` | grava | curadoria | Lista de processos com perguntas de um cliente, aproveitando o que já se respondeu. |
| `ver_operacao` | lê | curadoria, parsers | Como vai o serviço e a leitura das capturas. |
| `vigiar` | grava | curadoria | Acompanha uma OAB (RN1234), CPF, CNPJ ou nome: a cada `dias` alguém busca, e o processo achado entra na carteira (veja em o_que_mudou). |
