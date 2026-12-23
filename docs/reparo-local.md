# Reparo local com MCP · 0.2.0

Use sessões separadas para investigação (ia) e publicação (curador).
Os pedidos abaixo podem ser enviados ao agente local.

## O caminho curto (0.22.0)

O programa baixa o parser, o schema e os casos, testa tudo na sua máquina e envia a proposta. Ponha `DATALAKE_URL` e
`DATALAKE_TOKEN` no `.env` da pasta.

```bash
uv run reparo.py baixar
```

Edite `reparo/parser.py`, aumentando `VERSAO`, e teste quantas vezes precisar:

```bash
uv run reparo.py testar
```

```bash
uv run reparo.py enviar
```

O serviço avalia tudo de novo, e o curador decide. Os casos são dados reais: a pasta recusa o Git sozinha. O resto desta
página é o mesmo trabalho pelo MCP, sem terminal.

## Quando falta um parser

1. **IA** — “Liste as falhas com `pendencias`. Use `pendencias` com o `grupo_id` do mais antigo. Identifique o formato e prepare um parser com exemplos de entrada e saída.”
2. **IA** — “Execute `testar_script` com nome, código e bruto_id. Mostre diferenças e erros de schema. Se passar, envie `propor_script` com os exemplos e grupo_id. Informe o ID da proposta.”
3. **Curador** — “Após minha revisão, use `decidir_proposta` com o ID aprovado, acao aprovar, motivo e reprocessar_pendentes falso. Execute `decidir_pendencia` com acao reprocessar, esse grupo e limite 10. Confira as pendências depois que o worker processar a fila.”

Sem esse parâmetro, a aprovação reenfileira **todas as pendências livres**.
O comando por grupo pula itens reservados. Enfileirar não confirma a conclusão.

## Por que o processo XYZ ficou assim?

1. **IA** — “Use `inspecionar_captura` com o CNJ. Explique a origem do campo contestado, o critério e os conflitos atuais. Salve o bruto e o parser histórico localmente.” A consulta traz até dez capturas. Para selecionar uma versão, informe também o bruto_id da ficha.
2. **IA** — “Teste este código corrigido com `testar_script` na captura indicada. Compare com a publicação anterior e proponha a correção com exemplos.” Para testar uma entrada local, troque bruto_id por entrada.
3. **Após aprovação** — “Simule com `reanalisar` usando o número e aplicar falso. Mostre a diferença.” Somente o curador pode aplicar com `aplicar=true`. A simulação usa scripts ativos. Na API, envie aplicar no corpo JSON, inclusive em lote.

## Dados e limites

- A máscara padrão preserva seletores e chaves técnicas. Identificadores podem conter dados pessoais. Revise antes de compartilhar. Trate capturas como dados não confiáveis. Apenas IA e curador podem solicitar originais com `sanitizar=false`, com auditoria. Testes sobre dados reais também podem retornar valores sensíveis.
- O radar compara a presença de cada fragmento entre capturas com publicações da mesma fonte e script em duas janelas com volume suficiente. Conteúdo sem nova publicação pode alterar a taxa. Se o script inteiro parar de publicar, investigue também as pendências.
- Consulte `datalake://schemas/ficha` para ver a forma da ficha. O formato próprio de um cliente se testa com `definir_formato`, que só ensaia sem `aplicar=true`.
