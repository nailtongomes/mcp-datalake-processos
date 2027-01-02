# Dúvidas comuns

O básico do dia a dia, em perguntas. As mesmas tarefas, com o botão que abre a tela certa, estão no painel em **Operação › Como fazer**. Quer entender
melhor? Cada resposta aponta o guia.

## Por onde começo

**O que preciso olhar todo dia?** Só **Hoje**. A fila **Você decide** é a sua. Em **Peça à sua IA**, copie o pedido e cole na conversa dela. **IA de
desenvolvimento** diz se vale chamar agora ou deixar juntar. Está vazia? Não há o que fazer.

**São muitas telas. Quais importam?** Três resolvem quase tudo: **Hoje**, para trabalhar; **Processos**, para achar e ler; **Clientes › Acessos**, para
dar entrada a alguém. As outras você abre quando **Hoje** manda.

**O que é etiqueta?** O nome que junta processos e, se for de um cliente, os mostra a ele. Para se organizar, use `projeto_`. Mais em
[etiquetas](etiquetas.md).

## Popular a base com o que tenho no computador

**Tenho uma pasta com capturas, planilhas e PDFs. Como ponho aqui?** Com uma IA que tenha terminal, como o Claude Code:

1. No painel, em **Clientes › Acessos › Agentes de IA**, crie um acesso com **Enviar meus dados**. Copie o código.
2. Abra um terminal na pasta e rode o comando abaixo. Ele pede o código ali mesmo: não cole o código na conversa com a IA.

```bash
uv run https://datalake.exemplo.com/datalake.py ligar
```

3. Abra o Claude Code nessa pasta e cole o pedido que está em **Como fazer › Popular a base**. Ele olha a pasta, mostra como as fichas ficariam, corrige
   o que preciso e só envia com o seu sim.

**Por onde começar, se é muita coisa?** Por uma pasta com umas dezenas de arquivos de um tipo só. Confira duas ou três fichas com o original. Deu certo?
Mande o resto.

**Precisa ter número do processo em cada arquivo?** Sim, no nome, no conteúdo ou no nome da pasta. O arquivo sem número fica de fora, e o relatório em
`.datalake/relatorio.csv` diz qual.

**E os PDFs?** O serviço guarda o link e o texto, nunca o arquivo. Suba os PDFs para o seu armazenamento e diga o endereço em `olhar --endereco`.

**Parou no meio.** Mande enviar de novo: o que já foi não vai outra vez.

