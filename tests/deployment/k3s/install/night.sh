#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare REFRESH_ROOT SSL_CERT_FILE
unit() { # Start a service of the refresh, and print what it says.
  systemctl --user start "$1" || true
  follow 'Did the nightly refresh work?' ../operations.md
  sudo journalctl _SYSTEMD_USER_UNIT="$1" --output cat
}

refresh_now() { # The site refreshes itself with the code that it was installed from.
  code=$HOME/depositarAI ours refresh_now "$@"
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
  refresh_now "$settings" | tee "$HOME/night.log"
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
  refused 'site changed. See update-the-site.md#make-the-catalog-anew' "$HOME/my-site/site.yaml"
  search 海龜
  systemctl --user is-active depositarai-k3s-{refresh,visibility}.timer
  follow 'Make the catalog anew' update-the-site.md
  search | tee "$HOME/second.log"
  grep -q 'https://second.example.org/dataset/' "$HOME/second.log"
  systemctl --user is-active depositarai-k3s-{refresh,visibility}.timer
  unit depositarai-k3s-visibility.service | tee "$HOME/night.log"
  tail -n 1 "$HOME/night.log" | grep '"status": "checked"'
  refresh_now "$settings" | tee "$HOME/night.log"
  tail -n 1 "$HOME/night.log" | jq --exit-status '.status == "unchanged"'
}
