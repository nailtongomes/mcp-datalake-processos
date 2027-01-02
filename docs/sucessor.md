# Manual do sucessor

Para quem vai assumir o serviço, ou cuidar dele por uns dias. O trabalho de rotina está no [guia do curador](curador.md). Aqui
está o que não se percebe olhando a tela, e o que fazer quando algo dá errado.

## O serviço em um minuto

Robôs, planilhas e softwares mandam dados de processos. O serviço junta tudo numa **ficha por processo**. Uma **etiqueta** diz que cliente
vê cada processo. IAs de fora ajudam a organizar e a consertar; **aprovar, dar acesso e apagar é com o curador**, que é você.

## Primeiro dia

1. **Peça um acesso só seu.** Comece como `supervisor@seu-nome`: ele abre a tela de acompanhamento e consulta tudo, sem mudar nada. Depois de
   umas semanas, troque por `curador@seu-nome`. Nunca use o código de outra pessoa: a auditoria diz quem fez pelo código (D-254).
2. **Veja estas telas junto com quem sai**, que só o curador abre: **Hoje**, com as três filas e o que foi apagado na semana; e
   **Clientes › Acessos**, com o que cada cliente enxerga. É nesta que um clique mostra dados a alguém.
3. **Confira se há backup.** Em **Operação › Saúde** não pode haver aviso de backup, e as duas listas abaixo devem ter cópia de hoje ou de ontem.
   A de fora está desligada? Ligue antes de qualquer outra coisa ([como](curador.md#backup-fora-da-vps-d-138)).

```bash
docker compose -f compose.producao.yaml exec datalake ls -lh /data/backups
```

```bash
docker compose -f compose.producao.yaml exec datalake datalake backup-remoto listar
```

4. **Ensaie uma volta.** Isto sobe uma cópia do último backup e a compara com o que há, sem tocar na produção:

```bash
docker compose -f compose.producao.yaml run --rm datalake ensaiar
```

Ao atualizar, `deploy/atualizar.sh --ensaiar` faz isso com a versão nova antes de trocar.

## O que nunca fazer

| Não faça | Por quê |
|---|---|
| Pôr a etiqueta de um cliente para organizar o seu trabalho | Ela mostra o processo a ele. Para organizar, use `projeto_` ([etiquetas](etiquetas.md)) |
| Confirmar um aviso sem ler o número | “Acme passa a ver 12 processos” é o que vai acontecer, na hora |
| Apagar a pasta ou o volume `datalake_datalake-data` | É a base inteira, com os backups locais dentro |
| Mudar prazo ou limite no `.env` sem ler a linha de cima | `DATALAKE_RETENCAO_BRUTO_SECONDS` é em segundos. Abaixo de 7 dias o serviço não sobe |
| Perder a senha da cópia de fora | Sem `DATALAKE_BACKUP_SENHA` ninguém abre a cópia, nem você |
| Dar o código de curador a uma IA | Ela tem o acesso dela, em **Agentes de IA**, que não aprova, não dá acesso e não tira etiqueta de cliente |
| Mandar código de acesso por chat ou e-mail aberto | Quem tem o código entra. Vazou? Revogue e crie outro |
| Mexer direto no banco, com o SQLite | O serviço pode estar gravando, e a ficha é refeita a partir das capturas |
| Ajustar o resultado esperado de um teste para ele passar | Ele é o caso que alguém conferiu à mão |

## Errei, e agora?

Respire: quase tudo tem volta. **Não tente consertar por cima.** Ache a linha do que aconteceu:

| O que aconteceu | O que fazer |
|---|---|
| Mostrei processo ao cliente errado, ou tirei uma etiqueta | **Operação › Manutenção › Auditoria**, abra a ação e clique em **Desfazer**. Vale por 30 dias (D-253) |
| Dei a visão errada a um cliente | O mesmo: a ação se chama `visao` |
| Criei um acesso para a pessoa errada | **Clientes › Acessos › Revogar**. Para de valer na hora |
| Aprovei um parser que lê pior | **Scripts › Parsers**, abra a proposta aprovada, escreva o motivo e clique em **Desfazer**. As fichas são relidas |
| Decidi um conflito errado | Na ficha, no campo, **desfazer resolução**: ele volta ao que as fontes dizem |
| Descartei uma pendência que era boa | **Auditoria**, abra a ação `descartar` e clique em **Desfazer**. Vale por 30 dias |
| Mandei um arquivo errado | Pendência se descarta; se já virou ficha, abra o processo e **tirar este arquivo** ([como](duvidas.md#mandei-errado)) |
| Mandei uma pasta errada | Desfaça a remessa, em **Agentes de IA** ou embaixo dos tokens do cliente. Isto **não tem volta** |
| Desfiz a remessa errada | Mande de novo. Se tirou 500 processos ou mais, o serviço guardou antes uma cópia do banco, com `antes` no nome |
| Um cliente foi travado à toa | **Clientes › Acessos › Liberar** |
| O serviço não sobe depois de mexer no `.env` | Rode `verificar-config`, abaixo: ele diz a linha e o valor aceito |
| A versão nova quebrou | O `atualizar.sh` volta sozinho. Notou depois, até dias depois? [Volte a versão](curador.md#atualizar), sem perder o que chegou |
| A versão nova não sobe e diz que perderia dado | O banco não foi tocado. Rode o comando que ela mostra, para voltar à versão de antes, e mande a mensagem à IA de desenvolvimento |
| O serviço não sobe, e o log diz que a base sumiu ou está com defeito | Rode o [`restaurar`](curador.md#restaurar) sem nome de arquivo: ele escolhe a última cópia boa e pergunta antes |
| **Hoje** diz que a base auxiliar não abre | O resto funciona. Reinicie: o serviço repõe o arquivo pela cópia. Não resolveu? Rode `restaurar-remoto`, se houver cópia fora |
| **Hoje** diz que há arquivo de parser com defeito | O resto funciona. Em **Scripts › Parsers**, arquive o arquivo ou peça a correção à IA de desenvolvimento |
| Perdi o servidor | Servidor novo, o `.env` guardado e a [cópia de fora](curador.md#backup-fora-da-vps-d-138) |

```bash
docker compose -f compose.producao.yaml run --rm datalake verificar-config
```

**Restaurar é o último recurso.** Volta a base inteira a uma data, e perde o que chegou depois. O comando recusa com o serviço no ar, mostra
quantas capturas se perdem, pede que você escreva RESTAURAR e guarda o banco de agora ao lado, com a data no nome. O [passo a
passo](curador.md#restaurar) está no guia. Quando tiver certeza de que não precisa mais dele, apague o arquivo guardado: ele ocupa tanto quanto o banco.

**Suspeita de código vazado?** Revogue o acesso em **Clientes › Acessos**. Se é um código do `.env` (curador, IA, robô), troque a linha e suba
de novo: os outros continuam valendo. Depois veja na Auditoria o que ele fez.

## O que não tem volta

Desfazer remessa ou contribuição, tirar um arquivo da ficha, retirar um processo (só o número se libera), apagar contato ou anotação, remover o formato ou o webhook de um cliente, e revogar um acesso (cria-se outro,
com outro código). **Hoje** mostra as da semana, com o nome de quem fez. As duas primeiras pedem o nome escrito no painel.

## Uma pessoa pediu para excluir os dados dela (LGPD)

Nem todo pedido obriga a apagar: processo público pode ter outra base legal. Responda no prazo, anote a decisão e, na dúvida, pergunte ao jurídico antes.

1. Procure pelo CPF em **Processos**, para saber em quais ela aparece.
2. Telefone, e-mail e endereço: `DELETE /v1/pessoas/{cpf}/contatos` apaga todos, com o código de curador.
3. O processo inteiro: abra a ficha e clique em **Retirar da base**. O número fica bloqueado, e robô nenhum o traz de volta.

Diga a ela o que fica: o registro de quem apagou, as planilhas já entregues a clientes e as cópias de segurança, até vencerem.

## Proteções que ficam fora do serviço

Só o dono das contas liga. Confira se estão ligadas:

- **GitHub, `main` protegida:** em **Settings › Rules**, exija PR e CI verde. Sem isso, um engano vai direto para a próxima versão.
- **R2, bucket lock:** com prazo menor que a retenção, por exemplo 7 dias. Nem quem invadir o servidor apaga a cópia.
- **Senha da cópia fora do servidor,** num gerenciador que mais alguém abre.
- **Verificação em duas etapas** no GitHub, na hospedagem e na Cloudflare.

## O que passar adiante

Quem sai preenche isto com quem entra. **Anote onde está, nunca a senha.**

| O quê | Onde está | Quem mais abre |
|---|---|---|
| Servidor (hospedagem e acesso SSH) | | |
| Arquivo `.env` da produção | | |
| Senha da cópia de fora | | |
| Conta da Cloudflare (domínio, túnel e R2) | | |
| Conta do GitHub, dona do repositório | | |
| Mensageiro, que entrega os webhooks | | |
| Máquinas dos robôs e os logins dos tribunais | | |
| Clientes: contato de cada um e o que foi combinado | | |

A passagem, em quatro passos:

1. Quem entra recebe `supervisor@nome` e acompanha por duas semanas.
2. Recebe `curador@nome` e faz a rotina com quem sai por perto.
3. Faz sozinho uma atualização e um ensaio de restauração.
4. Tire do `.env` o código de quem saiu e suba de novo. Só ele deixa de entrar. Troque também a senha das contas que os dois usavam.

## Chamar ajuda

Problema de dado ou de parser: a IA de desenvolvimento, pelo botão em **Hoje**. Ela lê o [CLAUDE.md](../CLAUDE.md) e o
[resumo das decisões](resumo-decisoes.md), propõe um PR e espera você. Leia também o resumo antes de pedir uma mudança grande: o motivo de cada
regra está lá, e o que já foi recusado está em [recusadas.md](recusadas.md).
