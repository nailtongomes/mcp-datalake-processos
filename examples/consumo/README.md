# Consumir o datalake

Para o cliente que só lê: um cliente Python e um fluxo n8n. Os dois usam o token de cliente que a
equipe forneceu e enxergam só o que ele permite.

## Python

O próprio serviço entrega o arquivo. Baixe, leia e rode com [uv](https://docs.astral.sh/uv/):

```bash
curl -fsS https://datalake.exemplo.com/consumir.py -o consumir.py
```

```bash
export DATALAKE_TOKEN=...
```

```bash
uv run consumir.py https://datalake.exemplo.com sincronizar ./processos
```

`sincronizar` mantém uma pasta com um JSON por processo e só baixa o que mudou; agende no cron.
Há também `buscar`, `ficha`, `resumos`, `andamentos`, `mudancas` e `solicitar`: veja `--help`.

No seu código:

```python
from consumir import Datalake

with Datalake("https://datalake.exemplo.com", token) as d:
    ficha = d.ficha("0801234-12.2024.8.20.0001")  # repetir só baixa se mudou (ETag)
    if ficha["confianca"]["situacao"] != "em_dia":
        print(ficha["confianca"]["motivos"])
    for a in d.andamentos("0801234-12.2024.8.20.0001", q="sentenca", desde="2024-01-01"):
        print(a["data_hora"], a["descricao"])
```

## n8n

1. Importe `n8n-consumir-datalake.json`.
2. Crie uma credencial **Bearer Auth** com o token e escolha-a em `Eventos novos` e `Buscar fichas`.
3. Troque `https://datalake.exemplo.com` nesses dois nós.
4. No lugar de `Troque pelo seu sistema`, ponha a planilha, o banco ou a mensagem.
5. Ative o fluxo. O n8n só guarda o cursor em fluxo ativo: no botão de teste, ele começa do zero.

O cursor só avança depois que o seu passo termina. Se ele falhar, a próxima rodada repete os
eventos: grave por `numero` para não duplicar.

O fluxo segue os eventos. Processo antigo que só agora foi liberado para o seu token não gera
evento; para pegar esses, use `sincronizar` ou percorra `GET /v1/entidades` uma vez por dia.
