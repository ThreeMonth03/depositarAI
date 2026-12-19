#!/usr/bin/env bash
if [[ "$REPORT_COVERAGE" == true ]]; then
  source scripts/ci/start-python-coverage.sh "$RUNNER_TEMP/python-coverage"
fi
make test-integration SUITE=contracts
make test-integration SUITE=runtime
