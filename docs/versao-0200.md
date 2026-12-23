# Versão 0.20.0 • Formato do cliente por exemplo, IA com menos trabalho

Decisões: D-164 a D-169.

## O cliente recebe os dados com os nomes dele

Basta **um processo preenchido como o sistema dele usa**: um objeto JSON, ou o cabeçalho e uma linha da planilha. O serviço
compara com a ficha e monta o de para: nomes, códigos (`ativo` → `A`), datas e valores à brasileira, listas dentro de listas.

| Onde | Como |
| --- | --- |
| Painel | **Clientes › Formato** (o cliente vê a mesma tela na área dele) |
| MCP | `definir_formato(exemplo={...})`; corrija com `de_para`, grave com `aplicar=true` |
| API | `PUT /v1/modelo` com `exemplo` ou `de_para` |
| Planilha | `GET /v1/analises/fichas?formato=modelo_csv` |

A resposta mostra o que conferir e o que sairia diferente do exemplo. O JSON Schema de antes continua aceito.

**Saíram os adaptadores em Python**, que ninguém usava: cinco ferramentas do MCP e as rotas `/v1/adaptadores`. Quem chamar
o nome antigo recebe o novo na resposta.

## A IA da equipe começa mais leve

Em `/mcp`, sem perfil, a IA e o curador recebem a curadoria do dia, com a captura na máquina local: 49 ferramentas em vez de
81, com cerca de 30% menos contexto por conversa. Para corrigir parser, conecte em `/mcp?perfil=parsers`; para ver tudo,
`/mcp?perfil=completo`.

## A IA de fora recebe a pergunta pronta

`casos_para_ia` traz cada pergunta com os valores aceitos e os trechos do processo que falam dela. Nas amostras, isso ocupou
de 5 a 20 vezes menos que o texto inteiro. Se não havia o que dizer, `sem_achados=true` tira o processo da fila.
Na API: `GET /v1/classificacoes/pendentes?trechos=true`.

## O que a IA repete vira regra

Quando ela lê o mesmo indicador do mesmo jeito em três ou mais processos, a fila do dia avisa. O serviço monta a regra e a
testa nesses casos; você vê o efeito na base e aprova em **Scripts › Regras**. A partir daí, a IA não é mais necessária ali.

## Releitura sem alarme falso

O mesmo andamento, trazido duas vezes pela fonte no mesmo segundo, não segura mais a ficha esperando o curador.

## Desenvolvimento

`PROCESSOS=4 ./verificar.sh testes 1/4` usa os núcleos da máquina. A suíte roda em menos tempo, com os mesmos testes.

## Atualização

- **Há migração** (0019: sai a tabela de adaptadores). Ela roda sozinha ao subir. A 0.19.0 não abre um
  banco já migrado: faça um backup antes, para poder voltar.
- As fichas são refeitas ao subir, em segundo plano.
- Quem vem da 0.15.0 ou anterior pode ir direto para a 0.20.0: as migrações rodam em ordem. Leia também as notas da
  [0.16.0](versao-0160.md) à [0.19.0](versao-0190.md).
- Agente da equipe que usa ferramenta de parser precisa trocar o endereço para `/mcp?perfil=parsers` ou
  `/mcp?perfil=completo`.
