#!/usr/bin/env bash
# Look for secrets in every commit that HEAD can reach.
set -euo pipefail
# shellcheck source=scripts/ci/source/gitleaks.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/gitleaks.sh"

shallow=$(git rev-parse --is-shallow-repository)
if [[ "$shallow" != false ]]; then
  echo 'The history is not complete. Run "git fetch --unshallow".' >&2
  exit 1
fi
for round in "${rounds[@]}"; do
  scan gitleaks git --log-opts "$round HEAD" .
done
exit "$found"
