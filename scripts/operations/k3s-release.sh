#!/usr/bin/env bash
# Release the published images for this checkout, from its root.
# See docs/guide/operations/release.md for the options and checks.
set -euo pipefail
export PYTHONPATH="$PWD/src"
stop() {
  printf '%s\n' "$*" >&2
  exit 1
}

guard() { # Refuse to fill a disk from which the kubelet would delete images.
  python3 -I -B deploy/charts/observability/files/image-filesystem.py \
    guard "$K3S_IMAGE_STORE" "$@"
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
  exit "$status"
}

step=release.start
work='' revision=''
unset pulling
trap cleanup EXIT

preflight=(python3 -B -m depositarai.operations.deployment.release.preflight)
transaction=(python3 -B -m depositarai.operations.deployment.release.run)
settings=(python3 -B -m depositarai.operations.deployment.release.settings)
arguments=("$@") only_given='' pull_only=''
[[ ${1-} != --pull-only ]] || { pull_only=1 && shift; }
[[ ${1-} != --only-given ]] || { only_given=1 && shift; }
release=${1:?release name} namespace=${2:?namespace}
refresh_root=${3?refresh root, or an empty string without a refresh}
shift 3
# The unit of the release has this folder.
if [[ -n $refresh_root && -z $only_given && -z ${STATE_DIRECTORY-} ]]; then
  caller=$(id -u)
  [[ $caller != 0 ]] || stop 'Start the release as yourself, not as root.'
  exec python3 -B -m depositarai.operations.deployment.release.start "${arguments[@]}"
fi
export KUBECONFIG=${KUBECONFIG:?} K3S_IMAGE_STORE=${K3S_IMAGE_STORE:?} K3S_RELEASE_REVISION
scope=(--namespace "$namespace")
timer=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/depositarai-k3s-refresh.timer
[[ -n $refresh_root || -n $only_given || ! -e $timer ]] ||
  stop 'This host has a refresh timer. Pass its refresh root.'
work=$(mktemp -d)
step=release.checkout

changes=$(git status --porcelain --untracked-files=normal)
[[ -z $changes ]] || stop 'This checkout has local changes. Use a clean one.'
git merge-base --is-ancestor HEAD refs/remotes/origin/main ||
  stop 'Check out a commit of origin/main first.'
K3S_RELEASE_REVISION=$(git rev-parse HEAD)
revision=$K3S_RELEASE_REVISION
step=release.settings
# install holds the lock, has checked its file and passes its own values too.
[[ -n $only_given && -n ${SITE_LOCK-} ]] || "${settings[@]}" --check-site "$namespace" "$@"
step=release.images
python3 -B -m depositarai.operations.image_registry > "$work/images.json"
step=release.settings
helm get values "$release" "${scope[@]}" -o json > "$work/installed.json" \
  2> "$work/error" || grep -q 'release: not found' "$work/error" ||
  stop "Helm can't read the installed values. $(< "$work/error")"
[[ -s $work/installed.json ]] || echo '{}' > "$work/installed.json"
jq ${only_given:+-n} -f deploy/k3s/installed-values.jq "$work/installed.json" > "$work/values.json"
set -- --set-string "sourceRevision=$K3S_RELEASE_REVISION" \
  -f "$work/values.json" "$@" -f "$work/images.json"

step=release.refresh
slot_check=()
if [[ -z $pull_only && -z $refresh_root && -z $only_given ]]; then
  folder=$(jq -r '.storage.folder // empty' "$work/installed.json")
  if [[ -n $folder ]]; then
    exec {lock}< "$folder/."
    flock --nonblock "$lock" || stop 'The site folder is locked. Try again later.'
  fi
fi
if [[ -z $pull_only && -n $refresh_root ]]; then
  [[ -z $only_given ]] || flock --nonblock "${SITE_LOCK-}" ||
    stop 'Cannot take the refresh folder lock through SITE_LOCK.' \
      'Check for a running install or refresh, then start install again.'
  [[ -n $only_given ]] || "${transaction[@]}" --check-refresh-units "$refresh_root"
  K3S_INCUMBENT_REVISION=$(jq -r '.sourceRevision //
    error("Helm names no running commit")' "$work/installed.json")
  export K3S_INCUMBENT_REVISION K3S_INCUMBENT_CHART=$work/deploy/k3s/chart
  git archive "$K3S_INCUMBENT_REVISION" deploy/k3s/chart | tar -x -C "$work"
  slot=$("${preflight[@]}" --active-refresh-slot "$refresh_root") || stop "$slot"
  slot=$(jq -er .slot <<< "$slot")
  set -- "$@" --set-string "refresh.slot=$slot"
  slot_check=(--refresh-root "$refresh_root")
fi
step=release.settings
"${settings[@]}" ${pull_only:+--pull-only} "$namespace" "$work" "$@"
set -- -f "$work/normalized.json" -f "$work/settings.json"
helm template "$release" deploy/k3s/chart "${scope[@]}" "$@" > "$work/release.yaml"
step=release.pull
pulling=1
bash scripts/operations/k3s-pull-images.sh "$work" "$namespace"
[[ -z $pull_only ]] || exit 0

step=release.certificates
"${preflight[@]}" --release-tls "$work/release.yaml" --kubeconfig "$KUBECONFIG" \
  "${scope[@]}" "${slot_check[@]}"
step=release.upgrade
guard "${transaction[@]}" "$release" "$namespace" "$refresh_root" \
  "$work/release.yaml" "$@"
