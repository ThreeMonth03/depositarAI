#!/usr/bin/env bash
# Map an installer's stdout to the workflow's environment and PATH.
set -euo pipefail
installer=${1:?Expected an installer or versions}
script_dir="$(dirname -- "${BASH_SOURCE[0]}")"

require_command_file() {
  [[ -f "$1" && ! -L "$1" ]] ||
    {
      echo 'Expected a GitHub Actions command file.' >&2; exit 1
    }
}

if [[ "$installer" == versions ]]; then
  require_command_file "${GITHUB_OUTPUT:-}"
  # shellcheck source=scripts/ci/install/tools.env
  source "$script_dir/tools.env"
  printf 'node=%s\npython=%s\n' "$node_version" "$python_version" >> "$GITHUB_OUTPUT"
  exit 0
fi

case "$installer" in
  install-*) [[ "$installer" != */* ]] ;;
  *)
    echo 'Expected an installer name.' >&2; exit 1
    ;;
esac
lines="$(bash "$script_dir/$installer.sh" "${@:2}")"
environment=() paths=()
while IFS= read -r line; do
  case "$line" in
    PATH=/*) paths+=("${line#PATH=}") ;;
    DOCKER_CONFIG=/* | K3S_STAGING_SCHEMAS=/* | LD_LIBRARY_PATH=/* | OBSERVABILITY_FIXTURE_MMDB=/*)
      environment+=("$line")
      ;;
    '') ;;
    *)
      echo 'Expected installer environment assignments.' >&2; exit 1
      ;;
  esac
done <<< "$lines"
if ((${#paths[@]})); then require_command_file "${GITHUB_PATH:-}"; fi
if ((${#environment[@]})); then require_command_file "${GITHUB_ENV:-}"; fi
if ((${#paths[@]})); then printf '%s\n' "${paths[@]}" >> "$GITHUB_PATH"; fi
if ((${#environment[@]})); then printf '%s\n' "${environment[@]}" >> "$GITHUB_ENV"; fi
