#!/usr/bin/env bash
# Open an Issue when a workflow fails on main, and close it when it passes.
set -euo pipefail

: "${GH_REPO:?}" "${WORKFLOW_NAME:?}" "${WORKFLOW_PATH:?}"
export TITLE="Main is failing · $WORKFLOW_NAME"
result=$(bash "$(dirname -- "$0")/main-result.sh" "${WORKFLOW_PATH##*/}")
read -r result url <<< "$result"
# Without a result, or while someone repeats the run, there is nothing to say.
[[ "$result" =~ ^(success|failure|timed_out|cancelled)$ ]] || exit 0

api() {
  gh api "repos/$GH_REPO/$1" --silent "${@:2}"
}

# Each workflow keeps one Issue, which this script opens again if necessary.
issue=$(gh api --paginate \
  "repos/$GH_REPO/issues?state=all&creator=github-actions%5Bbot%5D&per_page=100" \
  --jq '.[] | select(.title == env.TITLE) | "\(.number) \(.state)"')
read -r number state <<< "$issue"

if [[ "$result" == success ]]; then
  if [[ "$state" == open ]]; then
    api "issues/$number/comments" -f body="[$WORKFLOW_NAME is green]($url)."
    api "issues/$number" -X PATCH -f state=closed -f state_reason=completed
  fi
  exit
fi

failed=$(gh api --paginate "repos/$GH_REPO/actions/runs/${url##*/}/jobs?per_page=100" \
  --jq '.jobs[] | select(.conclusion | IN("failure", "timed_out", "cancelled"))
    | .step = first((.steps[]? | select(.conclusion | IN("failure", "cancelled")) | .name), "no failed step")
    | "- **\(.name)** · \(.step)"')
body="**$WORKFLOW_NAME** ended with \`$result\` on \`main\`: [workflow run]($url).

Failed jobs and their first failed steps:

$failed"
if [[ -n "$number" ]]; then
  api "issues/$number" -X PATCH -f state=open -f body="$body"
else
  api issues -f title="$TITLE" -f body="$body" \
    -f 'labels[]=bug' -f 'labels[]=area:ci' -f 'labels[]=priority:P1'
fi
