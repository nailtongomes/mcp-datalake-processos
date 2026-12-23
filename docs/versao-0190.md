# Versão 0.19.0 • Menos ferramentas, nota por fonte

Decisões: D-161 a D-163.

## Nota por fonte

Cada fonte recebe uma nota de 0 a 10: quanto do que ela manda é entendido e quanto da ficha isso preenche. A nota é
comparada com a do período anterior. Se um site muda e um campo some, a fonte aparece como "piorou", com o porquê:
"valor da causa: 0%, eram 100%".

| Onde | Como |
| --- | --- |
| Painel | **Scripts › Parsers**, "Nota por fonte" |
| Fila do dia | "Fontes que passaram a preencher menos da ficha" |
| API | `GET /v1/qualidade/fontes?dias=30`, com `fonte` |
| MCP | `ver_operacao(visao="notas")` |

O que a fonte nunca informou aparece como "nunca traz" e não tira ponto.

## Menos ferramentas para a IA da equipe

Eram 100; são 81. O cliente continua com as mesmas do dia a dia. Quem chamar um nome antigo recebe o novo na resposta.

| Antes | Agora |
| --- | --- |
| `resumo_operacional`, `diagnostico_operacional`, `resumo_plantao`, `listar_falhas`, `falhas_similares`, `monitorar_falhas`, `radar_parsers`, `relatorios_radar` | `ver_operacao(visao=...)` |
| `fichas_processos` | `ficha_processo(numero=[...])` |
| `arquivos_processo` | `documentos_processo` |
| `colunas_disponiveis` | `contar_processos()` |
| `esquema_sql` | `consultar_sql()` |
| `acompanhar_sinal` | `listar_sinais(sinal_id=...)` |
| `resolver_conflito`, `resolver_conflitos_em_lote` | `resolver_conflitos` (`valor_novo=true` para um valor que nenhuma fonte informou) |
| `revogar_compartilhamento` | `alterar_compartilhamento(codigo, revogar=true)` |
| `reanalisar_processo`, `reanalisar_defasadas` | `reanalisar(numero=...)` ou `reanalisar(defasadas=true)` |
| `reverter_parser` | `decidir_proposta(acao="reverter")` |
| `historico_script` | `consultar_script(nome, versoes=true)` |
| `consultar_referencia` | `listar_referencias(id=...)` |
| `pacote_reparo` | `preparar_reparo(script=...)` |

`GET /v1/operacao/plantao` diz a próxima ação com esses nomes: `listar_sinais`, `preparar_reparo` e `ver_operacao`.

## Código por assunto

`api/app.py` e `ui.html` foram divididos em `api/rotas/` e `api/ui/`. Endereços, respostas e telas são os mesmos.

## Atualização

- Não há migração: basta trocar a imagem, e dá para voltar à 0.18.0 da mesma forma.
- Quem vem da 0.17.0 ou anterior passa pela migração da 0.18.0. Faça um backup antes e leia as
  [notas da 0.18.0](versao-0180.md).
- Automação própria que chama uma ferramenta antiga pelo nome precisa trocar o nome.
