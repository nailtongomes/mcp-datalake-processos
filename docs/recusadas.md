# Sugestões recusadas

Leia antes de testar o serviço ou propor melhoria (D-224). A sugestão está aqui e o **rever quando** não aconteceu? Não repita. Aconteceu?
Proponha, citando a linha e o número novo.

As medidas são de uma base sintética de 300 mil processos e 900 mil eventos, na 0.33.0, salvo indicação.

## Banco de dados

| Sugestão | Por que não | Rever quando | Decisão |
|---|---|---|---|
| Aumentar o `cache_size` do SQLite | Com 64 MB por conexão, ler a base inteira foi de 386 para 444 ms, e contar eventos, de 271 para 392. Quatro conexões gastaram 255 MB a mais. O sistema já guarda o arquivo na memória livre | O banco não couber na memória livre da VPS e **Saúde** mostrar leituras lentas | D-208, D-222 |
| `temp_store` na memória | Nenhuma diferença medida: as telas ordenam pouca coisa por vez | Uma tela precisar ordenar mais de 100 mil linhas | D-222 |
| `mmap_size` | Leitura da base inteira 10% mais rápida, telas iguais. O arquivo passa a aparecer como memória do processo e confunde o aviso de memória | Ler a base inteira virar rotina de todo dia | D-222, D-223 |
| Índice de eventos por data e tipo | O resumo do dia ficou igual: o tempo é de juntar os eventos, não de achá-los. O filtro por tipo foi de 67 para 1 ms sem índice novo | O resumo de 24 horas passar de 1 segundo na produção | D-208, D-222 |
| Índice por valor da causa | Valor raro fica instantâneo, mas o comum vai de 2 para 350 ms: o SQLite não sabe quantos processos passam do valor | O filtro por valor for usado todo dia e passar de 1 segundo | D-222 |
| Trocar o SQLite por PostgreSQL | Uma instância só, e a gravação em fila dá conta. Traria outro serviço para cuidar e fazer backup | Precisar de duas instâncias gravando, ou o banco passar de 20 GB | D-26, D-68 |
| Tirar espaços e campos vazios do JSON | Rendia 8%, que a compactação já inclui | A compactação deixar de existir | D-210 |
| Ler a ficha parada direto da base auxiliar, sem trazê-la | Cada rota teria dois caminhos, e quem abriu costuma abrir de novo. Trazer leva 13 ms | Um programa varrer a base e trazer milhares à toa | D-304 |
| Compactar a trilha de eventos | Os registros são tão curtos que cresceriam | O evento passar a levar texto longo | D-210 |

## Dados

| Sugestão | Por que não | Rever quando | Decisão |
|---|---|---|---|
| Dizer quem ganhou quando o pedido foi aceito, no todo ou em parte, e o recurso foi provido sem dizer de quem | Os dois lados podiam recorrer. Chutar daria resultado errado com cara de certo. A ficha diz “a conferir” e manda ler a decisão; nos outros casos, já diz quem ganhou | O texto do acórdão, ou quem recorreu, vier na captura da maioria dos processos | D-334 |
| Trocar sozinho a classe que ficou para trás | A classe é do tribunal, e quem consulta espera a mesma. A ficha avisa que está desatualizada e mostra a original e a atual | Um tribunal publicar a classe certa em outra fonte | D-332 |
| Criar ficha para todo processo ligado que não temos | Enche a base de fichas vazias que ninguém acompanha. A ligação já aparece nos dois sentidos, com ou sem ficha do outro lado, e um botão pede a captura | A maioria dos ligados que faltam estiver sendo pedida à mão | D-159, D-224, D-228 |
| Capturar sozinho o processo achado por vigia ou planilha | Uma planilha de 5 mil linhas ocuparia os robôs por descuido. A captura é pedida pela etiqueta | O dono do serviço pedir, para uma etiqueta | D-114, D-136 |
| Juntar pessoas pelo nome | Homônimo juntaria processos de gente diferente. Só CPF, CNPJ ou OAB junta | A fila de homônimos crescer mais do que dá para conferir | D-57 |
| Achar nome com erro de digitação (“Elena” por “Helena”) | Exige outro índice, e ninguém mediu o tamanho e o tempo dele numa base grande. Nome parecido também mistura pessoas | Uma busca real voltar vazia por letra trocada, e a medida com 100 mil processos estar feita | D-250 |
| Treinar modelo só com o que as regras leram | Ele aprenderia a imitar a expressão regular, com os erros dela. A exportação deixa a regra de fora, e quem quiser pede | O modelo já treinado for comparado com a regra, e não ensinado por ela | D-312 |
| Modelo em CPU dentro do serviço, mesmo em observação | O dono deixou para depois: faltam exemplos respondidos por gente ou pelo tribunal | Houver algumas centenas de exemplos de cada resposta em `GET /v1/treino` | D-152, D-312 |
| IA dentro do serviço | O motor é sempre externo: custo, chave e escolha do modelo ficam com quem usa. Aqui se decide, por regra, o que fazer com a resposta | O dono do serviço mudar essa escolha | D-152 |
| OCR no servidor | Pesado para a VPS. O texto do PDF é lido na máquina de quem captura | A maioria das iniciais chegar só como imagem | D-160 |
| Guardar na ficha o número do tema repetitivo que suspendeu o processo | O dono não aprovou para a 0.53.0: faltam casos para saber em que andamento e de que jeito ele vem | A lista de andamentos sem regra ou de suspensões trazer o tema em pelo menos 20 processos | D-288 |
| Filtro “qualquer uma destas etiquetas” | Uma etiqueta que junta as outras resolve | Aparecer um caso que ela não resolva | D-45 |
| Guardar ou entregar PDF pelo serviço | O banco, o backup e a VPS cresceriam com arquivo que o armazenamento já guarda. A ficha fica com o link | O dono do serviço mudar essa escolha | D-36, D-266 |
| Página de entrega ao cliente, com prazo | O armazenamento já controla quem abre e até quando. Seria mais uma porta pública para cuidar | Um cliente não puder receber a planilha nem abrir o armazenamento | D-266 |

