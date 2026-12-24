#!/usr/bin/env bash
# Look for secrets and private details in text that will be public.
#
#   public-text.sh < draft.md   reads a text
#   public-text.sh BASE HEAD    reads the commits after BASE and their messages
#
# DEPOSITAR_PUBLIC_TEXT_DENY_LIST can name a file outside the repository with
# one text per line that must not appear either.
set -euo pipefail

security="$(dirname -- "${BASH_SOURCE[0]}")/../../../.github/security"
words=
if [[ -n "${DEPOSITAR_PUBLIC_TEXT_DENY_LIST:-}" ]]; then
  words=$(grep . "$DEPOSITAR_PUBLIC_TEXT_DENY_LIST") || {
    echo 'The private list is missing or empty.' >&2
    exit 2
  }
fi
found=0

scan() {
  "${GITLEAKS_BINARY:-gitleaks}" "$@" --ignore-gitleaks-allow --redact \
    --verbose --no-banner --log-level warn || found=1
}

denied() {
  local count
  [[ -n "$words" ]] || return 0
  # Through a file, because everyone can read the arguments of a program.
  count=$(grep -ciFf <(printf '%s\n' "$words") || (($? == 1)) )
  if ((count)); then
    echo "$count lines have a text of the private list." >&2
    found=1
  fi
}

if (($#)); then
  # secret-scan.sh says why there are two rounds.
  for merges in '--max-parents=2 remerge' '--min-parents=3 first-parent'; do
    range=("${merges% *}" "--diff-merges=${merges#* }" "$1..$2")
    scan git --config "$security/public-text.toml" --log-opts "${range[*]}" .
    added=$(git log -p -U0 --format= "${range[@]}")
    added=$(grep '^+' <<< "$added" || true)
    denied <<< "$added"
  done
  text=$(git log --format=%B "$1..$2")
else
  text=$(cat)
fi
scan stdin --config "$security/gitleaks.toml" <<< "$text"
scan stdin --config "$security/public-text.toml" <<< "$text"
denied <<< "$text"
if ((found)); then
  echo 'Allow a value in .github/security/public-text.toml, with a reason.' >&2
fi
exit "$found"
