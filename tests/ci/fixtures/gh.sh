#!/usr/bin/env bash
# Stand in for `gh api`: answer from $ANSWERS, and note every change there.
set -euo pipefail

: "${ANSWERS:?}" "${GH_REPO:?}"
filter=.
changes=()
while shift && (($#)); do
  case "$1" in
    --jq) filter=$2 && shift ;;
    -f | -X) changes+=("$2") && shift ;;
    --paginate | --silent) ;;
    *) path=${1#"repos/$GH_REPO/"} ;;
  esac
done
echo "$path" >> "$ANSWERS/calls"
if ((${#changes[@]})); then
  printf '%s\n' "$path: ${changes[*]}" >> "$ANSWERS/changes"
else
  jq -r "$filter" "$ANSWERS/${path%%\?*}.json"
fi
