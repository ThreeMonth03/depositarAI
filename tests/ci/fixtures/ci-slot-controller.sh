#!/usr/bin/env bash
set -eu

[[ $1 == -B && $2 == */scripts/ci/runner/ci_image_dev.py ]]
[[ $3 == --event && $4 == pull_request ]]
printf 'started\n'
read -r released
[[ $released == release ]]
