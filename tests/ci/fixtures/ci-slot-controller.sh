#!/usr/bin/env bash
set -eu

[[ "$*" == "-B -m scripts.ci.runner.ci_image_dev --event pull_request" ]]
printf 'started\n'
read -r released
[[ $released == release ]]
