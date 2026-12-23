#!/usr/bin/env bash
# Lint every tracked shell script.
set -euo pipefail

git ls-files -z -- '*.sh' '*.bash' |
  xargs -0 -r shellcheck \
    --enable=add-default-case,avoid-nullary-conditions,check-extra-masked-returns \
    --enable=check-set-e-suppressed,check-unassigned-uppercase,require-double-brackets \
    --external-sources --source-path=SCRIPTDIR --source-path=. --
