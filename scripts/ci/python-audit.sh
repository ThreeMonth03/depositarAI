#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
project=${1:-dependencies}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

python3.13 -m venv "$scratch/env"
python="$scratch/env/bin/python"
uv="$scratch/env/bin/uv"
bash scripts/ci/install-uv.sh "$scratch/env/bin"

export_options=(--project "$project" --frozen --offline --no-python-downloads)
"$uv" export --project dependencies --frozen --offline --no-python-downloads \
  --only-group audit --quiet --output-file "$scratch/tools.txt"
"$python" -I -m pip install --disable-pip-version-check --no-deps \
  --require-hashes --only-binary=:all: -r "$scratch/tools.txt"
"$python" -I -m pip check

# The handbook and runtime groups conflict. PEP 751 exports preserve all
# locked versions and markers, including pins for Python 3.9 and 3.12.
mkdir "$scratch/lock"
"$uv" export "${export_options[@]}" --only-group docs --format pylock.toml \
  --quiet --output-file "$scratch/lock/pylock.docs.toml"
"$uv" export "${export_options[@]}" --all-groups --no-group docs \
  --format pylock.toml --quiet --output-file "$scratch/lock/pylock.other.toml"

# pip-audit reads PEP 751 directly and only needs the advisory service.
result=0
"$python" -I -m pip_audit --locked --strict --vulnerability-service pypi \
  --format json --desc off --aliases on --progress-spinner off \
  --output "$scratch/report.json" "$scratch/lock" || result=$?
if [[ "$result" -gt 1 || ! -s "$scratch/report.json" ]]; then
  echo 'pip-audit failed to produce a complete report. See its output above.' >&2
  exit 1
fi
"$python" -I -S -B scripts/ci/python_audit.py \
  "$project/uv.lock" "$scratch/report.json" scripts/ci/python-audit-allowlist.json
