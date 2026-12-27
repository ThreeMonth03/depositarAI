#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare SITE_NAMESPACE REFRESH_ROOT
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
  helm list --namespace "$SITE_NAMESPACE" --pending --output json |
    jq --exit-status --arg status "$1" '.[0].status == $status' > /dev/null
}

cut_install() { # Like a cut of the power while Helm installs the index
  names
  follow 'Check the settings first'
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
