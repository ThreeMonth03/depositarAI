#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_dir"
export PYTHONDONTWRITEBYTECODE=1

action=${1:-check}
if [[ $# -gt 1 || ! "$action" =~ ^(install|install-ci|check|format)$ ]]; then
  echo 'Usage: python-lint.sh [install|install-ci|check|format]' >&2
  exit 2
fi

tool_policy() {
  python3 -I -B - search/api/requirements-test.lock "$1" <<'PY'
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re
import sys

mode = sys.argv[2]
local_tools = {"ruff", "vulture"}
ci_tools = {
    "import-linter", "click", "grimp", "rich", "markdown-it-py", "mdurl",
    "pygments",
    "shellcheck-py", "yamllint", "pathspec", "pyyaml",
}
required = local_tools | ci_tools if mode == "install-ci" else local_tools
selected = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    match = re.match(r"^([a-z0-9-]+)==([^ ;]+)", line)
    if match is None:
        continue
    name, pinned = match.groups()
    if name not in required and name != "tomli":
        continue
    if name in selected or not re.search(r" --hash=sha256:[0-9a-f]{64}$", line):
        raise SystemExit("Invalid lint tool requirements lock.")
    selected[name] = (pinned, line)
if not required <= selected.keys():
    raise SystemExit("Lint tool pins are missing from the existing lock.")
if mode.startswith("install"):
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Activate a Python virtual environment before install.")
    print("\n".join(line for _, line in selected.values()))
else:
    try:
        matched = all(
            version(name) == selected[name][0] for name in local_tools
        )
    except PackageNotFoundError:
        matched = False
    if not matched:
        raise SystemExit("Install the locked lint tools before running checks.")
PY
}

if [[ "$action" == install* ]]; then
  requirements_file=$(mktemp)
  trap 'rm -f "$requirements_file"' EXIT
  tool_policy "$action" > "$requirements_file"
  python3 -I -B -m pip install --disable-pip-version-check --no-deps \
    --require-hashes --only-binary=:all: -r "$requirements_file"
  if [[ "$action" == install-ci ]]; then
    python3 -I -B -m pip check
  fi
  tool_policy versions
  exit
fi

tool_policy versions
lint_roots=(search scripts tests deploy/docker)
if [[ "$action" == format ]]; then
  recipe_paths=$(python3 -I -S -B scripts/ci/catalog-summary.py --paths)
  python3 -I -B -m ruff format --no-cache \
    --config "extend-exclude = $recipe_paths" "${lint_roots[@]}"
  exit
fi

python3 -I -B -m ruff check --no-cache "${lint_roots[@]}"
python3 -I -B -m ruff format --check --no-cache "${lint_roots[@]}"
bash scripts/ci/python-unused.sh
