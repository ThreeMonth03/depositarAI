#!/usr/bin/env bash
set -eu
{
  printf 'CALL'
  for argument in "$@"; do
    printf '\t%s' "$argument"
  done
  printf '\n'
} >>"$FAKE_DOCKER_LOG"
case "${1:-}" in
  ps|volume|version) exit 0 ;;
  image)
    printf '%s\n' '{"id":"sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
    exit 0
    ;;
  run)
    IFS= read -r password
    [[ "$password" =~ ^[0-9a-f]{64}$ ]] || exit 44
    count=0
    [[ ! -f "$FAKE_DOCKER_COUNT" ]] || count=$(<"$FAKE_DOCKER_COUNT")
    count=$((count + 1))
    printf '%s' "$count" >"$FAKE_DOCKER_COUNT"
    if [[ "$count" == 1 ]]; then
      printf '%s\n' "\$2y\$12\$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    else
      printf '%s\n' "\$2y\$12\$BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
    fi
    exit 0
    ;;
  *) exit 42 ;;
esac
