#!/usr/bin/env bash
# Run the pytest tests of one CI job: run-pytest.sh JOB
#
# A test's folder decides its job. core-host takes every folder that no other
# job names here, so CI runs a new test file without any registration. A test
# that needs Docker has the marker docker(job="<ID>"), and only that job runs
# it. A few tests run inside an image without pytest: the unittest/ entries in
# jobs.toml name them.
set -euo pipefail

declare -A folders=(
  ["core-host-api"]=tests/api
  ["core-host-contracts"]=tests/ci
  ["k3s-install"]=tests/deployment/k3s/install
  ["k3s-offline"]=tests/deployment/k3s
  ["observability-offline"]=tests/deployment/observability
  ["observability-producers"]=tests/integration/observability
)
job=${1:?usage: run-pytest.sh JOB}

# By default, runs share a folder and delete its old parts when they end. If two
# runs end together, that can fail, and pytest exits without its summary.
options=(--basetemp="$(mktemp -d)/pytest")
parallel=(-n "${PYTEST_WORKERS:-$(nproc)}" --maxprocesses=4 --dist loadgroup)
if [[ -n ${folders[$job]:-} ]]; then
  options+=("${parallel[@]}" "${folders[$job]}")
  # A folder inside this one can have a job of its own.
  for folder in "${folders[@]}"; do
    [[ $folder != "${folders[$job]}"/* ]] || options+=("--ignore=$folder")
  done
elif [[ $job == core-host ]]; then
  options+=("${parallel[@]}" tests "${folders[@]/#/--ignore=}")
else
  # These tests share Docker names and ports, so they run one by one.
  options+=(tests -m "docker(job='$job')")
fi
if [[ -n ${CI_WORKER_BUDGET:-} ]]; then
  options+=(--ci-worker-budget="$CI_WORKER_BUDGET")
  unset CI_WORKER_BUDGET PYTEST_WORKERS
fi

if [[ ${CI_COVERAGE:-} == true ]]; then
  # In a container job, only this variable has the right path. runner.temp
  # names the directory on the host.
  shard=${RUNNER_TEMP:?}/python-coverage
  mkdir -p -- "$shard"
  git rev-parse HEAD 'HEAD^{tree}' > "$shard/source"
  export COVERAGE_FILE=$shard/coverage
  unset CI_COVERAGE
fi

python_cmd=(python3 -B)
if [[ -n ${COVERAGE_FILE:-} ]]; then
  mkdir -p -- "$(dirname -- "$COVERAGE_FILE")"
  python_cmd+=(-m coverage run --parallel-mode)
fi
exec "${python_cmd[@]}" -m pytest -q --durations=25 --ci-test-suite="$job" "${options[@]}"
