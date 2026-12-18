#!/usr/bin/env bash
sudo unshare --net --setuid "$(id -u)" --setgid "$(id -g)" -- \
  env "PATH=$RUNNER_TEMP:$PATH" nice -n 19 make static-observability-fixtures
