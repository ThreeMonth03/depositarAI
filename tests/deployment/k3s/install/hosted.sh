#!/usr/bin/env bash
# Install a site on a hosted runner with the commands of the handbook. Stand-ins
# play the CKAN site and the language models.
set -euo pipefail
[[ ${GITHUB_ACTIONS-} == true ]] || {
  echo 'Only for a hosted runner, because it installs k3s.' >&2
  exit 1
}
checkout=${GITHUB_WORKSPACE:?}
checks=$HOME/checks/checks/bin/python3

ours() { # Run a program of the tests with the code of this checkout.
  PYTHONPATH="$checkout/src:$checkout" "$checks" -B -m \
    "tests.deployment.k3s.install.$1" "${@:2}"
}

follow() { # Run the commands under a heading of the handbook.
  local commands
  commands=$(ours page "$@")
  printf '\n%s\n' "$commands"
  eval "$commands"
}

names() {
  export SSL_CERT_FILE=$HOME/stand-ins/trusted.pem
  follow 'Set the names'
  # As the page says, somebody with another folder writes that.
  site_folder=$(sed -n 's/^  folder: //p' "$HOME/my-site.yaml")
}

listeners() { # What others could reach, without the ports of k3s that the page names
  sudo ss -Htuln | awk '{print $1, $5}' |
    grep -vE '127\.|\[::1\]|:(6443|10250|8472)$' | sort -u
}

objects() { # Everything that a second run must leave alone, with its version
  kubectl --namespace "$SITE_NAMESPACE" get secrets,configmaps,pvc,services --output json |
    jq -r '.items[] | "\(.kind) \(.metadata.name) \(.metadata.resourceVersion)"' |
    grep -v ' sh\.helm\.release' | sort
  kubectl --namespace "$SITE_NAMESPACE" get pods --output name | sort
  (cd "$site_folder/private" && find . -type f ! -name objects.json -print0 |
    sort -z | xargs -0 sha256sum)
}

open_site() {
  (follow 'Open a way to the site' > /dev/null 2>&1) &
  trap 'pkill -f "port-forward --address" || true' EXIT
}

machine() { # As the page says, on a machine that has nothing of the site yet
  # The clone of the page takes this commit, as if it were on main.
  cd "$checkout"
  git config user.name tests && git config user.email tests@example.invalid
  if [[ ${GITHUB_REF:?} != refs/heads/main ]]; then
    # Only main publishes images, so a branch uses those of its base.
    base=$(git merge-base HEAD origin/main)
    git worktree add --quiet "$HOME/base" "$base"
    (cd "$HOME/base" &&
      PYTHONPATH=src python3 -B -m depositarai.operations.image_registry) > "$HOME/images.json"
    echo 'print(open("/home/runner/images.json").read())' \
      > src/depositarai/operations/image_registry.py
    git commit --quiet --all --message 'Use the images of main'
  fi
  git checkout --quiet -B main
  git config --global url."file://$checkout".insteadOf \
    https://github.com/ThreeMonth03/depositarAI.git
  # The packages of the tests, for the programs of this folder
  bash scripts/ci/install/install-tool.sh uv "$HOME/checks/uv"
  "$HOME/checks/uv/uv" python install --quiet 3.13
  python=$("$HOME/checks/uv/uv" python find --managed-python 3.13)
  UV_PYTHON=$python bash scripts/ci/install/packages.sh "$HOME/checks" checks
  follow 'Install the programs'
  follow 'Get the code and the tools'
  follow 'Install Kubernetes'
}

stand_ins() {
  local address folder=$HOME/stand-ins
  mkdir -p "$folder"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Stand-in' \
    -addext 'subjectAltName=DNS:ckan.example.org' \
    -keyout "$folder/key.pem" -out "$folder/certificate.pem" 2> /dev/null
  cat /etc/ssl/certs/ca-certificates.crt "$folder/certificate.pem" > "$folder/trusted.pem"
  echo '127.0.0.1 ckan.example.org' | sudo tee -a /etc/hosts
  sudo sysctl --write net.ipv4.ip_unprivileged_port_start=443
  address=$(ip -4 -json route get 1.1.1.1 | jq -r '.[0].prefsrc')
  (ours stand_ins "$folder" "$address" > "$folder/log" 2>&1) &
  until grep -q 'stand-ins listen' "$folder/log"; do sleep 1; done
  listeners > "$HOME/listeners"
  # What a person writes with the editor
  sed -e "s|https://models.example/v1|http://${address}:8081/v1|" \
    -e 's|filter: ""|filter: "organization:parks"|' \
    "$HOME/depositarAI/deploy/k3s/my-site.yaml" > "$HOME/my-site.yaml"
  install -m 0600 "$folder/model-key.txt" "$HOME/model-key.txt"
  names
  follow 'Store the key'
}

