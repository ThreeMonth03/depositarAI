#!/usr/bin/env bash
set -e
: "${BASE_SHA:?}" "${RUNNER_TEMP:?}"

[[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]]
git cat-file -e "$BASE_SHA^{commit}"
report_dir="$RUNNER_TEMP/python-coverage-report"
if [[ ${1:-} == --local ]]; then
  mapfile -t shards <<< "${CI_COVERAGE_SHARDS:?Missing local coverage shards}"
  head="${CI_HEAD_SHA:?Missing tested source SHA}"
else
  shards=("$RUNNER_TEMP/python-coverage-shards/python-coverage-"{core-host,core-host-api,core-host-contracts,k3s-offline})
  head="${GITHUB_SHA:?Missing tested source SHA}"
fi
tested_head=$(git rev-parse HEAD)
[[ "$tested_head" == "$head" ]]
tested_source=$(git rev-parse HEAD 'HEAD^{tree}')
for shard in "${shards[@]}"; do
  diff -q "$shard/source" - <<< "$tested_source"
  compgen -G "$shard/coverage.*" > /dev/null
done

mkdir -p "$report_dir"
export COVERAGE_FILE="$report_dir/coverage"
python3 -m coverage combine "${shards[@]}"
python3 -m coverage xml -o "$report_dir/cobertura.xml"
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo 'cobertura=true' >> "$GITHUB_OUTPUT"
fi
total=$(python3 -m coverage report --format=total)
python3 -B -m scripts.ci.source.coverage_gate "$report_dir" "$BASE_SHA" "$total" "$@"
