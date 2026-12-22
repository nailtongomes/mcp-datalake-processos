# Versão 0.8.0 • Uma pessoa, um registro

Resolve a [issue 57](https://github.com/nailtongomes/mcp-datalake-processos/issues/57). Decisão:
D-109.

## Correções

- **Advogado com OAB em mais de uma UF** aparece uma vez em `buscar_pessoa`, com todas as inscrições.
  Qualquer uma acha a pessoa e traz os processos de todas.
- **Documento igual com rótulo diferente** (PJe com "Petição (Petição inicial)", PDPJ com
  `inicial.pdf`) não abre mais divergência. Fica o rótulo que diz mais; o arquivo vai para
  `nome_arquivo`.
- **Aviso de captura parcial** some quando chega a captura completa. Antes ficava para sempre.
- **`datalake ingerir`** não troca mais CRLF por LF. O bruto é guardado como chega.

## Para operar

| Quero | Como |
| --- | --- |
| Saber se um script local cobre o que a biblioteca já faz | `aviso` em `/health`; detalhes em `situacao_do_servico` |
| Ver o que mudaria ao reprocessar | `reanalisar_defasadas(script=..., fonte=...)` ou `datalake reanalisar --fonte pje --tudo` |
| Gravar o reprocessamento | o mesmo, com `aplicar=true` ou `--aplicar` (curador) |
| Contar capturas incompletas | `capturas_parciais` em `resumo_operacional` |
| Listar capturas incompletas | `buscar_processos(apenas_parciais=true)` |

A ficha mostra a chegada, marcada como "estimado", quando o robô não informa a data da captura.

## Atualização

- Faça o backup antes. A migração 0011 acrescenta uma coluna anulável em `vinculos`.
- A primeira subida recalcula todas as fichas, uma vez. O serviço só responde depois disso.
- Para tirar o aviso parcial das fichas antigas, rode `datalake reanalisar --script pje_autos_html
  --tudo` e, se a simulação estiver certa, repita com `--aplicar`.
- Quem consulta `partes` por SQL: a OAB suplementar saiu das linhas e está em `outras_oabs`.
- Nenhum token muda de permissão.
- Voltar à versão anterior: restaure o backup de antes da atualização junto com a imagem anterior.
