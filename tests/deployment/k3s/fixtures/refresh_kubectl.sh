#!/bin/sh
case "$5:$6" in
  get:pods) cat "${0%/*}/pods.json" ;;
  get:*) printf '%s' '{"name": "目錄"}' ;;
  create:*) cat ;;
  rollout:*) printf '%s' 'complete' ;;
  *)
    printf '%s' 'kubectl failed' >&2; exit 1
    ;;
esac