## Acesso e MCP

| Sugestão | Por que não | Rever quando | Decisão |
|---|---|---|---|
| Uma ferramenta por rota | Cada ferramenta ocupa a conversa do agente. Há uma por pergunta, e um teto conferido por teste | Um agente errar por falta de ferramenta, com exemplo | D-161, D-205 |
| Avisar o agente quando a lista de ferramentas mudar | O serviço não guarda sessão. Ele informa por quanto tempo a lista vale | Um agente em uso só funcionar com o aviso | D-219 |
| Lista de ferramentas só para modelo pequeno | A lista do cliente já cabe, com 3,5 mil tokens. O que travava era a resposta sem saída, e isso foi corrigido para todos | Um modelo de 4B errar a escolha da ferramenta na lista do cliente | D-248 |
| Aceitar aplicativo identificado por endereço (CIMD) | O servidor teria de buscar uma página escolhida por outra pessoa | Um agente em uso só conseguir entrar assim | D-140 |
| O servidor fazer a captura | O tribunal pode barrar o endereço da VPS, e credencial não entra no serviço. A captura roda na máquina de quem tem acesso | O dono do serviço mudar essa escolha | D-121, D-134 |
| Código Python por cliente para mudar o formato | Ninguém usava, e era código para manter. O formato nasce de um exemplo preenchido | Um cliente real precisar de conta que o exemplo não expresse | D-165 |
| Rota pública, sem código de acesso, para mandar e consultar | Quem usa de graça não devolve nada, e a cota por endereço de rede é fácil de contornar. Quem contribui é software de confiança, com acesso próprio | O dono do serviço quiser divulgá-lo | D-232 |
| Ficha separada para cada parceiro | Desfaz a junção das fontes, que é o que a base tem de melhor, e multiplica a captura. A etiqueta já separa quem vê o processo | Um parceiro exigir em contrato que o que ele manda não sirva a mais ninguém | D-234 |
| Medir cobrança dentro do serviço | Ninguém é cobrado ainda. A contagem por etiqueta e os pedidos já dão o número | A forma de cobrar estar decidida | D-236 |
| Ferramenta MCP para contribuir | A página inteira passaria pela conversa do agente, e quem manda é um software, pela API | Um agente em uso precisar mandar páginas sem ter como chamar a API | D-205, D-232 |

## Operação

