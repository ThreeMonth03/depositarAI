#!/usr/bin/env bash
# Build the CI image, or run checks and tools in it. --help lists the actions.
set -euo pipefail
export PYTHONPATH="$PWD/src"
# Help must not wait for a slot or log in to the registry.
[[ "${*:1:2}" != 'dev '@(-h|--help) ]] || exec python3 -B -m scripts.ci.runner.ci_image_dev --help
[[ "${*:1:2}" != 'publish '@(-h|--help) ]] || set -- --help
if [[ ${1:-} == dev ]]; then
  shift
  slots=${CI_DEV_SLOTS-2}
  case "$slots" in
    [1-4]) ;;
    *)
      printf '%s\n' 'ci-dev: CI_DEV_SLOTS must be an integer from 1 to 4' >&2
      exit 2
      ;;
  esac

  python=python3
  if [[ ${LANES:-} =~ [^[:space:]] ]]; then
    # Checking lane names reads the TOML job manifest.
    python=
    for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
      if "$candidate" -Ic 'import tomllib' 2> /dev/null; then
        python=$candidate
        break
      fi
    done
    if [[ -z $python ]]; then
      printf '%s\n' 'ci-dev: LANES requires Python 3.11 or newer' >&2
      exit 2
    fi
  fi

  commit=$("$python" -B -m scripts.ci.runner.ci_image_dev --preflight "$@")
  hint='No slot needed: make test TESTS=tests/test_private_io.py'
  hint+='::test_one_process_holds_a_directory'
  # Share the slots across worktrees on this host, including with a networked home.
  slot_dir=${CI_DEV_SLOT_DIR:-"/var/tmp/depositarai-ci-slots-$UID"}
  (umask 077 && mkdir -p -- "$slot_dir")
  slot_mode=$(stat -c '%a' -- "$slot_dir")
  if [[ -L $slot_dir || ! -O $slot_dir || $slot_mode != 700 ]]; then
    printf '%s\n' 'ci-dev: slot directory must be private and account-owned' >&2
    exit 2
  fi

  if [[ ${CI_DEV_DOCKER:-} == 1 ]]; then
    # These checks share image names, so one run at a time locks the machine.
    exec {docker_fd}< /var/tmp
    if ! flock --nonblock "$docker_fd"; then
      printf 'ci-dev: waiting for another run with CI_DEV_DOCKER=1. %s\n' \
        "$hint" >&2
      flock "$docker_fd"
    fi
  fi

  SECONDS=0
  next_report=0
  while :; do
    holders=()
    for ((slot = 1; slot <= slots; slot++)); do
      slot_file=$slot_dir/$slot.lock
      exec {slot_fd}>> "$slot_file"
      if flock --nonblock --conflict-exit-code 75 "$slot_fd"; then
        printf 'pid=%s worktree=%q\n' "$$" "$PWD" > "$slot_file"
        # The controller retains the descriptor across exec. Keep the lock file
        # in place so the kernel can release the same lock when the run exits.
        exec "$python" -B -m scripts.ci.runner.ci_image_dev \
          --expected-commit "$commit" "$@"
      else
        status=$?
      fi
      exec {slot_fd}>&-
      if [[ $status != 75 ]]; then
        exit "$status"
      fi
      IFS= read -r holder < "$slot_file" || holder='owner starting'
      holders+=("slot $slot ($holder)")
    done
    if ((SECONDS >= next_report)); then
      printf 'ci-dev: waited %s s for a local CI slot. Holders: %s. %s\n' \
        "$SECONDS" "${holders[*]}" "$hint" >&2
      next_report=$((SECONDS + 5))
    fi
    sleep 1
  done
fi
case ${1:-} in
  test | format) exec python3 -B -m scripts.ci.runner.ci_image_run "$@" ;;
  publish) exec bash scripts/ci/runner/ci-image-publish.sh ;;
  *) exec python3 -B -m scripts.ci.runner.ci_image "$@" ;;
esac
