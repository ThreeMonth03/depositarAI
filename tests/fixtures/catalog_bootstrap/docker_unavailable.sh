#!/usr/bin/env bash
set -eu
case "${1:-}" in
  ps|volume) exit 0 ;;
  version) exit 42 ;;
  *) exit 42 ;;
esac
