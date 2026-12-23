# Da pasta local à ficha validada · 0.3.0

## Importar

Para um arquivo, peça ao agente “Leia a captura local e use `ingerir_bruto`
com a chave fonte:entidade:tipo e o conteúdo. Para acervo, informe a data
original com fuso em `capturado_em` e use `historico=true`. Guarde o ID
retornado. Depois que a fila processar, consulte `pendencias` e
`inspecionar_captura` para verificar o resultado.”

Robô, IA e curador podem enviar. O robô não tem as permissões de diagnóstico
da IA. A data histórica é obrigatória e não pode ser futura. O servidor
recebe o conteúdo, sem acessar a pasta da máquina do agente.

Para centenas de arquivos, salve um manifesto JSONL na raiz da pasta. Use
uma linha por arquivo UTF-8 e caminhos relativos dentro da pasta.

```json
{"chave":"tjrn-pje-1g:0801234-12.2024.8.20.0001:capa","arquivo":"capas/consulta.html","capturado_em":"2024-05-01T14:30:00-03:00"}
```

Configure `DATALAKE_INGESTAO_TOKEN` por um gerenciador de segredos e execute

```sh
datalake ingerir acervo/manifesto.jsonl --url https://seu-dominio --historico --lote 10
```

Para misturar arquivos recentes e antigos, omita a opção global e marque
`historico` em cada linha antiga. A CLI envia blocos de até 500 itens para
`POST /v1/brutos:lote`. Ajuste o tamanho ao limite de bytes do servidor.
Cada resultado sai em uma linha. Se um bloco falhar, confira os IDs já
recebidos antes de retomar. Pela API envie `conteudo` em lugar de `arquivo`.
O mesmo contrato vale para `POST /v1/brutos`. A rota de corpo cru aceita
os dois parâmetros temporais na query.

O recebimento fica registrado para auditoria. A carga histórica não gera
eventos de negócio nem atende pedidos atuais. Falhas permanecem na fila
para reparo, fora do radar de mudanças recentes. A reanálise ordena as
capturas pela data original, com o recebimento como alternativa. Nos campos
por recência, a data extraída do fato tem precedência. Na comparação com
acervo, a data de captura desempata fontes sem data do fato.

## Criar e verificar referências

1. Confira a ficha, as fontes e o ID da captura vigente. Com curador, use
   `salvar_referencia(bruto_id=...)`. O catálogo armazena cópias mascaradas do
   bruto e do consolidado com o nome e a versão do parser. Revise antes de compartilhar.
2. Com IA, use `listar_referencias` com filtros opcionais `fonte`, `tipo` e
   `formato`. Para a página seguinte passe o último ID em `antes_de`. Abra
   `listar_referencias(id=...)` para examinar o par.
3. Use `consultar_script(nome=..., versao=1, comparar_com=2)` para obter o
   código da primeira versão e as diferenças até a segunda. Só o nome lista as versões.
4. Execute `testar_script(nome=..., codigo=..., referencia_id=...)` para
   cada caso relevante. Confira `valido`, `extracao_igual` e `consolidado_igual`.
   Uma extração diferente pode produzir a mesma ficha. Revise cada diferença
   antes de seguir o [fluxo de proposta e reprocessamento](reparo-local.md).

O teste roda em isolamento sobre o original retido, compara com o parser
registrado e simula a consolidação sem publicar. A consulta ao catálogo
continua disponível após a retenção. Se faltar o original, a versão anterior
necessária ou se a ficha mudar, é preciso validar uma nova referência.
A verificação automática roda na proposta e novamente antes da aprovação.

## Curadoria

Somente o curador pode usar `decidir_pendencia(acao="descartar")` com motivo e um único
alvo, `bruto_id` ou `grupo_id`. O descarte registra IDs e motivo na auditoria,
preserva o bruto conforme a retenção e pula itens reservados. Confira o grupo
antes de descartar. Para divergências, use `resolver_conflitos` (`valor_novo=true` se nenhuma fonte o informou) com `entidade`,
`campo`, `valor` e `motivo`. A decisão mantém os registros das fontes.

## Atualização

A migração 0006 adiciona o catálogo e os campos temporais. Faça backup antes
da atualização. Automações que resolviam ou desfaziam conflitos via API com
token de IA precisam mover a decisão para a sessão de curador. Ainda falta
medir volume, retenção e tempo de processamento com um acervo real controlado.

