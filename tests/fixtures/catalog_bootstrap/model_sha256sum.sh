#!/usr/bin/env bash
set -eu
if [[ $# -eq 1 ]]; then
  case "$1" in
    */ollama/models/"$FAKE_MODEL_MANIFEST"|*/ollama/models/"$FAKE_V2_MANIFEST")
      printf '%s  %s\n' '3b190e632ef8093f7118dff7c98d8575e1a8fa70e133e86bf74e77b666f2df31' "$1"
      exit 0
      ;;
    */ollama/models/blobs/sha256-*)
      name="${1##*/sha256-}"
      case "$name" in
        "$FAKE_MODEL_DIGEST"|"$FAKE_CONFIG_DIGEST"|"$FAKE_PARAMS_DIGEST")
          printf '%s  %s\n' "$name" "$1"
          exit 0
          ;;
        *) ;;
      esac
      ;;
    *) ;;
  esac
fi
exec /usr/bin/sha256sum "$@"
