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
  (cd "$checkout" && PYTHONPATH=src "$checks" -B -m \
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
  [[ ! -v other ]] || export SITE_NAMESPACE=$other HELM_RELEASE=$other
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
  (cd "$REFRESH_ROOT/private" && find . -type f ! -name objects.json -print0 |
    sort -z | xargs -0 sha256sum)
}

open_site() {
  pkill -f 'port-forward --address' || true
  (follow 'Open a way to the site' > /dev/null 2>&1) &
  trap 'pkill -f "port-forward --address" || true' EXIT
}

machine() { # As the page says, on a machine that has nothing of the site yet
  local base new old origin=$HOME/origin.git
  cd "$checkout"
  old=$(git merge-base HEAD~1 origin/main)
  git config user.name tests && git config user.email tests@example.invalid
  if [[ ${GITHUB_REF:?} == refs/tags/v* ]]; then
    git merge-base --is-ancestor HEAD origin/main
  elif [[ $GITHUB_REF != refs/heads/main ]]; then
    # Only main publishes images, so a branch uses those of its base.
    base=$(git merge-base HEAD origin/main)
    git worktree add --quiet "$HOME/base" "$base"
    (cd "$HOME/base" &&
      PYTHONPATH=src python3 -B -m depositarai.operations.image_registry) > "$HOME/images.json"
    echo 'print(open("/home/runner/images.json").read())' \
      > src/depositarai/operations/image_registry.py
    git commit --quiet --all --message 'Use the images of main'
  fi
  new=$(git rev-parse HEAD)
  # Start with the previous commit and expose only the test release tag.
  git init --quiet --bare "$origin"
  git -C "$origin" fetch --quiet --no-tags "$checkout" "$new"
  git -C "$origin" symbolic-ref HEAD refs/heads/main
  git -C "$origin" update-ref refs/heads/main "$old"
  git config --global url."file://$origin".insteadOf \
    https://github.com/ThreeMonth03/depositarAI.git
  # The packages of the tests, for the programs of this folder
  bash scripts/ci/install/install-tool.sh uv "$HOME/checks/uv"
  "$HOME/checks/uv/uv" python install --quiet 3.13
  python=$("$HOME/checks/uv/uv" python find --managed-python 3.13)
  UV_PYTHON=$python bash scripts/ci/install/packages.sh "$HOME/checks" checks
  follow 'Install the programs'
  follow 'Get the code and the tools'
  git -C "$origin" update-ref refs/heads/main "$new"
  if [[ $GITHUB_REF == refs/tags/v* ]]; then
    git -C "$origin" tag "${GITHUB_REF#refs/tags/}" "$new"
  fi
  cd "$HOME/depositarAI"
  git fetch --quiet --tags origin
  git switch --quiet --detach origin/main
  bash scripts/operations/k3s-release-tools.sh "$HOME/depositarai-tools"
  follow 'Close the ports'
  sudo ufw status verbose
  follow 'Install Kubernetes'
}

settings() { # What a person writes into the example of a version. Only the last site has a refresh.
  local address
  address=$(ip -4 -json route get 1.1.1.1 | jq -r '.[0].prefsrc')
  mkdir -p "$HOME/my-site"
  git -C "$HOME/depositarAI" show "$1:deploy/k3s/my-site/site.yaml" |
    sed -e "s|https://models.example/v1|http://${address}:8081/v1|" \
      -e 's|filter: ""|filter: "organization:parks"|' -e '/^refresh:/d' > "$HOME/my-site/site.yaml"
}

