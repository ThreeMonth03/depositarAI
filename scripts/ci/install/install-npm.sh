#!/usr/bin/env bash
# Install the locked packages of a Node project, without running their scripts.
set -euo pipefail
if [[ $# == 0 || $# -gt 2 || ($# == 2 && $2 != --prefer-offline) ]]; then
  echo 'Usage: install-npm.sh PROJECT [--prefer-offline]' >&2
  exit 2
fi
project=$1
shift
exec npm ci --prefix "$project" --ignore-scripts --no-audit --no-fund "$@"
