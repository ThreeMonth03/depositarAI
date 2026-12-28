#!/usr/bin/env bash
# Look for secrets and private details in text that will be public.
#
#   public-text.sh < draft.md   reads a text
#   public-text.sh BASE HEAD    reads the commits after BASE and their messages
#
# DEPOSITAR_PUBLIC_TEXT_DENY_LIST can name a file outside the repository with
# one text per line that must not appear either.
set -euo pipefail
# shellcheck source=scripts/ci/source/gitleaks.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/gitleaks.sh"

words=
if [[ -n "${DEPOSITAR_PUBLIC_TEXT_DENY_LIST:-}" ]]; then
  words=$(grep . "$DEPOSITAR_PUBLIC_TEXT_DENY_LIST") || {
    echo 'The private list is missing or empty.' >&2
    exit 2
  }
fi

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
  for round in "${rounds[@]}"; do
    read -ra range <<< "$round $1..$2"
    scan public-text git --log-opts "${range[*]}" .
    added=$(git log -p -U0 --format= "${range[@]}")
    added=$(grep '^+' <<< "$added") || [[ $? == 1 ]] || exit 2
    denied <<< "$added"
  done
  text=$(git log --format=%B "$1..$2")
else
  text=$(cat)
fi
scan gitleaks stdin <<< "$text"
scan public-text stdin <<< "$text"
denied <<< "$text"
if ((found)); then
  echo 'Allow a value in .github/security/public-text.toml, with a reason.' >&2
fi
exit "$found"
