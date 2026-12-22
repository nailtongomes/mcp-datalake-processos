#!/usr/bin/env bash
# Tudo o que o CI confere, em paralelo e com um comando só (D-122).
#
#   ./verificar.sh              qualidade e testes; sai com erro se algo falhar
#   ./verificar.sh qualidade    formatação, lint, tipos e biblioteca
#   ./verificar.sh testes 2/4   uma das quatro partes da suíte (é o que cada máquina do CI roda)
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
testes() {
  local parte=${1%/*} total=${1#*/} arquivos
  arquivos=$(find tests -name 'test_*.py' -printf '%s %p\n' | sort -k1,1nr -k2 |
    awk -v p="$parte" -v t="$total" '(NR - 1) % t == p - 1 {print $2}')
  # shellcheck disable=SC2086
  uv run pytest -q -p no:cacheprovider $arquivos
}

case "${1:-tudo}" in
  qualidade) qualidade ;;
  testes) testes "${2:-1/1}" ;;
  tudo)
    saida=$(mktemp -d)
    trap 'rm -rf "$saida"' EXIT
    uv sync --frozen -q || exit 1
    declare -A processo
    qualidade >"$saida/qualidade" 2>&1 &
    processo[qualidade]=$!
    for i in 1 2 3 4; do
      testes "$i/4" >"$saida/testes-$i" 2>&1 &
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
    exit $erro
    ;;
  *)
    echo "uso: ./verificar.sh [qualidade | testes PARTE/TOTAL]" >&2
    exit 2
    ;;
esac
