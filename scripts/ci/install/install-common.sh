#!/usr/bin/env bash
# Shared checks for installers that write only to a caller-owned directory.
if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
  # shellcheck source=scripts/ci/install/tools.env
  source "$(dirname -- "${BASH_SOURCE[0]}")/tools.env"
fi

prepare_destination() {
  local requested=${1:?Expected a destination directory} machine
  machine=$(uname -sm)
  if [[ "$machine" != 'Linux x86_64' ]]; then
    printf 'The pinned tools need Linux on an x86-64 processor. This is %s.\n' "$machine" >&2
    return 1
  fi
  [[ "$requested" != / && "$requested" != *$'\n'* && "$requested" != *$'\r'* ]]
  mkdir -p -- "$requested"
  destination="$(cd -- "$requested" && pwd -P)"
  [[ "$destination" != / && "$destination" != *$'\n'* && "$destination" != *$'\r'* ]]
}

prepare_download() {
  prepare_destination "$1"
  scratch="$(mktemp -d "$destination/.download.XXXXXX")"
  # mktemp creates 0700, and `cp -a scratch/. destination/` copies that mode onto
  # the tool root, which hides the tool from a non-root container user.
  chmod 0755 -- "$scratch"
  trap 'rm -rf -- "$scratch"' EXIT
}

download_verified() {
  if [[ $# != 3 ]]; then
    printf 'Expected a URL, SHA256 digest and output path\n' >&2
    return 2
  fi
  local url=$1 digest=$2 output=$3 part=$3.part status=0
  # The caller of a big download sets DOWNLOAD_MAX_SECONDS, a number. 0 means no limit.
  curl --disable --fail --silent --show-error --location --globoff \
    --proto '=https' --proto-redir '=https' \
    --tlsv1.2 --connect-timeout 10 --max-time "${DOWNLOAD_MAX_SECONDS:-120}" \
    --retry 3 --retry-max-time 240 \
    --output "$part" --url "$url" || status=$?
  if [[ "$status" == 0 ]] &&
    ! printf '%s  %s\n' "$digest" "$part" | sha256sum --check --status; then
    printf 'Download failed SHA256 verification: %s\n' "$url" >&2
    status=1
  fi
  if [[ "$status" != 0 ]]; then
    rm -f -- "$part"
    return "$status"
  fi
  mv -f -- "$part" "$output"
}

extract_archive() {
  tar --extract --file "$scratch/archive" --directory "$scratch" \
    --no-same-owner --no-same-permissions "$@"
}

install_archive_binary() {
  local tool=$1 member=$2 url=${1}_url digest=${1}_sha256
  download_verified "${!url}" "${!digest}" "$scratch/archive"
  extract_archive "$member"
  install -m 0755 -- "$scratch/$member" "$destination/$tool"
}

install_tree() {
  rm -- "$scratch/archive"
  cp -a -- "$scratch"/. "$destination/"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  download_verified "$@"
fi
