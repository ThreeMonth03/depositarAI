#!/usr/bin/env bash
# Functions for the hosted installer test, for a site that the version before made.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare REFRESH_ROOT SITE_NAMESPACE HELM_RELEASE
version_before() { # It installs the site with its own programs.
  names
  time follow 'Start the installation'
  runs main
  search 路燈 before
}

update() { # The new version does what its page says.
  names
  revision > "$HOME/revision"
  follow 'Keep what runs now' update-the-site.md
  follow 'Get a new version' update-the-site.md
  runs origin/main
  helm get metadata "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" |
    grep '^APPLY_METHOD: client-side apply$'
  search
}

next_night() { # The refresh works once a day, so let it forget that it has worked.
  jq 'del(.day)' "$REFRESH_ROOT/refresh.json" > "$HOME/refresh.json"
  cat "$HOME/refresh.json" > "$REFRESH_ROOT/refresh.json"
  refresh_now "$REFRESH_ROOT/refresh-settings.json" | tee "$HOME/night.log"
  tail -n 1 "$HOME/night.log" | jq --exit-status '.status == "refreshed"'
}

broken_version() { # One of its programs never gets ready, so the release goes back.
  local good commit=(git -c user.name=tests -c user.email=tests commit --quiet)
  cd "$HOME/depositarAI"
  good=$(git rev-parse HEAD)
  sed --in-place "s|exec: \[wget, .*/healthz'\]|exec: ['false']|" deploy/k3s/chart/workloads.yaml
  "${commit[@]}" --all --message 'Never get ready'
  git push --quiet origin HEAD:refs/heads/main
  refused 'the release failed' "$HOME/my-site/site.yaml"
  grep -F 'release_rollback=ok' "$HOME/error"
  runs "$good"
  search 海龜
  git push --quiet --force origin "$good:refs/heads/main"
  follow 'Get a new version' update-the-site.md
  runs "$good"
}

recipe() { # The recipe of the catalogs that a version builds
  git -C "$HOME/depositarAI" show "$1:src/depositarai/catalog/build/identity.py" |
    grep '^RECIPE_VERSION'
}

older_catalog() { # The version before can't read the new recipe, so the new one goes back first.
  refused 'The catalog needs a newer version of the program.' "$HOME/my-site/site.yaml"
  use origin/main
  follow 'Restore the previous catalog' recovery.md | tee "$HOME/night.log"
  grep '"status": "restored"' "$HOME/night.log"
  search 海龜
  use main
}

nights() { # The same for a site with a refresh, which moves the search to another program.
  local before after
  use main
  settings HEAD
  library
  search 路燈 before
  night
  names
  follow 'Get a new version' update-the-site.md
  runs origin/main
  search 海龜
  next_night
  follow 'Start the installation' | tee "$HOME/release.log"
  grep '^release_slot_sync=ok' "$HOME/release.log"
  search 海龜
  # The version before goes on with what the new one has stored.
  use main
  before=$(recipe main)
  after=$(recipe origin/main)
  if [[ $before != "$after" ]]; then older_catalog; fi
  follow 'Start the installation'
  runs main
  search 海龜
  follow 'Get a new version' update-the-site.md
  runs origin/main
  broken_version
  search 海龜
  remove
}
