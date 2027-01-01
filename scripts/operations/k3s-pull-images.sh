#!/usr/bin/env bash
# Pull the images of a release with one Pod, before anything changes.
# k3s-release.sh starts this with images.json and release.yaml in its folder.
# It removes the Pod at its end. Until then, the kubelet keeps the images.
set -euo pipefail
work=${1:?folder of the release} scope=(--namespace "${2:?namespace}")
: "${K3S_IMAGE_STORE:?}"
store=(python3 -I -B scripts/operations/image-filesystem.py)
pod=(pod/image-pull "${scope[@]}")

jq --rawfile release "$work/release.yaml" -f deploy/k3s/image-pull.jq \
  "$work/images.json" > "$work/pull.json"
kubectl get nodes -o json > "$work/nodes.json"
if ! jq -e --slurpfile nodes "$work/nodes.json" '
  [$nodes[0].items[].status.images[]?.names[]] as $cached |
  all(.spec.containers[]; .image as $image | $cached | index($image) != null)
' "$work/pull.json" > /dev/null; then
  "${store[@]}" reserve "$K3S_IMAGE_STORE"
fi
kubectl delete "${pod[@]}" --ignore-not-found --request-timeout=60s
"${store[@]}" guard "$K3S_IMAGE_STORE" \
  kubectl create "${scope[@]}" -f "$work/pull.json"
echo 'Waiting for the images. The download can take up to 30 minutes.'
if ! kubectl wait "${pod[@]}" --timeout=30m \
  --for=jsonpath='{.status.phase}'=Succeeded; then
  kubectl describe "${pod[@]}" >&2
  exit 1
fi
