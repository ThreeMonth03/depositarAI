#!/usr/bin/env bash
# Fail on code that this branch copies, and list similar Python functions.
set -euo pipefail

base=$(git merge-base "${BASE_SHA:-refs/remotes/origin/main}" HEAD)
jscpd=scripts/ci/source/jscpd
compare() { # A folder that doesn't exist fails.
  "$jscpd/node_modules/.bin/jscpd" --config "$1" --no-colors \
    --baseline-from-ref "$base" --fail-on-new-clones --fail-on-empty "${@:2}"
}
# Images that share a pinned base get the same new pin in one update. That is
# no copied code, so source.json leaves these lines out.
compare "$jscpd/source.json" src scripts deploy .github web/src
# Tests may repeat short setup, so they have their own limits.
compare "$jscpd/tests.json" src scripts deploy web/src tests web/tests web/acceptance
timeout 30 python3 -B -m scripts.ci.source.similar_functions --base "$base" ||
  echo 'The list of similar functions is missing. This does not fail the check.'
