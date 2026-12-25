#!/usr/bin/env bash
# Hosted CI-image jobs start as root, but product tests refuse to run as root.
# Run one workflow step as the image's unprivileged ci user:
#   shell: bash scripts/ci/runner/run-as-ci-user.sh [OUTPUT_DIR...] {0}
# Each OUTPUT_DIR is created under RUNNER_TEMP for the ci user, so later root
# steps can read it. RUNNER_TEMP keeps its owner, because the runner writes
# the scripts of later steps there.
set -euo pipefail

if (($# < 1)); then
  echo 'usage: run-as-ci-user.sh [OUTPUT_DIR...] SCRIPT' >&2
  exit 2
fi
: "${RUNNER_TEMP:?}" "${GITHUB_WORKSPACE:?}"
for name in "${@:1:$#-1}"; do
  case $name in
    '' | /* | *..*)
      echo "output directory must stay under RUNNER_TEMP: $name" >&2
      exit 2
      ;;
    *) ;;
  esac
  install -d -o ci -g ci -- "$RUNNER_TEMP/$name"
done
step=${!#}

scratch=$(mktemp -d /tmp/ci-user.XXXXXX)
install -d -o ci -g ci -- "$scratch/home"
chown --no-dereference ci:ci -- "$scratch" "$GITHUB_WORKSPACE"
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
  chown --no-dereference ci:ci -- "$GITHUB_STEP_SUMMARY" || true
fi
export HOME="$scratch/home" USER=ci LOGNAME=ci TMPDIR=/tmp

# The runner or root owns the checkout's Git metadata. A local clone of the
# checkout opens its .git directory directly, so trust both paths. The system
# scope also applies to tests that set their own HOME.
for path in "$GITHUB_WORKSPACE" "$GITHUB_WORKSPACE/.git"; do
  git config --system --replace-all --fixed-value \
    safe.directory "$path" "$path"
done
exec setpriv --reuid=ci --regid=ci --clear-groups --no-new-privs \
  bash --noprofile --norc -eo pipefail "$step"
