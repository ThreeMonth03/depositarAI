#!/usr/bin/env bash
# Lint tracked YAML and the chart fixture output.
set -euo pipefail

git ls-files -z -- '*.yml' '*.yaml' |
  xargs -0 -r yamllint --strict -c .yamllint.yml --
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
bash scripts/ci/images/render-chart-fixtures.sh helm "$scratch" --yaml
yamllint --strict -c .yamllint.yml "$scratch"
python3 -B -m scripts.ci.source.lint_chart_config_yaml "$scratch"
