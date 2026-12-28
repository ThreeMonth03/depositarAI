#!/usr/bin/env bash
# How a release ends. k3s-release.sh reads this file; don't start it alone.
work='' revision='' step=release.start scope=()
namespace='' pull_only='' only_given=''
unset pulling

stop() {
  printf '%s\n' "$*" >&2
  exit 1
}

explain() { # Stop with advice from what Helm says, without printing a setting.
  python3 -B -m depositarai.operations.deployment.release.helm_errors "$@" < "$work/error"
  exit 1
}

cleanup() {
  local status=$?
  set +e
  [[ -z $work ]] || rm -rf -- "$work"
  [[ ! -v pulling ]] || kubectl delete pod/image-pull "${scope[@]}" \
    --ignore-not-found --request-timeout=60s
  if ((status != 0)); then
    python3 -B -m depositarai.operations.deployment.release.commands \
      "$step" "$status" "$revision"
  fi
  # install can need two releases, so only it knows how they ended.
  [[ -z $namespace || -n $pull_only$only_given ]] ||
    python3 -B -m depositarai.operations.deployment.release.outcome \
      "$step" "$status" "$revision"
  exit "$status"
}
trap cleanup EXIT
# Without these, a signal ends the script with the status 0.
trap 'exit 130' INT
trap 'exit 143' HUP TERM
