#!/usr/bin/env bash
# Tudo o que o CI confere, em paralelo e com um comando só (D-122).
#
#   ./verificar.sh              qualidade e testes; sai com erro se algo falhar
#   ./verificar.sh qualidade    formatação, lint, tipos e biblioteca
#   ./verificar.sh testes 2/4   uma das quatro partes da suíte (é o que cada máquina do CI roda)
#   ./verificar.sh estresse 1/3 parte dos cenários de carga, no tamanho de DATALAKE_ESTRESSE_ESCALA
#   ./verificar.sh cobertura    junta as partes rodadas com COBERTURA=1 e confere o piso (D-251)
#   ./verificar.sh provas       tenta quebrar o serviço e o compara com a última versão publicada
#
# PROCESSOS=4 divide a parte pedida entre quatro processos na mesma máquina (D-164). Os cenários de
# carga medem tempo de resposta: rodam depois, um de cada vez, com a máquina só para eles (D-175).
set -uo pipefail
cd "$(dirname "$0")"

qualidade() {
  uv run ruff format --check . &&
    uv run ruff check src tests pacotes examples &&
    uv run mypy &&
    uv run datalake biblioteca
}

# Os arquivos vão do maior para o menor, um para cada parte: ficam com tempo parecido, e um
# arquivo de teste novo entra sozinho.
parte_da_suite() {
  local parte=${1%/*} total=${1#*/} arquivos
  arquivos=$(find tests -name 'test_*.py' ! -name test_estresse.py -printf '%s %p\n' | sort -k1,1nr -k2 |
    awk -v p="$parte" -v t="$total" '(NR - 1) % t == p - 1 {print $2}')
  # shellcheck disable=SC2086
  if [ -n "${COBERTURA:-}" ]; then
    COVERAGE_CORE=sysmon uv run --no-sync coverage run -m pytest -q -p no:cacheprovider $arquivos
  else
    uv run --no-sync pytest -q -p no:cacheprovider $arquivos
  fi
}

# Junta o que as partes da suíte mediram (COBERTURA=1) e acusa se caiu do piso do pyproject.
cobertura() {
  uv run --no-sync coverage combine -q && uv run --no-sync coverage report "$@"
}

testes() {
  local parte=${1%/*} total=${1#*/} n=${PROCESSOS:-1} pasta k erro=0
  local -a filhos=()
  if [ "$n" -le 1 ]; then
    parte_da_suite "$1" || erro=1
    estresse "$1" || erro=1
    return $erro
  fi
  pasta=$(mktemp -d)
  for ((k = 0; k < n; k++)); do
    parte_da_suite "$((parte + k * total))/$((total * n))" >"$pasta/$k" 2>&1 &
    filhos[k]=$!
  done
  for ((k = 0; k < n; k++)); do
    wait "${filhos[$k]}" || erro=1
    cat "$pasta/$k"
  done
  rm -rf "$pasta"
  estresse "$1" || erro=1
  return $erro
}

# Um cenário de cada vez na máquina: aqui o que se mede é o tempo de resposta.
estresse() {
  local parte=${1%/*} total=${1#*/} todos casos
  todos=$(uv run --no-sync pytest --collect-only -q tests/test_estresse.py | grep '::') || return 1
  casos=$(awk -v p="$parte" -v t="$total" '(NR - 1) % t == p - 1' <<<"$todos")
  [ -n "$casos" ] || return 0 # mais partes que cenários
  # shellcheck disable=SC2086
  uv run --no-sync pytest -s -p no:cacheprovider $casos
}

# Queda, disco cheio, corrida, entrada torta, atualização e velocidade contra a versão anterior
# (D-199). Aceita o nome das provas e as opções de tests/provas.py.
provas() {
  uv run --no-sync python -m tests.provas "$@"
}

case "${1:-tudo}" in
  qualidade) qualidade ;;
  testes) testes "${2:-1/1}" ;;
  estresse) estresse "${2:-1/1}" ;;
  provas) provas "${@:2}" ;;
  cobertura) cobertura "${@:2}" ;;
  tudo)
    saida=$(mktemp -d)
    trap 'rm -rf "$saida"' EXIT
    uv sync --frozen -q || exit 1
    declare -A processo
    qualidade >"$saida/qualidade" 2>&1 &
    processo[qualidade]=$!
    for i in 1 2 3 4; do
      parte_da_suite "$i/4" >"$saida/testes-$i" 2>&1 &
      processo[testes-$i]=$!
    done
    erro=0
    for nome in qualidade testes-1 testes-2 testes-3 testes-4; do
      if wait "${processo[$nome]}"; then
        echo "ok     $nome: $(tail -n 1 "$saida/$nome")"
      else
        erro=1
        echo "FALHOU $nome"
        tail -n 60 "$saida/$nome"
      fi
    done
    if estresse 1/1 >"$saida/estresse" 2>&1; then
      echo "ok     estresse: $(tail -n 1 "$saida/estresse")"
    else
      erro=1
      echo "FALHOU estresse"
      tail -n 60 "$saida/estresse"
    fi
    if provas >"$saida/provas" 2>&1; then
      echo "ok     provas: $(tail -n 1 "$saida/provas")"
    else
      erro=1
      echo "FALHOU provas"
      tail -n 60 "$saida/provas"
    fi
    exit $erro
    ;;
  *)
    echo "uso: ./verificar.sh [qualidade | testes PARTE/TOTAL | cobertura | estresse PARTE/TOTAL | provas]" >&2
    exit 2
    ;;
esac
