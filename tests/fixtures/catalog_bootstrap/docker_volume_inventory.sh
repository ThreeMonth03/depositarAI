#!/usr/bin/env bash
set -eu
printf '%s\n' "$*" >>"$FAKE_DOCKER_LOG"
case "${1:-}" in
  ps) exit 0 ;;
  volume)
    if [[ "$FAKE_VOLUME_EXISTS" == 1 ]]; then
      printf '%s\n' "$FAKE_INDEX_VOLUME"
      exit 0
    fi
    exit 47
    ;;
  *) exit 48 ;;
esac
