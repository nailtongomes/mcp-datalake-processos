# Guia do curador

Para quem mantém a base: o que olhar por dia, como atender os clientes e como cuidar do servidor. Quer só o passo a passo de uma tarefa?
**Operação › Como fazer**, no painel, ou [dúvidas comuns](duvidas.md). Está assumindo agora? Veja o [manual do sucessor](sucessor.md). **Caiu?** [Emergência](emergencia.md).

## O dia

Abra **Hoje**. Há três filas, cada uma na ordem do que mais atrasa o cliente, e cada item abre a tela que o resolve:
**Você decide**; **Peça à sua IA**, com um botão que copia o pedido pronto; e **IA de desenvolvimento**, que diz se vale chamar
agora ou deixar juntar (D-245). Embaixo, quem trabalhou nos últimos 7 dias. Aviso que não atrasa ninguém tem o botão **convivo com isso**: sai da fila, fica numa lista e volta se crescer muito (D-356). A IA conecta em `/mcp`; para corrigir parser, em `/mcp?perfil=parsers`.

| Item | O que é | O que fazer |
|---|---|---|
| Clientes esperando | Pedido acima do que o acesso libera | Encaminhar ou recusar |
| Processo de controle mudou | A página da fonte pode ter mudado | Ver o que sumiu; corrigir o parser ou aceitar o novo |
| Login ou token vencido numa fonte | Nada é capturado ali, e a fila espera sem se perder (D-348) | Renovar na máquina que captura e clicar em retomar |
| Tarefa que um agente devolveu | Ele não conseguiu, e diz por quê | Resolver ou oferecer de novo |
| Formato sem parser | Captura que ninguém entendeu | Corrigir com a IA e aprovar a proposta. Veio errado? Descartar um ou todos; volta por 30 dias (D-275) |
| Captura cortada | Outra fonte mostra andamentos que faltam nesta | Pedir de novo, com um botão |
| Fila sem robô | Há pedido esperando e ninguém passa por aquela fonte há duas horas | Ligar o robô ou capturar na sua máquina |
| Correções do fiscal | Só acrescentam dado, e entram sozinhas em 3 dias | Nada, ou recusar antes ([como](#o-fiscal-de-qualidade-d-324)) |
| Parser trocado lê pior | As primeiras capturas mostraram | Desfazer, com um botão |
| Conflito | Fontes discordam num campo | Decidir; a IA pode sugerir |
| Ficha esperando | O parser novo leria com menos dados | Ver o que sairia, aceitar ou manter |
| Cliente travado | Tirou processos demais da base | Liberar, se for alarme falso ([como](#cliente-travado-d-247)) |
| Programa fora do ritmo | Passa do limite toda hora, ou repete a mesma chamada à toa | Avisar quem cuida dele: o motivo e o conserto estão em **Operação › Saúde** (D-299, D-300) |
| Cliente sem receber o aviso | O mensageiro recusou o endereço ou o token | Ler o motivo e corrigir em **Integração** |
| Configuração arriscada | Algo no `.env` deixa o serviço exposto | Copiar a correção mostrada, ou **convivo com isso** |

## Onde está cada coisa

| Área | Abas |
|---|---|
| **Hoje** | O que fazer · Pedidos (com os [trabalhos para clientes](../examples/trabalho/README.md)) |
| **Processos** | Processos · Novidades (com a agenda) · Acompanhar (manter atualizado, vigias, o que falta e as capturas cortadas) |
| **Clientes** | Acessos (de clientes e de agentes de IA, com “ver como cliente”) · Integração (formato e webhook) |
| **Scripts** | Parsers (com pendências, propostas e regras) · Coletores (com roteiros) |
| **Operação** | Como fazer (as tarefas do dia a dia, em passos) · Saúde (com os problemas anotados, o processo de controle e o que cada acesso usa) · Manutenção (com amostras, auditoria e SQL) |

## Dar acesso a um cliente

Em **Clientes › Acessos**, escolha o tipo, dê o nome e crie: visão geral ou só o que tem a etiqueta dele. O que a base já tem ele
recebe na hora; a captura nova vai direto ou passa por você. O painel entrega o código e o texto pronto para enviar. Dá para revogar e renovar ali mesmo. O sistema do escritório, que só lê: **Software jurídico** ([como ele segue a carteira](cliente.md#a-carteira-no-meu-software)). Software que também manda dados: escolha **Software que contribui**, siga o [README](../README.md#conectar-um-software-como-contribuidor) e veja ou desfaça o que ele mandou embaixo dos tokens.

Relatório para quem contratou você: **Processos › Relatório**, com o CPF ou CNPJ dele e a etiqueta do trabalho. Cada grupo baixa em planilha (D-338). Etiqueta organiza e dá acesso ao mesmo tempo. Se ela já abre a carteira de alguém, etiquetar um processo mostra esse
processo a ele; o serviço diz quantos e pede o seu sim (D-252). Errou? **Auditoria**, abra a ação e **Desfazer**, por 30 dias. Nomes, etiqueta automática de cada acesso e contagem por cliente: [boas práticas](etiquetas.md).

### Cliente travado (D-247)

Quem tira da base mais de 3.000 processos diferentes em 24 horas é travado e recebe o motivo. Quem só chama demais fica lento e volta sozinho. O que já
é da carteira dele não conta. Em **Clientes › Acessos**, **Liberar** recomeça a conta e **Não travar mais este cliente** serve para quem lê a
base em lote por combinação com você. Não reconhece o uso? Deixe travado e revogue o código. Os [limites](api.md#limites) mudam no `.env`.

## Pôr um agente de IA para trabalhar

Em **Clientes › Acessos › Agentes de IA**, dê um nome ao agente e marque o que ele pode (os tipos **Robô de captura**, **Fiscal de qualidade**, **Saúde do serviço** e **IA da equipe** já marcam): cuidar do dia a dia, atender pedidos, enviar dados seus, consertar parsers, conferir a qualidade, cuidar do serviço ou ler os textos. A **IA da equipe** ajuda você: ela cadastra, organiza, corrige processos ligados e anota problemas. Se quiser, limite as fontes e a quantidade por dia. Copie o texto que aparece e ponha na configuração dele.

Os que atendem a fila perguntam qual é a próxima tarefa, fazem e repetem até não haver mais nada. O que não conseguirem volta para **Hoje**, com o motivo. Aprovar parser (salvo onde você ligou a aprovação automática), aceitar perda de dado e dar acesso continuam só com você. A mesma tela mostra o que cada agente entregou e acertou em 30 dias. O que eles acharem de errado fica em **Operação › Saúde › Problemas**, com um botão que leva a lista à IA de desenvolvimento. Consulta que ficou lenta entra ali sozinha.

Quando um tribunal cai, a fonte para e volta sozinha. Quando o login vence, ela espera você. Tela de login, captcha ou página de erro que chegue mesmo assim é descartada sozinha, com o motivo; o que foi descartado aparece na auditoria como `descartar_lixo` (D-249).

### O fiscal de qualidade (D-324)

Crie o acesso com o tipo **Fiscal de qualidade** e ponha o texto que aparece para rodar uma vez por dia, na IA que quiser. Ele compara 10 processos com o original, mede o defeito na base e propõe a correção. No alto de **Agentes de IA** ficam os processos corrigidos sem você, o que não procedia e o que entra sozinho, com um botão que **para a esteira**. O achado errado, feche em Problemas com **Não procede**. O **caderno** mostra o que ele já olhou: corrija para mudar o rumo.

### A IA que cuida do serviço (D-367)

Crie o acesso com o tipo **Saúde do serviço** e ponha o texto que aparece para rodar uma vez por dia. **Sozinha, ela** lê rapidez, disco, cópias, erros e versão, diz a causa provável, anota o problema novo e pede uma cópia do banco ou o teste da de fora. **Com você ficam** rodar o comando que ela traz pronto, atualizar, voltar versão, restaurar, apagar, dar acesso e mudar o `.env`. Ela não vê processo, pessoa nem cliente, e não precisa de SSH: não lhe dê a senha do servidor. Se o serviço cair, ela também não o alcança; para isso serve um [monitor de fora](#alertas).

## Colocar dados

- **Uma pasta do seu computador**: em Agentes de IA, crie um acesso com “Enviar meus dados” e siga o texto que aparece. A IA mostra como ficaria, envia com o seu sim e desfaz se precisar. Passo a passo em [versoes.md](versoes.md).
- **Capturar na sua máquina**, com o seu IP: na pasta ligada, `uv run .datalake/datalake.py capturar` busca o que falta e entrega.
- **Relação de processos** em planilha, CSV ou texto: **Processos › Etiquetar, cadastrar relação**, ou `POST /v1/relacoes`. **Robô**: um POST por página ([api.md](api.md)).
- **Manter atualizado**: em **Acompanhar**, recaptura de tempos em tempos um processo ou uma etiqueta inteira. Sem regra, nada é recapturado nem cobrado ([como](duvidas.md#acompanhar)).
- **Processo novo de um cliente**: em **Acompanhar › Vigiar** ([como](duvidas.md#vigiar)).
- **PDF ou texto da petição**: pela ficha, ou `POST /v1/entidades/{numero}/arquivos`.

## Vigiar as fontes

Escolha **um processo conhecido por fonte** em **Operação › Saúde**. De preferência antigo, público e com muitos andamentos.
Ele é recapturado todo dia, e a primeira captura vira o esperado: confira se ela veio completa. A nota de cada fonte, em
**Scripts › Parsers**, mostra a tendência; o controle avisa no mesmo dia.

O controle depende de um robô que atenda aquela fonte. Sem captura por um dia e meio, ele também avisa.

## Aprovar um parser

A IA propõe, o serviço testa em todos os casos e em capturas reais, sem mudar nada. Em **Parsers › Propostas** você vê o que
melhora e o que se perde, e decide. Ficam guardadas as versões anteriores, para voltar.

**Para não decidir o óbvio**, abra o parser em **Scripts › Parsers** e marque “Aprovar sozinho o que é seguro”. Vale só a
correção que lê mais e não tira nem muda nada em nenhuma captura guardada, com pelo menos cinco para comparar. O resto
continua esperando você. O que entrou assim aparece em **Hoje** por três dias, com o botão de desfazer.

**Depois de toda troca**, o serviço compara as primeiras capturas que chegam com o que o parser anterior leria delas. Piorou?
A que entrou sozinha é desfeita sozinha, e aquele parser para de aprovar até você religar. A que você aprovou vira aviso.

O passo a passo de quem conserta, investiga uma ficha ou manda acervo antigo está no [guia do agente](agentes.md).

## O servidor

### Instalar

```bash
git clone https://github.com/nailtongomes/mcp-datalake-processos /opt/datalake
cd /opt/datalake/deploy && cp .env.example .env
```

Preencha os tokens (24 caracteres ou mais; um `curador@nome` por pessoa) e `DATALAKE_DOMINIO`, crie o volume da base, confira e suba:

```bash
docker volume create datalake_datalake-data
docker compose -f compose.producao.yaml run --rm datalake verificar-config
docker compose -f compose.producao.yaml --profile https up -d
```

**Caddy e túnel (D-246).** O limite de quem não tem código é por endereço, e quem diz o endereço é o Caddy, com o
[Caddyfile](../deploy/Caddyfile) deste repositório. Seu Caddy atende outros sites? Copie o bloco `servers`, no topo, e o `header_up`, no site
do datalake. **Com o túnel da Cloudflare, feche as portas 80 e 443 para fora.** Se o endereço chegar errado, **Hoje** mostra qual chegou e o que copiar. Reinicie o Caddy depois.

### Atualizar

A versão nova só entra quando você quiser. Leia as [notas](versoes.md) e rode:

```bash
/opt/datalake/deploy/atualizar.sh
```

Ele faz o backup, baixa a imagem, troca e confere. Se algo falhar, volta sozinho. Notou um problema dias depois? `deploy/voltar.sh 0.54.0` volta a essa versão com o que chegou nesse
tempo (D-297). As fichas são refeitas com o serviço no ar; se a versão as piorar, ela para e pergunta em **Hoje** (D-298). A linha **Banco:** das notas diz se a versão muda o banco:
nesse caso ela muda uma cópia, e precisa haver no disco duas vezes o tamanho dele (D-294).

**Quer testar antes, na sua base?** Com `/opt/datalake/deploy/atualizar.sh --ensaiar`, a versão nova sobe primeiro sobre uma cópia, relê o que tiver de reler e compara todas as fichas. Se algo se perder, nada é trocado. Leva de um a poucos minutos, com a produção no ar, e pede livres quatro vezes o tamanho do banco mais 1 GB (D-368).

### Todo mês (D-244)

1. **Atualize** a VPS com o comando acima e veja se **Hoje** e **Saúde** estão sem aviso.
2. **Bibliotecas:** o GitHub abre um PR com as versões novas. CI verde, faça o merge.
3. **Parsers:** gere o link em **Operação › Manutenção › Amostras** e mande à IA de desenvolvimento. Ela confere se algo deixou
   de ser lido e lê os problemas anotados.
4. **Uso:** mande também o que **Saúde** mostra como nunca chamado. Depois de um mês contado, o que ninguém usa pode sair.

Fora disso, mexa só se algo quebrar ou um cliente pedir.

### Restaurar

O backup local é diário, em `/data/backups`. O comando escolhe a última cópia boa, recusa com o serviço no ar, mostra o que se perde e pergunta (D-255, D-258). Para outra data, escreva o arquivo no fim da linha. O banco cresceu? `datalake compactar` o encolhe (D-210). O processo parado há 180 dias fica na [base auxiliar](duvidas.md#base-auxiliar), com cópia própria (D-303).

```bash
docker compose -f compose.producao.yaml stop datalake
docker compose -f compose.producao.yaml run --rm datalake restaurar
docker compose -f compose.producao.yaml up -d datalake
```

### Backup fora da VPS (D-138)

Todo dia o serviço manda uma cópia **cifrada** do banco, dos scripts aprovados e das capturas antigas para
um armazenamento compatível com S3. Uma vez por semana ele baixa a cópia mais nova e confere se ela abre. No Cloudflare R2:

1. Crie um bucket privado, só para isto.
2. Em **R2 → Manage API tokens**, crie um token com **Object Read & Write**, restrito a esse bucket. Anote
   o Access Key ID, o Secret Access Key e o endereço S3 da conta.
3. Gere a senha da cifra e **guarde-a também fora da VPS**, num gerenciador de senhas. Sem ela ninguém
   abre a cópia, nem você:

```bash
openssl rand -base64 32
```

4. Preencha os cinco `DATALAKE_BACKUP_...` do `.env`, suba de novo e faça o primeiro envio e o teste:

```bash
docker compose -f compose.producao.yaml up -d
docker compose -f compose.producao.yaml exec datalake datalake backup-remoto enviar
docker compose -f compose.producao.yaml exec datalake datalake backup-remoto testar
```

Ficam as cópias dos últimos 14 dias e a última de cada mês por 12 meses. Se um envio ou um teste falhar,
aparece na telemetria. Contra invasão da VPS, ligue também um **bucket lock** no R2 com prazo menor que a
retenção (por exemplo, 7 dias): nem a chave da VPS apaga antes disso.

Para voltar a um dia anterior na mesma VPS, pare o serviço, rode o `restaurar` acima com o nome que
`backup-remoto listar` mostra, e suba de novo. Perdeu a VPS? Numa nova, com o mesmo `.env`:

```bash
docker compose -f compose.producao.yaml run --rm datalake backup-remoto restaurar
docker compose -f compose.producao.yaml up -d
```

### Webhook dos clientes (D-212)

Crie no [mensageiro](https://github.com/nailtongomes/mensageiro) uma aplicação com token de publicador, preencha
`DATALAKE_MENSAGEIRO_URL` e `DATALAKE_MENSAGEIRO_TOKEN` no `.env` e suba de novo. Os endereços ficam em **Clientes › Integração**.
Remessa não gera aviso; antes de outra carga grande, pause ali. Entrega que falhou aparece no painel do mensageiro.

### Alertas

Com `DATALAKE_AVISO_URL` no `.env`, o serviço chama esse endereço quando a leitura para, o backup atrasa, o disco enche ou a base estraga, uma vez por dia cada. Sai pelo mensageiro acima (D-260). Ele não avisa a própria queda: para isso, aponte um monitor para `https://SEU-ENDERECO/v1/telemetria?falhar=true` (503 é crítico; [exemplos](../examples/monitor/README.md)).
