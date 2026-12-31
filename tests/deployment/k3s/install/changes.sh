#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare SITE_NAMESPACE REFRESH_ROOT REFRESH_CONFIG checkout checks
nano() { # What a person changes in the settings of the version before
  echo 'refresh: {enabled: false}' >> "$1"
}

go_back() { # The version before runs on the same data, and then the new one again.
  local before now
  names
  before=$(git -C "$HOME/depositarAI" rev-parse main)
  # That version never ran here, so make the copy that somebody would have of it.
  settings "$before"
  backup=$(mktemp -d "$HOME/my-site-before.XXXXXXXX")
  cp -a "$HOME/my-site" "$backup/site"
  echo "$before" > "$backup/commit"
  settings origin/main
  running=$(follow 'Go back to the version before' update-the-site.md |
    sed -n 's/^[0-9]* deployed .* //p')
  now=$(git -C "$HOME/depositarAI" rev-parse HEAD)
  [[ $running == "$now" ]]
  follow 'Go back to the version before' update-the-site.md 2 | grep "/commit $before$"
  # The test knows the folder, and this site has no timers to stop.
  for block in 5 6 7; do
    follow 'Go back to the version before' update-the-site.md "$block"
  done
  runs "$before"
  search 路燈 before
  follow 'Keep what runs now' update-the-site.md
  [[ $(< "$backup/commit") == "$before" ]]
  follow 'Get a new version' update-the-site.md
  runs origin/main
  search
}

lost_index() { # The index can be built again while the site is installed.
  names
  follow 'Make the catalog anew' update-the-site.md
  search
}

from_nothing() { # The same site can be made again in another folder, with its version and its list.
  local backup copy withdrawn
  names
  withdrawn=$(cd "$checkout" && PYTHONPATH=src "$checks" -B -c \
    'from tests.deployment.k3s.install.stand_ins import CSV_ID; print(CSV_ID)')
  as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" \
    add --dataset-id "$withdrawn"
  follow 'Keep what runs now' update-the-site.md
  follow 'Save the list' withdraw-a-dataset.md
  follow 'Rebuild from empty storage' recovery.md
  follow 'Rebuild from empty storage' recovery.md 2
  # A new cluster has no list, but this one has kept it.
  kubectl --namespace "$SITE_NAMESPACE" delete configmap withdrawals
  sed --in-place 's|/srv/depositarai|/srv/depositarai-new|' "$HOME/my-site/site.yaml"
  names
  follow 'Start the installation'
  saved=$copy follow 'Put the list back' withdraw-a-dataset.md | tee "$HOME/list.log"
  tail -n 1 "$HOME/list.log" | jq --exit-status --arg withdrawn "$withdrawn" \
    '.status == "listed" and (.datasets | keys) == [$withdrawn]'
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

library() { # A site can have any name, for example the one of a library.
  export other=library
  sed --in-place -e 's|/srv/depositarai[-a-z]*|/srv/library|' \
    -e 's|fields: {}|fields: {remarks: extras.update_frequency, language: wrong.path}|' \
    "$HOME/my-site/site.yaml"
  echo 'refresh: {enabled: true, files: {per_night: 3, pause_seconds: 1}}' >> "$HOME/my-site/site.yaml"
  own_folder /srv/library
  install -m 0600 "$HOME/stand-ins/model-key.txt" "$HOME/model-key.txt"
  names
  follow 'Store the key'
  follow 'Start the installation' | tee "$HOME/another_name.log"
}

another_name() {
  library
  # One path of the settings is right, and one leads to nothing.
  grep -E '^remarks: ([0-9]+) of \1 datasets have a usable value\.$' "$HOME/another_name.log"
  grep -E '^WARNING: 0 of [0-9]+ datasets have a usable value at .wrong\.path' "$HOME/another_name.log"
  search
  night
  # A new version leaves the visitors with the catalog of the night.
  follow 'Start the installation'
  search 海龜
  another_catalog
  remove
}
