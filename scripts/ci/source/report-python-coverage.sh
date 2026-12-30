#!/usr/bin/env bash
# Combine the test coverage, and fail if less than 80% of the changed lines ran.
set -euo pipefail
: "${BASE_SHA:?}" "${RUNNER_TEMP:?}"

[[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]]
git cat-file -e "$BASE_SHA^{commit}"
report_dir="$RUNNER_TEMP/python-coverage-report"
if [[ ${1:-} == --local ]]; then
  directories=${CI_COVERAGE_SHARDS:?Missing local coverage shards}
  head="${CI_HEAD_SHA:?Missing tested source SHA}"
else
  prefix=$RUNNER_TEMP/python-coverage-shards/python-coverage-
  directories=$(python3 -S -B -m scripts.ci.runner.ci_job --manifest |
    jq -er --arg prefix "$prefix" '."python-coverage".needs[] | $prefix + .')
  head="${GITHUB_SHA:?Missing tested source SHA}"
fi
mapfile -t shards <<< "$directories"
tested_source=$(git rev-parse HEAD 'HEAD^{tree}')
[[ ${tested_source%%$'\n'*} == "$head" ]]
for shard in "${shards[@]}"; do
  diff -q "$shard/source" - <<< "$tested_source"
  compgen -G "$shard/coverage.*" > /dev/null
done

mkdir -p "$report_dir"
export COVERAGE_FILE="$report_dir/coverage"
# A program that a test stops can leave an unfinished file. Coverage goes on
# without that file, which can only lower the numbers below.
python3 -m coverage combine "${shards[@]}"
python3 -m coverage xml -o "$report_dir/cobertura.xml"
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo 'cobertura=true' >> "$GITHUB_OUTPUT"
fi
total=$(python3 -m coverage report --format=total)
result=0
# Covered fixtures and tests must not hide product lines without a test.
diff-cover "$report_dir/cobertura.xml" --compare-branch "$BASE_SHA" \
  --diff-range-notation ... --ignore-staged --ignore-unstaged \
  --exclude '*/test/*' '*/tests/*' '*/__tests__/*' '*/fixtures/*' '*/generated/*' 'test_*.py' \
  '*_test.py' conftest.py 'fixture_*.py' '*_fixture.py' '*.generated.py' \
  --fail-under 80 --format "markdown:$report_dir/changed-lines.md" || result=$?
printf 'Total line coverage: **%s%%**\n\n' "$total" |
  cat - "$report_dir/changed-lines.md" >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"
settings=scripts/ci/source/test-coverage.toml
echo "Test lines that never ran, with the limit in $settings:"
python3 -m coverage report --rcfile "$settings" || result=$?
exit "$result"
