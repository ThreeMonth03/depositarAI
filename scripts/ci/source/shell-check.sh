#!/usr/bin/env bash
# Check the format of every tracked shell script, and lint it.
set -euo pipefail

git ls-files -z -- '*.sh' '*.bash' | xargs -0 -r shfmt --diff --
git ls-files -z -- '*.sh' '*.bash' |
  xargs -0 -r shellcheck \
    --enable=add-default-case,avoid-nullary-conditions,check-extra-masked-returns \
    --enable=check-set-e-suppressed,check-unassigned-uppercase,require-double-brackets \
    --external-sources --source-path=SCRIPTDIR --source-path=. --
