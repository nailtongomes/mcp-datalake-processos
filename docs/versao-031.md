# Versão 0.3.1

## Diagnóstico e consumo de tokens

Implementados os itens 1, 4, 5 e 8. Use `inspecionar_captura` com entidade
e bruto_id para investigar uma falha. A resposta inclui erro mascarado,
parser disponível, divergências dos campos homônimos e próxima ação.
Use `secoes=["qualidade"]` para triagem ou `limite_texto=500` para abreviar
cada valor textual. Reticências indicam corte. Leia o código inteiro antes de editar.

A completude mede presença de classe, órgão julgador, distribuição, valor da causa,
assuntos e partes. Confira também conflitos e a data da atualização. A presença
de um valor não atesta sua exatidão. No HTML sintético do teste de diagnóstico,
a resposta passou de 7.495 caracteres para 118 ao selecionar apenas qualidade.
O cache de catálogo e schemas guarda JSON serializado por biblioteca e é
substituído com ela. A autorização continua sendo verificada por requisição.

## Proteção de mudanças

Implementados os itens 2, 9, 10 e 11. Uma proposta e sua aprovação testam as
referências ativas do mesmo nome de script. Divergência de extração ou de
consolidação e referência indisponível impedem publicação. O tempo total de
avaliação continua limitado a 90 segundos. Para substituir um caso obsoleto,
valide outro e use como curador `POST /v1/referencias/{id}/arquivar` com
`{"motivo":"captura substituída"}`. O registro e a auditoria permanecem.

Antes de aplicar, confira `impacto` e `alteracoes` na reanálise. Os valores
antes e depois podem conter dados pessoais. A aba Saúde classifica as versões
por falhas nas últimas 24 horas, excluindo acervo e itens sem parser.
Para limitar o token de amostras a duas horas, use o instante Unix obtido
com `date -d '+2 hours' +%s` no [formato temporário](diagnostico-ab2l.md).
A expiração é verificada por requisição e não renova na reinicialização.

## Lotes e desempenho

Itens 3, 6, 7 e 12 implementados. Guarde os IDs válidos de `resultados` da
ingestão e consulte `acompanhar_lote(ids=[10,11,10])` ou
`GET /v1/operacao/lote?ids=10&ids=11&ids=10`. A contagem segue as posições,
inclusive repetidas. Divida consultas maiores que 500 IDs. Investigue retidos
com `falhas_similares` ou `GET /v1/operacao/falhas-similares`. São até 50
famílias por volume pendente, com tipo, formato e assinatura iguais em grupos
distintos. Confira exemplos de cada fonte antes de propor o mesmo reparo.

A preparação reutiliza assinatura e prévia dentro do lote. A listagem de grupos
busca exemplos em blocos de até 500. A migração 0007 adiciona o índice
`ix_brutos_modo`. Faça backup e reserve tempo para criação em bases grandes.

### Medições locais sintéticas

- Preparar 200 entradas HTML iguais de 100 divs, sem banco, melhor de cinco
  execuções, passou de 47,67 ms para 1,35 ms.
- SQLite em memória com uma captura comum seguida de 10 mil históricas da
  mesma chave. Ler ID e hash da última comum 100 vezes, melhor de três séries,
  passou de 133,58 ms com índice por chave e ID para 0,13 ms com o novo índice.

São casos favoráveis. Falta medir latência com a distribuição real de conteúdos,
tempo da migração e custo de escrita do índice no ambiente de destino.
