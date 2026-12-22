#!/usr/bin/env bash
set -euo pipefail
case "${1:?}" in
  login) cat >/dev/null ;;
  pull)
    printf '%s\n' "${FIXTURE_PULL:?}"
    [[ "$FIXTURE_PULL" == "Digest: "* ]]
    ;;
  *) printf 'unexpected Docker invocation: %s\n' "$1" >&2; exit 2 ;;
esac
