#!/usr/bin/env bash
set -euo pipefail

[[ $1 == buildx && $2 == bake ]]
target=${!#}
output=
tagged=
while (( $# )); do
  case $1 in
    --allow)
      # Bake asks for access to the parent of a missing directory.
      if [[ ! -d ${2#fs.*=} ]]; then
        echo 'ERROR: additional privileges requested' >&2
        exit 1
      fi
      ;;
    --set)
      echo "$2" >> "${RUNNER_TEMP:?}/bake-overrides"
      if [[ $2 == "$target.output=type=local,dest="* ]]; then
        output=${2#*,dest=}
      elif [[ $2 == "$target.tags=depositarai-scan:$target" ]]; then
        tagged=1
      fi
      ;;
    --metadata-file)
      [[ $tagged == 1 ]]
      # A containerd store records only this digest.
      printf '{"%s": {"containerimage.digest": "%s"}}\n' \
        "$target" "${IMAGE_ID:?}" > "$2"
      ;;
    *) ;; # The fixture ignores every other option.
  esac
  shift
done
if [[ $target == *-context ]]; then
  cp -R "${CONTEXT_FIXTURE:?}" "${output:?}/ctx"
fi
