#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.."
project=${1:-dependencies}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

export_options=(--project "$project" --frozen --offline --no-python-downloads)
if [[ -n ${CI_ENV:-} ]]; then
  python="$CI_ENV/audit/bin/python"
  uv=$(command -v uv)
else
  python3.13 -m venv "$scratch/env"
  python="$scratch/env/bin/python"
  uv="$scratch/env/bin/uv"
  bash scripts/ci/install/install-uv.sh "$scratch/env/bin"
  PATH="$scratch/env/bin:$PATH" bash scripts/ci/install/install-python-profile.sh \
    --profile audit --python "$python" --prefix "$scratch/env" \
    --export "$scratch/tools.txt"
fi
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
PYTHONPATH=src "$python" -P -S -B scripts/ci/source/python_audit.py \
  "$project/uv.lock" "$scratch/report.json" scripts/ci/source/python-audit-allowlist.json
