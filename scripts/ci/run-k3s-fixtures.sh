#!/usr/bin/env bash
sudo unshare --net --setuid "$(id -u)" --setgid "$(id -g)" -- \
  env "PATH=$RUNNER_TEMP:$PATH" \
  "K3S_STAGING_SCHEMAS=$K3S_STAGING_SCHEMAS" make static-k3s-fixtures
