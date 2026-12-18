#!/usr/bin/env bash
set -eu
case "${1:-}" in
  ps) printf '%s\n' '0123456789ab'; exit 0 ;;
  *) exit 42 ;;
esac
