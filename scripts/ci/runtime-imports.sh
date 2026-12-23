#!/usr/bin/env bash
# Verify the built image itself; source bind mounts must not mask missing files.
set -euo pipefail

if [[ "$#" -ne 2 ]]; then
  echo 'Usage: runtime-imports.sh IMAGE {conversation|web|reranker}' >&2
  exit 64
fi

image="$1"
role="$2"
if [[ -z "$image" || "$image" == -* ]]; then
  echo 'Error: a Docker image reference is required.' >&2
  exit 64
fi
case "$role" in
  conversation|web) interpreter='/usr/local/bin/python' ;;
  reranker) interpreter='/opt/conda/bin/python' ;;
  *)
    echo 'Error: unsupported runtime import role.' >&2
    exit 64
    ;;
esac

gid=$(id -g)
docker run --rm --interactive --runtime runc --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$UID:$gid" \
  --cpus 2 --memory 2g --pids-limit 96 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777 \
  --entrypoint "$interpreter" "$image" -I -B - "$role" \
  < "$(dirname "${BASH_SOURCE[0]}")/runtime_imports.py"
