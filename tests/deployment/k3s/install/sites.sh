#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare SITE_NAMESPACE HELM_RELEASE REFRESH_ROOT
search() { # Search for data about street lights, or about this word.
  names
  open_site
  ours first_search "$@"
  follow 'Test the models' models.md
}

revision() {
  helm list --namespace "$SITE_NAMESPACE" --output json | jq -r '.[0].revision'
}

again() { # A second run makes nothing again. Helm only counts one more revision.
  local before after
  names
  objects > "$HOME/before"
  before=$(revision)
  time follow 'Start the installation'
  objects | diff "$HOME/before" -
  after=$(revision)
  ((after == before + 1))
  echo "Nothing was made again. Helm went from revision $before to $after."
}

own_folder() {
  sudo install -d -m 0700 -o "$UID" "$1"
}

other_site() { # Another folder must not touch what somebody else made.
  local left theirs=depositarai-shadow
  names
  own_folder /srv/other
  sed 's|/srv/depositarai|/srv/other|' "$HOME/my-site/site.yaml" > "$HOME/other.yaml"
  objects > "$HOME/before"
  refused 'the namespace depositarai has things of others' "$HOME/other.yaml"
  objects | diff "$HOME/before" -
  # Without that check, Kubernetes refuses a second owner of the label.
  if jq -n '{apiVersion: "v1", kind: "Namespace", metadata: {name: "depositarai",
      labels: {"depositarai-folder": "other"}}}' |
    kubectl apply --server-side --field-manager depositarai-other -f - 2> "$HOME/error"; then
    echo 'Two folders can have one namespace.'
    exit 1
  fi
  grep 'conflict with "depositarai-' "$HOME/error"
  # Things of somebody who never used this command
  kubectl create namespace "$theirs"
  kubectl --namespace "$theirs" create secret generic model-key --from-literal key=theirs
  kubectl --namespace "$theirs" create configmap theirs
  SITE_NAMESPACE=$theirs refused "the namespace $theirs has things of others" "$HOME/other.yaml"
  # One folder has one site.
  kubectl --namespace "$theirs" delete configmap theirs
  SITE_NAMESPACE=$theirs refused "$REFRESH_ROOT must be empty, or made for this" \
    "$HOME/my-site/site.yaml"
  left=$(ls -A /srv/other)
  [[ -z $left ]]
  kubectl get namespace "$theirs" --output json |
    jq --exit-status '.metadata.labels | has("depositarai-folder") | not'
  kubectl delete namespace "$theirs"
}

never() { # Stop if this works. `!` alone would go on.
  if "$@"; then
    echo "This must fail: $*"
    exit 1
  fi
}

value() { # Read a value of the last release.
  helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
    jq -r "$1"
}

runs() { # Whether Helm and the website have this version, and Helm itself is the right one
  local installed version
  installed=$(value .sourceRevision)
  version=$(git -C "$HOME/depositarAI" rev-parse "$1")
  [[ $installed == "$version" ]]
  kubectl --namespace "$SITE_NAMESPACE" get deployment web --output json |
    jq --exit-status --arg version "$version" '.spec.template.spec.containers[0].env |
      any(.name == "SOURCE_REVISION" and .value == $version)'
  version=$(helm version --template '{{slice .Version 1}}')
  grep --line-regexp "helm_version=$version" "$HOME/depositarAI/scripts/ci/install/tools.env"
}

index_ready() { # Whether the index gets ready within this time
  kubectl --namespace "$SITE_NAMESPACE" wait pod/opensearch-search-0 \
    --for=condition=Ready --timeout="$1"
}
