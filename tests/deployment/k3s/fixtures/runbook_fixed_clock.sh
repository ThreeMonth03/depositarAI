# shellcheck shell=bash
fixed_now=$1
shift
date() {
  if [[ $* == '-u +%s' ]]; then
    printf '%s\n' "$fixed_now"
  else
    command date "$@"
  fi
}
