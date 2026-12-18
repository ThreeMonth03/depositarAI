#!/usr/bin/env bash
set -eu
case "${1:-}" in
  ps|volume|version) exit 0 ;;
  image) printf '%s\n' "$FAKE_IMAGE_METADATA"; exit 0 ;;
  run) exit 99 ;;
  *) exit 42 ;;
esac