| Sugestão | Por que não | Rever quando | Decisão |
|---|---|---|---|
| A VPS se atualizar sozinha, por cron ou Watchtower | O dono do serviço prefere baixar e subir a versão quando quiser | O dono do serviço pedir | D-174, D-224 |
| Limitar por endereço quem tem código de acesso | Escritório, túnel e nuvem põem muita gente no mesmo endereço, e o limite por cliente já resolve | Um código vazado ser usado de muitos lugares ao mesmo tempo | D-246 |
| Guardar os contadores de limite no banco ou no Redis | É um processo só. Cada chamada viraria uma escrita, e reiniciar zera no máximo um dia de conta | O serviço passar a rodar em mais de um processo | D-246, D-247 |
| Restaurar o backup sozinho quando a base estraga | Perde o que chegou depois da cópia, e um defeito de disco volta em seguida. O serviço diz o comando, e uma pessoa decide | Haver uma segunda cópia do banco atualizada a cada instante | D-259 |
| Reiniciar o serviço quando a fila demora | Fila grande é trabalho, e reiniciar atrasa mais. Só o travamento de verdade reinicia | A leitura parar sem travar o processo, e o reinício resolver | D-259 |
| Wiki do GitHub para quem vai assumir | Fica fora do PR e do CI: ninguém confere se a tela ou o comando ainda existe. O manual é um arquivo do repositório, e vai para o site | Alguém que não usa o GitHub precisar editar o manual | D-256 |
| Duas pessoas para aprovar uma ação perigosa | Há um curador só, e ele ficaria parado. Confirmação com o efeito, desfazer por 30 dias e cópia antes cobrem o engano | Haver dois curadores ao mesmo tempo | D-252 |
| Planos com limites diferentes por cliente | São poucos clientes, e o limite geral é folgado. Quem precisa de mais tem a trava desligada no painel | Dois clientes precisarem de limites por minuto diferentes | D-247 |
| Juntar as migrações antigas numa só | Mexe em banco de produção sem ganho: as 34 rodam em 0,3 segundo numa base vazia | A subida de uma base nova passar de 5 segundos | D-225 |
| Apagar do histórico as fotos antigas do painel | Obrigaria a reescrever o repositório inteiro, com as tags. Fotos novas não entram mais | O clone completo começar a atrapalhar o CI ou a VPS | D-243 |
| Mascarar os dados das amostras de desenvolvimento | A máscara quebra o que o parser lê: de 26 casos, só 7 deram os mesmos campos. O link vence e só baixa o pacote | Outra pessoa além do dono passar a receber o link | D-120 |
| Retirar as rotas de robô e de lote que o painel não chama (`/v1/descobertas:lote`, `/v1/localizar`, contatos, anotações, itens de análise, cancelar pedidos) | Quem chama é programa de fora, e isso não se vê pelo código. `/v1/descobertas:lote` é a entrada do robô que varre nomes | Um mês de uso contado mostrar que ninguém chama, em `ver_operacao(visao="uso")` | D-238, D-241 |
| Transformar em constante as variáveis já documentadas (tetos da consulta SQL, prazo do envio parado, reserva) | O dono pode tê-las ajustado, e a troca mudaria o valor em silêncio | O dono confirmar que o `.env` dele não as muda | D-240 |
| Um assento de operações para vigiar o fiscal, conferência às cegas e conversa entre agentes | Dobra o custo antes de se saber se o primeiro acha algo. O dono já vê o número e o que não procedia | O fiscal passar no teste de duas semanas e apontar mais do que o dono consegue ler | D-324, D-327 |
| Tirar do ar sozinho o processo que passou a correr em segredo | O dono não aprovou para a 0.51.0. O segredo dito na entrada já é tratado (D-233, D-236), e o curador pode retirar o processo à mão (D-276) | O dono pedir, ou um processo assim aparecer para um cliente | D-276 |
| Limitar as capturas por dia de cada login de tribunal | O dono não aprovou para a 0.51.0. O acesso de cada agente já pode ter limite por dia (D-176) | Um tribunal bloquear um login por excesso, ou o dono pedir | D-176 |
| Dizer a chance de ganhar, ou prever a data da sentença, com um modelo | O serviço diz o que já aconteceu com os parecidos, com quantos casos. Previsão de um caso só parece promessa, e quem lê é o cliente | Haver milhares de processos encerrados na base e o dono pedir um modelo, treinado fora daqui | D-339, D-341 |
| O serviço guardar, ou sugerir, quem é o cliente de cada carteira | Quem é o cliente depende do software que consulta ou de quem contratou, e muda de uma consulta para outra | O dono pedir um cadastro de clientes no serviço | D-338 |