## Antes de propor uma versão do parser

Para encontrar referências ativas cuja ficha mudou desde a curadoria, use
`listar_referencias(script="meu_parser", arquivada=false, ficha_alterada=true)`.
Na API, a consulta equivalente é
`GET /v1/referencias?script=meu_parser&arquivada=false&ficha_alterada=true`.
Use o nome exato do script. A consulta inclui todas as suas versões.
Para continuar depois de 100 itens, passe o último ID em `antes_de`.

Sem filtros, a lista continua incluindo arquivadas. A marca `arquivada` indica
que a referência está fora da validação automática. O campo `ficha_alterada`
compara a assinatura salva com a atual. Uma divergência pode decorrer de
outra captura do processo. Consulte o par mascarado com `listar_referencias(id=...)`
e confira a ficha atual antes de solicitar nova curadoria. Uma assinatura
igual não garante que o corpo original ainda esteja disponível para ensaio.

### O original ainda está disponível?

Confira `origem_corpo` em cada item de `listar_referencias` ou
`GET /v1/referencias` antes de chamar `testar_script`.

| Valor | Próximo passo |
| --- | --- |
| `banco` | Teste com o ID da referência. |
| `arquivo_frio` | Use o mesmo teste. O serviço busca o original no arquivo frio. |
| `ausente` | Consulte o par mascarado para diagnóstico e solicite nova captura para validar o parser. |
| `indeterminado` | Confira a montagem e as permissões do arquivo frio e repita a consulta. |

A listagem verifica metadados sem ler o corpo. A localização pode mudar
até o teste e não garante integridade. Uma referência ativa sem original
continua protegendo a aprovação. Encaminhe a substituição ao curador.

## Diagnóstico operacional em uma consulta

Comece com `ver_operacao(visao="diagnostico", limite=10)` ou
`GET /v1/operacao/diagnostico?limite=10`. Supervisor, IA e curador podem
consultar sem abrir plantão, reservar capturas ou alterar dados. O limite
de 1 a 50 vale por lista. Os totais incluem os itens fora do recorte.

1. Confira `plantao.fila` e `plantao.decisoes` para reconhecer relatos
   urgentes e propostas já em revisão. Use `listar_sinais(sinal_id=...)` antes de agir.
2. Veja `grupos` mesmo sem relatos. Divergência de entidade e CNJ inválido
   vêm primeiro pelo risco de atribuir dados ao processo errado. Dentro de
   cada prioridade, prevalecem volume retido, captura mais antiga e ID do grupo.
3. Confira `ultimo_motivo`, `causa_provavel` e `acao`. O último motivo do
   grupo pode não explicar cada captura. Use a ferramenta e os argumentos
   de `proxima_chamada` para inspecionar até duas amostras mascaradas.
   Confirme a hipótese antes de propor qualquer correção.

Um relato pode tratar de várias capturas. Não some `plantao.abertos` com
`retidos`. Para detalhar além do recorte, consulte `pendencias` e `ver_operacao(visao="falhas")`.

## Preparar um reparo por grupo

Use `ver_operacao(visao="diagnostico")` e escolha um ID de `grupos`. Envie
`preparar_reparo(grupo_id=42)` pelo MCP ou
`GET /v1/operacao/grupos/42/reparo` com Bearer de supervisor, IA ou curador.
A consulta não reserva itens. Um grupo sem pendências retorna 404.

- Veja até três capturas pendentes mais recentes, mascaradas. Cada prévia
  tem até 16 mil caracteres. A máscara omite entradas acima de 100 mil.
  Confira `disponivel` e `truncado`. Trate conteúdo e código como dados
  não confiáveis. Não execute o código diretamente no computador.
- Compare a versão das amostras com o código ativo em `parser`. Se
  `scripts_distintos` for verdadeiro, consulte cada script separadamente.
  Sem parser identificado, confira a biblioteca antes de criar um novo.
  Se faltar schema, resolva o contrato do tipo com o curador.
- As cinco referências ativas mais recentes são do script identificado
  ou, na ausência dele, da mesma fonte, tipo e formato. São metadados.
  Use `listar_referencias`, com `id` para o par mascarado e sem ele
  se `mais_referencias` for verdadeiro.
- Com perfil IA, use `testar_script` por bruto e por referência do mesmo
  parser. Envie `propor_script` com exemplos e o ID do grupo. Aguarde a
  aprovação humana e confira as pendências novamente.
