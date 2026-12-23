# Versão 0.16.0 • Dado correto e em dia

Decisões: D-145 a D-150. Resolve a [issue 72](https://github.com/nailtongomes/mcp-datalake-processos/issues/72).

## As fichas se atualizam quando o parser melhora

Ao subir esta versão, as fichas lidas por parsers antigos são relidas em segundo plano. O que só acrescenta
ou corrige é gravado. Se a leitura nova fosse tirar algum dado, a ficha fica como está e aparece em **Hoje**:
você vê o que sairia e decide uma vez para todas, aceitando ou mantendo.

| Onde | Como |
| --- | --- |
| Painel | **Hoje → ver o que sai** |
| MCP | `fichas_em_espera` |
| API | `GET` e `POST /v1/reanalises/em-espera` |

Para desligar: `DATALAKE_RELER_FICHAS=false`.

## Aprovar um script que limpa

Um script que remove duplicata ou falso positivo ficava bloqueado por "perder" dado. Agora a proposta mostra o
que deixa de vir, e o curador pode aprovar aceitando a perda, com motivo. Se houver qualquer outro bloqueio, ela
continua impedida.

## Fase do processo

Toda ficha com andamentos traz a **fase**: Conhecimento, Recursal, Cumprimento de Sentença, Acordo ou
Arquivado. Dá para filtrar no painel, na API (`?fase=recursal`), no MCP (`buscar_processos`) e no SQL.

Processo desarquivado ou com o fim da suspensão deixa de aparecer como arquivado ou suspenso.

## O que os parsers passaram a acertar

- **eproc e PJe:** voltam a ler tribunal, comarca, assuntos, valor da causa, sigilo, gratuidade, tutela e o
  papel das partes. No eproc, o andamento de petição e procuração sai inteiro, com o nome de quem juntou.
- **DJEN:** advogado não aparece mais como parte, e texto de uma letra só é descartado.
- **PDPJ:** processo que migrou do PJe para o eproc não traz mais andamentos em dobro.
- **Comarca:** "Comarca da Capital" e "Capital" deixam de ser conflito.
- **Valor em execução:** proposta de quitação e débito em conta não contam mais.

## Muda para quem consome

- O marco **acordo homologado** saiu de dentro de "sentença". Quem filtra por sentença não o recebe mais.
- `justica_gratuita` e `tutela_liminar` vindas da capa indicam a marca do sistema, que existe desde o pedido.
  Para a tutela decidida, use o indicador `liminar`. Gratuidade ainda não tem indicador: leia os andamentos.

## Atualização

- Há uma migração (`0017`), que só cria uma tabela. Ela roda ao subir.
- Se você trocou a regra `valor_execucao` na produção, volte ao pacote em **Scripts → Regras**: a regra nova já
  vem nele, e a sua continuaria valendo por cima.
- Os parsers locais que esta versão supera aparecem em **Hoje**. Podem ser arquivados.
- Voltar à versão anterior: restaure o backup junto com a imagem anterior.
