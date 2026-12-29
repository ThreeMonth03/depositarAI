#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare checkout
stand_in_registry() {
  python3 -B "${BASH_SOURCE[0]%/*}/stand_in_registry.py"
}

machine() { # As the page says, on a machine that has nothing of the site yet
  local base new old origin=$HOME/origin.git
  cd "$checkout"
  old=$(git merge-base HEAD~1 origin/main)
  git config user.name tests && git config user.email tests
  if [[ ${GITHUB_REF:?} == refs/tags/v* ]]; then
    git merge-base --is-ancestor HEAD origin/main
  elif [[ $GITHUB_REF != refs/heads/main ]]; then
    # Only main publishes images, so a branch uses those of its base.
    base=$(git merge-base HEAD origin/main)
    git worktree add --quiet "$HOME/base" "$base"
    (cd "$HOME/base" &&
      PYTHONPATH=src python3 -B -m depositarai.operations.image_registry) > "$HOME/images.json"
    stand_in_registry
    # The API in these images answers with the contract of the base.
    git checkout --quiet "$base" -- src/depositarai/transport/version.py
    git commit --quiet --all --message 'Use the images of main'
    # The programs of the tests run from this checkout, with its own version.
    git checkout --quiet HEAD~1 -- src/depositarai/transport/version.py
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
  [[ ${UPDATE-} == true ]] || use origin/main
  follow 'Close the ports'
  sudo ufw status verbose
  follow 'Install Kubernetes'
  # k3s can't answer this in its first seconds.
  timeout 120 bash -c 'until sudo k3s secrets-encrypt status; do sleep 2; done' |
    grep -F 'Encryption Status: Enabled'
}

use() { # Take this version of the code, with its tools.
  cd "$HOME/depositarAI"
  git switch --quiet --detach "$1"
  bash scripts/operations/k3s-release-tools.sh "$HOME/depositarai-tools"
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
  until grep -q 'stand-ins listen' "$folder/log"; do
    kill -0 "$!" || {
      cat "$folder/log"
      return 1
    }
    sleep 1
  done
  listeners > "$HOME/listeners"
  settings HEAD
  install -m 0600 "$folder/model-key.txt" "$HOME/model-key.txt"
  names
  follow 'Store the key'
}
