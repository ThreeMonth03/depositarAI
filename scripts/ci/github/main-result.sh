#!/usr/bin/env bash
# Print the result and the address of the newest finished run of a workflow on
# main, for example "failure https://…". Without such a run it prints nothing.
#
#   main-result.sh ci.yml
set -euo pipefail

: "${GH_REPO:?}"
runs="repos/$GH_REPO/actions/workflows/$1/runs?branch=main&per_page=100"
# A failed run that someone started again has no new result yet. It counts
# with the name of its state, so nobody takes main for green in the meantime.
# GitHub also calls a run cancelled if a job exceeded its time limit.
rows=$(gh api "$runs" --jq '.workflow_runs[]
  | select(.event == "push" or .event == "schedule")
  | .result = (.conclusion // .status)
  | select(.run_attempt > 1 or
      (.result | IN("success", "failure", "timed_out", "cancelled")))
  | "\(.result) \(.html_url) \(.id)"')
while read -r result url id; do
  # After most merges, ci.yml repeats no check. Such a run proves nothing.
  if [[ "$1 $result" == 'ci.yml success' ]]; then
    full=$(gh api "repos/$GH_REPO/actions/runs/$id/jobs?per_page=100" --jq \
      'any(.jobs[]; .name == "validate" and .conclusion == "success")')
    [[ "$full" == true ]] || continue
  fi
  echo "$result $url"
  break
done <<< "$rows"
