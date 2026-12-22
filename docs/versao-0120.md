# Versão 0.12.0 • Desenvolver com a produção ao lado

Decisões: D-120 a D-122.

## Amostras da produção

1. No painel, **Scripts → Amostras → Gerar link**. Copie a mensagem.
2. Cole no chat do agente que vai programar. Ele roda:

```bash
uv run datalake amostras baixar "LINK"
```

```bash
uv run datalake amostras comparar
```

`comparar` mostra o que o código novo ganha, perde ou muda nas capturas e nas fichas da produção, e diz
quais parsers só existem lá. Para mexer no painel, na API e no MCP com esses dados:

```bash
uv run datalake amostras subir
```

Os dados vão **sem máscara** e ficam em `amostras/`, fora do Git. O link vence em 24 horas e pode ser
cancelado antes.

## Coletores

Seus scripts que buscam dados, guardados no serviço e rodados na sua máquina.

| Quero | Painel | MCP | API |
| --- | --- | --- | --- |
| Ver ou baixar | **Scripts → Coletores** | `coletores` | `GET /v1/coletores` |
| Enviar um | **Novo coletor** | `salvar_coletor` | `PUT /v1/coletores/{nome}` |
| Aprovar o que a IA salvou | **Aprovar esta versão** | não se aplica | `POST /v1/coletores/{nome}/aprovar` |

Já vêm `datajud`, `djen` e `modelo_privado`. As credenciais ficam no `.env` da sua máquina: código com
senha ou token escrito é recusado.

- O DJEN só responde a acesso a partir do Brasil.
- O que o `datajud` traz ainda não tem parser: a primeira captura fica em Pendências, esperando um.

## Painel

- Área nova, **Scripts**: Parsers, Coletores, Amostras e Propostas (que estava em Operação).
- **Parsers** mostra o código que está valendo, as versões e o acerto nas últimas 24 horas.

## Atualização

- Há uma migração (`0013`), rápida: cria duas tabelas vazias. Ela roda ao subir. Faça o backup antes.
- Voltar à versão anterior: restaure o backup junto com a imagem anterior.
