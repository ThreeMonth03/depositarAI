#!/usr/bin/env bash
# Hosted CI-image jobs start as root, but product tests refuse to run as root.
# Run one workflow step as the image's unprivileged ci user:
#   shell: bash scripts/ci/run-as-ci-user.sh [OUTPUT_DIR...] {0}
# Each OUTPUT_DIR is created under RUNNER_TEMP for the ci user, so later root
# steps can read it. RUNNER_TEMP keeps its owner, because the runner writes
# the scripts of later steps there.
set -euo pipefail

if (($# < 1)); then
  echo 'usage: run-as-ci-user.sh [OUTPUT_DIR...] SCRIPT' >&2
  exit 2
fi
for name in "${@:1:$#-1}"; do
  case $name in
    '' | /* | *..*)
      echo "output directory must stay under RUNNER_TEMP: $name" >&2
      exit 2
      ;;
  esac
  install -d -o ci -g ci -- "$RUNNER_TEMP/$name"
done
step=${!#}

scratch=$(mktemp -d /tmp/ci-user.XXXXXX)
install -d -o ci -g ci -- "$scratch/home"
chown --no-dereference ci:ci -- "$scratch" "$GITHUB_WORKSPACE"
export HOME="$scratch/home" USER=ci LOGNAME=ci TMPDIR=/tmp

as_ci=(setpriv --reuid=ci --regid=ci --clear-groups --no-new-privs)
# The workspace's Git metadata can be owned by the runner or root.
"${as_ci[@]}" git config --global --add safe.directory "$GITHUB_WORKSPACE"
exec "${as_ci[@]}" bash --noprofile --norc -eo pipefail "$step"
