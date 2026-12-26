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

pull_images() {
  jq --rawfile release "$work/release.yaml" -f deploy/k3s/image-pull.jq \
    "$work/images.json" > "$work/pull.json"
  kubectl get nodes -o json > "$work/nodes.json"
  if ! jq -e --slurpfile nodes "$work/nodes.json" '
    [$nodes[0].items[].status.images[]?.names[]] as $cached |
    all(.spec.containers[]; .image as $image | $cached | index($image) != null)
  ' "$work/pull.json" > /dev/null; then
    python3 -I -B deploy/charts/observability/files/image-filesystem.py \
      reserve "$K3S_IMAGE_STORE"
  fi
  pod=(pod/image-pull "${scope[@]}")
  kubectl delete "${pod[@]}" --ignore-not-found --request-timeout=60s
  guard kubectl create "${scope[@]}" -f "$work/pull.json"
  if ! kubectl wait "${pod[@]}" --timeout=30m \
    --for=jsonpath='{.status.phase}'=Succeeded; then
    kubectl describe "${pod[@]}" >&2
    return 1
  fi
}

cleanup() { # A Pod that stays behind doesn't fail the release.
  rm -rf -- "$work"
  [[ ! -v pod ]] || kubectl delete "${pod[@]}" --ignore-not-found --request-timeout=60s || true
}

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
trap cleanup EXIT

changes=$(git status --porcelain --untracked-files=normal)
[[ -z $changes ]] || stop 'This checkout has local changes. Use a clean one.'
git merge-base --is-ancestor HEAD refs/remotes/origin/main ||
  stop 'Check out a commit of origin/main first.'
K3S_RELEASE_REVISION=$(git rev-parse HEAD)
# install holds the lock, has checked its file and passes its own values too.
[[ -n $only_given && -n ${SITE_LOCK-} ]] || "${settings[@]}" --check-site "$namespace" "$@"
python3 -B -m depositarai.operations.image_registry > "$work/images.json"
helm get values "$release" "${scope[@]}" -o json > "$work/installed.json" \
  2> "$work/error" || grep -q 'release: not found' "$work/error" ||
  stop "Helm can't read the installed values. $(< "$work/error")"
[[ -s $work/installed.json ]] || echo '{}' > "$work/installed.json"
jq ${only_given:+-n} -f deploy/k3s/installed-values.jq "$work/installed.json" > "$work/values.json"
set -- --set-string "sourceRevision=$K3S_RELEASE_REVISION" \
  -f "$work/values.json" "$@" -f "$work/images.json"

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
"${settings[@]}" ${pull_only:+--pull-only} "$namespace" "$work" "$@"
set -- -f "$work/normalized.json" -f "$work/settings.json"
helm template "$release" deploy/k3s/chart "${scope[@]}" "$@" > "$work/release.yaml"
pull_images
[[ -z $pull_only ]] || exit 0

"${preflight[@]}" --release-tls "$work/release.yaml" --kubeconfig "$KUBECONFIG" \
  "${scope[@]}" "${slot_check[@]}"
guard "${transaction[@]}" "$release" "$namespace" "$refresh_root" \
  "$work/release.yaml" "$@"
