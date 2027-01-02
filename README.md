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
| **Software que também manda dados**: junta o que obteve com o que a base tem | [Conectar como contribuidor](#conectar-um-software-como-contribuidor) |
| **Curador**: mantém a base, os acessos e o servidor | [Guia do curador](docs/curador.md) |
| **Quem tem uma dúvida do dia a dia**: mandei errado, como populo a base, como dou acesso | [Dúvidas comuns](docs/duvidas.md) |
| **Quem vai assumir o serviço**, ou cuidar dele por uns dias | [Manual do sucessor](docs/sucessor.md) |
| **Agente de IA da equipe**: pega tarefas, conserta parser, investiga ficha | [Guia do agente](docs/agentes.md) |
| **Quem lê páginas no próprio computador**: Jupyter ou terminal, com os parsers daqui | [Parsers na sua máquina](examples/parsers/README.md) |
| **Quem quer um job que consulta as fontes** e envia tudo ao Datalake | [Coleta das fontes](examples/coleta/README.md) |
| **Quem responde perguntas de clientes** sobre uma lista de processos, até a planilha | [Trabalho para um cliente](examples/trabalho/README.md) |
| **Quem desenvolve**: muda o código, escreve parser ou integra um robô | [Guia de quem desenvolve](docs/desenvolver.md) |

### O que você quer fazer?

| Atender um cliente | |
|---|---|
| Ele mandou uma planilha com os números | [Trabalho para um cliente](examples/trabalho/README.md) · [só as publicações](docs/duvidas.md#clientes) |
| Quer saber de processo novo de um CPF, CNPJ, OAB ou nome | [Vigiar](docs/duvidas.md#vigiar) |
| Quer o acervo ativo de um advogado ou empresa | [Dúvidas › Clientes](docs/duvidas.md#clientes) |
| Quer acesso, no navegador, no agente ou no sistema dele | [Dar acesso](docs/curador.md#dar-acesso-a-um-cliente) |
| Saiu, ou tem processo em segredo de justiça | [Etiquetas e acessos](docs/etiquetas.md#remover-um-cliente) |
| Quero cobrar, ou saber quanto ele usou | [Cobrar pelo serviço](docs/preco.md) |

| Cuidar do serviço | |
|---|---|
| **Caiu, está lento ou sem disco** | [Emergência](docs/emergencia.md) |
| Atualizar, testar antes ou voltar à versão anterior | [Atualizar](docs/curador.md#atualizar) |
| Cópia fora do servidor e restauração | [Backup](docs/curador.md#backup-fora-da-vps-d-138) · [restaurar](docs/curador.md#restaurar) |
| Pôr uma IA para cuidar dele, sem dar a senha do servidor | [A IA que cuida do serviço](docs/curador.md#a-ia-que-cuida-do-serviço-d-367) |
| Mandei errado, ou cliquei onde não devia | [Errei, e agora?](docs/sucessor.md#errei-e-agora) |
| Pediram para excluir os dados de uma pessoa | [LGPD](docs/sucessor.md#uma-pessoa-pediu-para-excluir-os-dados-dela-lgpd) |

| Capturar e programar | |
|---|---|
| Escrever ou guardar um script que consulta uma fonte | [Coleta das fontes](examples/coleta/README.md) |
| Mandar o que já tenho no computador | [Popular a base](docs/duvidas.md#popular-a-base-com-o-que-tenho-no-computador) |
| Ligar um software à API | [Integrar por programa](docs/agentes.md#integrar-por-programa) · [rotas](docs/api.md) |

Não achou? No agente, `receitas(caso="o que você quer fazer")`. Na API, `GET /v1/receitas?q=`. A busca olha as receitas e os guias.

Para agentes: conecte em `/mcp`, com o código de acesso. A instância se descreve em `/llms.txt`, `/integracoes.json` e
`/conectar`. Um processo inteiro cabe numa pergunta: “resuma o 0801234-56.2024.8.20.0001 e diga a próxima audiência”.

[Rotas da API](docs/api.md) · [ferramentas do MCP](docs/ferramentas.md) · [histórico de versões](docs/versoes.md) ·
[decisões de projeto](docs/decisoes.md) · [o que vale hoje](docs/resumo-decisoes.md) · [sugestões recusadas](docs/recusadas.md) · [site com o painel ao vivo](https://nailtongomes.github.io/mcp-datalake-processos/)

## O que ele faz

- **Recebe** página crua, JSON, planilha, e o link e o texto de PDFs, de qualquer robô ou da sua máquina. O que não tem parser fica guardado e
  agrupado; a IA escreve o parser, o serviço testa, e o curador aprova.
- **Consolida** capa, partes, andamentos, publicações e documentos de várias fontes, sem duplicar. Quando discordam, mostra.
- **Lê os textos**: indicadores, valores, prazos e audiências, sempre com o trecho de onde saíram.
- **Avisa** o que mudou, o que falta, o que veio cortado e que fonte parou de funcionar.
- **Entrega** por API, MCP e painel, só o que cada cliente pode ver, no formato dele.

## Conectar um software como contribuidor

Para um sistema de gestão ou um ERP que já baixa páginas do tribunal ou publicações do DJEN para vários usuários. Ele manda o que
obteve e recebe, **na mesma resposta**, a ficha do processo com tudo o que a base sabe. O que ele manda fica guardado e melhora a
ficha para as próximas consultas.

**Só tem publicações?** Vá direto para [as publicações do dia](#as-publicações-do-dia), com o mesmo acesso.

**1. Crie o acesso.** No painel, em **Clientes › Acessos**, dê um nome ao software, escolha **Software que contribui**
e crie. Copie o código: ele aparece uma vez só. Um software que já é cliente ganha a permissão na lista de tokens, em **contribui**,
sem trocar o código. Guarde o código no servidor do software, nunca no navegador nem no aplicativo.

**2. Mande o que obteve**, até 30 itens por chamada, do mesmo processo ou de vários:

```bash
curl -X POST "$URL/v1/contribuicoes" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{
    "usuario": "u-1842",
    "itens": [
      {"numero": "0801234-12.2024.8.20.0001", "fonte": "djen", "conteudo": {"count": 1, "items": ["..."]}},
      {"numero": "0801234-12.2024.8.20.0001", "fonte": "tjrn-pje-1g", "conteudo": "<html>a página inteira</html>"}
    ]}'
```

| Campo | O que mandar |
|---|---|
| `usuario` | O código interno de quem usa o seu software. Serve para a cota e para saber de onde veio. **Nunca** nome, CPF ou e-mail |
| `numero` | O CNJ do processo, com ou sem pontuação |
| `fonte` | O sistema de onde veio: `djen`, `tjrn-pje-1g`, `tjsc-eproc-1g` |
| `conteudo` | HTML, texto ou JSON, como veio, sem recortar |
| `anexo_do_usuario` | `true` se foi uma pessoa que anexou o arquivo, e não o seu sistema que baixou |
| `tipo` | Só para petição inicial: `peticao-inicial`. No resto, deixe vazio |

**3. Leia a resposta.** Em `processos`, a `ficha` de cada um. Em `itens`, o que houve com cada item:

| `situacao` | O que significa | O que fazer |
|---|---|---|
| `na_ficha` | Foi lido e já está na ficha | Nada |
| `guardada` | Ninguém ensinou o serviço a ler esse formato, ou a leitura falhou. Ficou guardado, e a equipe recebeu a tarefa | Nada: a ficha melhora quando o conserto sair. A `dica` diz se há algo a corrigir |
| `lendo` | Ainda está na fila | Repita a mesma chamada em instantes |
| `recusada` | O número, a fonte ou o conteúdo não serve | Corrija pelo que diz a `dica` |

Um item ruim não derruba os outros, e repetir a mesma chamada não duplica nada. Guarde o código em `contribuicao`.

**Já tem o dado estruturado?** Mande no formato padrão, e ele entra na ficha na hora, sem ninguém escrever um parser. Só `formato` e
`numero` são obrigatórios; da capa, diga pelo menos a `classe`. É o que vai em `conteudo`:

```json
{
  "formato": "padrao/1",
  "numero": "0801234-12.2024.8.20.0001",
  "consultado_em": "2026-12-15T09:30:00",
  "classe": "Execução de Título Extrajudicial", "assuntos": ["Cheque"],
  "tribunal": "TJRN", "orgao_julgador": "1ª Vara Cível de Natal", "grau": "G1",
  "data_distribuicao": "2024-03-05", "valor_causa": 15000.50, "segredo_justica": false,
  "partes": [{"polo": "ativo", "nome": "EMPRESA EXEMPLO LTDA", "documento": "11.222.333/0001-81",
              "advogados": [{"nome": "CICLANA ADVOGADA", "oab": "RN1234"}]}],
  "andamentos": [{"data": "2026-12-01T10:00:00", "descricao": "Penhora realizada"}],
  "publicacoes": [{"data": "2026-12-10", "texto": "Fica a parte ré intimada...", "orgao": "1ª Vara Cível de Natal"}],
  "documentos": [{"id": "9001", "nome": "Petição inicial", "data": "2024-03-05", "link": "https://..."}]
}
```

Datas em `AAAA-MM-DD`, com `THH:MM:SS` se souber a hora, a de Brasília. `polo` é `ativo`, `passivo` ou `outros`; `grau`, `G1`, `JE`, `G2`, `TR` ou
`SUP`. Campo errado volta em `dica`, com o nome dele, e não atrapalha os outros itens. O que o tribunal disse continua valendo: se o seu
dado for diferente, a ficha mostra os dois.

**Quer separar o que veio dele?** Em **Mais opções**, ponha uma **etiqueta automática**, como `parceiro_gestor`: tudo o que entrar por
esse acesso sai marcado. Veja as [boas práticas de etiquetas](docs/etiquetas.md).

**4. Acompanhe.** O processo entra na carteira do software: dali em diante, leia sem mandar nada em `POST /v1/processos` e cadastre
um [webhook](docs/cliente.md#ser-avisado-quando-algo-muda) para saber quando muda.

### As publicações do dia

O software já recebeu as publicações do DJEN e quer saber o que cada uma é e como ficou o processo. Nada é baixado de novo. Mande até 100 por chamada:

```bash
curl -X POST "$URL/v1/publicacoes" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{
    "ensaiar": true,
    "publicacoes": [
      {"numero": "0801234-12.2024.8.20.0001", "data": "2026-12-28", "orgao": "3ª Vara Cível de Natal",
       "texto": "SENTENÇA. Ante o exposto, JULGO PROCEDENTE o pedido...", "codigo": "pub-991"}
    ]}'
```

Guardou o item do DJEN inteiro? Mande-o no lugar desses campos, ou a página toda (`items`), mesmo com vários processos. `codigo` é o seu: volta na resposta.

| Em cada publicação | |
|---|---|
| `nova` | `false` se a base já tinha esta |
| `ato` | `tipo` (sentença, decisão, despacho…) e `de`: se o tribunal disse, ou se saiu do título ou do texto |
| `prazos`, `audiencias`, `indicadores` | O que está escrito, para quem, e o trecho. O vencimento é por sua conta |
| `id` | Guarde: é com ele que se corrige |

Em cada processo, `mudou` traz frases prontas para o advogado, e `ficha`, a situação, o que vem a seguir e o histórico, sem repetir o texto.

- **Teste primeiro.** Com `"ensaiar": true`, a resposta é a mesma e nada é gravado. Deu certo? Tire a linha.
- **Processo que só tem a publicação:** `"pedir_captura": true` pede ao tribunal a capa e os andamentos. O acesso precisa poder pedir.
- **Publicação cancelada:** mande com `"cancelada": true`. Ela deixa de valer na ficha.
- **A leitura errou?** `POST /v1/correcoes` com `{"correcoes": [{"numero", "publicacao": "o id", "campo": "ato", "certo": "despacho"}]}`. A equipe decide, e
  a resposta aparece em `GET /v1/correcoes`.
- **De quem é o processo?** Mande `"em_nome_de": "CPF, CNPJ ou OAB do cliente"`, e a ficha diz também se ele ganhou ou perdeu.
- `usuario` só é preciso quando a chamada é de uma pessoa. Na rotina do dia, deixe de fora.
- Só quer as fichas? `GET /v1/fichas?formato=resumida` traz a carteira e, depois, só o que mudou: [como seguir](docs/cliente.md#a-carteira-no-meu-software).

O que vale sempre:

- **Cota:** 90 itens por minuto para cada `usuario`, 900 para o software inteiro e 2 GB por dia. Passou, a resposta é 429 com `Retry-After`, e nada
  daquela chamada é gravado. Ajuste em `DATALAKE_CONTRIBUICAO_POR_USUARIO` e `DATALAKE_CONTRIBUICAO_POR_SOFTWARE`.
- **Segredo de justiça:** `em_segredo: true`. A ficha traz só o que veio naquela chamada, e o processo não entra na carteira.
- **Anexo de usuário** pode ter sido alterado. Ele só preenche o que falta, aparece como `enviado-por-usuario` e dá lugar ao
  dado do tribunal quando ele chega.
- **Mandou errado?** `POST /v1/contribuicoes/{codigo}/desfazer` mostra o que sairia; com `{"aplicar": true}`, tira. O painel também
  desfaz. As últimas chamadas estão em `GET /v1/contribuicoes`.
- **Quem vê o quê é do seu software.** O serviço sabe o que o software alcança, e não o que cada usuário dele pode ver.
- **Avise os seus usuários.** Os termos de uso precisam dizer que os dados dos processos consultados também alimentam esta base.
  Um texto possível: “Os dados de processos que você consulta ou anexa são guardados em uma base compartilhada de informações
  processuais, usada para completar e atualizar as fichas. O seu nome, CPF e e-mail não são enviados.”

Todos os campos estão em `/docs/cliente`, na sua instância. As regras: [D-232, D-233 e D-308 a D-311](docs/decisoes.md).

## O painel (`/ui`)

As imagens são refeitas sozinhas, com dados sintéticos, e ficam no site do projeto (D-243).

| Curador | |
|---|---|
| Processos e ficha consolidada ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/01-processos.png) | Clientes: quem lê quais etiquetas ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/02-clientes.png) |
| Carteiras: "ver como cliente" ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/03-carteira-ver-como.png) | Propostas de script com bloqueio de segurança ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/04-propostas.png) |
| Saúde: melhorias, configuração e consumo ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/05-saude.png) | Consulta SQL com esquema e mais lentas ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/06-consulta-sql.png) |
| Eventos (o que mudou) ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/07-eventos.png) | Hoje: o que é seu, da sua IA e da IA de desenvolvimento ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/11-hoje.png) |
| O que falta, e pedir só isso ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/12-o-que-falta.png) | Coletores: scripts que rodam na sua máquina ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/14-coletores.png) |
| Trabalhos: a lista do cliente, o que falta e as entregas ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/15-trabalhos.png) | Como fazer: as tarefas do dia a dia, passo a passo ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/16-como-fazer.png) |
| Vigiar: quem procurar, onde, o que entregar e o que chegou ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/19-vigiar.png) | Ferramentas do MCP: o que cada uma pesa, quem usa, tirar e devolver ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/20-ferramentas.png) |

| Cliente (token `leitor@a`) | |
|---|---|
| Ficha resumida: a mesma que o software recebe, com lugar para opinar ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/17-ficha-resumida.png) | Relatório: o que pede atenção e se o cliente ganha ou perde ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/18-relatorio.png) |
| Início: busca, pedidos e o que mudou ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/08-cliente-carteira.png) | Novidades ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/09-cliente-novidades.png) |
| Processos da carteira ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/10-cliente-processos.png) | No celular ![](https://nailtongomes.github.io/mcp-datalake-processos/telas/13-celular.png) |

## Licença

GPL-3.0-only. Veja [LICENSE](LICENSE).