begin() { # Start the command in a group of its own, so that all of it can end at once.
  log=$HOME/$1.log
  set -m
  (follow 'Start the installation') > "$log" 2>&1 &
  group=$!
  set +m
}

reach() { # Wait until this is true, but not longer than the command runs.
  until "$@"; do
    kill -0 "$group" 2> /dev/null || {
      cat "$log"; exit 1
    }
    sleep 1
  done
}

release_is() {
  helm list --namespace "$SITE_NAMESPACE" --all --output json |
    jq --exit-status --arg status "$1" '.[0].status == $status' > /dev/null
}

cut_install() { # Like a cut of the power while Helm installs the index
  names
  begin cut_install
  reach release_is pending-install
  kill -KILL -- "-$group"
  sleep 2
  release_is pending-install
}

cut_vectors() { # Kill the command while it computes vectors. The next one goes on.
  names
  begin cut_vectors
  reach grep -q '^Computing' "$log"
  # A batch has eight datasets, and is in the index after about 16 seconds.
  sleep 40
  pkill -KILL -f 'depositarai.py install'
  cat "$log"
}

releases_the_site() {
  kubectl --namespace "$SITE_NAMESPACE" get deployment conversation-api > /dev/null 2>&1 || return
  release_is pending-upgrade
}

cut_upgrade() { # The same while Helm adds the site
  names
  begin cut_upgrade
  reach releases_the_site
  # Without its parent, the release goes on, and nobody else may start one.
  pkill -KILL -f 'depositarai.py install'
  refused 'Another install works in this folder' "$HOME/my-site.yaml"
  kill -KILL -- "-$group"
  sleep 2
  release_is pending-upgrade
}

refused() { # The command stops with this message.
  cd "$HOME/depositarAI"
  if python3 scripts/depositarai.py install "$2" 2> "$HOME/error"; then
    echo "It didn't stop: $1"
    exit 1
  fi
  cat "$HOME/error"
  grep -qF "$1" "$HOME/error"
}

go_on() {
  names
  time follow 'Start the installation'
  # The vectors of the killed run were not computed again.
  jq --exit-status '.computed_documents > .written_this_invocation' \
    "$site_folder"/build/*/catalog-build.json
}

search() {
  names
  open_site
  ours first_search
  follow 'Test the models' ../../REFERENCE.md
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
  sed 's|/srv/depositarai|/srv/other|' "$HOME/my-site.yaml" > "$HOME/other.yaml"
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
  SITE_NAMESPACE=$theirs refused "$site_folder must be empty, or made for this" \
    "$HOME/my-site.yaml"
  left=$(ls -A /srv/other)
  [[ -z $left ]]
  kubectl get namespace "$theirs" --output json |
    jq --exit-status '.metadata.labels | has("depositarai-folder") | not'
  kubectl delete namespace "$theirs"
}

lost_index() { # The index can be built again while the site is installed.
  names
  follow 'Make room for a new index' recovery.md
  follow 'Start the installation'
  search
}

from_nothing() { # The same site can be made again in another folder.
  names
  follow 'Rebuild from empty storage' recovery.md
  sed --in-place 's|/srv/depositarai|/srv/depositarai-new|' "$HOME/my-site.yaml"
  names
  follow 'Start the installation'
  search
}

remove() { # Nothing of the site stays in the cluster, and its folder is gone.
  names
  show
  follow 'See that the names are right' | grep -E '^depositarai '
  follow 'Delete everything'
  [[ ! -e $site_folder && ! -e $HOME/model-key.txt ]]
  kubectl get namespaces,persistentvolumes --output name | tee "$HOME/left"
  ! grep -E 'depositarai|persistentvolume' "$HOME/left"
}

outside() { # Only what listened before the installation may listen now.
  listeners | diff "$HOME/listeners" -
  echo 'Nothing new can be reached from outside.'
}

show() {
  free -m
  df -h /
  export KUBECONFIG=$HOME/.kube/config
  local SITE_NAMESPACE=depositarai site_folder=${site_folder-/srv/depositarai}
  kubectl get nodes,pods,pvc,pv --all-namespaces --output wide || true
  kubectl top pods --all-namespaces || true
  kubectl --namespace "$SITE_NAMESPACE" get events --sort-by .lastTimestamp | tail -40 || true
  for part in deployment/conversation-api deployment/filtered-embedding deployment/web \
    statefulset/opensearch-search; do
    echo "== $part"
    kubectl --namespace "$SITE_NAMESPACE" logs "$part" --all-containers --tail 40 || true
  done
  du -sh "$site_folder"/* || true
}

trap '(($? == 0)) || show; pkill -f k3s.install.stand_ins || true' EXIT
for step in machine stand_ins cut_install cut_vectors cut_upgrade go_on search again \
  other_site outside lost_index from_nothing remove; do
  echo "::group::$step"
  started=$SECONDS
  ("$step")
  echo "::endgroup::"
  echo "$step: $((SECONDS - started)) seconds"
done
