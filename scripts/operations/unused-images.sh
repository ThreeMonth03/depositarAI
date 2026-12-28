#!/usr/bin/env bash
# List the images on this host that no Pod uses and neither version needs.
# Usage: unused-images.sh RUNNING BEFORE, two Helm revisions of $HELM_RELEASE.
set -euo pipefail

stop() {
  printf '%s\n' "$1" >&2
  exit 1
}

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for revision in "${1:?Helm revision of the running version}" \
  "${2:?Helm revision of the version before}"; do
  helm get manifest "${HELM_RELEASE:?}" --namespace "${SITE_NAMESPACE:?}" \
    --revision "$revision" > "$work/manifest"
  sed -nE 's/^[ -]*image: *"?([^" ]+)"?.*/\1/p' "$work/manifest" > "$work/images"
  [[ -s $work/images ]] || stop "Helm names no images for revision $revision."
  cat "$work/images" >> "$work/needed"
done
kubectl get pods,deployments,statefulsets,daemonsets,jobs,cronjobs \
  --all-namespaces --output json > "$work/cluster"
jq -r '.. | objects | .image, .imageID | strings | select(. != "")' \
  "$work/cluster" > "$work/images"
[[ -s $work/images ]] || stop 'Kubernetes names no images of running Pods.'
cat "$work/images" >> "$work/needed"
k3s=$(command -v k3s)
sudo "$k3s" crictl images --output json | jq .images > "$work/host"
jq -e 'length > 0' "$work/host" > /dev/null || stop 'k3s names no images on this host.'

# A tag can leave out the registry and :latest. A digest or an ID is enough.
jq -r --rawfile needed "$work/needed" '
  def full:
    if contains("@") then sub(".*@"; "")
    elif startswith("sha256:") then .
    else
      (if test("^([^/]*[.:][^/]*|localhost)/") then .
       elif contains("/") then "docker.io/" + .
       else "docker.io/library/" + . end)
      | if test(":[^/]*$") then . else . + ":latest" end
    end;
  ($needed | split("\n") | map(select(. != "") | full)) as $needed
  | .[] | select(.pinned | not)
  | ([.repoDigests[]?, .repoTags[]? | full] + [.id]) as $names
  | select(($names | length) > 1 and $names - $needed == $names)
  | "\(.id)  \(.size | tonumber / 1e6 | floor) MB  \(.repoTags[0] // .repoDigests[0])"' \
  "$work/host"
