#!/usr/bin/env bash
# Install a site on a hosted runner with the commands of the handbook. Stand-ins
# play the CKAN site and the language models.
set -euo pipefail
[[ ${GITHUB_ACTIONS-} == true ]] || {
  echo 'Only for a hosted runner, because it installs k3s.' >&2
  exit 1
}
# As an account of Ubuntu has it. Others in its group may then write its files.
umask 0002
checkout=${GITHUB_WORKSPACE:?}
checks=$HOME/checks/checks/bin/python3

ours() { # Run a program of the tests with the code of this checkout.
  (cd "${code:-$checkout}" && PYTHONPATH=src "$checks" -B -m \
    "tests.deployment.k3s.install.$1" "${@:2}")
}

follow() { # Run the commands under a heading of the handbook.
  local commands
  commands=$(ours page "$@")
  printf '\n%s\n' "$commands"
  eval "$commands"
}

names() {
  export SSL_CERT_FILE=$HOME/stand-ins/trusted.pem XDG_RUNTIME_DIR=/run/user/$UID
  follow 'Set the names'
  # As the page says, somebody with other names writes those.
  REFRESH_ROOT=$(sed -n 's/^  folder: //p' "$HOME/my-site/site.yaml")
  export REFRESH_CONFIG=$REFRESH_ROOT/refresh-settings.json
  [[ ! -v other ]] || export SITE_NAMESPACE=$other HELM_RELEASE=$other
}

listeners() { # Compare the guide's list before and after the site starts.
  local command
  command=$(ours page 'Check the listening ports' open-to-visitors.md)
  bash -c "$command" | awk '{print $1, $5}' |
    grep -vE '127\.|\[::1\]' | sort -u
}

objects() { # Everything that a second run must leave alone, with its version
  kubectl --namespace "$SITE_NAMESPACE" get secrets,configmaps,pvc,services --output json |
    jq -r '.items[] | "\(.kind) \(.metadata.name) \(.metadata.resourceVersion)"' |
    grep -v ' sh\.helm\.release' | sort
  kubectl --namespace "$SITE_NAMESPACE" get pods --output name | sort
  (cd "$REFRESH_ROOT/private" && find . -type f ! -name objects.json -print0 |
    sort -z | xargs -0 sha256sum)
}

open_site() {
  pkill -f 'port-forward --address' || true
  (follow 'Open a way to the site' > /dev/null 2>&1) &
  trap 'pkill -f "port-forward --address" || true' EXIT
}

source tests/deployment/k3s/install/setup.sh
source tests/deployment/k3s/install/interruptions.sh
source tests/deployment/k3s/install/sites.sh
source tests/deployment/k3s/install/certificates.sh
source tests/deployment/k3s/install/changes.sh
source tests/deployment/k3s/install/night.sh
source tests/deployment/k3s/install/network.sh
source tests/deployment/k3s/install/monitoring.sh
source tests/deployment/k3s/install/update.sh
source tests/deployment/k3s/install/helm.sh

trap '(($? == 0)) || show; pkill -f k3s.install.stand_ins || true' EXIT
steps=(machine stand_ins cut_install cut_vectors cut_upgrade go_on search again
  other_site outside by_hand too_late renew go_back lost_index from_nothing
  monitoring_before monitoring monitoring_off crash remove another_name)
[[ ${UPDATE-} != true ]] || steps=(machine stand_ins version_before monitoring_before
  update monitoring monitoring_off helm_by_hand crash go_back remove nights)
for step in "${steps[@]}"; do
  echo "::group::$step"
  started=$SECONDS
  ("$step")
  echo "::endgroup::"
  echo "$step: $((SECONDS - started)) seconds"
done
