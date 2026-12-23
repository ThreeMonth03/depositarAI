#!/bin/sh
set -eu

if [ "${0##*/}" = sleep ]; then
  printf '%s\n' "$1" >> delays
  exit
fi

target=
url=
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output)
      shift
      target=$1
      ;;
    --url)
      shift
      url=$1
      ;;
    *) ;;
  esac
  shift
done
test -n "${target}" && test -n "${url}" || exit 99
printf '%s\n' "${url}" >> transfers
case ${TEST_TRANSFER:-download} in
  transfer)
    printf 'partial' > "${target}"; exit 1
    ;;
  checksum) printf 'wrong' > "${target}" ;;
  *) printf 'fixture jar' > "${target}" ;;
esac
