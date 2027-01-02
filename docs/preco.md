# Cobrar pelo serviço

Para quem quer vender o acesso à base e os pedidos. O serviço conta; quem cobra é você, por fora: ele não guarda preço nem cartão (D-236).

## Como cobrar um cliente

Três coisas custam trabalho, e é por elas que se cobra. Pergunta à API não entra na conta: o cliente não sabe prever quantas vai fazer, e deixaria de consultar.

| O que se cobra | Por quê | Onde está o número |
|---|---|---|
| Processo na carteira, por mês | Guardar, juntar as fontes e avisar | `GET /v1/etiquetas`, na etiqueta do cliente |
| Alvo vigiado (OAB, CPF, CNPJ ou nome), por mês | Uma busca recorrente, com a frequência combinada | **Processos › Acompanhar › Vigiar** |
| Peça pedida e entregue: inicial ou cópia integral | É a captura mais cara | `GET /v1/solicitacoes` |

O jeito mais simples é um plano com franquia das três e um preço para o que passar. **Avise em 80% da franquia e só cobre o que passar se o cliente autorizou.** Fatura
surpresa custa o cliente.

O serviço avulso (um acervo, uma planilha de análise) tem preço próprio, por entrega.

## Quanto cada cliente usou

No fechamento do mês:

1. `GET /v1/etiquetas`: quantos processos a etiqueta dele tem. É a foto do dia, então guarde o número. Some só as que abrem a carteira dele.
2. `GET /v1/solicitacoes`: o que pediu e o que foi entregue. O que não deu certo não se cobra.
3. As vigias dele, com a frequência de cada uma.

**Operação › Saúde** mostra o que cada acesso chamou em 30 dias. Serve para ver quem parou de usar antes de ele cancelar, e não para cobrar. Os cuidados da conta
estão em [etiquetas](etiquetas.md#se-um-dia-for-cobrar).

## Antes de vender

- **Confira os termos de cada fonte.** Algumas APIs, públicas ou privadas, não deixam revender o dado. Cobre pelo trabalho de organizar e acompanhar, e pergunte à fonte na dúvida.
- **Combine por escrito** o que a captura não promete: tribunal fora do ar, segredo de justiça e peça que o sistema não mostra.
- **Diga que a base é compartilhada**, como no texto do [README](../README.md#conectar-um-software-como-contribuidor).

## Testar o preço sem programar nada

Ofereça a três clientes por 30 dias, com cobrança manual. Anote o tempo que cada pedido tomou. Dois pagaram, e sobrou mais da metade depois do seu tempo e das fontes? O preço se
sustenta. Automatizar a cobrança só compensa com uns cinco pagantes. Aí o primeiro passo é o extrato mensal por cliente, e não o cartão.
