#!/usr/bin/env bash
set -eu

controller='-B -m scripts.ci.runner.ci_image_dev'
if [[ "$*" == "$controller --preflight --event pull_request" ]]; then
  printf 'fixture\n'
  exit 0
fi
[[ "$*" == "$controller --expected-commit fixture --event pull_request" ]]
printf 'started\n'
read -r released
[[ $released == release ]]
