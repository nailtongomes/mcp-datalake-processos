# datalake

Dados de processos judiciais **consolidados e confiáveis**, para software, agente de IA e gente. Junta o que cada tribunal,
diário e portal mostra sobre o mesmo processo numa ficha só, diz de onde veio cada valor e aceita pedidos de captura.

```bash
curl -X POST "$URL/v1/processos" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"numeros": ["0801234-56.2024.8.20.0001"]}'
```

Se a ficha existe, ela vem; se falta, a captura é pedida. Repita até `situacao` ser `pronto`.

## Por onde começar

| Você é | Leia |
|---|---|
| **Cliente**: quer os dados no agente, no sistema ou no navegador | [Guia do cliente](docs/cliente.md) |
| **Curador**: mantém a base, os acessos e o servidor | [Guia do curador](docs/curador.md) |
| **Agente de IA da equipe**: pega tarefas, conserta parser, investiga ficha | [Guia do agente](docs/agentes.md) |
| **Quem desenvolve**: muda o código, escreve parser ou integra um robô | [Guia de quem desenvolve](docs/desenvolver.md) |

Para agentes: conecte em `/mcp`, com o código de acesso. A instância se descreve em `/llms.txt`, `/integracoes.json` e
`/conectar`. Um processo inteiro cabe numa pergunta: “resuma o 0801234-56.2024.8.20.0001 e diga a próxima audiência”.

[Rotas da API](docs/api.md) · [ferramentas do MCP](docs/ferramentas.md) · [histórico de versões](docs/versoes.md) ·
[decisões de projeto](docs/decisoes.md) · [sugestões recusadas](docs/recusadas.md) · [site com o painel ao vivo](https://nailtongomes.github.io/mcp-datalake-processos/)

## O que ele faz

- **Recebe** página crua, JSON, planilha ou PDF, de qualquer robô ou da sua máquina. O que não tem parser fica guardado e
  agrupado; a IA escreve o parser, o serviço testa, e o curador aprova.
- **Consolida** capa, partes, andamentos, publicações e documentos de várias fontes, sem duplicar. Quando discordam, mostra.
- **Lê os textos**: indicadores, valores, prazos e audiências, sempre com o trecho de onde saíram.
- **Avisa** o que mudou, o que falta, o que veio cortado e que fonte parou de funcionar.
- **Entrega** por API, MCP e painel, só o que cada cliente pode ver, no formato dele.

## O painel (`/ui`)

As imagens são refeitas sozinhas, com dados sintéticos, a cada mudança do painel (D-79).

| Curador | |
|---|---|
| Processos e ficha consolidada ![](docs/telas/01-processos.png) | Clientes: quem lê quais etiquetas ![](docs/telas/02-clientes.png) |
| Carteiras: "ver como cliente" ![](docs/telas/03-carteira-ver-como.png) | Propostas de script com bloqueio de segurança ![](docs/telas/04-propostas.png) |
| Saúde: melhorias, configuração e consumo ![](docs/telas/05-saude.png) | Consulta SQL com esquema e mais lentas ![](docs/telas/06-consulta-sql.png) |
| Eventos (o que mudou) ![](docs/telas/07-eventos.png) | Hoje: eficiência, fila do dia e conflitos ![](docs/telas/11-hoje.png) |
| O que falta, e pedir só isso ![](docs/telas/12-o-que-falta.png) | Coletores: scripts que rodam na sua máquina ![](docs/telas/14-coletores.png) |

| Cliente (token `leitor@a`) | |
|---|---|
| Início: busca, pedidos e o que mudou ![](docs/telas/08-cliente-carteira.png) | Novidades ![](docs/telas/09-cliente-novidades.png) |
| Processos da carteira ![](docs/telas/10-cliente-processos.png) | No celular ![](docs/telas/13-celular.png) |

## Licença

GPL-3.0-only. Veja [LICENSE](LICENSE).
