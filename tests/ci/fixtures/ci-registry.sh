#!/usr/bin/env bash
set -euo pipefail
case "${1:?}" in
  login) cat > /dev/null && echo '{}' > "${DOCKER_CONFIG:?}/config.json" ;;
  pull)
    printf '%s\n' "${FIXTURE_PULL:?}"
    [[ "$FIXTURE_PULL" == "Digest: "* ]]
    ;;
  buildx)
    if [[ $2 == create ]]; then printf '%s\n' "$@"; fi
    [[ $2 == bake ]] || exit 0
    while [[ $1 != --metadata-file ]]; do shift; done
    printf '{"ci": {"containerimage.digest": "%s"}}' "${FIXTURE_BUILT:?}" > "$2"
    ;;
  *)
    printf 'unexpected Docker invocation: %s\n' "$1" >&2; exit 2
    ;;
esac
