#!/usr/bin/env bash
# Look for known security problems in the locked Python packages.
set -euo pipefail

project=${1:-dependencies}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

export_options=(--project "$project" --frozen --offline --no-python-downloads)
if [[ -z ${CI_ENV:-} ]]; then
  bash scripts/ci/install/packages.sh "$scratch" checks
  PATH="$scratch/checks/bin:$scratch/uv:$PATH"
fi

# The handbook and runtime groups conflict. PEP 751 exports preserve all
# locked versions and markers, including pins for Python 3.9 and 3.12.
mkdir "$scratch/lock"
uv export "${export_options[@]}" --only-group docs --format pylock.toml \
  --quiet --output-file "$scratch/lock/pylock.docs.toml"
uv export "${export_options[@]}" --all-groups --no-group docs \
  --format pylock.toml --quiet --output-file "$scratch/lock/pylock.other.toml"

# pip-audit reads PEP 751 directly and only needs the advisory service.
result=0
python3 -I -m pip_audit --locked --strict --vulnerability-service pypi \
  --format json --desc off --aliases on --progress-spinner off \
  --output "$scratch/report.json" "$scratch/lock" || result=$?
if [[ "$result" -gt 1 || ! -s "$scratch/report.json" ]]; then
  echo 'pip-audit failed to produce a complete report. See its output above.' >&2
  exit 1
fi
PYTHONPATH=src:. python3 -P -S -B -m scripts.ci.source.python_audit \
  "$project/uv.lock" "$scratch/report.json" scripts/ci/source/python-audit-allowlist.json
