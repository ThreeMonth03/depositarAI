#!/usr/bin/env bash
# Stand-ins for the commands that the guide about visitor data runs.
proxy_fixture() { # docker with one stopped container that writes to both streams
  if [[ $1 == ps ]]; then
    [[ $2 == --all ]] || exit 1
    echo stopped
  else
    [[ $2 == stopped ]] || exit 1
    echo "${first:?}"
    echo "${second:?}" >&2
  fi
}

http_fixture() { # curl that prints its arguments
  printf '%s\n' "$@"
}

http_reply() { # curl that prints the deletions; $second answers for port 3101
  if [[ $* == *:3101/* ]]; then
    eval "${second:?}"
  else
    printf '%s\n' "${jobs:?}"
  fi
}

log_fixture() { # kubectl that prints one line that counts and one that doesn't
  echo "$* marked as processed"
  echo unrelated
}