stand_ins() {
  local address folder=$HOME/stand-ins
  mkdir -p "$folder"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Stand-in' \
    -addext 'subjectAltName=DNS:ckan.example.org,DNS:second.example.org' \
    -keyout "$folder/key.pem" -out "$folder/certificate.pem" 2> /dev/null
  cat /etc/ssl/certs/ca-certificates.crt "$folder/certificate.pem" > "$folder/trusted.pem"
  echo '127.0.0.1 ckan.example.org second.example.org' | sudo tee -a /etc/hosts
  sudo sysctl --write net.ipv4.ip_unprivileged_port_start=443
  address=$(ip -4 -json route get 1.1.1.1 | jq -r '.[0].prefsrc')
  (ours stand_ins "$folder" "$address" > "$folder/log" 2>&1) &
  until grep -q 'stand-ins listen' "$folder/log"; do sleep 1; done
  listeners > "$HOME/listeners"
  settings origin/main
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
  refused 'Another install or the nightly refresh works in this folder' "$HOME/my-site/site.yaml"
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
    "$REFRESH_ROOT"/build/*/catalog-build.json
}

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

runs() { # Whether the site runs this version of the clone
  local installed version
  installed=$(value .sourceRevision)
  version=$(git -C "$HOME/depositarAI" rev-parse "$1")
  [[ $installed == "$version" ]]
}

index_ready() { # Whether the index gets ready within this time
  kubectl --namespace "$SITE_NAMESPACE" wait pod/opensearch-search-0 \
    --for=condition=Ready --timeout="$1"
}

end_certificate() { # Let the index run with a certificate that has ended.
  local private=$REFRESH_ROOT/private secret
  secret=$(value .inputs.catalogTLS)
  openssl req -new -key "$private/index/node-key.pem" -subj /CN=opensearch-search \
    -addext 'subjectAltName=DNS:opensearch-search,IP:127.0.0.1' |
    openssl x509 -req -copy_extensions copy -CA "$private/index-ca/root-ca.pem" \
      -CAkey "$private/index-ca/root-ca-key.pem" -set_serial 1 -days -1 -out "$HOME/ended.pem"
  openssl x509 -in "$HOME/ended.pem" -noout -enddate
  never openssl x509 -in "$HOME/ended.pem" -noout -checkend 0
  cat "$HOME/ended.pem" > "$private/index/node.pem"
  kubectl --namespace "$SITE_NAMESPACE" get secret "$secret" --output json |
    jq --rawfile pem "$HOME/ended.pem" --rawfile key "$private/index/node-key.pem" \
      '.data += ({"node.pem": $pem, "node-key.pem": $key} | map_values(@base64)) |
        del(.metadata.uid, .metadata.resourceVersion)' |
    kubectl replace --force -f -
  # Kubernetes keeps the old Secret, which can't change, until it starts again.
  sudo systemctl restart k3s
  timeout 120 bash -c 'until kubectl get --raw /readyz; do sleep 2; done'
  kubectl --namespace "$SITE_NAMESPACE" delete pod opensearch-search-0
  kubectl --namespace "$SITE_NAMESPACE" wait pod/opensearch-search-0 \
    --for=create --timeout=60s
  kubectl --namespace "$SITE_NAMESPACE" wait pod/opensearch-search-0 \
    --for=jsonpath='{.status.phase}'=Running --timeout=120s
  kubectl --namespace "$SITE_NAMESPACE" exec opensearch-search-0 -- \
    cat /usr/share/opensearch/config/node.pem | cmp - "$HOME/ended.pem"
  never index_ready 90s
}

by_hand() { # The page for a site with the nightly refresh, where install only stops
  names
  end_certificate
  follow 'Replace an ended certificate of the index' certificates.md
  index_ready 10s
}

too_late() { # The certificate of the index has ended, and the same command helps.
  names
  end_certificate
  # The site stays as it is while the next version can't start.
  touch "$HOME/depositarAI/changed"
  refused 'the release failed' "$HOME/my-site/site.yaml"
  kubectl --namespace "$SITE_NAMESPACE" get deployment/web statefulset/opensearch-search
  rm "$HOME/depositarAI/changed"
  follow 'Start the installation' | tee "$HOME/too_late.log"
  grep '^Removing the programs' "$HOME/too_late.log"
  # The vectors were there all the time.
  never grep '^Computing' "$HOME/too_late.log"
  search
}

kubeconfig_end() {
  kubectl config view --raw --output 'jsonpath={.users[0].user.client-certificate-data}' |
    base64 -d | openssl x509 -noout -enddate
}

renew() { # The certificates of Kubernetes too, long before they end
  local after before
  names
  before=$(kubeconfig_end)
  follow 'Renew the certificates' update-the-site.md
  after=$(kubeconfig_end)
  echo "$before, and now $after"
  [[ $before != "$after" ]]
  sudo k3s certificate check --output table
  search
}

go_back() { # The version before runs on the same data, and then the new one again.
  local before
  names
  before=$(git -C "$HOME/depositarAI" rev-parse main)
  # What the page asks for before each new version, as it was then
  settings "$before"
  git -C "$HOME/depositarAI" switch --quiet --detach "$before"
  follow 'Keep what runs now' update-the-site.md
  settings origin/main
  follow 'Go back to the version before' update-the-site.md
  runs "$before"
  search 路燈 before
  follow 'Get a new version' update-the-site.md
  runs origin/main
  search
}

lost_index() { # The index can be built again while the site is installed.
  names
  follow 'Make the catalog anew' update-the-site.md
  search
}

from_nothing() { # The same site can be made again in another folder.
  names
  follow 'Rebuild from empty storage' recovery.md
  sed --in-place 's|/srv/depositarai|/srv/depositarai-new|' "$HOME/my-site/site.yaml"
  names
  follow 'Start the installation'
  search
}

remove() { # Nothing of the site stays in the cluster, and its folder is gone.
  names
  show
  follow 'See that the names are right' update-the-site.md | grep "^$SITE_NAMESPACE "
  follow 'Delete everything' update-the-site.md
  [[ ! -e $REFRESH_ROOT && ! -e $HOME/model-key.txt ]]
  kubectl get namespaces,persistentvolumes --output name | tee "$HOME/left"
  never grep -E "$SITE_NAMESPACE|persistentvolume" "$HOME/left"
  never systemctl --user cat depositarai-k3s-refresh.timer
}

another_name() { # A site can have any name, for example the one of a library.
  export other=library
  sed --in-place -e 's|/srv/depositarai-new|/srv/library|' \
    -e 's|fields: {}|fields: {remarks: extras.update_frequency, language: wrong.path}|' \
    "$HOME/my-site/site.yaml"
  echo 'refresh: {enabled: true, files: {per_night: 3, pause_seconds: 1}}' >> "$HOME/my-site/site.yaml"
  own_folder /srv/library
  install -m 0600 "$HOME/stand-ins/model-key.txt" "$HOME/model-key.txt"
  names
  follow 'Store the key'
  follow 'Start the installation' | tee "$HOME/another_name.log"
  # One path of the settings is right, and one leads to nothing.
  grep -E '^remarks: ([0-9]+) of \1 datasets have a value\.$' "$HOME/another_name.log"
  grep -E '^WARNING: 0 of [0-9]+ datasets have a value at .wrong\.path' "$HOME/another_name.log"
  search
  night
  # A new version leaves the visitors with the catalog of the night.
  follow 'Start the installation'
  search 海龜
  another_catalog
  remove
}

unit() { # Start a service of the refresh, and print what it says.
  systemctl --user start "$1" || true
  follow 'See whether it worked' nightly-refresh.md
  sudo journalctl _SYSTEMD_USER_UNIT="$1" --output cat
}

night() { # A dataset changes, and the refresh brings it into the search.
  local settings=$REFRESH_ROOT/refresh-settings.json
  systemctl --user is-enabled depositarai-k3s-{refresh,visibility}.timer
  systemctl --user set-environment "SSL_CERT_FILE=$SSL_CERT_FILE"
  # The real service of the refresh starts, but it works only at 19:30 UTC.
  unit depositarai-k3s-refresh.service | tee "$HOME/night.log"
  grep '"outside_start_window"' "$HOME/night.log"
  unit depositarai-k3s-visibility.service | tee "$HOME/night.log"
  grep '"status": "checked"' "$HOME/night.log"
  touch "$HOME/stand-ins/next-day"
  ours refresh_now "$settings" | tee "$HOME/night.log"
  tail -n 1 "$HOME/night.log" | jq --exit-status '.status == "refreshed" and .files.read == 3
    and .diff == {added: 0, missing: 0, changed: 4}'
  jq --exit-status '.status == "refreshed"' /var/lib/depositarai-refresh-status/last-run.json
  search 海龜
  ours first_search csv
}

another_catalog() { # The site reads a second CKAN site, after nights with the first one.
  local settings=$REFRESH_ROOT/refresh-settings.json
  sed --in-place -e 's|https://ckan.example.org|https://second.example.org|' \
    -e 's|organization:parks|organization:roads|' "$HOME/my-site/site.yaml"
  # Without the commands of the page, the site and its nights stay as they are.
  refused 'invalid public metadata cache marker' "$HOME/my-site/site.yaml"
  search 海龜
  systemctl --user is-active depositarai-k3s-{refresh,visibility}.timer
  follow 'Make the catalog anew' update-the-site.md
  search | tee "$HOME/second.log"
  grep -q 'https://second.example.org/dataset/' "$HOME/second.log"
  systemctl --user is-active depositarai-k3s-{refresh,visibility}.timer
  unit depositarai-k3s-visibility.service | tee "$HOME/night.log"
  tail -n 1 "$HOME/night.log" | grep '"status": "checked"'
  ours refresh_now "$settings" | tee "$HOME/night.log"
  tail -n 1 "$HOME/night.log" | jq --exit-status '.status == "unchanged"'
}

outside() { # Only what listened before the installation may listen now.
  listeners | diff "$HOME/listeners" -
  other_computer
  echo 'Nothing new can be reached from outside.'
}

other_computer() { # It has an address of its own, and the firewall stops it.
  local address log='UFW BLOCK.* SRC=192.0.2.2 .*PROTO=UDP .*DPT=8472 '
  address=$(ip -4 -json route get 1.1.1.1 | jq -r '.[0].prefsrc')
  sudo ip netns add other
  sudo ip link add to-other type veth peer name eth0 netns other
  sudo ip address add 192.0.2.1/24 dev to-other
  sudo ip link set to-other up
  sudo ip -n other address add 192.0.2.2/24 dev eth0
  sudo ip -n other link set eth0 up
  sudo ip -n other route add default via 192.0.2.1
  # This port never answers, so the firewall has to say that it stopped us.
  timeout 120 bash -c "until sudo journalctl --dmesg --since -3min | grep '$log'; do
    sudo ip netns exec other bash -c 'echo > /dev/udp/$address/8472'; sleep 5; done"
  never answers 6443
  never answers 10250
  # Without the firewall, both would answer.
  sudo ufw allow from 192.0.2.2
  answers 6443
  answers 10250
  sudo ufw delete allow from 192.0.2.2
  never answers 6443
  sudo ip netns delete other
}

answers() { # Ask as the page says, from the other computer.
  sudo ip netns exec other curl --insecure --silent --show-error --max-time 5 \
    --output /dev/null "https://$address:$1"
}

show() {
  free -m
  df -h /
  export KUBECONFIG=$HOME/.kube/config
  local SITE_NAMESPACE=depositarai
  [[ $step != another_name ]] || SITE_NAMESPACE=library
  kubectl get nodes,pods,pvc,pv --all-namespaces --output wide || true
  kubectl top pods --all-namespaces || true
  kubectl --namespace "$SITE_NAMESPACE" get events --sort-by .lastTimestamp | tail -40 || true
  for part in service/conversation-api deployment/filtered-embedding deployment/web \
    statefulset/opensearch-search; do
    echo "== $part"
    kubectl --namespace "$SITE_NAMESPACE" logs "$part" --all-containers --tail 40 || true
  done
  du -sh "/srv/$SITE_NAMESPACE"/* || true
}

trap '(($? == 0)) || show; pkill -f k3s.install.stand_ins || true' EXIT
for step in machine stand_ins cut_install cut_vectors cut_upgrade go_on search again \
  other_site outside by_hand too_late renew go_back lost_index from_nothing remove another_name; do
  echo "::group::$step"
  started=$SECONDS
  ("$step")
  echo "::endgroup::"
  echo "$step: $((SECONDS - started)) seconds"
done
