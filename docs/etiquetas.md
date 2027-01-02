# Etiquetas e acessos: boas práticas

Para quem dá acesso à base. A regra que explica o resto: **a ficha é uma só, e a etiqueta diz quem vê o processo.** O que um robô ou um
parceiro trouxe serve a todos os que têm aquele processo na carteira.

## Como um processo chega a um cliente

| O que aconteceu | O que o cliente ganha |
|---|---|
| Pediu um processo que a base **já tem** | A ficha na hora e a etiqueta dele. Nenhum robô é ocupado, mesmo com pedidos **com revisão** |
| Pediu captura nova, com pedidos **diretos** | O pedido vai ao robô e a etiqueta entra logo |
| Pediu captura nova, **com revisão** | Espera você. **Liberar** põe a etiqueta |
| O software dele mandou páginas | A ficha completa e a etiqueta |
| Você ou um robô dedicado etiquetou | Passa a ver o processo |
| O processo está em **segredo de justiça** | Nada, até você aprovar |

Dois casos fogem da primeira linha. Número que só apareceu numa busca não é ficha: segue como captura nova. Cliente com mais de uma
etiqueta precisa dizer em qual quer o processo; sem isso, o pedido com revisão espera você.

O pedido que a base já atende também conta no limite do dia (`DATALAKE_SOLICITACOES_DIRETAS_POR_DIA`, 100). É o que impede um cliente de
baixar a base inteira número por número.

## Nomes

| Prefixo | Para quê | Exemplo |
|---|---|---|
| `cliente_` | A carteira de um cliente. O serviço cria sozinho | `cliente_acme` |
| `parceiro_` | De que software ou parceiro veio | `parceiro_gestor` |
| `projeto_` | Um trabalho seu, com começo e fim. [Abrir um trabalho](../examples/trabalho/README.md) cria sozinho | `projeto_execucoes_2027` |

Robô que atende todo mundo pode ter uma etiqueta genérica, como `monitoramento`, ou nenhuma. Ela é interna: não abre nada a ninguém e o
cliente não a vê.

## Etiqueta automática do acesso

Fica no próprio acesso e marca o que ele **manda ou pede** daí em diante. Serve para três casos:

- **Visão geral:** o cliente vê a base inteira, e a etiqueta separa o que ele usou.
- **Dois softwares do mesmo cliente:** um acesso para cada um, com etiquetas diferentes, na mesma carteira.
- **Robô ou IA da equipe:** tudo o que ele trouxer sai marcado. Se a etiqueta abre a carteira de um cliente, o painel avisa quem passa
  a ver.

Em **Clientes › Acessos**, ela está em **Mais opções** e no botão **Etiqueta** de cada acesso. Na API, é `etiqueta_automatica` em
`POST /v1/compartilhamentos` e `PATCH /v1/compartilhamentos/{codigo}`; vazia, tira. Trocar não mexe no que já foi marcado.

## O que fazer e o que evitar

- **Um acesso por software.** Um código usado por dois não diz quem mandou o quê, e revogar um derruba o outro.
- **Um cliente, uma carteira.** Crie a segunda etiqueta só se ele precisar separar os processos.
- **Não use a etiqueta de um cliente para organizar o seu trabalho.** Ela dá acesso. Para organizar, `projeto_`.
- **Etiqueta não esconde parte da ficha.** Dois clientes no mesmo processo veem a mesma ficha, com o que cada um trouxe. O que não pode
  ser compartilhado não deve entrar na base.
- **Leia o número antes de confirmar.** O serviço diz quantos processos o cliente passa a ver. Errou? A **Auditoria** desfaz por 30 dias (D-253).
- **Avise nos termos de uso** que a base é compartilhada. Há um texto pronto no [README](../README.md#conectar-um-software-como-contribuidor).

## Remover um cliente

1. **Clientes › Acessos › Revogar**, em cada acesso dele. Ele para de ver na hora, e as vigias dele param sozinhas (D-357).
2. Apague a regra dele em **Processos › Acompanhar › Manter atualizado**, se houver. Ela não depende do acesso.
3. Guarde o número do fechamento e tire a etiqueta dele. Enquanto ela existir, continua contando processo.

As fichas ficam: servem a outros clientes e a você. Dois clientes no mesmo processo, ou vigiando o mesmo CPF? O outro não percebe nada.

## Segredo de justiça

Processo em segredo nunca abre sozinho, nem para quem o pediu: o pedido espera você em **Hoje**, e contribuição de software não o põe na carteira de ninguém. Confira se o
cliente é parte ou representa uma antes de liberar. Passou a correr em segredo depois? Tire a etiqueta ou [retire o processo](duvidas.md#mandei-errado).

## Se um dia for cobrar

`GET /v1/etiquetas` diz quantos processos cada etiqueta tem e que clientes a veem. É uma etiqueta por cliente e processo: pedir de novo
não conta duas vezes, e o mesmo processo em dois clientes conta uma vez em cada um. Para ser uma medida justa, lembre:

- **É a foto de hoje, não o mês.** Etiqueta tirada some da conta. Guarde o número no fechamento.
- **Conta também o que não deu certo:** o número pedido direto é etiquetado antes de a captura chegar.
- **Conta o que você etiquetou para ele**, e não só o que ele pediu. Os pedidos, um a um, estão em `GET /v1/solicitacoes`.
- **Visão geral sem etiqueta automática não aparece.** Ponha uma ao criar o acesso.
- **Some só as que abrem a carteira do cliente**, no campo `clientes` da resposta. As de parceiro e de projeto contariam o mesmo
  processo outra vez.
