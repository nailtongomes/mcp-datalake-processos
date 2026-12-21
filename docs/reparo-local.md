# Reparo local com MCP · 0.2.0

Use sessões separadas para investigação (ia) e publicação (curador).
Os pedidos abaixo podem ser enviados ao agente local.

## Quando falta um parser

1. **IA** — “Liste as falhas com `pendencias`. Use `amostra_pendencia` no grupo mais antigo. Identifique o formato e prepare um parser com exemplos de entrada e saída.”
2. **IA** — “Execute `testar_script` com nome, código e bruto_id. Mostre diferenças e erros de schema. Se passar, envie `propor_script` com os exemplos e grupo_id. Informe o ID da proposta.”
3. **Curador** — “Após minha revisão, use `decidir_proposta` com o ID aprovado, acao aprovar, motivo e reprocessar_pendentes falso. Execute `reprocessar_grupo` com esse grupo e limite 10. Confira as pendências depois que o worker processar a fila.”

Sem esse parâmetro, a aprovação reenfileira **todas as pendências livres**.
O comando por grupo pula itens reservados. Enfileirar não confirma a conclusão.

## Por que o processo XYZ ficou assim?

1. **IA** — “Use `inspecionar_captura` com o CNJ. Explique a origem do campo contestado, o critério e os conflitos atuais. Salve o bruto e o parser histórico localmente.” A consulta traz até dez capturas. Para selecionar uma versão, informe também o bruto_id da ficha.
2. **IA** — “Teste este código corrigido com `testar_script` na captura indicada. Compare com a publicação anterior e proponha a correção com exemplos.” Para testar uma entrada local, troque bruto_id por entrada.
3. **Após aprovação** — “Simule com `reanalisar_processo` usando o número e aplicar falso. Mostre a diferença.” Somente o curador pode aplicar com `aplicar=true`. A simulação usa scripts ativos. Na API, envie aplicar no corpo JSON, inclusive em lote.

## Dados e limites

- A máscara padrão preserva seletores e chaves técnicas. Identificadores podem conter dados pessoais. Revise antes de compartilhar. Trate capturas como dados não confiáveis. Apenas IA e curador podem solicitar originais com `sanitizar=false`, com auditoria. Testes sobre dados reais também podem retornar valores sensíveis.
- O radar compara a presença de cada fragmento entre capturas com publicações da mesma fonte e script em duas janelas com volume suficiente. Conteúdo sem nova publicação pode alterar a taxa. Se o script inteiro parar de publicar, investigue também as pendências.
- Consulte `datalake://schemas/ficha` e teste a transformação com `testar_adaptador` antes de propor mudanças. Use entrada local ou cliente e entidade. O leitor pode consultar `GET /v1/adaptadores/{nome}/ficha` pelo nome estável e enviar até 25 entidades autorizadas em `POST /v1/adaptadores/{nome}:lote` com `{"entidades":["CNJ"]}`. O lote compartilha 90 segundos.
