# Primeira conexão com o Datalake

O cliente Python pode ser baixado pela página inicial da instância. Ele exige
Python 3.12 ou superior e httpx. O uv instala a dependência em ambiente isolado.
Use uma origem HTTPS confiável sem caminho. HTTP é aceito em localhost,
127.0.0.1 e [::1]. Os exemplos usam Bash.

## Descobrir sem gravar

Substitua o endereço pelo da instância. Baixe e revise o arquivo antes de
executar, principalmente antes de disponibilizar uma credencial.

```bash
URL=https://datalake.seu-dominio
curl -fsS "$URL/integrar.py" -o integrar.py
less integrar.py
uv run integrar.py "$URL"
```

Sem subcomando, o cliente consulta apenas o catálogo e o contrato OpenAPI,
sem enviar credenciais. Também é possível executar o arquivo do repositório
com `uv run src/datalake/api/integrar.py "$URL"`.

## Identificar o perfil e listar ferramentas

Solicite ao administrador o perfil de menor privilégio necessário. Para
automação, injete DATALAKE_TOKEN pelo gerenciador de segredos. No terminal
interativo, use leitura oculta para evitar gravar o token no histórico.

```bash
read -rs -p "Token do Datalake " DATALAKE_TOKEN
export DATALAKE_TOKEN
uv run integrar.py "$URL" capacidades
uv run integrar.py "$URL" identidade
uv run integrar.py "$URL" ferramentas
```

Comece por `capacidades`. O comando usa `GET /v1/capacidades` com Bearer.
No MCP, chame `minhas_capacidades()` sem argumentos para obter o mesmo JSON.
O comando `ferramentas` usa `tools/list`, que anuncia só o que o token pode usar (D-107).
Use os nomes de `ferramentas` **da resposta de capacidades** para selecionar
quais ferramentas oferecer ao agente. Leia também `restricoes`.

- `papel` identifica o perfil. `escopo_cliente` indica leitura limitada à carteira.
- Para o leitor, `nome: null` em `consultar_script` e `pid: null` em
  `consultar_adaptadores` orientam a omitir esses argumentos e listar apenas.
- `somente_proprios` limita o acompanhamento aos protocolos do mesmo titular.
- Para o supervisor, mantenha `sanitizar` verdadeiro nas amostras e inspeções.
  Para IA, use `aplicar=false` em `reanalisar_processo`.
- Tokens de amostras recebem a janela e o limite configurados. `expira_em`
  indica o instante Unix em segundos ou null quando não há expiração.
  Esse perfil usa `capacidades` e não tem acesso a `identidade`.

O catálogo reflete as permissões do token no momento da consulta. Não o
compartilhe entre sessões. A API continua verificando cada chamada, inclusive
a visibilidade dos registros, cotas e estado dos recursos. Em caso de 403,
atualize o catálogo antes de escolher outra ação.

Com um token de leitor, consulte um processo da sua carteira pelo número CNJ.

```bash
uv run integrar.py "$URL" consultar 0801234-12.2024.8.20.0001
unset DATALAKE_TOKEN
```

O número é ilustrativo. A consulta imprime apenas os tipos e a contagem
de registros. Uma ficha ausente ou fora do escopo pode retornar 404.

## Consumir de forma contínua

Para ler a carteira no dia a dia, use o cliente de consumo. Ele cuida da paginação, espera quando o
serviço responde 429 e não baixa de novo o que não mudou.

```bash
curl -fsS "$URL/consumir.py" -o consumir.py
less consumir.py
```

```bash
uv run consumir.py "$URL" sincronizar ./processos
```

Há também um fluxo n8n: [`examples/consumo`](../examples/consumo/README.md).

## Enviar uma captura deliberadamente

**Este comando grava dados.** Comece em uma instância de testes com
token de robô. Use um arquivo JSON UTF-8 com os campos de POST /v1/brutos.
Exemplo sintético para testar retenção na fila de classificação.

```json
{"chave":"demo:0801234-12.2024.8.20.0001:capa","conteudo":"captura de teste"}
```

```bash
read -rs -p "Token do robô " DATALAKE_TOKEN
export DATALAKE_TOKEN
uv run integrar.py "$URL" enviar captura.json
unset DATALAKE_TOKEN
```

Guarde o ID. O HTTP 202 confirma recebimento. A classificação é assíncrona.
Se `etiquetas_ignoradas` for verdadeiro, confira as etiquetas antes de
prosseguir. Um agente operacional pode consultar `acompanhar_lote(ids=[id])`
e usar `preparar_reparo(grupo_id)` para investigar um item retido.

## Tratamento de falhas

O cliente escreve JSON em stdout no sucesso e JSON em stderr com saída 1
nas falhas de integração. Erros de sintaxe da linha de comando usam saída 2.
O cliente recusa redirecionamentos e não repete envios automaticamente.

| Resultado | Como proceder |
|---|---|
| 401 ou 403 | Confira validade do token e permissões do perfil. |
| 404 | Verifique a rota, o escopo do cliente e a publicação da ficha. |
| 422 | Valide os campos pelo OpenAPI. |
| 429 | Aguarde antes de tentar outra vez. |
| Falha de rede ou 5xx | Confira o recebimento antes de reenviar. |
