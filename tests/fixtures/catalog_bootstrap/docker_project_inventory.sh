#!/usr/bin/env bash
set -eu
printf '%s\n' "$*" >>"$FAKE_DOCKER_LOG"
case "${1:-}" in
  ps)
    [[ " $* " != *" label=com.docker.compose.project=$FAKE_DOCKER_PROJECT "* ]] \
      || printf '%s\n' '0123456789ab'
    exit 0
    ;;
  volume) exit 0 ;;
  *) exit 42 ;;
esac
