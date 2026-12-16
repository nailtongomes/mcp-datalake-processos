# Instruções para agentes

- Antes de mudar qualquer comportamento, leia `docs/decisoes.md`. Se a mudança contraria uma
  decisão, proponha um item novo que a substitua; não altere o comportamento em silêncio.
- Documentação, mensagens e nomes do domínio em português.
- Mudança de esquema: só com migration Alembic nova em `src/datalake/migrations/versions/`
  (o teste `test_schema_matches_migrations` precisa passar).
- Script da biblioteca mudou? Aumente `VERSAO` e acrescente ou atualize as fixtures ao lado.
  Nunca ajuste um `esperado.json` só para o teste passar: ele é o caso aprovado.
- O processo da API não executa código de script (D-08): não importe scripts em `src/`.
- Antes de abrir PR: `uv run ruff format src tests pacotes examples`,
  `uv run ruff check src tests pacotes examples`, `uv run mypy`, `uv run datalake biblioteca`
  e `uv run pytest`.
- Fixtures com dados reais: anonimize nomes, CPF/CNPJ e OAB antes de commitar.
