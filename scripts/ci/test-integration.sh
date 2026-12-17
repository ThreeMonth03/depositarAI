#!/usr/bin/env bash
set -euo pipefail
suite=${1-all}
pytest=(python3 -B -m pytest -v --durations=25)
if (( $# > 1 )); then exit 64; fi
case "$suite" in all|core|contracts|runtime) ;; *) exit 64 ;; esac

if [[ "$suite" == all || "$suite" == core ]]; then
  bash scripts/ci/check-core-shell.sh
  python3 scripts/ci/search_syntax.py
  docker compose --env-file deploy/env/catalog.env.example \
    --file deploy/compose/compose.catalog.yaml config --format json |
    python3 scripts/validate_catalog_compose.py
  DEPOSITAR_TEST_HOST_CORE=1 "${pytest[@]}" tests search/tests \
    -m 'host_search or (integration and not (dedicated or host_runtime or host_contracts))'
fi

if [[ "$suite" == all || "$suite" == contracts ]]; then
  "${pytest[@]}" --check-test-tiers -m host_contracts
fi

if [[ "$suite" == all || "$suite" == runtime ]]; then
  "${pytest[@]}" tests -m host_runtime
fi
