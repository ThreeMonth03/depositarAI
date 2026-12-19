#!/usr/bin/env bash
set -e

[[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]]
git cat-file -e "$BASE_SHA^{commit}"
report_dir="$RUNNER_TEMP/python-coverage-report"
shard_dir="$RUNNER_TEMP/python-coverage-shards"
shards=("$shard_dir/python-coverage-host" "$shard_dir/python-coverage-contracts"
  "$RUNNER_TEMP/python-coverage-checkout")
[[ "$(git rev-parse HEAD)" == "${GITHUB_SHA:?Missing tested source SHA}" ]]
for shard in "${shards[@]}"; do
  diff -q "$shard/source" <(git rev-parse HEAD 'HEAD^{tree}')
  compgen -G "$shard/coverage.*" >/dev/null
done

mkdir -p "$report_dir"
export COVERAGE_FILE="$report_dir/coverage"
python3 -m coverage combine "${shards[@]}"
python3 -m coverage xml -o "$report_dir/cobertura.xml"
diff-cover "$report_dir/cobertura.xml" --compare-branch "$BASE_SHA" \
  --diff-range-notation=.. --ignore-staged --ignore-unstaged --quiet \
  --format "json:$report_dir/changed.json"
total=$(python3 -m coverage report --format=total)
{
  echo '### Python coverage from checkout unit and integration tests'
  echo
  printf 'Total line coverage: **%s%%**\n\n' "$total"
  python3 -I -S -B scripts/ci/coverage-summary.py "$report_dir/changed.json"
} >> "$GITHUB_STEP_SUMMARY"
