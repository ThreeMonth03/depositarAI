#!/usr/bin/env bash
# Install locked packages, or only compare the Python packages with the lock:
#   packages.sh [--check] DIRECTORY NAME...
# Each name gets a folder of its own in DIRECTORY.
set -euo pipefail

mode=()
if [[ ${1:-} == --check ]]; then
  mode=(--check --offline)
  shift
  if [[ ! " ${*:2}" =~ ^(\ (checks|docs|release))+$ ]]; then
    echo '--check compares only the packages checks, docs and release.' >&2; exit 2
  fi
fi
usage='Usage: packages.sh [--check] DIRECTORY NAME...'
directory=$(realpath -m -- "${1:?$usage}")
: "${2:?$usage}"
# shellcheck source=scripts/ci/install/tools.env
source scripts/ci/install/tools.env

export PATH="$directory/uv:$PATH" UV_LINK_MODE=copy
found=$(uv --version 2> /dev/null || true)
if [[ $found != "uv $uv_version "* ]]; then
  if ((${#mode[@]})); then
    echo "uv $uv_version isn't in $directory. The command without --check installs it." >&2; exit 1
  fi
  bash scripts/ci/install/install-tool.sh uv "$directory/uv"
fi

python_packages() {
  # Only jieba has no wheel. The setuptools of the lock builds it.
  UV_PROJECT_ENVIRONMENT="$directory/$name" uv sync --project dependencies --locked \
    --no-python-downloads "${mode[@]}" "${@/#/--only-group=}" \
    --no-build --no-binary-package jieba --no-build-isolation-package jieba
}

npm_packages() {
  mkdir -p -- "$directory/$name"
  cp -- "$1"/package.json "$1"/package-lock.json "$directory/$name/"
  bash scripts/ci/install/install-npm.sh "$directory/$name"
}

checks=(checkout typecheck coverage-report audit)
for name in "${@:2}"; do
  case $name in
    checks) python_packages "${checks[@]}" ;;
    dev)
      python_packages "${checks[@]}"
      # This adds the commands of the checkout, such as depositarai.
      uv pip install --python "$directory/dev" --no-deps --no-build-isolation --editable .
      ;;
    docs) python_packages docs ;;
    release) python_packages api api-test ;;
    web) npm_packages web ;;
    jscpd) npm_packages scripts/ci/source/jscpd ;;
    *)
      echo "Unknown name: $name" >&2; exit 2
      ;;
  esac
done
