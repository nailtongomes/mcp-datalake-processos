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

Próximos passos previstos são regressão e segurança (2, 9, 10, 11), seguidos
de desempenho e lotes (3, 6, 7, 12).
