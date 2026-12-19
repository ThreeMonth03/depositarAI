#!/usr/bin/env bash
# Source this before running measured tests for one shard directory.
export COVERAGE_FILE="$1/coverage"
mkdir -p "$1"
git rev-parse HEAD 'HEAD^{tree}' > "$1/source"
