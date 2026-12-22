#!/usr/bin/env bash
set -eu
case "${1:-}" in
  verify) exit 0 ;;
  pkey) printf 'test-public-key\n'; exit 0 ;;
  x509)
    case " $* " in
      *' -text '*) printf 'CA:TRUE\n' ;;
      *' -pubkey '*) printf 'test-public-key\n' ;;
      *) ;;
    esac
    exit 0
    ;;
  *) exit 41 ;;
esac
