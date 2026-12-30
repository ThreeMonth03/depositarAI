#!/usr/bin/env bash
# Succeed if the merged pull request has already passed every check on exactly
# the files of this commit. Then ci.yml doesn't repeat them. Fail in every other
# case, also if GitHub gives no clear answer.
set -euo pipefail

: "${GH_REPO:?}" "${GITHUB_SHA:?}"
# A light run skips these jobs of ci.yml, and scans only the changed images.
checks=(validate private-website observability-offline 'Python lock audit'
  'Build reader handbook' 'Copy-paste ratchet' 'Container image security')

api() {
  gh api "repos/$GH_REPO/$1" --jq "$2" "${@:3}"
}

# GitHub can need some seconds to link a commit to its pull request.
for pause in 0 10 10; do
  sleep "$pause"
  pull=$(api "commits/$GITHUB_SHA/pulls" \
    '.[] | select(.merge_commit_sha == env.GITHUB_SHA and .base.ref == "main")
     | "\(.number) \(.head.sha)"')
  [[ -z "$pull" ]] || break
done
read -r number head <<< "$pull"
[[ -n "$head" ]]

commit=$(api "git/commits/$GITHUB_SHA" '"\(.tree.sha) \(.parents[0].sha)"')
read -r tree parent <<< "$commit"
tested=$(api "git/commits/$head" .tree.sha)
[[ "$tree $parent" =~ ^[0-9a-f]{40}\ [0-9a-f]{40}$ && "$tested" == "$tree" ]]
# CI tests a pull request together with main. If the pull request already had
# all of main, both have the same files.
missing=$(api "compare/$parent...$head?per_page=1" .behind_by)
[[ "$missing" == 0 ]]

# The checks could belong to another pull request with the same commit, or to
# an earlier base branch.
pulls=$(api "commits/$head/pulls" "map(select(.head.sha == \"$head\")) | length")
[[ "$pulls" == 1 ]]
moved=$(api "issues/$number/events?per_page=100" '.[].event
  | select(IN("base_ref_changed", "automatic_base_change_succeeded"))' --paginate)
[[ -z "$moved" ]]

# Another workflow or app can have a check with the same name.
suites=$(api "actions/runs?head_sha=$head&per_page=100" '[.workflow_runs[]
  | select(.path | IN(".github/workflows/ci.yml", ".github/workflows/container-images.yml"))
  | .check_suite_id]')
passed=$(api "commits/$head/check-runs?per_page=100" \
  '[.check_runs[] | select(.conclusion != "skipped")
     | select(.check_suite.id | IN('"$suites"'[]))] | group_by(.name)[]
   | max_by(.id) | select(.conclusion == "success") | .name')
for check in "${checks[@]}"; do
  grep -Fxq -- "$check" <<< "$passed"
done
echo "Pull request #$number has passed every check on these files."
