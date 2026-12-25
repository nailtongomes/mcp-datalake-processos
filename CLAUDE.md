# Instruções para agentes

- Antes de mudar qualquer comportamento, leia `docs/decisoes.md`. Se a mudança contraria uma
  decisão, proponha um item novo que a substitua; não altere o comportamento em silêncio.
- Vai testar o serviço ou propor melhoria? Leia `docs/recusadas.md` e não repita o que está lá, a não ser que o
  “rever quando” tenha acontecido. Recusou uma sugestão? Acrescente a linha.
- Documentação, mensagens e nomes do domínio em português.
- Mudança de esquema: só com migration Alembic nova em `src/datalake/migrations/versions/`
  (o teste `test_schema_matches_migrations` precisa passar).
- Script da biblioteca mudou? Aumente `VERSAO` e acrescente ou atualize as fixtures ao lado.
  Nunca ajuste um `esperado.json` só para o teste passar: ele é o caso aprovado.
- O processo da API não executa código de script (D-08): não importe scripts em `src/`.
- Antes de abrir PR: `uv run ruff format src tests pacotes examples` e `./verificar.sh` (lint, tipos,
  biblioteca e a suíte em paralelo; é o que o CI roda).
- Recebeu um link de amostras? `uv run datalake amostras baixar "LINK"` e, depois de mexer em parser,
  schema ou consolidação, `uv run datalake amostras comparar`. São dados reais: ficam em `amostras/` e
  não vão para commit, PR, issue nem log.
- Fixtures com dados reais: anonimize nomes, CPF/CNPJ e OAB antes de commitar.