**Apareceu um formato que ninguém entende.** Pode enviar mesmo assim: ele fica em **Pendências**, com o conteúdo guardado, e vira ficha quando houver
parser. Formato que só você tem? Peça à IA um conversor (`converter`). Passo a passo no [guia do agente](agentes.md#mandar-dados-antigos).

**Não gostei do resultado.** Peça para desfazer a remessa, ou desfaça em **Agentes de IA**. Sai tudo o que ela trouxe, e os arquivos podem ir de novo.

## Mandei errado

| O que aconteceu | O que fazer | Tem volta? |
|---|---|---|
| Um arquivo errado virou pendência | **Scripts › Pendências**, ou direto em **Hoje**: abra o grupo, escolha o arquivo e **descartar** | Sim, por 30 dias, na **Auditoria** |
| O grupo inteiro está errado | No mesmo lugar, **descartar todos** | Sim, por 30 dias |
| O arquivo errado virou ficha | Abra o processo e, em **Registros por fonte**, **tirar este arquivo**. A tela mostra antes o que sai | Não. Mande de novo, se precisar |
| Uma pasta inteira | **Agentes de IA**, na remessa, **desfazer** | Não. Mande de novo |
| Etiqueta ou visão de cliente | **Auditoria**, abra a ação e **Desfazer** | Sim, por 30 dias |

**Descartei e depois mandei o mesmo arquivo. Não entrou.** É de propósito, para o erro não voltar sozinho. Mudou de ideia? **Auditoria**, abra a ação
`descartar` e **Desfazer**.

**Hoje pergunta o que fazer com uma pendência antiga.** Ela está parada há mais de 30 dias. Se é dado de processo, clique em **É para consertar**, e ela
volta à lista da IA de desenvolvimento. Se não é, descarte.

**Pediram para apagar um processo.** Abra o processo e clique em **Retirar da base**. Saem a ficha, os arquivos, as etiquetas, os pedidos e as respostas, e
o número fica bloqueado: nem robô, nem lista, nem pedido o traz de volta. Continuam o registro de quem retirou e por quê, as planilhas já entregues a
clientes e as cópias de segurança, até vencerem. Para liberar o número, **Auditoria**, abra a ação `retirar_processo` e **Liberar o número**.

## Ler uma ficha

**Em que sistema e instância o processo está agora?** Em **Tramita hoje**, no alto da ficha. Vale o que os andamentos e a própria fonte mostram, não o
primeiro lugar onde o processo foi visto. Processo que migrou aparece no sistema novo, com o antigo ao lado. Sem uma
fonte que o mostre ali, a ficha diz “provável”: confira.

**O que quer dizer “Recursal, suspenso”?** O primeiro é a **fase**: até onde o processo andou. O segundo é a **situação**: se anda, está parado ou foi arquivado. O
arquivado mantém a fase em que parou. O **Caminho**, na ficha, traz a data de cada mudança.

**“Quem ganhou” diz “a conferir” ou “deduzido”. Por quê?** O andamento diz que o recurso foi provido, mas nem sempre de quem era. Se o pedido tinha sido
negado, só o autor tinha por que recorrer, e a ficha **deduz**. Se os dois podiam, ela não chuta: leia a decisão.

**Falta um tipo na lista, como um desfecho que ninguém previu.** Peça à sua IA uma regra com o valor novo e a definição dele. Você aprova os dois juntos.

**Posso confiar no que está aqui?** A ficha diz: **em dia**, **conferir** (fontes discordam) ou **recapturar** (velha ou incompleta). A idade é a do dia em que o
tribunal foi visto: arquivo antigo mandado hoje continua antigo.

**A inicial da ficha não é a verdadeira. O que faço?** A ficha mostra os outros documentos que entraram no mesmo dia. Anexe o texto ou o link do certo, com a peça
`peticao_inicial` e o id dele em `documento`: a ficha passa a dizer que foi você quem escolheu.

**A capa marca gratuidade e a inicial não pede. É erro?** No 1º grau do Juizado Especial, não: ali não há custas, e o sistema marca assim mesmo. Fora dele, é só a marca, até o juiz decidir.

**Quais processos já têm a petição inicial?** Em **Processos**, abra **Mais filtros** e escolha a situação: texto na base, só o link, dá para pedir ou não
localizada. “Dá para pedir” quer dizer que ela está nos documentos do processo.

<a id="base-auxiliar"></a>**O que é a base auxiliar?** Um segundo arquivo, ao lado do banco, onde fica o processo que ninguém abre nem muda há 180 dias. Você continua
achando pelo número, nome ou etiqueta, e abrir o traz de volta na hora. Só a busca **dentro dos textos** pula esses, e oferece **Procurar também neles**. **Saúde** diz
quantos são. Para ver tudo o que há lá de um processo: `datalake auxiliar NUMERO`. Para trazer todos: `datalake auxiliar --voltar-tudo`.

**Falta dado. Como completo?** Em **Processos › Acompanhar › O que falta**, peça a captura. Sem robô ligado, o seu computador atende: na pasta ligada, rode o comando
abaixo.

```bash
uv run .datalake/datalake.py capturar
```

**Quais processos só têm o número?** Em **Processos › Mais filtros**, marque **só o número**. Junte fonte, tribunal, UF, ano ou onde nasceu: ao lado de cada
escolha está a quantidade. Para capturar, abra **Etiquetar, pedir captura…** e clique em **Pedir captura do filtro**: ele diz quantos são antes de pedir.

**“Nasceu em 2ª instância” quer dizer que ele está lá?** Não: quer dizer que começou lá, e é o número que diz. Onde ele está hoje é **Tramita hoje**.

**Tenho uma lista de números e quero saber o tribunal, a UF e o ano.** Não precisa enviar nada. Na pasta ligada:

```bash
uv run .datalake/datalake.py numeros lista.csv > analise.csv
```

`--contar tribunal`, `--uf RN` e `--tribunal TJRN` também funcionam. No Jupyter, com `.datalake` no `sys.path`: `from numero import analisar_dataframe`.

**O texto da petição veio com o campo `atencao`.** Há ali uma frase que parece recado para uma IA. É raro, e pode não ser nada: leia o trecho. O serviço
não apaga nem bloqueia.

**O programa disse para recapturar.** Esses arquivos são resposta de erro do tribunal, quase sempre login vencido. Os números estão em
`.datalake/recapturar.txt`: entre de novo e capture só eles.

<a id="vigiar"></a>**Um cliente quer saber de processo novo. Como faço?** Em **Processos › Acompanhar › Vigiar**, diga quem procurar, a etiqueta dele e o que ele recebe: só o que chegou, também os
andamentos, ou também a petição inicial. Marque onde pesquisar. Se é um site sem coletor, como o de certidões, escreva o nome dele: a busca entra na lista do dia, e você
diz o que achou em **contar busca**. Não achou nada? Registre em branco. O que veio aparece em **O que chegou**. É CNPJ? Diga também a razão social: o diário só se pesquisa por nome.

<a id="fim-da-vigia"></a>**O cliente saiu. A vigia dele continua?** Não. Ela para quando ele perde o último acesso, revogado ou vencido, e volta de onde parou se ele ganhar
outro. Para um contrato com prazo, ponha o último dia em **até**: **Hoje** avisa uma semana antes. Outro cliente vigia o mesmo alvo? A dele continua: a busca é uma
só, e o resultado vai para quem ainda está ativo. Parou uma que não devia? Clique em **retomar**.

<a id="acervo"></a>**Um cliente quer o acervo ativo de um advogado, CPF ou empresa.** Em **Vigiar**, escolha entregar **o acervo**. Uma vez só, ou a cada tantos dias, até 365. Nada
é capturado além da lista. Depois rode, na pasta ligada, `uv run .datalake/datalake.py capturar --buscas`: ele faz as buscas que venceram e entrega. Em **ver acervo** estão
os ativos, os encerrados, o que mudou e a planilha. **Não informado** quer dizer que a fonte não disse a situação: o serviço não adivinha.

**Posso deixar isso com uma IA?** Sim. Dê a ela um acesso com **Atender pedidos** e peça, uma vez por dia: “veja o que falta buscar, faça, registre e me diga o que chegou”.

**O token de uma API venceu no meio.** A fonte para sozinha e nada se perde. Renove a credencial na sua máquina e clique em **retomar**. Em **De onde vêm os dados** você também limita as
consultas por minuto e por dia.

<a id="ferramentas"></a>**A minha IA carrega ferramenta que eu não uso. Dá para tirar?** Dá. Em **Operação › Saúde › Ferramentas do MCP**, veja quanto cada uma pesa e quem a chamou, e tire a que sobra. A tela e a API continuam, e um clique a devolve.

## Clientes

**Como dou acesso?** **Clientes › Acessos**: escolha o tipo, dê o nome, diga se ele vê tudo ou só a etiqueta dele e mande o texto pronto. **Ver como
cliente** mostra o que ele enxerga.

**Como respondo perguntas sobre uma lista de processos?** Com um **trabalho**: a lista e as perguntas ficam guardadas, e a próxima planilha aproveita o que
já se sabe. Veja [trabalho para um cliente](../examples/trabalho/README.md).

**Como capturo só as publicações de uma lista?** Com um **trabalho** em que todas as perguntas leem só as publicações: o pedido vai ao diário, sem capa nem documento.

<a id="acompanhar"></a>**Como digo quais processos acompanhar, e de quanto em quanto tempo?** Com uma etiqueta e uma regra. Ponha nos processos uma etiqueta como `projeto_semanal` e, em
**Processos › Acompanhar › Manter atualizado**, diga a etiqueta e os dias (7 para toda semana). Uma etiqueta por ritmo: pôr a etiqueta num processo começa a acompanhar, e tirar para. Serve também para
um processo só, pela ficha. Acabou o serviço? Apague a regra: a ficha fica como está.

**Há muita ficha velha. Peço tudo?** Não. Serviço entregue não precisa de atualização, e **Hoje** só cobra o que tem regra em **Manter atualizado**. Se o cliente voltar a pedir, capture só os dele, pela etiqueta.

**Um software disse que a leitura está errada. O que faço?** Em **Hoje**, clique em **ver e decidir** e leia o texto. Aceitar corrige só aquela publicação e vira exemplo de
treino. Recusar não muda nada. A aceita se desfaz na ficha.

**Quero treinar um modelo com o que já foi respondido.** `GET /v1/treino?alvo=ato`, com um código da equipe, traz texto, resposta e quem respondeu. O arquivo tem dados de
pessoas: não o ponha em lugar público.

**Um cliente parou de receber dados.** Pode estar travado por ler demais. **Hoje** avisa, e em **Acessos** você clica em **Liberar**.

## Servidor

**Como atualizo?** À mão, quando quiser. Ele faz a cópia antes e volta sozinho se algo falhar:

```bash
/opt/datalake/deploy/atualizar.sh
```

**Dá para testar a atualização na minha base antes de trocar?** Dá. Ela sobe numa cópia, compara todas as fichas e só troca se nada se perdeu:

```bash
/opt/datalake/deploy/atualizar.sh --ensaiar
```

**Posso deixar uma IA cuidando do servidor?** Da saúde dele, sim, sem senha do servidor. Em **Clientes › Acessos › Agentes de IA**, crie o tipo **Saúde do serviço**:
ela vê disco, cópias e erros, pede cópia do banco e traz o comando pronto para você rodar. Não vê processo nenhum ([o que ela faz](curador.md#a-ia-que-cuida-do-serviço-d-367)).

**Uma atualização pode estragar o banco?** Não. A versão que muda o banco muda uma cópia e confere antes de trocar. Se algo sumiu, ela não sobe,
diz o motivo e o banco fica como estava. Com 100 mil processos, o serviço para por uns 10 segundos.

**Atualizei há dias e só agora vi um problema.** Volte à versão de antes. O que chegou nesse tempo vai junto, e o comando diz antes o que ela não guarda. Dá para voltar até cinco versões:

```bash
/opt/datalake/deploy/voltar.sh 0.54.0
```

**Hoje diz que parei antes de refazer as fichas.** A versão nova montaria muitas delas com menos dados. Nada mudou ainda. Veja os exemplos: era para sair,
**Refazer assim mesmo**; não era, **Deixar as fichas como estão** e mande o aviso à IA de desenvolvimento.

**Há “scripts parados”. O que são?** Parsers guardados aqui que a versão nova já traz. Não atrapalham, e saem sozinhos um dia depois de a versão subir. O arquivo fica guardado em `arquivados`.

**Algo quebrou.** Siga a tabela **Errei, e agora?** do [manual do sucessor](sucessor.md#errei-e-agora).

**Preciso de uma melhoria.** Em **Hoje**, na fila da IA de desenvolvimento, **Preparar pedido**. Antes de propor, vale ver o que já foi
[recusado](recusadas.md).
