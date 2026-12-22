# Amostras DJEN de regressão

Casos fictícios no formato da API pública do Comunica/DJEN. Servem para o parser
`djen_publicacao_json`, o coletor `djen` e os indicadores da Issue #67. Não há dado
real: nomes, OAB e números CNJ são inventados. O dígito verificador dos CNJ foi
ajustado para o pipeline aceitar o processo (D-52).

A pasta `amostras/` continua reservada a capturas reais da produção e não entra no git.

## Casos

| Arquivo | O que cobre |
|---|---|
| `caso_multi_orgao_datas_acordo.json` | Quatro comunicações do mesmo processo: mudança de `1ª Vara` para `3ª Vara`; o mesmo texto em `2024-03-26` e `2025-08-26`; duplicata no mesmo dia (`2026-11-13`) para destinatários distintos; partes e advogados com OAB; sentença com *homologo o pacto celebrado... Com o trânsito em julgado, arquivem-se os autos*. |
| `caso_falso_positivo_citacao_outro_caso.json` | Despacho instrutório que cita ementa de outro CNJ com *LIMINAR DEFERIDA... SENTENÇA... HOMOLOGO O ACORDO... ARQUIVEM-SE OS AUTOS*. O dispositivo deste feito só intima para especificação de provas. Não deve disparar acordo, sentença, liminar, trânsito nem arquivamento. |
| `caso_html_longo_liminar_final.json` | Publicação com HTML/CSS/JS e mais de 50 mil caracteres; o deferimento da tutela de urgência está no dispositivo final. |

Cada `*.json` tem o `*.esperado.json` da saída do parser (D-07), atualizado na v7: id pela
data e pelo texto, polo dos destinatários em `partes`, sem CSS/JS e sem o miolo dos textos acima
de 50 mil caracteres. Os testes em `tests/test_djen_amostras_regressao.py` conferem o resultado
na ficha: órgão mais recente, partes, indicadores só do dispositivo e nenhum falso positivo da
ementa citada (D-123, D-124).
