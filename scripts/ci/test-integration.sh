#!/usr/bin/env bash
set -euo pipefail
suite=${1-all}
if (( $# > 1 )); then exit 64; fi
case "$suite" in
  all|core|contracts|runtime|core-offline|catalog-compose|runtime-offline|runtime-docker) ;;
  *) exit 64 ;;
esac

parallel=()
if [[ "$suite" == core-offline || "$suite" == contracts ]]; then
  workers=${PYTEST_WORKERS:-}
  if [[ -z "$workers" ]]; then
    workers=$(nproc)
    if [[ -n "${CI_DEV_EVENT:-}" ]]; then
      # The two suites share the local CI CPU slice.
      workers=$(((workers + 1) / 2))
    fi
  fi
  parallel=(-n "$workers" --maxprocesses=4 --dist loadgroup -q)
fi

catalog_compose() {
  docker compose --env-file deploy/env/catalog.env.example \
    --file deploy/compose/compose.catalog.yaml config --format json |
    python3 scripts/validate_catalog_compose.py
}

if [[ "$suite" == all || "$suite" == core ]]; then
  bash scripts/ci/check-core-shell.sh
  python3 scripts/ci/search_syntax.py
  catalog_compose
elif [[ "$suite" == catalog-compose ]]; then
  catalog_compose
fi

if [[ "$suite" == all || "$suite" == core || "$suite" == core-offline ]]; then
  DEPOSITAR_TEST_HOST_CORE=1 bash scripts/ci/run-pytest.sh \
    --ci-test-suite=host-core "${parallel[@]}" tests search/tests \
    -m 'host_search or (integration and not (dedicated or host_runtime or host_contracts))'
fi

if [[ "$suite" == all || "$suite" == contracts ]]; then
  bash scripts/ci/run-pytest.sh \
    --ci-test-suite=host-contracts "${parallel[@]}" --check-test-tiers -m host_contracts
fi

case "$suite" in
  all|runtime) marks=host_runtime ;;
  runtime-offline) marks='host_runtime and not docker_daemon' ;;
  runtime-docker) marks='host_runtime and docker_daemon' ;;
  *) exit 0 ;;
esac
bash scripts/ci/run-pytest.sh "--ci-test-suite=$suite" tests -m "$marks"
