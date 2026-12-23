# Versão 0.17.0 • Ficha completa, com ajuda de IA de fora

Decisões: D-151 a D-156. Resolve a [issue 73](https://github.com/nailtongomes/mcp-datalake-processos/issues/73).

## Petição inicial

Mande o texto, o link do PDF ou os dois. Ela sempre aparece em documentos e em arquivos. O texto chega limpo do
que o OCR repete em cada página, e a ficha mostra o valor da causa, as OABs e se houve pedido de gratuidade e de
tutela.

| Onde | Como |
| --- | --- |
| Enviar | `POST /v1/entidades/{cnj}/arquivos` com `texto`, `link` ou os dois; MCP `anexar_arquivo` |
| Ler | `GET /v1/entidades/{cnj}/arquivos/peticao_inicial/texto`; MCP `ler_documento`; painel, **ler o texto** |

## Uma IA de fora melhora a ficha

O classificador roda onde você quiser. O serviço diz onde ler ajuda, confere a resposta e aplica o que dá para
aplicar com segurança.

1. `casos_para_ia` (`GET /v1/classificacoes/pendentes`): conflitos, campos vazios e processos que nenhuma IA leu.
2. A IA lê os textos.
3. `classificar_processos` (`POST /v1/classificacoes`): ensaia e, com `aplicar`, grava.

| Situação na ficha | O que a leitura da IA faz |
| --- | --- |
| Campo vazio | Completa, marcado como lido por IA |
| Fontes discordam | Desempata, com confiança alta e trecho achado na base |
| Regra leu errado um texto | Corrige, nas mesmas condições |
| O tribunal informou o dado | Nunca troca: vira sugestão para você decidir em **Hoje** |

Produto, valores do pedido e o formato da issue 73 entram como anotação, com o trecho e a confiança.

## Gratuidade decidida

`justica_gratuita` passa a mostrar a última decisão do juiz, com data e trecho. Sem decisão, a ficha avisa que o
valor é só a marca da capa.

## Em dia só quando completa

Ficha sem capa ou sem andamentos deixa de aparecer como "em dia", e a resposta diz o que pedir.

## Menos conflito falso

A mesma vara escrita de dois jeitos não é mais conflito. A vara antiga de um processo redistribuído vai para o
histórico.

## O resumo do dia

`o_que_mudou(resumo=true)`, `GET /v1/eventos/resumo` e a aba **Novidades** mostram o período com um processo por
linha, do mais importante para o menos.

## Muda para quem consome

- `justica_gratuita` pode mudar de valor em processo que tem decisão. `decisao`, `data` e `evidencia` dizem por quê.
- `confianca.situacao` passa a `recapturar` em ficha sem capa ou andamentos. `POST /v1/entidades:frescor` ganhou o
  estado `incompleta`.
- Item de `arquivos` pode vir sem `local`, quando só o texto foi enviado. `tem_texto` e `ler` são novos.
- `registros[].dados.texto` não traz mais o texto inteiro da peça: leia pelo arquivo.

## Atualização

- Não há migração. Ao subir, as fichas são relidas em segundo plano com as regras novas.
- Voltar à versão anterior: basta a imagem anterior. O que as IAs gravaram fica guardado e volta com a atualização.
