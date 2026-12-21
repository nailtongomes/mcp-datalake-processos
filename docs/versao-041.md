# Versão 0.4.1

Correções da [issue #47](https://github.com/nailtongomes/mcp-datalake-processos/issues/47).
Não há nova migração nem alteração na durabilidade do SQLite.

## Contrato de entrada e operação

- A API limita o JSON a 64 níveis de objetos e listas, incluindo o envelope.
  O HTTP 422 indica excesso de profundidade. Colchetes e chaves dentro de
  strings não contam. Para capturas que são JSON textual, o limite também
  vale para o conteúdo. Em `/v1/brutos:lote`, um envelope válido com uma
  captura textual profunda retorna `invalido` para esse item e preserva os
  demais. Um envelope profundo é rejeitado por inteiro.
- `acompanhar_lote` exige de 1 a 500 IDs. Consulte `isError` e `next_action`
  no resultado MCP. Divida listas maiores antes de reenviar.
- Para tokens de amostras, `tools/list` acompanha `minhas_capacidades`.
  Os demais perfis mantêm a listagem geral. A API verifica as permissões
  em cada execução.
- Quando a vaga de avaliação está ocupada, `POST /v1/testes/script` responde
  HTTP 409 com `Retry-After: 2`. O agente deve aguardar pelo menos dois
  segundos antes de repetir o ensaio. Limite as tentativas. Outros conflitos
  podem exigir intervenção. O serviço não repete a operação automaticamente.

## Descarte opcional de páginas de erro

O padrão mantém a triagem manual. Para habilitar o filtro, configure pares
exatos de fonte e tipo no ambiente do serviço e recrie o contêiner.
Exemplo para uma única fonte.

```dotenv
DATALAKE_DESCARTAR_RUIDO_HTML=tjrn-pje-1g:capa
```

Separe pares por vírgula. O filtro atua na classificação de HTML de até
2.048 bytes, fora do acervo histórico, quando o resultado seria `sem_script`
ou `implausivel`. O texto visível do corpo precisa coincidir por inteiro com
uma mensagem de `x-ruido-html` do schema. Na ausência de texto no corpo,
usa-se o título. Uma página válida não é descartada só por ser curta.

A captura recebe o estado `descartado`. A auditoria registra o ID, a fonte,
o tipo e o motivo na mesma transação, sem copiar o HTML. Confira
`GET /v1/auditoria?acao=descartar_ruido_html` com supervisor ou curador.
O corpo fica sujeito à retenção normal de descartados. Remover a configuração
e recriar o contêiner desativa a regra para as próximas classificações.
Isso não desfaz descartes anteriores nem limpa pendências retroativamente.

## Validação e oportunidades

A suíte cobre profundidade, escapes, lotes, limites MCP, escopo de amostras,
descarte, preservação da ficha, acervo e contenção. O CI testa duas rejeições
e a prontidão na mesma conexão TCP da imagem. Em uma rodada local com 100
requisições simultâneas, 50 entradas profundas retornaram 422 e 50 consultas
a `/ready` retornaram 200.

Ainda falta repetir a carga sustentada da issue em ambiente comparável.
Na próxima medição, separar o tempo de espera pela escrita do tempo da
transação e medir o p95 dos ensaios. Avaliar falsos positivos por fonte
antes de ampliar as regras de descarte.
