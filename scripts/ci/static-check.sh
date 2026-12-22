#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/tools.env
source "$(dirname -- "${BASH_SOURCE[0]}")/tools.env"

base_commit() {
  if [[ -n "${BASE_SHA:-}" ]]; then
    git rev-parse --verify --end-of-options "${BASE_SHA}^{commit}"
  else
    git merge-base origin/main HEAD
  fi
}

review_added() {
  reviewdog -f=rdjson -filter-mode=added -fail-level=any -reporter=local -diff="$1"
}

case "${1:?Select a static check}" in
  imports)
    base=$(base_commit)
    ruff check --config ruff.toml --config 'lint.per-file-ignores = {}' \
      --no-cache --select I --exit-zero --output-format rdjson \
      search scripts tests deploy |
      review_added "git diff --no-ext-diff --no-color $base HEAD --"
    ;;
  ruff-changed)
    base=$(base_commit)
    ruff check --config scripts/ci/ruff-changed.toml --no-cache \
      --output-format rdjson --exit-zero -- search scripts tests deploy |
      review_added "git diff -U0 --no-ext-diff --no-textconv --no-color $base --"
    ;;
  yaml) bash "$(dirname -- "${BASH_SOURCE[0]}")/yaml-check.sh" ;;
  lua)
    git ls-files -z -- '*.lua' |
      xargs -0 -r luacheck --no-default-config --no-config --std ngx_lua --codes --
    ;;
  shell)
    base=$(base_commit)
    bash scripts/ci/shellcheck-changed.sh "$base"
    ;;
  type-baseline)
    if [[ -e .basedpyright/baseline.json ]] || grep -q baselineFile pyproject.toml; then
      echo 'Fix the type errors instead of recording them in a baseline.' >&2; exit 1
    fi ;;
  public-diff) base=$(base_commit); head=$(git rev-parse HEAD); python3 -I -S -B scripts/ci/contribution.py --diff "$base" "$head" ;;
  contribution)
    if [[ -n "${PR_EVENT:-}" ]]; then
      python3 -I -S -B scripts/ci/contribution.py --kind pull_request \
        --repository ThreeMonth03/depositarAI --event "$PR_EVENT"
    else
      if [[ "${GITHUB_EVENT_NAME:-}" != pull_request ]]; then
        echo 'Set PR_EVENT to validate the pull request description with its event JSON.'
      fi
      python3 -I -S -B scripts/ci/contribution.py
    fi
    ;;
  source)
    scanner=${GITLEAKS_BINARY:-$(command -v gitleaks || true)}
    if [[ -z "$scanner" ]]; then
      echo 'Set GITLEAKS_BINARY to the verified Gitleaks executable.' >&2
      exit 2
    fi
    if [[ -z "${STATIC_SOURCE_DIR:-}" ]]; then
      scratch=$(mktemp -d)
      trap 'rm -rf -- "$scratch"' EXIT
      STATIC_SOURCE_DIR="$scratch/package"
    fi
    bash scripts/ci/source-package.sh "$STATIC_SOURCE_DIR" "$(git rev-parse HEAD)" "$scanner"
    ;;
  duplication) base=$(base_commit); python3 -I -S -B scripts/ci/duplication.py --base "$base" ;;
  web-suppressions) base=$(base_commit); python3 -B -m scripts.ci.exception_lifecycle --eslint-baseline --base "$base" ;;
  docs)
    scratch=$(mktemp -d)
    trap 'rm -rf -- "$scratch"' EXIT
    "$2" -m mkdocs build --strict --site-dir "$scratch/site"
    ;;
  web-build)
    scratch=$(mktemp -d)
    trap 'rm -rf -- "$scratch"' EXIT
    npm --prefix web run build -- --outDir "$scratch/site"
    ;;
  k3s-lint)
    values=tests/deployment/k3s/values.yaml
    cpu=deploy/k3s/values-shadow-cpu.yaml
    k3s_args=(deploy/k3s/chart --namespace depositarai-shadow --kube-version "$k3s_schema_version" -f "$values")
    helm lint --strict "${k3s_args[@]}"
    helm lint --strict "${k3s_args[@]}" -f "$cpu"
    helm lint --strict "${k3s_args[@]}" -f "$cpu" -f tests/deployment/k3s/values-staging.yaml
    ;;
  observability-lint)
    chart=deploy/charts/observability
    values=tests/deployment/observability/values.yaml
    helm lint --strict "$chart" --namespace depositarai-shadow --kube-version 1.34.0 -f "$values"
    helm lint --strict "$chart" --namespace depositarai-metrics --kube-version "$k3s_schema_version" \
      -f deploy/k3s/values-metrics.yaml
    helm lint --strict "$chart" --namespace fixture-observability --kube-version "$k3s_schema_version" \
      -f deploy/k3s/values-observability.yaml -f "$values" --set-string productNamespace=fixture-product
    ;;
  *) echo 'Unknown static check.' >&2; exit 2 ;;
esac
