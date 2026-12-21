#!/usr/bin/env bash
# Hosted CI-image jobs start as root, but product tests refuse to run as root.
# Run one workflow step as the image's unprivileged ci user:
#   shell: bash scripts/ci/run-as-ci-user.sh [OUTPUT_DIR...] {0}
# Each OUTPUT_DIR is created under RUNNER_TEMP for the ci user, so later root
# steps can read it. RUNNER_TEMP keeps its owner, because the runner writes
# the scripts of later steps there. COVERAGE_FILE selects a shard to stamp
# before the step runs. Pass its directory as an OUTPUT_DIR.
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

# The receipt writer reads dispatcher records after the step exits.
install -d -o ci -g ci -- /opt/ci-runtime/ci-invocations
scratch=$(mktemp -d /tmp/ci-user.XXXXXX)
install -d -o ci -g ci -- "$scratch/home"
chown --no-dereference ci:ci -- "$scratch" "$GITHUB_WORKSPACE"
export HOME="$scratch/home" USER=ci LOGNAME=ci TMPDIR=/tmp

# The runner or root owns the checkout's Git metadata. A local clone of the
# checkout opens its .git directory directly, so trust both paths. The system
# scope also applies to tests that set their own HOME.
for path in "$GITHUB_WORKSPACE" "$GITHUB_WORKSPACE/.git"; do
  git config --system --replace-all --fixed-value \
    safe.directory "$path" "$path"
done
as_ci=(setpriv --reuid=ci --regid=ci --clear-groups --no-new-privs)
if [[ -n ${COVERAGE_FILE:-} ]]; then
  "${as_ci[@]}" bash -e scripts/ci/start-python-coverage.sh \
    "$(dirname -- "$COVERAGE_FILE")"
fi
exec "${as_ci[@]}" bash --noprofile --norc -eo pipefail "$step"
