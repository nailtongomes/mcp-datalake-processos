# Versão 0.13.0 • Sua máquina só captura

Decisões: D-123 a D-133. Resolve as issues 65, 66 e 67.

## Capturar

Peça ao seu agente: **"o que falta capturar?"**. Ele recebe os pedidos em aberto já com o script e o
comando, roda na sua máquina e entrega.

| Quero | Painel | MCP | API |
| --- | --- | --- | --- |
| Saber o que falta e com que comando | não se aplica | `capturas_pendentes` | `GET /v1/pedidos/a-capturar` |
| Testar se um parser entende a saída | não se aplica | `testar_captura` | `POST /v1/testes/captura` |
| Ver o que mudou num script | **Comparar com a em uso** | `coletores(nome, versao, comparar_com)` | `GET /v1/coletores/{nome}/diferencas` |
| Aprovar, ou voltar a uma versão | **Aprovar** / **Voltar a esta** | `decidir_versao` | `POST /v1/coletores/{nome}/usar` |
| Guardar como se usa | **Scripts → Roteiros** | `salvar_roteiro` | `PUT /v1/roteiros/{nome}` |

- Ficam guardadas as cinco últimas versões aprovadas, e a que está em uso nunca é apagada.
- Se a IA partiu de uma versão antiga, o serviço avisa em vez de gravar por cima.
- Se uma versão começa a falhar, aparece em **Hoje**, com a opção de voltar.
- O script que você já baixou continua funcionando. Baixe de novo `datajud` e `djen` para a captura
  passar a dizer qual versão a trouxe.

## Publicações

- O mesmo texto em dias diferentes são publicações diferentes.
- Órgão julgador e partes saem da publicação enquanto não houver captura do processo.
- Desfecho, liminar e condenação são lidos só do trecho que decide. Citação de outro julgado não conta, e
  o que veio do texto aparece como `inferido`.
- Segredo de justiça, justiça gratuita e liminar: o "sim" de uma fonte vence o "não" de outra, que costuma
  ser só o padrão do sistema.

As fichas são refeitas sozinhas ao subir. Para preencher as partes das publicações que já estão na base,
reprocesse as capturas do DJEN: `reanalisar_defasadas` mostra o efeito antes de aplicar.

## Ajustar sem trocar a imagem

- **Scripts → Regras:** o que o serviço procura nos textos para dizer desfecho, liminar, acordo. A IA
  mede e propõe (`propor_regra_de_indicador`), você aprova, e dá para voltar à do pacote.
- **Scripts → Parsers → Scripts locais:** o que só existe na sua VPS e o que a imagem já superou, com
  **Arquivar**. No MCP, `arquivar_script_local`.

## O que muda para quem já usa

- `contar` por etiqueta conta o processo em cada etiqueta que ele tem, e campo desconhecido vira erro.
- O id das publicações do DJEN mudou. `id_origem`, o número que o DJEN dá, continua o mesmo.

## Atualização

- Há uma migração (`0014`), rápida: cria duas tabelas vazias e acrescenta colunas opcionais. Ela roda ao
  subir. Faça o backup antes.
- Voltar à versão anterior: restaure o backup junto com a imagem anterior.
