#!/usr/bin/env bash
set -eu
count=0
[[ ! -f "$FAKE_OPENSSL_COUNT" ]] || count=$(<"$FAKE_OPENSSL_COUNT")
count=$((count + 1))
printf '%s' "$count" >"$FAKE_OPENSSL_COUNT"
[[ "$count" -ne 1 ]] || exit 43
case "$count" in
  1) printf '%064d\n' 0 ;;
  2) printf '%064d\n' 1 ;;
  *) printf '%064d\n' 2 ;;
esac
