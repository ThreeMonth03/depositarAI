#!/usr/bin/env bash
# Look for secrets in every commit that HEAD can reach.
set -euo pipefail

security="$(dirname -- "${BASH_SOURCE[0]}")/../../../.github/security"

shallow=$(git rev-parse --is-shallow-repository)
if [[ "$shallow" != false ]]; then
  echo 'The history is not complete. Run "git fetch --unshallow".' >&2
  exit 1
fi
# The first round shows what a merge of two commits changed by hand. Git can't
# do this for a merge of three or more, so the second round shows those whole.
for merges in '--max-parents=2 --diff-merges=remerge' \
  '--min-parents=3 --diff-merges=first-parent'; do
  "${GITLEAKS_BINARY:-gitleaks}" git --config "$security/gitleaks.toml" \
    --ignore-gitleaks-allow --redact --verbose --no-banner --log-level warn \
    --log-opts "$merges HEAD" .
done
