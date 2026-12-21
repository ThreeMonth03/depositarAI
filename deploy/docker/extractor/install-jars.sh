#!/usr/bin/env bash
set -euo pipefail
here=$(dirname -- "${BASH_SOURCE[0]}")

destination=${1:?Expected a JAR destination}
cache=${2:?Expected a cache directory}
mkdir -p -- "$destination"

install_jar() {
  local checksum=$1 url=$2 filename jar cached delay status
  filename=${url##*/}
  jar=$destination/$filename
  cached=$cache/$filename
  if [[ -f "$cached" && ! -L "$cached" ]] &&
    printf '%s  %s\n' "$checksum" "$cached" | sha256sum --check --status; then
    cp -- "$cached" "$jar"
    echo "Using cached JAR: $filename"
    return
  fi

  echo "Downloading pinned JAR: $filename"
  for delay in 1 2 4 8 16 0; do
    if curl --disable --fail --silent --show-error --location \
      --proto '=https' --proto-redir '=https' --tlsv1.2 --globoff \
      --header 'Cache-Control: no-cache' --connect-timeout 10 --max-time 40 \
      --retry-max-time 120 --retry 5 --retry-all-errors \
      --output "$jar.part" --url "$url"; then
      if printf '%s  %s\n' "$checksum" "$jar.part" |
        sha256sum --check --status; then
        mv -- "$jar.part" "$jar"
        return
      fi
      printf 'Maven checksum mismatch: %s\n' "$filename" >&2
    else
      status=$?
      rm -f -- "$jar.part"
      return "$status"
    fi
    if [[ $delay == 0 ]]; then
      rm -f -- "$jar.part"
      return 1
    fi
    sleep "$delay"
  done
}

while read -r checksum url; do
  install_jar "$checksum" "$url"
done < "$here/jars.lock"
