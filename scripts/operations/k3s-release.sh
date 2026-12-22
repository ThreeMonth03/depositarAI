#!/usr/bin/env bash
# Release the images that main published for the checked-out commit.
#   k3s-release.sh [--pull-only] RELEASE NAMESPACE REFRESH_ROOT [HELM_OPTION...]
# Run it from the checkout root. docs/guide/operations.md explains the
# environment, the maintenance window and what the release checks.
set -euo pipefail
umask 077

stop() {
  printf '%s\n' "$1" >&2
  exit 1
}

guard() { # Refuse to fill a disk from which the kubelet would delete images.
  python3 -I -B deploy/charts/observability/files/image-filesystem.py \
    guard "$K3S_IMAGE_STORE" "$@"
}

pull_images() { # Every container only exits, so the Pod just downloads.
  jq '{apiVersion: "v1", kind: "Pod", metadata: {name: "image-pull"}, spec: {
    restartPolicy: "Never",
    automountServiceAccountToken: false,
    securityContext: {runAsNonRoot: true, runAsUser: 65534,
      seccompProfile: {type: "RuntimeDefault"}},
    containers: [.images | to_entries[] | {
      name: .key, image: .value, imagePullPolicy: "IfNotPresent",
      command: ["true"], workingDir: "/",
      securityContext: {allowPrivilegeEscalation: false,
        readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}}]
  }}' "$work/images.json" >"$work/pull.json"
  pod=(pod/image-pull "${scope[@]}")
  kubectl delete "${pod[@]}" --ignore-not-found
  guard kubectl create "${scope[@]}" -f "$work/pull.json"
  if ! kubectl wait "${pod[@]}" --timeout=30m \
    --for=jsonpath='{.status.phase}'=Succeeded; then
    kubectl describe "${pod[@]}" >&2
    return 1
  fi
}

cleanup() { # A Pod that stays behind doesn't fail the release.
  rm -rf -- "$work"
  [[ ! -v pod ]] || kubectl delete "${pod[@]}" --ignore-not-found || true
}

preflight=(python3 -B -m search.operations.deployment.k3s_preflight)
transaction=(python3 -B -m search.operations.deployment.k3s_release)
export KUBECONFIG=${KUBECONFIG:?} K3S_IMAGE_STORE=${K3S_IMAGE_STORE:?}
pull_only=
if [[ ${1-} == --pull-only ]]; then
  pull_only=1
  shift
fi
release=${1:?release name} namespace=${2:?namespace}
refresh_root=${3?refresh root, or an empty string without a refresh}
shift 3
scope=(--namespace "$namespace")
work=$(mktemp -d)
trap cleanup EXIT

timer=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/depositarai-k3s-refresh.timer
[[ -n $refresh_root || ! -e $timer ]] ||
  stop 'This host has a refresh timer. Pass its refresh root.'
changes=$(git status --porcelain --untracked-files=normal)
[[ -z $changes ]] || stop 'This checkout has local changes. Use a clean one.'
git merge-base --is-ancestor HEAD origin/main ||
  stop 'Check out a commit of origin/main first.'
K3S_RELEASE_REVISION=$(git rev-parse HEAD)
export K3S_RELEASE_REVISION
python3 -B -m search.operations.image_registry >"$work/images.json"
set -- --set-string "sourceRevision=$K3S_RELEASE_REVISION" "$@" \
  -f "$work/images.json"

slot_check=()
if [[ -z $pull_only && -n $refresh_root ]]; then
  "${transaction[@]}" --check-refresh-units \
    "${REFRESH_PYTHON:?}" "${REFRESH_CONFIG:?}"
  slot=$("${preflight[@]}" --active-refresh-slot "$refresh_root") ||
    stop "$slot"
  slot=$(jq -er .slot <<<"$slot")
  set -- "$@" --set-string "cutover.refreshSlot=$slot"
  slot_check=(--refresh-root "$refresh_root")
fi

echo 'Images that change (< installed, > new):'
helm get values "$release" "${scope[@]}" -o json |
  jq -S '.images | del(.["office-origin"])' |
  diff - <(jq -S .images "$work/images.json" || true) || true
pull_images
[[ -z $pull_only ]] || exit 0

helm template "$release" deploy/k3s/chart "${scope[@]}" "$@" \
  >"$work/release.yaml"
"${preflight[@]}" --release-tls "$work/release.yaml" --kubeconfig "$KUBECONFIG" \
  "${scope[@]}" "${slot_check[@]}"
guard "${transaction[@]}" "$release" "$namespace" "$refresh_root" \
  "$work/release.yaml" "$@"
