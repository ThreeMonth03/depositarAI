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
  install-checkout-tests.sh | install-npm.sh)
    ;;
  install-tool.sh)
    mkdir -p "$2"
    if [[ $1 == observability-fixtures ]]; then
      ln -s /usr/bin/true "$2/promtool"
    fi
    ;;
  *)
    echo 'Unexpected lock fixture installer' >&2
    exit 1
    ;;
esac
