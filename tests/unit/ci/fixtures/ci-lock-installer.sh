#!/usr/bin/env bash
# Supply tiny installer outputs for the offline hosted cache-miss probe.
set -euo pipefail
case ${0##*/} in
  install-python-profile.sh)
    prefix=$6
    mkdir -p "$prefix/bin"
    printf '#!/bin/sh\nprintf "[]\\n"\n' > "$prefix/bin/python"
    chmod +x "$prefix/bin/python"
    ;;
  install-checkout-tests.sh|install-npm.sh)
    ;;
  fetch-k3s-schemas.sh)
    mkdir -p "$1"
    ;;
  fetch-observability-fixtures.sh)
    mkdir -p "$1"
    ln -s /usr/bin/true "$1/promtool"
    ;;
  *)
    echo 'Unexpected lock fixture installer' >&2
    exit 1
    ;;
esac
