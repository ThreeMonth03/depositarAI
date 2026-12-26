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
