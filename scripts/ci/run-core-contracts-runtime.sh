#!/usr/bin/env bash
if [[ "$REPORT_COVERAGE" == true ]]; then
  export COVERAGE_FILE="$RUNNER_TEMP/python-coverage/coverage"
  mkdir -p "$(dirname "$COVERAGE_FILE")"
fi
make test-integration SUITE=contracts
make test-integration SUITE=runtime
