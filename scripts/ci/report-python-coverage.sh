#!/usr/bin/env bash
set -e

[[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]]
git cat-file -e "$BASE_SHA^{commit}"
report_dir="$RUNNER_TEMP/python-coverage-report"
if [[ ${1:-} == --local ]]; then
  mapfile -t shards <<< "${CI_COVERAGE_SHARDS:?Missing local coverage shards}"
  head="${CI_HEAD_SHA:?Missing tested source SHA}"
else
  shard_dir="$RUNNER_TEMP/python-coverage-shards"
  shards=("$shard_dir/python-coverage-core-host"
    "$shard_dir/python-coverage-core-host-contracts"
    "$shard_dir/python-coverage-core-host-docker"
    "$RUNNER_TEMP/python-coverage-checkout")
  head="${GITHUB_SHA:?Missing tested source SHA}"
fi
tested_head=$(git rev-parse HEAD)
[[ "$tested_head" == "$head" ]]
for shard in "${shards[@]}"; do
  diff -q "$shard/source" <(git rev-parse HEAD 'HEAD^{tree}')
  compgen -G "$shard/coverage.*" >/dev/null
done

mkdir -p "$report_dir"
export COVERAGE_FILE="$report_dir/coverage"
python3 -m coverage combine "${shards[@]}"
python3 -m coverage xml -o "$report_dir/cobertura.xml"
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo 'cobertura=true' >> "$GITHUB_OUTPUT"
fi
total=$(python3 -m coverage report --format=total)
python3 -B -m scripts.ci.coverage_gate "$report_dir" "$BASE_SHA" "$total" "$@"
